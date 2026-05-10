import logging
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, text as sa_text
from sqlalchemy.orm import Session

from app.models import (
    KbChunk,
    KbDocument,
    KbDocumentVersion,
    KbRequirement,
    ProcessingStatus,
    ProcessingTask,
)
from app.core.config import settings
from app.services.document_service import DocumentService, ExtractedDocument, ExtractedPage
from app.services.embeddings import EmbeddingProvider, embed_text, get_embedding_provider
from app.services.llm import LLMProvider, get_ingestion_llm_provider, get_llm_provider
from app.services.storage import ObjectStorage

logger = logging.getLogger(__name__)


def _format_vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"


# ---------------------------------------------------------------------------
# SBC ingestion preprocessing — front-matter skip + commentary detection.
# Both are heuristics tuned for the consolidated SBC PDFs (201, 401, 501,
# 801) but written defensively so they're safe on other documents too.
# ---------------------------------------------------------------------------

# Pattern that matches the first heading of real code content. Tightly
# scoped so a stray "Chapter" mentioned in the foreword doesn't false-fire.
_FIRST_HEADING_RE = re.compile(
    r"""
    (?:^|\n)\s*
    (?:
        CHAPTER\s+\d{1,3}                  # CHAPTER 1, CHAPTER 101
      | SECTION\s+\d{3}                    # SECTION 101 (3-digit code style)
      | \d{3}\.\d+\s+[A-Z][a-zA-Z]         # "101.1 Scope" / "705.2 Projections"
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)


def _skip_front_matter(extracted: ExtractedDocument) -> ExtractedDocument:
    """Drop pages before the first numbered chapter/section heading.

    SBC consolidated PDFs lead with a cover, royal portraits, committee
    roster, foreword, and TOC — typically 5–15 pages of pure noise that
    pollute embeddings if ingested. We scan the first N pages, find the
    first one that looks like real code content (has a numbered heading
    AND substantial prose, not a TOC line of dot-leaders), and start
    from there.

    Conservative behavior: if no heading is found within ``SCAN_LIMIT``
    pages, we keep all pages. We never accidentally drop everything.
    """
    SCAN_LIMIT = 40  # SBC front matter never extends past ~30 pages
    MIN_BODY_CHARS = 250  # Real content pages have at least this much non-dot text
    MAX_DOT_LEADERS = 6   # TOC pages are dense with "...." sequences

    pages = extracted.pages
    if not pages:
        return extracted

    first_real_idx: int | None = None
    for idx, page in enumerate(pages[:SCAN_LIMIT]):
        text = page.text or ""
        if not text.strip():
            continue
        if not _FIRST_HEADING_RE.search(text):
            continue
        # TOC heuristic — dot-leader lines like "Section 705 Exterior Walls .... 154"
        # Real code pages are prose-heavy; TOCs are dot-heavy.
        body_chars = sum(1 for ch in text if not ch.isspace() and ch != ".")
        dot_leaders = text.count("....")
        if body_chars >= MIN_BODY_CHARS and dot_leaders <= MAX_DOT_LEADERS:
            first_real_idx = idx
            break

    if first_real_idx is None or first_real_idx == 0:
        return extracted

    logger.info(
        "Skipping %d front-matter pages (first real content on page %d)",
        first_real_idx,
        first_real_idx + 1,
    )
    new_meta = dict(extracted.metadata or {})
    new_meta["front_matter_skipped"] = first_real_idx
    return ExtractedDocument(
        page_count=extracted.page_count,  # keep original count for citation accuracy
        pages=list(pages[first_real_idx:]),
        metadata=new_meta,
    )


# Patterns that signal a chunk is commentary (informative explanatory
# prose), not normative code text. SBC's Code & Commentaries editions
# put these inline after each clause; the LLM hallucinates fake
# requirements out of them if we don't filter at extraction time.
_COMMENTARY_HEAD_RE = re.compile(
    r"""
    ^\s*
    (?:
        \*?Commentary\*?\s*[:\-]            # Commentary: / *Commentary*: / Commentary -
      | \*\*Commentary\*\*                  # **Commentary** (bold markdown)
      | C\s*[:\-]\s+[A-Z]                   # "C: Some explanation"
    )
    """,
    re.VERBOSE,
)


@contextmanager
def _heartbeat(task_id: str | None, interval_sec: int = 60):
    """Background ``task.updated_at`` ticker for long ingestion runs.

    Why: the worker's zombie-reclaim sweep marks tasks as dead when
    ``updated_at`` is older than ZOMBIE_TASK_AFTER_MIN (8 min). The main
    pipeline only touches ``updated_at`` at major stage boundaries
    (10% / 65% / 100%) via ``_mark()``. On a 2,000-page SBC the Docling
    parse alone takes 15–30 minutes between those marks — well past the
    zombie window. Without this, a healthy long-running task gets
    falsely reclaimed mid-flight, a second worker claims it, and both
    end up duplicating expensive LLM work.

    The heartbeat runs in a daemon thread, opens its own SessionLocal
    so it doesn't fight the main session's transaction, and bumps
    updated_at every ``interval_sec`` seconds until the contextmanager
    exits. If the heartbeat itself errors (DB blip, etc.) we swallow
    and keep trying — better to under-heartbeat than crash the
    ingestion.
    """
    if task_id is None:
        yield
        return

    # Local import — avoids a circular import at module load time and
    # keeps test environments that don't construct a real engine happy.
    from app.db.session import SessionLocal

    stop_event = threading.Event()

    def _ping():
        while not stop_event.wait(interval_sec):
            try:
                with SessionLocal() as hb_db:
                    task = hb_db.get(ProcessingTask, task_id)
                    if task is None:
                        return
                    if task.status != ProcessingStatus.running:
                        # Task moved on (completed / failed / reclaimed
                        # by zombie sweep already) — no point pinging.
                        return
                    task.updated_at = datetime.now(timezone.utc)
                    hb_db.commit()
            except Exception:
                logger.exception("Heartbeat ping failed for task %s", task_id)

    thread = threading.Thread(target=_ping, name=f"hb-{task_id[:8]}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop_event.set()
        thread.join(timeout=5)


def _is_commentary_chunk(text: str) -> bool:
    """Heuristic — is this chunk informative commentary rather than
    normative code?

    Three signals (any one is enough):
      1. Starts with a "Commentary:" / **Commentary** marker (most
         reliable — Docling preserves these labels intact).
      2. High italic ratio relative to length (commentary is typically
         set in italic across the SBC C&C series; Docling renders
         italic as ``*text*`` markdown).
      3. The word "commentary" appears in the first ~150 chars and the
         text is paragraph-form (not a list or table row).

    False-positive cost: a true normative chunk is mis-tagged as
    commentary, so its requirements aren't extracted. The chunk is
    still embedded for retrieval, so a search question about it still
    works — we just don't get a structured KbRequirement record. Low
    blast radius; ship the heuristic and tune from validation.
    """
    if not text:
        return False
    head = text[:200]
    if _COMMENTARY_HEAD_RE.match(head):
        return True
    lower_head = head.lower()
    if "commentary:" in lower_head or "**commentary**" in lower_head:
        return True
    # Italic-density check — only meaningful for chunks long enough to
    # have a real paragraph. ``*`` in markdown almost always means
    # italic/bold; a chunk that's ~5% asterisks by char is heavily
    # styled, which in SBC docs almost always means commentary.
    if len(text) >= 200:
        asterisks = text.count("*")
        if asterisks / len(text) > 0.05:
            return True
    return False


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _persist_pgvector(
    db: Session, table: str, id_to_vector: dict[str, list[float]]
) -> None:
    """Write embeddings to the pgvector column. No-op on non-Postgres."""
    if not id_to_vector or not _is_postgres(db):
        return
    try:
        for row_id, vector in id_to_vector.items():
            db.execute(
                sa_text(
                    f"UPDATE {table} SET embedding = CAST(:qvec AS vector) WHERE id = :id"
                ),
                {"qvec": _format_vector_literal(vector), "id": row_id},
            )
    except Exception:
        logger.exception("Failed to persist vectors to %s; retrieval will fall back to Python path", table)

# Section header patterns:
#  - Require at least one dot in the number (e.g. "15.7", "16.1.1") so we don't
#    misfire on list markers like "4 " or "1.".
#  - Accept an optional ALL-CAPS prefix ("SECTION 15.7").
#  - **Title MUST start with an alphabetic character** (English or Arabic),
#    not a digit. Earlier the title group started with [A-Z0-9], which made
#    table rows like "4.5 1.00 1.21 1.47" parse as section number "4.5" with
#    title "1.00 1.21 1.47" — every table row became a fake section, every
#    cell became a micro-chunk, and the requirement-extraction gate dropped
#    them all because they were <80 chars. Forcing the title to begin with a
#    letter eliminates the false positive without breaking any real code
#    section header (titles always start with a word like "Enclosure",
#    "General", "Definitions", or "ENCLOSURE").
# Common SI / imperial measurement units that show up immediately after a
# numeric value in code tables (e.g. "12.7 mm", "230 MPa", "0.84 mm steel").
# When the candidate "title" begins with one of these, the line is a table
# row, not a section header — reject it.
_UNIT_RE_FRAG = (
    r"(?:mm|cm|m|ft|in|kg|kN|N|MPa|GPa|kPa|Pa|psf|psi"
    r"|Hz|°C|°F|%|kW|W|VA|A|V|kV|Ω)"
)
SECTION_RE = re.compile(
    r"(?m)^\s*((?:SECTION\s+|CHAPTER\s+)?(\d+(?:[-.]\d+){1,5}))\s+"
    # Reject titles that begin with a measurement unit — those are table
    # rows like "12.7 mm No. 6" or "230 MPa Design Yield". Case-insensitive
    # match catches "kN" / "KN" variants (the SBC PDFs are inconsistent).
    rf"(?!(?i:{_UNIT_RE_FRAG})\b)"
    # Reject titles that are an "n/a" placeholder common in code tables.
    r"(?!(?i:n/a)\b)"
    # Title MUST start with an uppercase Latin letter or any Arabic
    # letter. Lowercase-leading lines are body-text cross-references
    # to other sections, e.g. "903.3.1.1 or 903.3.1.2 and the common
    # path of egress travel does not exceed 38 m." — that line lives
    # inside an egress clause but, with the looser [A-Za-z] pattern,
    # would parse as a fake §903.3.1.1 header with an "or 903.3.1.2..."
    # title. The chunker then split the egress body in half and filed
    # the trailing piece under the wrong section number, producing
    # citation drift in the synthesizer (the "lookup_code_section
    # returns content that mentions §X but the body is actually §Y"
    # failure mode that surfaced in the May 2026 review of the
    # New Murraba submission).
    #
    # Real section titles in code books are always Title Case or
    # ALL CAPS — restricting to [A-Z] is a safe tightening that
    # eliminates the cross-reference false positive. Arabic doesn't
    # have case, so the Arabic block stays open.
    #
    # Title length cap dropped from 200 → 80. Real section titles are
    # virtually always under 80 characters; titles longer than that
    # are body text bleeding past the first line break (which can
    # happen when a PDF extractor concatenates a section header with
    # the start of its body text into a single line).
    r"([A-Z؀-ۿ][^\n]{1,80})"
)
# Detect lines that are the running chapter header (repeats on every page) so we
# can skip them when scanning for real section headers.
#
# We have to be conservative here — over-aggressive stripping erases real
# headings, leaving chunks orphaned without their section anchor. The patterns
# below cover the formats we've actually seen in SBC and similar code books:
RUNNING_HEADER_RE = re.compile(
    r"(?m)^\s*CHAPTER\s+\d+\s*[—–-]\s*[A-Z][^\n]{5,120}\s*$"
)

# Multi-line chapter banner: ALL-CAPS title \n CHAPTER N \n ALL-CAPS title.
# This is the SBC 401 layout — three lines repeating on every page that
# leak into chunk text and bloat embeddings without adding any signal.
CHAPTER_BANNER_RE = re.compile(
    r"(?m)^\s*[A-Z][A-Z\s,&\-/]{4,80}\s*\n"
    r"\s*CHAPTER\s+\d+(?:\s*[—–-]\s*[A-Z][^\n]{0,120})?\s*\n"
    r"\s*[A-Z][A-Z\s,&\-/]{4,80}\s*\n"
)

# Standalone running headers we also want gone — never carry information:
#   "CHAPTER 31"           (chapter banner alone)
#   "Page 7" or "Page 7 of 22"   (page numbers)
#   "7"                    (bare page number on its own line)
#   "SBC 201 — General"    (running document title at top of page)
STANDALONE_HEADER_RE = re.compile(
    r"(?m)^\s*("
    r"CHAPTER\s+\d+\s*[—–-]?\s*"  # bare chapter label
    r"|Page\s+\d+(?:\s+of\s+\d+)?\s*"  # page numbers
    r"|\d{1,4}\s*"  # bare page number
    r"|SBC\s+\d+[^\n]{0,80}\s*"  # SBC running header
    r")$"
)

# Trailing page-number contamination: PDF extractors sometimes concatenate
# the page footer into the line above, producing titles like
# "Design Deflectionp.1" or "Generalp.2". Strip the trailing pN/p.N when
# it appears at the end of any line so the section regex sees clean
# titles. Matches: "p.1", "p1", "p.10", "P.5", but not "approx" or
# "principal" — the trailing position + numeric tail rules those out.
PAGE_NUMBER_LEAK_RE = re.compile(
    r"(?m)([A-Za-z]{2,})\s*[pP]\.?(\d{1,4})\s*$"
)

# Normative hint regex — covers English code text, equations, conditional
# clauses, numeric bounds with units, and Arabic equivalents. This drives
# the gate that decides which chunks are worth a (paid) LLM extraction
# call. Too narrow → we lose normative content from structural/electrical
# chapters; too wide → we waste LLM calls on tables of contents and
# captions. The patterns below were tuned to recognize that structural
# code prose like "where: V = base shear" and "the design force shall
# not exceed 1.5g" is normative even when "shall/required/must" don't
# directly appear.
REQUIREMENT_HINT_RE = re.compile(
    r"("
    # Core English modal verbs and superlatives.
    r"\b(?:shall|required|must|not\s+less\s+than|minimum|maximum"
    r"|permitted|prohibited|exceed(?:s|ed)?|at\s+least|no\s+greater\s+than"
    r"|where\s+(?:applicable|required|provided)|when\s+required"
    r"|design(?:ed)?\s+(?:to|for)|in\s+accordance\s+with"
    r"|comply\s+with|conform\s+to)\b"
    # Equations / formulas: "= " preceded by a variable.
    r"|[A-Za-z_][A-Za-z0-9_]{0,8}\s*="
    # Quantitative bounds with units.
    r"|\d+(?:\.\d+)?\s*(?:mm|cm|m\b|ft\b|in\b|kg|kN|kPa|MPa|psf|psi|Hz|°C|°F|%)\b"
    # Arabic normative verbs: "shall", "must not", "minimum", "maximum",
    # "in accordance with", "as required".
    r"|يجب|يلزم|لا\s+يقل|لا\s+يتجاوز|الحد\s+الأدنى|الحد\s+الأقصى"
    r"|وفق\s+|بحسب\s+"
    r")",
    re.I,
)


# Patterns the post-LLM filter uses to recognise garbage requirements that
# slip past the prompt's "do not extract table cells" instruction.
_BARE_MEASUREMENT_RE = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*"
    rf"(?:{_UNIT_RE_FRAG})?"
    r"\s*(?:No\.\s*\d+|n/a|—|-|·)?\s*$",
    re.IGNORECASE,
)
_NORMATIVE_VERB_RE = re.compile(
    r"\b("
    r"shall(?:\s+not)?|must(?:\s+not)?|may(?:\s+not)?"
    r"|is\s+(?:required|permitted|prohibited)|are\s+(?:required|permitted|prohibited)"
    r"|comply\s+with|conform\s+to|in\s+accordance\s+with"
    r"|يجب|يلزم|لا\s+يجوز"  # Arabic equivalents
    r")\b",
    re.IGNORECASE,
)


def _looks_like_table_cell_noise(summary: str, normative_text: str) -> bool:
    """Return True if a (summary, normative_text) pair is almost certainly
    a table cell, equation legend, or dimension entry rather than a real
    normative requirement.

    The platform's accuracy depends on the requirement index containing
    only actionable normative content. A "requirement" with summary
    "0.258 kN" or "12.7 mm No. 6" is worse than useless: it pollutes
    retrieval, fragments citation grounding, and shows up in reviews as
    nonsense findings.

    We declare a requirement noise iff:
      * its summary matches a bare measurement / unit pattern, OR
      * its summary is short (<35 chars) AND it lacks a normative verb in
        either field. Real requirements always carry a "shall/must/is
        required" or equivalent imperative.
    """
    if _BARE_MEASUREMENT_RE.match(summary):
        return True
    too_short = len(summary) < 35
    no_normative_signal = not (
        _NORMATIVE_VERB_RE.search(summary) or _NORMATIVE_VERB_RE.search(normative_text)
    )
    return too_short and no_normative_signal


@dataclass(frozen=True)
class ChunkCandidate:
    text: str
    page_number: int | None
    section_number: str | None = None
    section_title: str | None = None


class RegulationIngestionService:
    def __init__(
        self,
        storage: ObjectStorage,
        docs: DocumentService,
        llm: LLMProvider | None = None,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self.storage = storage
        self.docs = docs
        # Default to the cheaper ingestion-tier provider (Haiku/gpt-4.1-mini).
        # Callers can still pass an explicit premium provider if they want to
        # re-ingest a high-stakes document with Opus quality.
        self.llm = llm or get_ingestion_llm_provider()
        self.embedder = embedder or get_embedding_provider()

    def ingest_version(self, db: Session, version_id: str, task_id: str | None = None) -> KbDocumentVersion:
        # Wrap the entire pipeline in a heartbeat context so big docs
        # (1000+ pages) don't get falsely zombie-reclaimed during the
        # long Docling parse / requirement-extraction phases. The
        # heartbeat thread bumps task.updated_at every minute,
        # independent of the main pipeline's stage-boundary _mark()
        # calls. Cheap insurance — without it, a healthy 30-minute
        # ingestion gets duplicated into two competing workers.
        with _heartbeat(task_id):
            return self._ingest_version_impl(db, version_id, task_id)

    def _ingest_version_impl(self, db: Session, version_id: str, task_id: str | None) -> KbDocumentVersion:
        version = db.get(KbDocumentVersion, version_id)
        if version is None:
            raise ValueError(f"KB document version not found: {version_id}")
        task = db.get(ProcessingTask, task_id) if task_id else None

        self._mark(db, version, task, ProcessingStatus.running, 10)

        # Resume vs. fresh-ingest detection. If chunks already exist
        # for this version, a previous run got at least through the
        # chunking phase before dying — we resume from where it left
        # off rather than re-extracting and re-chunking the document
        # (which is by far the slowest phase for big regulations).
        # This is what makes a zombie-reclaimed SBC 801 finishable
        # in minutes instead of hours.
        existing_chunk_count = (
            db.query(KbChunk)
            .filter(KbChunk.document_version_id == version.id)
            .count()
        )
        # `extracted` is the freshly-parsed document object. On the resume path
        # we skip parsing entirely and rely on the metadata persisted in
        # version.metadata_json from the original run. The finalizer below has
        # to handle both modes — see `resumed_from_existing` guard at line ~1000.
        extracted = None
        resumed_from_existing = False
        if existing_chunk_count > 0:
            resumed_from_existing = True
            existing_req_count = (
                db.query(KbRequirement)
                .filter(KbRequirement.document_version_id == version.id)
                .count()
            )
            existing_marked = (
                db.query(KbChunk)
                .filter(KbChunk.document_version_id == version.id)
                .filter(KbChunk.requirements_extracted_at.isnot(None))
                .count()
            )
            logger.info(
                "Resuming ingestion for version %s: %d chunks already "
                "persisted, %d already-marked-extracted, %d "
                "requirements present. Skipping document extraction "
                "and chunking phases.",
                version.id,
                existing_chunk_count,
                existing_marked,
                existing_req_count,
            )
            self._mark(db, version, task, ProcessingStatus.running, 65)
        else:
            path = self.storage.open_path(version.storage_key)
            extracted = self.docs.extract(path, version.content_type)

            # SBC consolidated PDFs (201, 401, 501, 801) start with
            # 5–15 decorative pages — cover, royal portraits,
            # committee roster, foreword, full TOC. None of that
            # should land in retrieval because it pollutes embeddings
            # (every chunk picks up "Vision 2030" / "Saudi Building
            # Code" boilerplate and crowds real content out of search
            # results). Drop everything before the first numbered
            # chapter/section heading.
            extracted = _skip_front_matter(extracted)

            chunks = self._chunk_pages(extracted.pages)
            # Batch-embed all chunk texts in one provider call to minimize round-trips.
            chunk_vectors = self.embedder.embed_batch(
                candidate.text for candidate in chunks
            )
            created_chunks: list[KbChunk] = []
            for index, (candidate, vector) in enumerate(
                zip(chunks, chunk_vectors)
            ):
                # Commentary chunks (informative explanatory prose,
                # not mandatory clauses) are still stored + embedded
                # for retrieval — users searching "why is this
                # required" want the commentary to surface — but
                # they're flagged so the requirement-extraction step
                # skips them. Otherwise the LLM hallucinates "shall"
                # requirements out of explanatory paragraphs.
                is_commentary = _is_commentary_chunk(candidate.text)
                chunk_row = KbChunk(
                    document_version_id=version.id,
                    chunk_index=index,
                    text=candidate.text,
                    page_number=candidate.page_number,
                    section_number=candidate.section_number,
                    section_title=candidate.section_title,
                    discipline_tags=self._discipline_tags(candidate.text),
                    metadata_json={
                        "extractor": extracted.metadata.get(
                            "extractor", "unknown"
                        ),
                        "embedding": vector,
                        "embedding_provider": self.embedder.label,
                        "is_commentary": is_commentary,
                    },
                )
                db.add(chunk_row)
                created_chunks.append(chunk_row)
            db.flush()
            _persist_pgvector(
                db,
                "kb_chunks",
                {
                    chunk.id: chunk.metadata_json["embedding"]
                    for chunk in created_chunks
                },
            )
            db.commit()  # commit chunks immediately so a crash from
            # this point on can resume without re-doing the
            # expensive document-extraction phase.
            self._mark(db, version, task, ProcessingStatus.running, 65)

        persisted_chunks = (
            db.query(KbChunk)
            .filter(KbChunk.document_version_id == version.id)
            .order_by(KbChunk.chunk_index)
            .all()
        )
        # Stage all requirements first, then do a single batched embed.
        # Two-stage extraction to keep ingestion cost predictable:
        #   1. Gate: skip chunks with no normative hints (shall/must/required/
        #      minimum/maximum/...) — these are typically tables, figure captions,
        #      headers, or continuation prose. Saves 30–50% of LLM calls.
        #   2. Batch: send surviving chunks to the ingestion LLM in groups so
        #      one round-trip covers N chunks instead of one per chunk.
        llm_results: dict[str, list[dict[str, Any]]] = {}
        attempted_ids: set[str] = set()
        # Track per-batch failures so the UI can surface partial-ingest
        # health. Without this, transient API errors during a batch
        # silently produce 0-requirement documents that look "completed"
        # but are actually broken.
        batch_errors: list[dict[str, Any]] = []
        # Cumulative log of (KbRequirement, embed_text) tuples persisted
        # during this run. Each batch persists itself immediately, but
        # we still track everything here so the rare image-fallback
        # path at the end of the function (which checks "did we
        # produce zero requirements?") can decide whether to retry
        # via PDF page images.
        staged: list[tuple[KbRequirement, str]] = []

        # Document-kind branch: reference docs (handbooks, design guides,
        # ASHRAE) skip the requirement-extraction step entirely. Their
        # value is the chunked content surfaced during retrieval, not
        # synthesized "requirements" — the LLM was hallucinating
        # normative clauses out of property tables and equations.
        document = db.get(KbDocument, version.document_id)
        document_kind = (document.kind if document else "regulation") or "regulation"
        skip_requirements = document_kind == "reference"
        if skip_requirements:
            logger.info(
                "Skipping requirement extraction for %s (kind=%s); "
                "chunks + embeddings are sufficient for retrieval.",
                version.id, document_kind,
            )

        if self.llm.is_enabled and not skip_requirements:
            # Three-stage filter:
            #   1. Skip chunks tagged is_commentary=True (Code &
            #      Commentaries editions — explanatory prose, not
            #      requirements). They're still embedded and
            #      retrievable; we just don't want the LLM treating
            #      them as normative clauses.
            #   2. Apply the existing normative-hint gate (shall/must
            #      /required/minimum/maximum/etc.) — saves ~30–50% of
            #      LLM calls on chunks that are definitely not
            #      requirements.
            #   3. Resumability: skip chunks whose
            #      requirements_extracted_at is already set — they
            #      were processed by a previous (possibly crashed)
            #      worker. This is what makes multi-thousand-chunk
            #      documents finishable: a zombie-reclaim no longer
            #      restarts at chunk 0.
            candidates = [
                c
                for c in persisted_chunks
                if not (c.metadata_json or {}).get("is_commentary")
                and c.requirements_extracted_at is None
                and self._needs_llm_extraction(c)
            ]
            attempted_ids = {c.id for c in candidates}
            batch_size = max(1, settings.ingestion_batch_size)
            total_batches = (len(candidates) + batch_size - 1) // batch_size
            already_done = sum(
                1 for c in persisted_chunks if c.requirements_extracted_at is not None
            )
            logger.info(
                "Requirement extraction starting: model=%s, "
                "batch_size=%d, total_chunks=%d, candidates=%d, "
                "already_done=%d, skipped_commentary_or_no_hints=%d, "
                "total_batches=%d",
                getattr(self.llm, "model", self.llm.label),
                batch_size,
                len(persisted_chunks),
                len(candidates),
                already_done,
                len(persisted_chunks)
                - len(candidates)
                - already_done,
                total_batches,
            )

            # Sliding-window concurrent batch processor (Tier 2).
            #
            # The serial loop this replaces was the dominant cost on
            # big regulations — one LLM call at a time meant 1200
            # batches × ~10s/call = several hours of wall clock for
            # SBC 801. Anthropic's API is I/O-bound and rate limits
            # let us run many in parallel; we sit well under Tier 3
            # caps even at concurrency=6.
            #
            # The threading model is deliberately simple:
            #   * A ThreadPoolExecutor runs the LLM calls. Each call
            #     uses only KbChunk *attributes* the main thread
            #     already loaded (id, text, section_number, etc.) —
            #     no DB round-trips happen in worker threads, so we
            #     don't need a separate session per thread.
            #   * The MAIN thread waits for futures to complete one
            #     at a time, persists their results, marks chunks
            #     done, and commits — same per-batch atomicity as
            #     Tier 1, just with more in flight.
            #   * As soon as one future completes, we submit the
            #     next batch to keep the pool saturated. Sliding
            #     window beats wave parallelism because we're never
            #     gated on the slowest call in a wave.
            from concurrent.futures import (
                ThreadPoolExecutor,
                as_completed,
            )
            concurrency = max(1, settings.ingestion_concurrency)
            batch_iter = enumerate(range(0, len(candidates), batch_size))
            in_flight: dict[Any, tuple[int, list[KbChunk]]] = {}
            completed = 0

            def _persist_batch(
                batch_idx: int,
                batch: list[KbChunk],
                batch_result: dict[str, list[dict[str, Any]]],
            ) -> None:
                """Embed + persist one batch's requirements, then
                mark its chunks done. Runs on the main thread so
                SQLAlchemy session ownership is single-threaded."""
                batch_requirements_for_persist: list[
                    tuple[KbRequirement, str]
                ] = []
                for chunk in batch:
                    extracted_requirements = batch_result.get(chunk.id, [])
                    for req_index, requirement in enumerate(
                        extracted_requirements
                    ):
                        key_suffix = (
                            ""
                            if len(extracted_requirements) == 1
                            else f"-{req_index + 1}"
                        )
                        embed_text_for_req = (
                            f"{requirement['summary']}\n"
                            f"{requirement['normative_text']}"
                        )
                        req_row = KbRequirement(
                            document_version_id=version.id,
                            chunk_id=chunk.id,
                            requirement_key=requirement.get("requirement_key")
                            or f"{chunk.section_number or 'REQ-' + str(chunk.chunk_index + 1).zfill(4)}{key_suffix}",
                            summary=requirement["summary"][:900],
                            normative_text=requirement["normative_text"][:3000],
                            applicability=requirement.get(
                                "applicability",
                                {
                                    "section": chunk.section_number,
                                    "page": chunk.page_number,
                                },
                            )
                            or {},
                            discipline_tags=requirement.get("discipline_tags")
                            or chunk.discipline_tags,
                            confidence=float(
                                requirement.get(
                                    "confidence",
                                    0.7 if self.llm.is_enabled else 0.55,
                                )
                            ),
                        )
                        batch_requirements_for_persist.append(
                            (req_row, embed_text_for_req)
                        )
                        db.add(req_row)

                if batch_requirements_for_persist:
                    batch_vectors = self.embedder.embed_batch(
                        text for _, text in batch_requirements_for_persist
                    )
                    for (req_row, _), vec in zip(
                        batch_requirements_for_persist, batch_vectors
                    ):
                        req_row.applicability = {
                            **(req_row.applicability or {}),
                            "_embedding": vec,
                        }
                    db.flush()
                    _persist_pgvector(
                        db,
                        "kb_requirements",
                        {
                            req_row.id: vec
                            for (req_row, _), vec in zip(
                                batch_requirements_for_persist, batch_vectors
                            )
                        },
                    )
                    staged.extend(batch_requirements_for_persist)

                now = datetime.now(timezone.utc)
                for chunk in batch:
                    chunk.requirements_extracted_at = now
                db.commit()

            def _safe_extract(
                batch: list[KbChunk],
            ) -> dict[str, list[dict[str, Any]]]:
                """Wrapper run in worker threads — wraps the LLM
                call in our standard exception handling so a single
                bad batch doesn't bring down the pool."""
                try:
                    return self._extract_requirements_batched(batch)
                except Exception as exc:
                    logger.exception(
                        "Batched LLM extraction raised in worker "
                        "thread; %d chunks affected",
                        len(batch),
                    )
                    raise exc

            def _snapshot(batch: list[KbChunk]) -> list[dict[str, Any]]:
                """Snapshot ORM chunk attributes into plain dicts so
                worker threads never trigger lazy-loads on the main
                thread's session. Without this, threads attempting
                to read `chunk.text` race with the main thread's
                commits and crash with InvalidRequestError."""
                return [
                    {
                        "id": c.id,
                        "text": c.text,
                        "section_number": c.section_number,
                        "section_title": c.section_title,
                        "page_number": c.page_number,
                        "discipline_tags": list(c.discipline_tags or []),
                    }
                    for c in batch
                ]

            with ThreadPoolExecutor(
                max_workers=concurrency,
                thread_name_prefix=f"ingest-{version.id[:8]}",
            ) as executor:
                # Prime the pool with `concurrency` batches in flight.
                for _ in range(concurrency):
                    try:
                        batch_idx, start = next(batch_iter)
                    except StopIteration:
                        break
                    batch = candidates[start : start + batch_size]
                    if not batch:
                        continue
                    fut = executor.submit(_safe_extract, _snapshot(batch))
                    in_flight[fut] = (batch_idx, batch)

                logger.info(
                    "Tier 2 sliding-window started: concurrency=%d, "
                    "batch_size=%d, primed=%d in-flight",
                    concurrency,
                    batch_size,
                    len(in_flight),
                )

                # Drain + refill loop. Each iteration: wait for any
                # one future to complete, persist its result, submit
                # the next batch (if any) to keep the pool saturated.
                while in_flight:
                    done_future = next(as_completed(in_flight))
                    batch_idx, batch = in_flight.pop(done_future)
                    try:
                        batch_result = done_future.result()
                        if batch and not batch_result:
                            batch_errors.append({
                                "batch_index": batch_idx,
                                "batch_size": len(batch),
                                "kind": "empty_response",
                                "message": (
                                    "Batched extraction returned no parsed "
                                    "requirements — likely JSON parse failure "
                                    "or provider error."
                                ),
                                "chunk_ids": [c.id for c in batch],
                            })
                    except Exception as exc:
                        batch_errors.append({
                            "batch_index": batch_idx,
                            "batch_size": len(batch),
                            "kind": "exception",
                            "message": f"{type(exc).__name__}: {str(exc)[:300]}",
                            "chunk_ids": [c.id for c in batch],
                        })
                        batch_result = {}

                    _persist_batch(batch_idx, batch, batch_result)
                    completed += 1

                    # Submit a fresh batch to replace the one that
                    # just completed, keeping the pool full.
                    try:
                        new_batch_idx, new_start = next(batch_iter)
                        new_batch = candidates[
                            new_start : new_start + batch_size
                        ]
                        if new_batch:
                            new_fut = executor.submit(
                                _safe_extract, _snapshot(new_batch)
                            )
                            in_flight[new_fut] = (new_batch_idx, new_batch)
                    except StopIteration:
                        pass  # no more batches to submit; drain remaining

                    # Per-batch progress reporting. Maps the
                    # extraction phase into the 65→95% slice of the
                    # task progress bar.
                    if task is not None:
                        fraction = completed / max(1, total_batches)
                        task.progress = 65 + int(fraction * 30)
                        payload = dict(task.payload or {})
                        payload["stage"] = "requirement_extraction"
                        payload["batches_done"] = completed
                        payload["batches_total"] = total_batches
                        payload["chunks_done"] = (
                            already_done + completed * batch_size
                        )
                        payload["chunks_total"] = len(persisted_chunks)
                        payload["batch_errors_count"] = len(batch_errors)
                        payload["concurrency"] = concurrency
                        payload["model"] = getattr(
                            self.llm, "model", self.llm.label
                        )
                        task.payload = payload
                        db.commit()

                    if completed % 25 == 0 or completed == total_batches:
                        logger.info(
                            "Ingestion progress: batch %d/%d (%d%%), "
                            "errors=%d, in_flight=%d, model=%s",
                            completed,
                            total_batches,
                            int((completed / max(1, total_batches)) * 100),
                            len(batch_errors),
                            len(in_flight),
                            getattr(self.llm, "model", self.llm.label),
                        )

        # Regex fallback path: chunks that didn't qualify for batching
        # (LLM disabled, too short, no normative hints) get a
        # deterministic regex extraction so the document still
        # produces *some* requirements when the LLM is off. Skip
        # chunks already extracted in a prior run.
        regex_staged: list[tuple[KbRequirement, str]] = []
        for chunk in persisted_chunks:
            if chunk.id in attempted_ids:
                continue
            if chunk.requirements_extracted_at is not None:
                continue
            extracted_requirements = self._extract_requirements(chunk)
            for req_index, requirement in enumerate(extracted_requirements):
                key_suffix = (
                    "" if len(extracted_requirements) == 1 else f"-{req_index + 1}"
                )
                embed_text_for_req = (
                    f"{requirement['summary']}\n{requirement['normative_text']}"
                )
                req_row = KbRequirement(
                    document_version_id=version.id,
                    chunk_id=chunk.id,
                    requirement_key=requirement.get("requirement_key")
                    or f"{chunk.section_number or 'REQ-' + str(chunk.chunk_index + 1).zfill(4)}{key_suffix}",
                    summary=requirement["summary"][:900],
                    normative_text=requirement["normative_text"][:3000],
                    applicability=requirement.get(
                        "applicability",
                        {
                            "section": chunk.section_number,
                            "page": chunk.page_number,
                        },
                    )
                    or {},
                    discipline_tags=requirement.get("discipline_tags")
                    or chunk.discipline_tags,
                    confidence=float(
                        requirement.get(
                            "confidence",
                            0.7 if self.llm.is_enabled else 0.55,
                        )
                    ),
                )
                regex_staged.append((req_row, embed_text_for_req))
                db.add(req_row)
            chunk.requirements_extracted_at = datetime.now(timezone.utc)
        if regex_staged:
            req_vectors = self.embedder.embed_batch(
                text for _, text in regex_staged
            )
            for (req_row, _), vector in zip(regex_staged, req_vectors):
                req_row.applicability = {
                    **(req_row.applicability or {}),
                    "_embedding": vector,
                }
            db.flush()
            _persist_pgvector(
                db,
                "kb_requirements",
                {
                    req_row.id: vec
                    for (req_row, _), vec in zip(regex_staged, req_vectors)
                },
            )
            staged.extend(regex_staged)
        db.commit()

        requirement_count = (
            db.query(KbRequirement).filter(KbRequirement.document_version_id == version.id).count()
        )
        if requirement_count == 0 and self.llm.is_enabled and version.content_type == "application/pdf":
            path = self.storage.open_path(version.storage_key)
            image_requirements = self._extract_requirements_from_pdf_images(path)
            if image_requirements:
                chunk_texts = [requirement["normative_text"] for requirement in image_requirements]
                req_texts = [
                    f"{requirement['summary']}\n{requirement['normative_text']}"
                    for requirement in image_requirements
                ]
                chunk_embeddings = self.embedder.embed_batch(chunk_texts)
                req_embeddings = self.embedder.embed_batch(req_texts)
                vision_chunk_vectors: dict[str, list[float]] = {}
                vision_req_vectors: dict[str, list[float]] = {}
                for index, (requirement, chunk_vec, req_vec) in enumerate(
                    zip(image_requirements, chunk_embeddings, req_embeddings)
                ):
                    chunk = KbChunk(
                        document_version_id=version.id,
                        chunk_index=len(persisted_chunks) + index,
                        text=requirement["normative_text"][:3000],
                        page_number=requirement.get("page_number"),
                        section_number=requirement.get("requirement_key"),
                        section_title=requirement.get("summary", "")[:500],
                        discipline_tags=requirement.get("discipline_tags") or ["general"],
                        metadata_json={
                            "extractor": "anthropic-vision",
                            "embedding": chunk_vec,
                            "embedding_provider": self.embedder.label,
                        },
                    )
                    db.add(chunk)
                    db.flush()
                    vision_chunk_vectors[chunk.id] = chunk_vec
                    req_row = KbRequirement(
                        document_version_id=version.id,
                        chunk_id=chunk.id,
                        requirement_key=requirement.get("requirement_key") or f"VISION-REQ-{index + 1:04d}",
                        summary=requirement["summary"][:900],
                        normative_text=requirement["normative_text"][:3000],
                        applicability={
                            **(requirement.get("applicability", {"page": requirement.get("page_number")}) or {}),
                            "_embedding": req_vec,
                        },
                        discipline_tags=requirement.get("discipline_tags") or ["general"],
                        confidence=float(requirement.get("confidence", 0.7)),
                    )
                    db.add(req_row)
                    db.flush()
                    vision_req_vectors[req_row.id] = req_vec
                _persist_pgvector(db, "kb_chunks", vision_chunk_vectors)
                _persist_pgvector(db, "kb_requirements", vision_req_vectors)

        version.status = ProcessingStatus.completed
        # Cap to the most recent 20 errors — full traces live in the worker
        # logs; this is a UI-surfacing field, not a forensic record.
        capped_errors = batch_errors[-20:]
        # On the resume path the document was never re-parsed, so `extracted`
        # is None — preserve whatever extractor metadata was written by the
        # original run instead of clobbering it with zeros/Unknown.
        prior_meta = dict(version.metadata_json or {})
        if extracted is not None:
            page_count_meta = extracted.page_count
            extractor_meta = extracted.metadata.get("extractor", "unknown")
            extractor_model_counts_meta = extracted.metadata.get(
                "extractor_model_counts", {}
            )
            extractor_escalation_meta = extracted.metadata.get(
                "extractor_escalation_count", 0
            )
            extractor_fallback_meta = extracted.metadata.get(
                "extractor_fallback_count", 0
            )
        else:
            page_count_meta = prior_meta.get("page_count", 0)
            extractor_meta = prior_meta.get("extractor", "unknown")
            extractor_model_counts_meta = prior_meta.get(
                "extractor_model_counts", {}
            )
            extractor_escalation_meta = prior_meta.get(
                "extractor_escalation_count", 0
            )
            extractor_fallback_meta = prior_meta.get(
                "extractor_fallback_count", 0
            )
        version.metadata_json = {
            **prior_meta,
            "page_count": page_count_meta,
            "chunk_count": db.query(KbChunk).filter(KbChunk.document_version_id == version.id).count(),
            "requirement_count": db.query(KbRequirement).filter(KbRequirement.document_version_id == version.id).count(),
            "extractor": extractor_meta,
            # Vision routing breakdown — how many pages went to which model
            # tier, and how many escalated / fell back to PyMuPDF. Surfaces
            # in the KB health panel so the user can see at a glance which
            # documents needed premium treatment.
            "extractor_model_counts": extractor_model_counts_meta,
            "extractor_escalation_count": extractor_escalation_meta,
            "extractor_fallback_count": extractor_fallback_meta,
            "llm_provider": self.llm.label,
            "llm_enabled": self.llm.is_enabled,
            "embedding_provider": self.embedder.label,
            "embedding_dimensions": self.embedder.dimensions,
            "batch_error_count": len(batch_errors),
            "batch_errors": capped_errors,
            # Quick health summary — true if at least one extraction batch
            # failed silently or the version produced no requirements while
            # LLM was on. The UI can render a warning badge off this flag.
            "ingest_healthy": (
                len(batch_errors) == 0
                and (
                    not self.llm.is_enabled
                    or db.query(KbRequirement).filter(KbRequirement.document_version_id == version.id).count() > 0
                )
            ),
        }
        doc = db.get(KbDocument, version.document_id)
        if doc:
            doc.current_version_id = version.id
        self._mark(db, version, task, ProcessingStatus.completed, 100)
        db.commit()
        db.refresh(version)
        return version

    def _mark(
        self,
        db: Session,
        version: KbDocumentVersion,
        task: ProcessingTask | None,
        status: ProcessingStatus,
        progress: int,
    ) -> None:
        version.status = status
        if task:
            task.status = status
            task.progress = progress
        db.commit()

    # Maximum number of pages we'll let a rolling section header carry
    # forward without seeing a fresh header. Most code-book sections
    # fit on 1-3 pages; 5 gives breathing room for tables/figures
    # while still preventing the "rolling carryover stretches across
    # an entire chapter" failure mode that produced the §510.8 / §406.3
    # citation drift in the May 2026 New Murraba review (where the
    # chunker tagged §602 commentary content as §510.8 because the
    # §602 header line didn't match the regex and the rolling section
    # from many pages back leaked through).
    ROLLING_SECTION_STALENESS_LIMIT_PAGES = 5

    def _chunk_pages(self, pages: list) -> list[ChunkCandidate]:
        chunks: list[ChunkCandidate] = []
        # Track the most recently seen section header so section-free continuation
        # pages (tables, figures) still get tagged with their parent section.
        rolling_section: str | None = None
        rolling_title: str | None = None
        # Page number where rolling_section was last (re)set. Used to
        # invalidate rolling after too many headerless pages — see
        # ROLLING_SECTION_STALENESS_LIMIT_PAGES above.
        rolling_set_at_page: int | None = None

        for page in pages:
            raw = re.sub(r"\n{3,}", "\n\n", page.text or "").strip()
            if not raw:
                continue

            # Strip repeating chapter headers so they don't consume the detection
            # window or show up as the title for every chunk. Four passes:
            #   1. Multi-line "ALL-CAPS / CHAPTER N / ALL-CAPS" banner block.
            #   2. The original single-line "CHAPTER N — Title".
            #   3. Standalone bare "CHAPTER N", page numbers, document banners.
            #   4. Trailing "pN"/"p.N" leaks that PDF extractors concatenate
            #      into the previous line ("Design Deflectionp.1" → "Design
            #      Deflection"). Without this the section regex captures the
            #      page number as part of the title.
            text = CHAPTER_BANNER_RE.sub("", raw)
            text = RUNNING_HEADER_RE.sub("", text)
            text = STANDALONE_HEADER_RE.sub("", text)
            text = PAGE_NUMBER_LEAK_RE.sub(r"\1", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            if not text:
                continue

            # Find every section header on this page. Each match marks the start
            # of a new logical section; text between matches belongs to it.
            header_hits = [
                (m.start(), m.group(2).strip(), self._clean_title(m.group(3)))
                for m in SECTION_RE.finditer(text)
            ]

            if not header_hits:
                # No headers on this page — inherit the most recent
                # section, BUT only if it's not stale. If we've gone
                # too many pages without a fresh header, the rolling
                # section is probably wrong (we likely crossed into a
                # new chapter whose header didn't match the regex
                # because of formatting). In that case, clear rolling
                # rather than ship a misleading section_number on the
                # chunk. The synthesizer agent's lookup_code_section
                # tool will return the right answer for chunks with
                # section_number=NULL ("not enough metadata to lookup
                # by section") instead of confidently returning the
                # wrong clause text.
                page_no = page.page_number
                if (
                    rolling_section is not None
                    and rolling_set_at_page is not None
                    and page_no is not None
                    and (page_no - rolling_set_at_page)
                        > self.ROLLING_SECTION_STALENESS_LIMIT_PAGES
                ):
                    rolling_section = None
                    rolling_title = None
                self._emit_chunks(
                    chunks, text, page.page_number, rolling_section, rolling_title
                )
                continue

            # If the page starts with body text before the first header (e.g. a
            # paragraph continuing from the previous page), emit that prefix
            # under the rolling section so we don't lose content.
            first_start = header_hits[0][0]
            if first_start > 30:
                prefix = text[:first_start].strip()
                if prefix:
                    self._emit_chunks(
                        chunks, prefix, page.page_number, rolling_section, rolling_title
                    )

            # Emit one group per detected section. Slice the page text between
            # consecutive header starts.
            for idx, (start, number, title) in enumerate(header_hits):
                end = (
                    header_hits[idx + 1][0]
                    if idx + 1 < len(header_hits)
                    else len(text)
                )
                segment = text[start:end].strip()
                if not segment:
                    continue
                self._emit_chunks(chunks, segment, page.page_number, number, title)
                rolling_section = number
                rolling_title = title
                rolling_set_at_page = page.page_number

        if not chunks:
            chunks.append(ChunkCandidate("No extractable regulation text found.", 1))
        # Merge adjacent tiny chunks under the same parent section so the
        # retrieval index doesn't get drowned in one-sentence fragments. The
        # first chunk in each merged run keeps its (leaf) section number/title
        # so display and citations still land on the right sub-section.
        return self._merge_small_chunks(chunks, min_chars=600, hard_cap=1800)

    @staticmethod
    def _parent_section(number: str | None) -> str | None:
        if not number:
            return None
        parts = number.split(".")
        return ".".join(parts[:2]) if len(parts) >= 2 else number

    def _merge_small_chunks(
        self,
        chunks: list[ChunkCandidate],
        min_chars: int,
        hard_cap: int,
    ) -> list[ChunkCandidate]:
        if len(chunks) <= 1:
            return chunks
        merged: list[ChunkCandidate] = []
        i = 0
        while i < len(chunks):
            head = chunks[i]
            if len(head.text) >= min_chars:
                merged.append(head)
                i += 1
                continue
            # Greedily absorb the next chunk while it shares the same parent
            # section, sits on the same page, and keeps us under hard_cap.
            acc_text = head.text
            j = i + 1
            while j < len(chunks):
                nxt = chunks[j]
                same_parent = self._parent_section(head.section_number) == self._parent_section(
                    nxt.section_number
                )
                same_page = head.page_number == nxt.page_number
                if not same_parent or not same_page:
                    break
                if len(acc_text) + len(nxt.text) + 2 > hard_cap:
                    break
                acc_text = f"{acc_text}\n\n{nxt.text}"
                j += 1
                if len(acc_text) >= min_chars:
                    break
            merged.append(
                ChunkCandidate(
                    acc_text,
                    head.page_number,
                    head.section_number,
                    head.section_title,
                )
            )
            i = j if j > i else i + 1
        return merged

    @staticmethod
    def _clean_title(raw: str) -> str:
        """Tidy a section title captured from OCR: collapse whitespace, trim
        trailing punctuation/noise, and cap at a reasonable length."""
        # Collapse newlines and runs of whitespace into single spaces.
        cleaned = re.sub(r"\s+", " ", raw).strip()
        # Cut off at the first sentence terminator so body text doesn't leak
        # into the title (sections often look like "Scope. This chapter...").
        sentence_end = re.search(r"[.!?]\s", cleaned)
        if sentence_end:
            cleaned = cleaned[: sentence_end.start() + 1].strip()
        return cleaned[:160]

    def _emit_chunks(
        self,
        out: list[ChunkCandidate],
        text: str,
        page_number: int | None,
        section_number: str | None,
        section_title: str | None,
    ) -> None:
        """Split a section's text into ~1800-char chunks and append them."""
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if not paragraphs:
            return
        buffer: list[str] = []
        buffer_len = 0
        for para in paragraphs:
            if buffer and buffer_len + len(para) > 1800:
                out.append(
                    ChunkCandidate(
                        "\n\n".join(buffer), page_number, section_number, section_title
                    )
                )
                buffer = []
                buffer_len = 0
            buffer.append(para)
            buffer_len += len(para)
        if buffer:
            out.append(
                ChunkCandidate(
                    "\n\n".join(buffer), page_number, section_number, section_title
                )
            )

    def _discipline_tags(self, text: str) -> list[str]:
        lower = text.lower()
        tags: list[str] = []
        if any(word in lower for word in ["fire", "egress", "occupancy", "sprinkler", "rating"]):
            tags.append("fire-life-safety")
        if any(word in lower for word in ["structural", "load", "concrete", "steel", "seismic"]):
            tags.append("structural")
        if any(word in lower for word in ["mechanical", "ventilation", "hvac", "smoke control"]):
            tags.append("mechanical")
        if any(word in lower for word in ["electrical", "voltage", "circuit", "lighting"]):
            tags.append("electrical")
        if any(word in lower for word in ["accessibility", "accessible", "ramp", "parking"]):
            tags.append("accessibility")
        return tags or ["general"]

    def _needs_llm_extraction(self, chunk: KbChunk) -> bool:
        """Decide whether a chunk is worth a (paid) LLM extraction call.

        Three layers, in order of cost:

          1. Hard floor — chunks under 80 chars are almost always table
             noise, captions, or fragments. Skip outright.
          2. Section-anchored substantial chunks — if the chunker tagged
             the chunk with a section_number AND it's >=200 chars, it's
             almost certainly a real code section worth extracting from,
             even if "shall/must" don't appear. This catches structural
             code (equations, units), electrical code (hyphen sections),
             and definition chapters that the hint regex would miss.
          3. Hint match — chunks without a section anchor but with
             normative-hint words still go through. Catches paragraphs
             continuing across page boundaries and prose-heavy chapters.
        """
        if not chunk.text or len(chunk.text) < 80:
            return False
        # Substantial chunks anchored to a real section number bypass the
        # hint check. The chunker only assigns section_number when it
        # detected a real header — so this is a precise signal that the
        # text is normative content, not running headers or stray cells.
        if chunk.section_number and len(chunk.text) >= 200:
            return True
        if REQUIREMENT_HINT_RE.search(chunk.text):
            return True
        return False

    def _extract_requirements_batched(
        self, chunks: list[Any]
    ) -> dict[str, list[dict[str, Any]]]:
        """Extract requirements from a batch of chunks in a single LLM call.
        Returns a {chunk_id: [requirement, ...]} map for only the chunks that
        produced valid JSON output. Chunks missing from the map fall back to
        the per-chunk regex path upstream.

        Accepts EITHER:
          * KbChunk ORM rows (used on the legacy serial path), or
          * plain dicts shaped like
            {"id", "text", "section_number", "section_title",
             "page_number", "discipline_tags"} (used by the
            concurrent path so worker threads never touch the main
            thread's SQLAlchemy session).
        """
        if not chunks or not self.llm.is_enabled:
            return {}

        def _attr(c: Any, name: str, default: Any = None) -> Any:
            if isinstance(c, dict):
                return c.get(name, default)
            return getattr(c, name, default)

        chunk_blocks: list[str] = []
        for chunk in chunks:
            # Truncate each chunk text to keep the batched prompt bounded.
            # 3500 chars × 10 chunks ≈ 35K chars ≈ 9K tokens — well within
            # Haiku/Sonnet input limits while amortizing the system prompt.
            body = (_attr(chunk, "text") or "")[:3500]
            chunk_blocks.append(
                f"--- CHUNK {_attr(chunk, 'id')} ---\n"
                f"Section: {_attr(chunk, 'section_number') or 'unknown'}\n"
                f"Section Title: {_attr(chunk, 'section_title') or 'unknown'}\n"
                f"Page: {_attr(chunk, 'page_number') or 'unknown'}\n"
                f"Text:\n{body}"
            )

        payload = self.llm.complete_json(
            system=(
                "You extract construction compliance requirements from regulation text. "
                "Return JSON only, matching this exact shape: "
                '{"chunks": [{"chunk_id": "<id>", "requirements": [{"requirement_key": "", '
                '"summary": "", "normative_text": "", "applicability": {}, '
                '"discipline_tags": [], "confidence": 0.0}, ...]}, ...]}. '
                "Never invent requirements. If a chunk has no normative requirement, "
                "return an empty requirements array for it. Keep summaries under 180 "
                "characters. Copy normative_text verbatim from the source. "
                "Valid discipline_tags: structural, mechanical, electrical, "
                "fire-life-safety, accessibility, general. Confidence is a float in [0,1]."
                "\n\n"
                "CRITICAL — DO NOT EXTRACT NOISE AS REQUIREMENTS. Return an empty "
                "requirements array when a chunk is any of the following:\n"
                "  - A standalone table cell or row of values (e.g. '0.258 kN', "
                "'12.7 mm No. 6', '230 MPa').\n"
                "  - A list of variable definitions or equation legend (e.g. 'V= "
                "Shear force, h= height, L= length').\n"
                "  - A row of dimensional or material specifications without an "
                "imperative verb ('shall', 'must', 'is permitted to', 'is "
                "prohibited from').\n"
                "  - Equation-only content ('Sup = 2.50 dp (2-54)').\n"
                "  - Table headers, captions, figure references, or running headers.\n"
                "A valid requirement always contains a complete normative sentence "
                "with an imperative verb describing what someone SHALL DO, not a "
                "single measurement value or table entry."
            ),
            user=(
                f"Extract up to 4 requirement objects per chunk from the following "
                f"{len(chunks)} regulation chunks. Preserve the chunk_id exactly as "
                f"given so I can map results back.\n\n" + "\n\n".join(chunk_blocks)
            ),
        )

        out: dict[str, list[dict[str, Any]]] = {}
        raw_chunks = payload.get("chunks")
        if not isinstance(raw_chunks, list):
            return out

        # Build a (id → chunk-or-dict) lookup that supports both
        # ORM rows and plain dicts.
        chunk_by_id: dict[str, Any] = {
            (c.get("id") if isinstance(c, dict) else c.id): c for c in chunks
        }
        for entry in raw_chunks:
            if not isinstance(entry, dict):
                continue
            chunk_id = str(entry.get("chunk_id") or "").strip()
            if chunk_id not in chunk_by_id:
                continue
            requirements = entry.get("requirements")
            if not isinstance(requirements, list):
                continue
            chunk = chunk_by_id[chunk_id]
            cleaned: list[dict[str, Any]] = []
            for item in requirements[:4]:
                if not isinstance(item, dict):
                    continue
                summary = str(item.get("summary") or "").strip()
                normative = str(item.get("normative_text") or "").strip()
                if not summary or not normative:
                    continue
                if _looks_like_table_cell_noise(summary, normative):
                    # Belt-and-braces: even if the LLM ignored the system
                    # prompt's "do not extract noise" instruction, we drop
                    # standalone measurement-value "requirements" here so
                    # they never enter the index.
                    continue
                cleaned.append(
                    {
                        "requirement_key": str(item.get("requirement_key") or "").strip(),
                        "summary": summary,
                        "normative_text": normative,
                        "applicability": item.get("applicability")
                        if isinstance(item.get("applicability"), dict)
                        else {
                            "section": _attr(chunk, "section_number"),
                            "page": _attr(chunk, "page_number"),
                        },
                        "discipline_tags": item.get("discipline_tags")
                        if isinstance(item.get("discipline_tags"), list)
                        else _attr(chunk, "discipline_tags"),
                        "confidence": item.get("confidence", 0.72),
                    }
                )
            if cleaned:
                out[chunk_id] = cleaned
        return out

    def _extract_requirements(self, chunk: KbChunk) -> list[dict[str, Any]]:
        if self.llm.is_enabled and len(chunk.text) > 80:
            payload = self.llm.complete_json(
                system=(
                    "You extract construction compliance requirements from regulation text. "
                    "Return JSON only. Do not invent requirements. If text has no normative requirement, return {\"requirements\": []}."
                ),
                user=(
                    "Extract up to 4 requirement objects from this regulation chunk. "
                    "Each object must include requirement_key, summary, normative_text, applicability, discipline_tags, confidence.\n\n"
                    f"Section: {chunk.section_number or 'unknown'}\n"
                    f"Page: {chunk.page_number or 'unknown'}\n"
                    f"Text:\n{chunk.text[:5000]}"
                ),
            )
            requirements = payload.get("requirements")
            if isinstance(requirements, list):
                cleaned: list[dict[str, Any]] = []
                for item in requirements[:4]:
                    if not isinstance(item, dict):
                        continue
                    summary = str(item.get("summary") or "").strip()
                    normative = str(item.get("normative_text") or "").strip()
                    if summary and normative and not _looks_like_table_cell_noise(summary, normative):
                        cleaned.append(
                            {
                                "requirement_key": str(item.get("requirement_key") or "").strip(),
                                "summary": summary,
                                "normative_text": normative,
                                "applicability": item.get("applicability") if isinstance(item.get("applicability"), dict) else {},
                                "discipline_tags": item.get("discipline_tags") if isinstance(item.get("discipline_tags"), list) else chunk.discipline_tags,
                                "confidence": item.get("confidence", 0.72),
                            }
                        )
                if cleaned:
                    return cleaned

        # Same gate as _needs_llm_extraction — section-anchored chunks are
        # normative even without hint words; everything else needs a hint.
        if not (
            (chunk.section_number and len(chunk.text) >= 200)
            or REQUIREMENT_HINT_RE.search(chunk.text)
        ):
            return []
        first_sentence = re.split(r"(?<=[.!?])\s+", chunk.text.strip())[0][:500]
        return [
            {
                "requirement_key": chunk.section_number or f"REQ-{chunk.chunk_index + 1:04d}",
                "summary": first_sentence,
                "normative_text": chunk.text[:2500],
                "applicability": {"section": chunk.section_number, "page": chunk.page_number},
                "discipline_tags": chunk.discipline_tags,
                "confidence": 0.62 if chunk.section_number else 0.48,
            }
        ]

    def _extract_requirements_from_pdf_images(self, path) -> list[dict[str, Any]]:
        all_requirements: list[dict[str, Any]] = []
        for start_page in range(0, 40, 2):
            images = self.docs.render_pdf_pages_as_images(path, max_pages=2, start_page=start_page)
            if not images:
                break
            payload = self.llm.complete_json_with_images(
                system=(
                    "You extract construction code requirements from scanned regulation PDF pages. "
                    "Return JSON only. Do not invent clauses that are not visible. "
                    "If pages are cover/index pages with no requirements, return {\"requirements\": []}."
                ),
                user=(
                    f"Read these regulation page images for pages {start_page + 1}-{start_page + len(images)}. "
                    "Extract up to 4 compliance requirement objects. Each object must include requirement_key, "
                    "summary, normative_text, page_number, applicability, discipline_tags, confidence. "
                    "Prefer section numbers when visible."
                ),
                images=images,
            )
            requirements = payload.get("requirements")
            if isinstance(requirements, list):
                all_requirements.extend(item for item in requirements if isinstance(item, dict))
            if len(all_requirements) >= 24:
                break
        cleaned: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in all_requirements[:24]:
            if not isinstance(item, dict):
                continue
            summary = str(item.get("summary") or "").strip()
            normative = str(item.get("normative_text") or "").strip()
            if not summary or not normative:
                continue
            dedupe_key = (str(item.get("requirement_key") or "") + summary[:80]).lower()
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            page_number = item.get("page_number")
            try:
                page_number = int(page_number) if page_number is not None else None
            except (TypeError, ValueError):
                page_number = None
            cleaned.append(
                {
                    "requirement_key": str(item.get("requirement_key") or "").strip(),
                    "summary": summary,
                    "normative_text": normative,
                    "page_number": page_number,
                    "applicability": item.get("applicability") if isinstance(item.get("applicability"), dict) else {},
                    "discipline_tags": item.get("discipline_tags") if isinstance(item.get("discipline_tags"), list) else ["general"],
                    "confidence": item.get("confidence", 0.7),
                }
            )
        return cleaned
