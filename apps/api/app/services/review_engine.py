import itertools
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from app.models import (
    Annotation,
    ApplicabilityRecord,
    IssueEvidence,
    IssueSeverity,
    IssueStatus,
    ProcessingStatus,
    ReviewIssue,
    ReviewRun,
    Submission,
    SubmissionStatus,
)
from app.services.applicability_verifier import (
    ApplicabilityVerifier,
    ensure_par_for_review_run,
    par_for_review_run,
)
from app.services.citation_grounding import CitationGroundingVerifier
from app.services.llm import LLMProvider, get_llm_provider
from app.services.retrieval import HybridRetriever, RetrievalQuery


# Prose patterns the synthesizer uses when it implicitly admits a
# finding isn't a real compliance issue. The CITATION FIDELITY +
# evidence-citing prompts cut most of these — but when a clause is
# actually irrelevant (a definition, an electrical-EMC topic on a
# structural review, a fire-code commentary on the wrong discipline)
# the model sometimes still produces a finding card and tells the
# reviewer "no action required" or "route to other discipline" inside
# the prose. Heuristic backstop catches these and drops them, since
# they're noise on the reviewer's screen and the platform's own
# self-critique already catches the obvious cases.
_NON_FINDING_SIGNALS: tuple[str, ...] = (
    "no action required",
    "no structural action",
    "not applicable to",
    "not applicable to this discipline",
    "is a definition, not a requirement",
    "is a definition not a requirement",
    "route this citation to",
    "route this to the",
    "should be addressed in the architectural",
    "is purely an electrical",
    "outside the structural scope",
    "outside structural scope",
    "no measurable design parameter",
    "imposes no compliance obligation",
    "no obligation on the structural drawings",
    "this citation imposes no requirement",
    "no compliance requirement to evaluate",
)


def _looks_like_self_signaled_non_finding(issue: Any) -> bool:
    """Detect prose patterns that mean the synthesizer wrote a finding
    card it doesn't actually believe in.

    Conservative — we only drop when the signal is in either the
    gap_analysis or recommendation field (the parts a reviewer reads
    first). A title or reasoning_summary mentioning "not applicable"
    isn't enough on its own; reviewers sometimes write "X not
    applicable per Y exception" as a legitimate qualified finding.
    """
    fields = (
        str(getattr(issue, "gap_analysis", "") or ""),
        str(getattr(issue, "recommendation", "") or ""),
    )
    blob = " ".join(fields).lower()
    return any(signal in blob for signal in _NON_FINDING_SIGNALS)


# ---------------------------------------------------------------------------
# Off-topic / admin-finding filter (post-synthesis)
# ---------------------------------------------------------------------------
#
# The seed-filter we shipped earlier only catches off-topic items in
# the OBSERVATION path (project_observer's identified_risks). The
# topic-cluster synthesis path bypassed it entirely, so admin items
# like "page count discrepancy", "engineer-of-record not designated",
# "who takes meeting minutes" still leaked through and shipped as
# bogus compliance findings.
#
# This filter runs against any synthesized issue and drops the ones
# whose discipline is administrative/contractual rather than code.
# Conservative — only drops when the discipline string is *itself*
# clearly admin (we don't try to parse the gap-analysis prose, that
# was failing in the previous attempt).

_ADMIN_DISCIPLINE_KEYWORDS: frozenset[str] = frozenset({
    "document-control", "document_control", "documentcontrol",
    "contract-admin", "contract_admin", "contractadmin",
    "procurement",
    "project-management", "project_management", "projectmanagement",
    "general-coordination", "general_coordination",
    "administration",
    "qa-qc", "qa_qc", "quality-assurance", "quality_assurance",
})

_ADMIN_TITLE_HINTS: tuple[str, ...] = (
    "page count discrepancy",
    "page count mismatch",
    "revision control",
    "meeting minutes responsibility",
    "engineer of record not designated",
    "decision authority not defined",
    "interface responsibility",
    "submission integrity",
)


def _looks_like_admin_finding(issue: Any) -> bool:
    """Drop findings that are document-control / contract-admin
    items dressed as code findings. These ship as noise on every
    review and the user has flagged them explicitly.
    """
    discipline = str(getattr(issue, "discipline", "") or "").strip().lower()
    discipline_norm = discipline.replace(" ", "-").replace("/", "-")
    # Match exact admin disciplines or any prefix where the head
    # before any " / " or " - " separator is admin (e.g.
    # "Fire Protection / Quality Assurance" → tail "quality-assurance"
    # — we still want to drop those because the SUBSTANCE is QA).
    parts = [p.strip() for p in discipline_norm.replace("/", "-").split("-") if p.strip()]
    if any(p in _ADMIN_DISCIPLINE_KEYWORDS for p in parts):
        return True
    if discipline_norm in _ADMIN_DISCIPLINE_KEYWORDS:
        return True

    # Title-based fallback — covers cases where the discipline is
    # technical (e.g. "structural") but the finding is really about
    # spec page counts or revision logs.
    title = str(getattr(issue, "title", "") or "").strip().lower()
    if any(hint in title for hint in _ADMIN_TITLE_HINTS):
        return True

    return False


# ---------------------------------------------------------------------------
# Project-element grounding check
# ---------------------------------------------------------------------------
#
# A real compliance finding cites something CONCRETE from the
# uploaded submission — a filename, a sheet number, a spec section.
# The generic boilerplate findings (CIQ-0007 fire command center
# Phase I elevator recall, CIQ-0001 commercial kitchen hoods) don't
# reference any actual project element because they're regurgitated
# from the KB without being applied to anything.
#
# Hardened heuristic (vs the earlier "any of these soft hints"
# version): require either a filename pattern (``.pdf``, ``-DDW-``,
# ``-SDY-``, ``-SPC-``) OR a sheet/page number reference
# (``sheet 000001``, ``page 6``, ``§1234``) in ``applies_because``.
# Soft hints alone ("this project", "the design") are NOT enough
# any more — they let CIQ-0007 through last time.

# Hard-grounding tokens: any one of these appearing in applies_because
# proves the synthesiser pointed at the actual submission.
_HARD_GROUNDING_PATTERNS = (
    ".pdf",
    "-ddw-",
    "-sdy-",
    "-spc-",
    "-dds-",
    "-ddt-",
    "sheet 0",
    "sheet 1",
    "sheet 2",
    "sheet 3",
    "sheet 4",
    "sheet 5",
    "sheet 6",
    "sheet 7",
    "sheet 8",
    "sheet 9",
)

import re as _re_grounding

# Pattern matching either "page N" (decimal), or "§N.N" / "section N",
# or any 6+-digit sheet code (matches ``110131``, ``600010``,
# ``000001`` etc.). Also matches section codes like "SBC 801 §1005".
_HARD_GROUNDING_REGEX = _re_grounding.compile(
    r"\b("
    r"page\s+\d+"          # "page 6"
    r"|§\s*\d+(\.\d+)*"    # "§1005.3.1"
    r"|section\s+\d+(\.\d+)*"  # "Section 1005.3.1"
    r"|\d{6,}"             # any 6-digit sheet code
    r")\b",
    _re_grounding.IGNORECASE,
)


_SUBMISSION_DESCRIBING_PHRASES: tuple[str, ...] = (
    "submission package",
    "submission contains",
    "submission includes",
    "submission does",
    "the package contains",
    "the package includes",
    "design package",
    "documents include",
    "documents do not",
    "does not include",
    "does not contain",
    "is not included",
    "is not present",
    "is not documented",
    "no architectural",
    "no mechanical",
    "no electrical",
    "no structural",
    "no hvac",
    "no fire",
    "no smoke",
    "the dome structure",
    "the dome",
    "the building",
)


def _is_grounded_in_project(issue: Any) -> bool:
    """Return True iff ``applies_because`` cites something concrete
    in the submission. Three tiers, in priority order:

      Strong: filename pattern (``.pdf``, ``-DDW-``, ``-SDY-``,
              ``-SPC-``) OR a section reference (``§1005.3.1``,
              ``page 6``, a 6-digit sheet code).
      Medium: long applies_because (≥150 chars) that DESCRIBES the
              submission contents/gaps using one of the
              submission-describing phrases ("submission package
              contains... but does not include..."). This catches
              real findings whose grounding is in the package shape
              rather than a single named sheet.
      Reject: short text or pure clause restatement.
    """
    txt = str(getattr(issue, "applies_because", "") or "").strip().lower()
    if not txt or len(txt) < 80:
        return False
    # Tier 1 — hard pattern match.
    if any(p in txt for p in _HARD_GROUNDING_PATTERNS):
        return True
    if _HARD_GROUNDING_REGEX.search(txt):
        return True
    # Tier 2 — submission-content description (only when the prose is
    # substantial enough to actually be making a project-level claim).
    if len(txt) >= 150 and any(
        p in txt for p in _SUBMISSION_DESCRIBING_PHRASES
    ):
        return True
    return False


# ---------------------------------------------------------------------------
# Self-admitted non-finding filter
# ---------------------------------------------------------------------------
#
# Sometimes the synthesiser writes a finding card and then explicitly
# says, in its own gap analysis, that this isn't really a code
# finding ("the primary issue is contractual allocation of survey
# responsibility rather than a specific technical code violation").
# When the agent itself disclaims the finding, we should listen.

_SELF_ADMITTED_DISCLAIMERS: tuple[str, ...] = (
    "not a specific technical code violation",
    "not a specific code violation",
    "not a code violation",
    "not directly retrieved",
    "primary issue is contractual",
    "primary issue is procedural",
    "primary issue is administrative",
    "is contractual rather than",
    "is administrative rather than",
    "is procedural rather than",
    "code provisions are not directly",
    "no specific code citation",
    "no specific code section",
    "rather than a code requirement",
)


def _self_admits_non_finding(issue: Any) -> bool:
    """Drop findings whose own prose disclaims the code basis."""
    blob = " ".join(
        str(getattr(issue, field, "") or "")
        for field in ("requirement_summary", "gap_analysis", "reasoning_summary")
    ).lower()
    return any(d in blob for d in _SELF_ADMITTED_DISCLAIMERS)


# ---------------------------------------------------------------------------
# Title-similarity dedup
# ---------------------------------------------------------------------------
#
# Two synthesis clusters can produce near-duplicate findings — same
# discipline, same code section, slightly different titles. The user
# saw this in CIQ-0005 ≈ CIQ-0006 (both ASHRAE 62.1 ventilation
# rates) and CIQ-0008 ≈ CIQ-0009 (both system ventilation efficiency).
# Dedupe by normalised title-prefix + discipline; keep the higher-
# confidence representative.

import re as _re_dedup


# Common stopwords pulled out of titles before token-overlap scoring.
# Without this, two titles can score 50% similar just from sharing
# "the / for / and / of / not".
_TITLE_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for",
    "from", "has", "have", "in", "into", "is", "it", "of", "on", "or",
    "that", "the", "this", "to", "via", "with", "without",
    "not", "no", "non", "any",
    # Verb noise that appears in lots of finding titles.
    "documented", "specified", "declared", "addressed",
    "provided", "missing", "absent",
    # Vague nouns common across findings.
    "design", "stage", "submission", "finding", "system", "systems",
    "requirements", "requirement",
})


def _significant_title_tokens(issue: Any) -> set[str]:
    """Return the set of substantive tokens in the title — lowercased,
    alphanumeric-only, stopwords stripped, lightly stemmed. Used for
    Jaccard-overlap duplicate detection."""
    title = str(getattr(issue, "title", "") or "").strip().lower()
    cleaned = _re_dedup.sub(r"[^a-z0-9 ]+", " ", title)
    cleaned = _re_dedup.sub(r"\s+", " ", cleaned).strip()
    return {
        _stem(t)
        for t in cleaned.split()
        if len(t) > 2 and t not in _TITLE_STOPWORDS
    }


def _normalised_discipline(issue: Any) -> str:
    """Map the discipline string to its primary classification token,
    so 'fire-life-safety' and 'Fire & Life Safety / Structural
    Coordination' both collapse to 'fire'."""
    raw = str(getattr(issue, "discipline", "") or "").strip().lower()
    # Pick the first leading keyword. Order matters — more specific
    # disciplines come first.
    keywords = (
        ("fire", "fire"),
        ("life-safety", "fire"),
        ("life safety", "fire"),
        ("egress", "fire"),
        ("structural", "structural"),
        ("electrical", "electrical"),
        ("mechanical", "mechanical"),
        ("plumbing", "plumbing"),
        ("architectural", "architectural"),
        ("civil", "civil"),
        ("ict", "ict"),
        ("security", "security"),
        ("acoustics", "acoustics"),
        ("accessibility", "accessibility"),
    )
    for needle, mapped in keywords:
        if needle in raw:
            return mapped
    return raw or "general"


# Jaccard-overlap threshold. Two findings whose substantive tokens
# overlap by ≥ 0.32 (and share a discipline) are duplicates. This is
# tuned to catch the CIQ-0004/CIQ-0010 (catwalk + fire escape) pair,
# the CIQ-0012/CIQ-0013 (UPS backup duration) pair, and the
# ASHRAE-ventilation pair, while keeping CIQ-0008 (load combinations
# + seismic) and CIQ-0009 (seismic design category) — those share
# only ~12% tokens.
_DEDUPE_JACCARD_THRESHOLD = 0.32


def _stem(token: str) -> str:
    """Tiny rule-based stemmer — collapse trailing plural/-ed forms
    so 'route' / 'routes' and 'remove' / 'removal' overlap."""
    if len(token) <= 4:
        return token
    for suffix in ("ies", "ing", "ed", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            base = token[: -len(suffix)]
            if suffix == "ies":
                base += "y"
            return base
    return token


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


def _dedupe_by_title(issues: list[Any]) -> list[Any]:
    """Token-overlap deduplication. Two findings sharing the same
    discipline AND a Jaccard overlap of substantive title tokens
    above ``_DEDUPE_JACCARD_THRESHOLD`` are merged — the higher-
    confidence one wins. Order is preserved for survivors.
    """
    keepers: list[tuple[int, Any, set[str], str]] = []
    survivor_at: list[int | None] = [None] * len(issues)

    for idx, issue in enumerate(issues):
        if issue is None:
            continue
        tokens = _significant_title_tokens(issue)
        discipline = _normalised_discipline(issue)
        # No substantive tokens (one-word title, all stopwords) —
        # keep, can't compare meaningfully.
        if not tokens:
            keepers.append((idx, issue, tokens, discipline))
            survivor_at[idx] = idx
            continue

        # Look for an existing keeper that's a duplicate of this one.
        match_pos = None
        for pos, (_, kept_issue, kept_tokens, kept_disc) in enumerate(keepers):
            if kept_disc != discipline:
                continue
            if _jaccard(tokens, kept_tokens) < _DEDUPE_JACCARD_THRESHOLD:
                continue
            match_pos = pos
            break

        if match_pos is None:
            keepers.append((idx, issue, tokens, discipline))
            survivor_at[idx] = idx
            continue

        # Duplicate — keep the higher-confidence one.
        kept_idx, kept_issue, _kt, _kd = keepers[match_pos]
        new_conf = float(getattr(issue, "confidence", 0) or 0)
        old_conf = float(getattr(kept_issue, "confidence", 0) or 0)
        if new_conf > old_conf:
            keepers[match_pos] = (idx, issue, tokens, discipline)
            survivor_at[kept_idx] = None
            survivor_at[idx] = idx
        # else: drop the new duplicate.

    return [
        issues[i] if survivor_at[i] is not None else None
        for i in range(len(issues))
    ]


@dataclass
class WorkflowTrace:
    classification: dict[str, Any] = field(default_factory=dict)
    applicability: dict[str, Any] = field(default_factory=dict)
    retrieval: dict[str, Any] = field(default_factory=dict)
    verification: dict[str, Any] = field(default_factory=dict)


class DocumentClassifier:
    DISCIPLINE_HINTS = {
        "fire-life-safety": ["fire", "egress", "occupancy", "sprinkler", "exit", "rated"],
        "structural": ["structural", "foundation", "beam", "column", "slab", "seismic"],
        "mechanical": ["hvac", "mechanical", "ventilation", "smoke control", "duct"],
        "electrical": ["electrical", "lighting", "panel", "circuit", "voltage"],
        "accessibility": ["accessible", "ramp", "parking", "toilet", "door clearance"],
        "architectural": ["floor plan", "section", "elevation", "wall", "room"],
    }

    def classify(self, submission: Submission) -> dict[str, Any]:
        project = submission.project
        title_parts: list[str] = []
        if project is not None:
            title_parts.append(project.name or "")
        title_parts.append(submission.description or "")
        corpus = " ".join(
            title_parts
            + [
                f.filename + " " + (f.extracted_text or "")[:5000]
                for f in submission.files
            ]
        )
        lower = corpus.lower()
        disciplines = [
            discipline
            for discipline, hints in self.DISCIPLINE_HINTS.items()
            if any(hint in lower for hint in hints)
        ]
        if not disciplines:
            disciplines = ["architectural", "fire-life-safety"]
        drawing_types = []
        for file in submission.files:
            name = file.filename.lower()
            if any(key in name for key in ["life", "fire", "egress"]):
                drawing_types.append({"file_id": file.id, "type": "life_safety_plan"})
            elif any(key in name for key in ["floor", "plan", "arch"]):
                drawing_types.append({"file_id": file.id, "type": "architectural_plan"})
            else:
                drawing_types.append({"file_id": file.id, "type": file.role.value})
        return {"disciplines": disciplines, "drawing_types": drawing_types}


class SubmissionPreprocessor:
    """Classify an uploaded submission and stash the results for planning.

    Replaces the legacy ``SessionPreprocessor`` which also produced free-text
    clarification questions. With the PAR structured form, the reviewer fills
    occupancy/sprinkler/height/etc. directly, so preprocessing just needs to
    infer disciplines + drawing types and update the submission status for
    the UI to reflect that the classifier has run.
    """

    def __init__(self, classifier: DocumentClassifier | None = None) -> None:
        self.classifier = classifier or DocumentClassifier()

    def run(self, db: Session, submission: Submission) -> dict[str, Any]:
        classification = self.classifier.classify(submission)
        submission.inferred_disciplines = classification["disciplines"]
        submission.fact_model = {
            **(submission.fact_model or {}),
            "classification": classification,
        }
        if submission.status in (SubmissionStatus.received, SubmissionStatus.preprocessing):
            submission.status = SubmissionStatus.questions_ready
        db.commit()
        db.refresh(submission)
        return classification


class ApplicabilityPlanner:
    """Builds the retrieval queries that drive the KB scan.

    Old design (deprecated): six discipline-coarse queries hardcoded as a
    dict ("electrical lighting emergency power circuit protection" etc.).
    Across the entire review the retriever ran 7 queries × 4 results
    capped at 8 — far too coarse for code review. With an empty PAR we
    routinely produced 3-finding runs because the queries were so generic
    that no canonical clause stood out in cosine space.

    New design: drive queries from the canonical 28-topic compliance
    taxonomy (topic_clusterer.TOPICS). One topic = one targeted query
    built from that topic's seed phrases. The retriever runs 25-30
    queries instead of 7, each one specific enough that the cosine
    matcher actually surfaces the canonical SBC/IBC sections (egress
    capacity → §1005, fire dampers → §717, energy recovery → §6.5.6.1).
    PAR facts and document signals (sheet titles, spec headings) layer
    in as additional enrichment queries — the platform behaves the same
    whether the user filled the PAR or skipped it entirely.
    """

    # Per-query KB-result cap. Old value was 4 (so 7 queries × 4 = 28 raw,
    # capped to 8 deduped). With topic-driven planning we get less
    # overlap per query, so 8 results × 25 topics → ~120 candidates,
    # which dedupes/clusters to a healthy 10-15 findings.
    PER_QUERY_LIMIT = 8

    # Maximum retrieved candidates after dedupe and before applicability
    # filtering. Old hardcoded 8 was the smoking gun behind 3-finding
    # runs. 80 gives synthesis enough breadth that topic clustering has
    # something to fold without starving any topic.
    TOTAL_CANDIDATE_LIMIT = 80

    def plan(
        self,
        submission: Submission,
        par: ApplicabilityRecord | None,
    ) -> dict[str, Any]:
        # Prefer the sheet-inventory's review_scope.in_scope over the
        # coarse inferred_disciplines from the file-name classifier.
        # The inventory was built by a vision pass that actually looked
        # at each page; it's the right signal for "what disciplines can
        # we review against." Falls back to inferred_disciplines when
        # no inventory exists yet (e.g. submission predates this code,
        # or vision LLM was unavailable at inventory time).
        disciplines = self._scope_from_inventory(submission)
        if not disciplines:
            disciplines = submission.inferred_disciplines or ["architectural"]
        queries = self._topic_queries(disciplines)

        par_facts = self._par_facts(par)
        if par_facts:
            # Give retrieval the PAR values as one free-text query so the
            # cosine matcher sees "B occupancy II-B construction fully
            # sprinklered" as a single project-grounded query in addition
            # to the topic queries.
            queries.append(" ".join(str(v) for v in par_facts.values()))

        # Document-grounded enrichment — pulls signal from what's
        # actually in the submission (sheet titles, file names that
        # carry discipline hints, spec section headings) so a sheet
        # labelled "High Voltage Corridor" automatically becomes an
        # MV-clearance / transformer-room query even when no PAR fact
        # mentions electrical.
        for q in self._document_signal_queries(submission):
            if q and q not in queries:
                queries.append(q)

        return {
            "disciplines": disciplines,
            "queries": queries,
            "par_facts": par_facts,
        }

    # --- private helpers -------------------------------------------------

    @staticmethod
    def _scope_from_inventory(submission: Submission) -> list[str]:
        """Return the inventory's in-scope disciplines, or [] if none.

        The inventory builder maps to a richer discipline vocabulary
        than the planner's topic taxonomy (it has 'plumbing',
        'landscape', etc. that no compliance topic targets). We
        normalize down to disciplines that actually exist in the topic
        taxonomy so the planner can match them.
        """
        fm = submission.fact_model or {}
        inventory = fm.get("sheet_inventory") or {}
        scope = inventory.get("review_scope") or {}
        in_scope_raw = scope.get("in_scope") or []
        if not isinstance(in_scope_raw, list):
            return []

        # Topic-taxonomy disciplines (from topic_clusterer.TOPICS).
        # Anything outside this set won't match any topic so we drop it.
        valid = {
            "fire-life-safety",
            "structural",
            "mechanical",
            "electrical",
            "accessibility",
            "architectural",
        }
        out: list[str] = []
        for d in in_scope_raw:
            if not isinstance(d, str):
                continue
            if d in valid:
                out.append(d)
            elif d == "plumbing":
                # Plumbing topics live under mechanical in our taxonomy.
                if "mechanical" not in out:
                    out.append("mechanical")
        return out

    @staticmethod
    def _topic_queries(disciplines: list[str]) -> list[str]:
        """One query per topic in the canonical compliance taxonomy that
        is relevant to at least one of the submission's disciplines.

        The query string is built from the topic's seed phrases — these
        are the same phrases the topic clusterer matches against, so
        retrieval and clustering speak the same vocabulary. We include
        the topic label too so the retriever has both the abstract
        ("Egress capacity & occupant load") and the concrete ("occupant
        load factor", "egress width per occupant") signal.
        """
        from app.services.topic_clusterer import TOPICS

        discipline_set = {d for d in disciplines if d}
        out: list[str] = []
        for topic in TOPICS:
            # Skip topics that don't overlap with this submission's
            # disciplines. ALWAYS include topics that span multiple
            # disciplines so we don't miss e.g. opening_protectives
            # (which is FLS+mech+arch) for an electrical-only review.
            if discipline_set and not (
                set(topic.disciplines) & discipline_set
            ):
                continue
            # Top 6 seeds keeps the query tight enough that vector
            # similarity stays focused. Adding the label prepends a
            # human-readable hook for embeddings.
            seed_text = " ".join(topic.seeds[:6])
            out.append(f"{topic.label} — {seed_text}")
        return out

    @staticmethod
    def _document_signal_queries(submission: Submission) -> list[str]:
        """Pull retrieval-friendly phrases out of what the user actually
        uploaded. Sheet index titles, file names with discipline hints,
        any extracted spec section headings. Bounded to ~6 queries to
        avoid blowing up the retrieval cost.
        """
        out: list[str] = []
        seen: set[str] = set()

        files = list(getattr(submission, "files", []) or [])
        # Sheet index — populated by the sheet-index extractor on upload
        # and stored on the submission's fact_model.
        fm = submission.fact_model or {}
        sheet_index = fm.get("sheet_index") or []
        for entry in sheet_index[:8] if isinstance(sheet_index, list) else []:
            if not isinstance(entry, dict):
                continue
            title = (entry.get("title") or "").strip()
            if not title or len(title) < 4:
                continue
            key = title.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(title)

        # File names — last-resort signal, but useful when the user
        # uploaded "Floor Plan 2nd Floor.pdf" or "M-301 Mechanical
        # Schedule.pdf" without any other context.
        for f in files[:6]:
            name = (getattr(f, "filename", "") or "").strip()
            if not name:
                continue
            # Strip extension and noise tokens
            clean = re.sub(r"\.(pdf|dwg|png|jpg|jpeg)$", "", name, flags=re.I)
            clean = re.sub(r"[_\-]", " ", clean).strip()
            if len(clean) < 6:
                continue
            key = clean.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(clean)

        return out[:6]

    @staticmethod
    def _par_facts(par: ApplicabilityRecord | None) -> dict[str, Any]:
        if par is None:
            return {}
        out: dict[str, Any] = {}
        if par.occupancy:
            out["occupancy"] = par.occupancy
        if par.construction_type:
            out["construction_type"] = par.construction_type
        if par.sprinklered and par.sprinklered.value != "unknown":
            out["sprinklered"] = par.sprinklered.value
        if par.height_ft is not None:
            out["height_ft"] = par.height_ft
        if par.stories is not None:
            out["stories"] = par.stories
        if par.area_sqft is not None:
            out["area_sqft"] = par.area_sqft
        if par.fire_separation_ft is not None:
            out["fire_separation_ft"] = par.fire_separation_ft
        if par.hazardous_materials:
            out["hazardous_materials"] = "true"
        return out


class DesignEvidenceRetriever:
    def __init__(self, retriever: HybridRetriever) -> None:
        self.retriever = retriever

    def evidence_for_requirement(
        self, db: Session, submission: Submission, requirement_text: str
    ) -> list[dict[str, Any]]:
        query = self._evidence_query(requirement_text)
        return [
            result.model_dump()
            for result in self.retriever.search_submission_evidence(
                db, submission, query, limit=4
            )
        ]

    def _evidence_query(self, text: str) -> str:
        """Build a design-evidence query from the requirement text.

        For English KBs (SBC, IBC) we extract the most discriminative
        compliance keywords — short query, high signal for BM25.

        For non-English KBs (Russian SP/TSN, Arabic SBC AR editions)
        the English keyword list returns nothing, which previously
        collapsed to the literal placeholder 'code compliance design
        evidence' and caused every cluster's design-evidence pool to
        be empty (so every topic ended up deferred). When that
        happens, fall back to the first 200 chars of the actual
        requirement text — the embedder is multilingual so cosine
        similarity still finds relevant design content even when
        BM25 can't.
        """
        english_keywords = re.findall(
            r"\b(?:occupancy|sprinkler|egress|exit|fire|rating|load|"
            r"ventilation|accessible|height|area|travel|stair|door|"
            r"smoke|alarm|seismic|wind|construction)\b",
            text.lower(),
        )
        if english_keywords:
            return " ".join(english_keywords[:8])
        # Bilingual fallback: hand the full clause text to the
        # retriever; multilingual embeddings (text-embedding-3-large)
        # handle Russian/Arabic/Chinese clauses cleanly.
        snippet = text.strip()
        return snippet[:200] if snippet else "code compliance design evidence"


class IssueSynthesizer:
    def __init__(self, llm: LLMProvider | None = None) -> None:
        self.llm = llm or get_llm_provider()
        # Populated per-finding when vision-grounded synthesis runs so
        # the engine can persist viewed-sheets as additional evidence.
        # Always reset by ``synthesize()`` before each new requirement.
        self.last_viewed_sheets: list[Any] = []

    def synthesize(
        self,
        regulation_result: dict[str, Any],
        design_evidence: list[dict[str, Any]],
        discipline: str,
        index: int,
        *,
        submission: Submission | None = None,
        review_run_vision_budget: int | None = None,
    ) -> ReviewIssue | None:
        # Confidence is computed deterministically from concrete signals
        # (retrieval score, evidence count) — not from the LLM's
        # self-rating. With temperature=0.05 and a "conservative reviewer"
        # system prompt the model returns "low" on every finding, which
        # made every issue render at 40% regardless of actual support.
        confidence = self._compute_confidence(regulation_result, design_evidence)
        has_design_evidence = bool(design_evidence)
        # Reset the viewed-sheets log for this finding. Stays empty for
        # text-only findings; populated by the vision tool when used.
        self.last_viewed_sheets = []

        llm_issue: dict[str, Any] | None = None

        # Prefer the vision-grounded path when the submission has design
        # files we can render. The model decides per-requirement whether
        # to actually call the tool — text-only requirements (occupancy
        # classification, sprinkler scope, narrative checks) skip the
        # render and return as fast as the legacy path. Falls back to
        # the text-only synthesizer if the provider can't run tool-use
        # (no ``complete_with_tools``, no API key, etc.).
        if (
            submission is not None
            and self._vision_synthesis_enabled(submission, review_run_vision_budget)
        ):
            llm_issue = self._synthesize_with_vision_tools(
                regulation_result,
                design_evidence,
                discipline,
                submission,
                vision_budget=review_run_vision_budget,
            )

        # Fallback: classic single-shot JSON synthesis with no vision.
        if llm_issue is None:
            llm_issue = self._synthesize_with_llm(
                regulation_result, design_evidence, discipline
            )

        # Per-clause synthesizer can also declare not-applicable. Bubble
        # None up so the caller (synthesize_topic delegation path or the
        # cluster loop) routes this to the deferred consolidator.
        if isinstance(llm_issue, dict) and llm_issue.get("_not_applicable"):
            return None

        if llm_issue:
            reasoning = llm_issue.get("reasoning_summary") or (
                "Generated by LLM-backed deterministic workflow from retrieved citations and evidence."
            )
            # Read viewed sheets per-call from the payload, not from
            # self.last_viewed_sheets — instance state isn't safe under
            # parallel synthesis.
            viewed_sheets = llm_issue.get("_viewed_sheets") or []
            if viewed_sheets:
                viewed_str = ", ".join(
                    f"{vs.filename} p.{vs.page_number}"
                    for vs in viewed_sheets
                    if getattr(vs, "rendered", False)
                )
                if viewed_str:
                    reasoning = (reasoning.rstrip(".") + (
                        f". Vision-grounded — model viewed {viewed_str} "
                        "before writing this finding."
                    ))
            mode = self._verification_mode(llm_issue.get("mode"))
            verdict = self._verdict(llm_issue.get("verdict"), mode)
            issue = ReviewIssue(
                issue_code=f"CIQ-{index:04d}",
                title=llm_issue["title"][:500],
                discipline=llm_issue.get("discipline") or discipline,
                severity=self._severity(llm_issue.get("severity")),
                confidence=confidence,
                status=self._status(llm_issue.get("status"), has_design_evidence),
                applies_because=llm_issue["applies_because"][:2500],
                requirement_summary=llm_issue["requirement_summary"][:2500],
                gap_analysis=llm_issue["gap_analysis"][:2500],
                recommendation=llm_issue["recommendation"][:2500],
                reasoning_summary=reasoning[:2500],
                verification_mode=mode,
                verdict=verdict,
            )
            setattr(issue, "_viewed_sheets", viewed_sheets)
            setattr(
                issue,
                "_section_lookups",
                llm_issue.get("_section_lookups") or [],
            )
            return issue

        status = IssueStatus.open if has_design_evidence else IssueStatus.needs_more_info
        severity = IssueSeverity.medium if has_design_evidence else IssueSeverity.advisory
        title = self._fallback_title(regulation_result, discipline)
        cleaned_snippet = self._clean_snippet(regulation_result.get("snippet", ""))
        requirement_summary = self._fallback_requirement_summary(
            regulation_result, cleaned_snippet
        )
        gap = (
            "The selected design/context evidence appears relevant but does not clearly demonstrate compliance with the cited requirement."
            if has_design_evidence
            else "No direct design evidence was found for this requirement in the uploaded files."
        )
        recommendation = (
            "Confirm the requirement against the referenced sheet/page and add explicit notes, dimensions, calculations, or schedules showing compliance."
            if has_design_evidence
            else "Provide the missing drawing, schedule, narrative, or project fact needed to evaluate this requirement."
        )
        return ReviewIssue(
            issue_code=f"CIQ-{index:04d}",
            title=title,
            discipline=discipline,
            severity=severity,
            confidence=confidence,
            status=status,
            applies_because=f"Applicability planner selected {discipline} based on uploaded files, session facts, and selected code pack.",
            requirement_summary=requirement_summary,
            gap_analysis=gap,
            recommendation=recommendation,
            reasoning_summary="Generated by deterministic review workflow after regulation retrieval, design evidence retrieval, and verification.",
        )

    def _synthesize_with_llm(
        self,
        regulation_result: dict[str, Any],
        design_evidence: list[dict[str, Any]],
        discipline: str,
    ) -> dict[str, Any] | None:
        if not self.llm.is_enabled:
            return None
        allowed_citations = self._allowed_citations_block([regulation_result])
        payload = self.llm.complete_json(
            system=(
                "You are a senior construction compliance reviewer. "
                "Use only the supplied regulation citation and design/context evidence. "
                "Never invent facts. If evidence is missing, status must be needs_more_info. "
                "Return JSON only.\n\n"
                "CITATION FIDELITY — CRITICAL.\n"
                "STRICT RULE: every concrete reference in your output must "
                "appear VERBATIM in the supplied clause text. This applies to:\n"
                "  - Section numbers: only cite section/sub-section numbers "
                "    you can find character-for-character in the supplied "
                "    text. If the supplied clause is §509.2, do NOT also cite "
                "    §1105.4.1 or §510.8 unless those exact strings are in "
                "    the text. Inventing plausible-sounding adjacent sections "
                "    is the dominant hallucination mode.\n"
                "  - Numerical specifics: do NOT invent durations (\"4-hour\"), "
                "    dimensions (\"1334 mm\"), areas (\"659.350 m²\"), "
                "    percentages, occupant load factors, capacity factors, "
                "    travel distances, or any other measurement that does not "
                "    appear verbatim in the supplied text. If you need to "
                "    reference a value, write \"as required by §X\" without "
                "    naming the number.\n"
                "  - Standards bodies: NFPA / ASTM / ASCE / etc. references "
                "    are allowed only when the supplied clause explicitly "
                "    names them (e.g. 'per NFPA 13' inside an SBC clause).\n"
                "  - Bracket-indexed references like [1], [2] used to point "
                "    at the supplied clauses are encouraged — those are NOT "
                "    invented section numbers and won't fail grounding.\n"
                "If the supplied clause doesn't answer the question, set "
                "status=needs_more_info and write the gap without inventing "
                "specifics. A short, accurate finding beats a long, "
                "fabricated-detail finding every time."
            ),
            user=(
                "Create one conservative compliance issue object with keys: "
                "title, discipline, severity, confidence, status, applies_because, "
                "requirement_summary, gap_analysis, recommendation, reasoning_summary.\n\n"
                f"Discipline hint: {discipline}\n"
                "ALLOWED CITATIONS — these are the only source documents you may "
                "reference in this finding:\n"
                f"{allowed_citations}\n\n"
                f"Regulation citation:\n{regulation_result.get('title')}\n{regulation_result.get('snippet')}\n"
                f"Regulation metadata: {regulation_result.get('metadata')}\n\n"
                f"Design/context evidence:\n{design_evidence[:4]}"
            ),
            temperature=0.05,
        )
        # applicable=false sentinel — same handling as the topic paths.
        if isinstance(payload, dict) and payload.get("applicable") is False:
            logger.info(
                "Per-clause synthesis declared not applicable. Reason: %s",
                str(payload.get("reason") or "(none)")[:200],
            )
            return {"_not_applicable": True, "reason": payload.get("reason")}
        required = ["title", "applies_because", "requirement_summary", "gap_analysis", "recommendation"]
        if not all(str(payload.get(key) or "").strip() for key in required):
            return None
        return payload

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Jurisdiction guardrail
    # ------------------------------------------------------------------
    # Without this, Opus pattern-matches on topic ("sprinklers" → NFPA
    # 13/13R/13D, "fire alarm" → IBC §907) and confabulates external
    # standard references that don't exist in the cited Russian / Saudi
    # / etc. KB. The grounding verifier catches it after the fact (17/23
    # findings ungrounded on the first Russia-demo run) but by then the
    # bogus references have already shipped to the reviewer card with
    # confidence demoted to 0.5 — looks like generic mediocrity but
    # is actually a jurisdiction mismatch.
    #
    # Fix: extract the source document titles from the cluster's
    # clauses and render them in the prompt as the ONLY allowed cite
    # corpus. The model is explicitly told it may not reference any
    # other code, standard, or authority.

    @staticmethod
    def _allowed_citations_block(clauses: list[dict[str, Any]]) -> str:
        """Render the deduplicated set of source documents the model is
        allowed to cite. Format is human-readable so it lands in the
        prompt as guidance, not as a structured field the model might
        try to parse and edit."""
        sources: list[str] = []
        seen: set[str] = set()
        for clause in clauses:
            title = str(clause.get("source_title") or "").strip()
            if not title:
                # Fall back to the clause's own title if the source
                # title isn't denormalized onto the row.
                title = str(clause.get("title") or "").strip()
            if not title:
                continue
            key = title.lower()
            if key in seen:
                continue
            seen.add(key)
            sources.append(title)
        if not sources:
            return "(no source titles available — cite only the supplied clauses)"
        bullet = "\n".join(f"  - {s}" for s in sources)
        return bullet

    # Topic-aware synthesis
    # ------------------------------------------------------------------
    # When the upstream clusterer hands us several clauses on one
    # compliance topic ("egress capacity & occupant load"), we
    # synthesize ONE finding that reasons across them — exactly how
    # a real plan reviewer thinks. Single-clause clusters still
    # delegate to the per-clause synthesize() so behaviour for
    # fall-through ("other" topic) clauses stays unchanged.

    def synthesize_topic(
        self,
        cluster: Any,  # topic_clusterer.TopicCluster
        pooled_design_evidence: list[dict[str, Any]],
        discipline: str,
        index: int,
        *,
        submission: Submission | None = None,
        review_run_vision_budget: int | None = None,
        project_context: str = "",
    ) -> ReviewIssue | None:
        """Produce one ReviewIssue for the entire topic cluster, or
        None if the synthesizer declared the topic not applicable to
        the submission. The cluster loop in ReviewEngine.run() routes
        None into the deferred-topics consolidator.

        For a single-clause cluster, this is a thin wrapper around
        ``synthesize`` — same prompt, same behaviour. For multi-clause
        clusters, a new prompt path asks the model to write ONE
        finding addressing the topic across all clauses.
        """

        clauses: list[dict[str, Any]] = list(cluster.clauses)
        if not clauses:
            # Defensive: shouldn't happen, but if it does we return a
            # placeholder that the verifier will demote to advisory.
            return ReviewIssue(
                issue_code=f"CIQ-{index:04d}",
                title="(empty cluster)",
                discipline=discipline,
                severity=IssueSeverity.advisory,
                confidence=0.5,
                status=IssueStatus.needs_more_info,
                applies_because="Empty cluster.",
                requirement_summary="No clauses in this cluster.",
                gap_analysis="No clauses to evaluate.",
                recommendation="Re-run the review.",
                reasoning_summary="Empty cluster — engine bug.",
            )

        if len(clauses) == 1:
            # One clause → defer to existing per-clause logic.
            return self.synthesize(
                clauses[0],
                pooled_design_evidence,
                discipline,
                index,
                submission=submission,
                review_run_vision_budget=review_run_vision_budget,
            )

        # Multi-clause: write one finding for the whole topic.
        confidence = self._compute_confidence_topic(
            clauses, pooled_design_evidence
        )
        has_design_evidence = bool(pooled_design_evidence)
        self.last_viewed_sheets = []

        topic_label = getattr(cluster, "label", "Compliance topic")

        llm_issue: dict[str, Any] | None = None

        if (
            submission is not None
            and self._vision_synthesis_enabled(submission, review_run_vision_budget)
        ):
            llm_issue = self._synthesize_topic_with_vision_tools(
                topic_label,
                clauses,
                pooled_design_evidence,
                discipline,
                submission,
                vision_budget=review_run_vision_budget,
                project_context=project_context,
            )

        if llm_issue is None:
            llm_issue = self._synthesize_topic_with_llm(
                topic_label, clauses, pooled_design_evidence, discipline,
                project_context=project_context,
            )

        # Evidence-citing mode: the synthesizer can declare that the
        # design has nothing concrete to evaluate against this clause
        # set. The engine treats the sentinel like an empty-evidence
        # cluster and rolls it into the consolidated submission-
        # completeness finding rather than shipping a vague
        # "needs_more_info — submit X" card.
        if isinstance(llm_issue, dict) and llm_issue.get("_not_applicable"):
            return None

        # Diagnostic — when synthesis falls all the way through to the
        # deterministic boilerplate path it's almost always a prompt or
        # parsing regression, not actually "LLM unavailable". Surface
        # it loudly so we don't quietly ship template findings to the
        # reviewer card the way we just did for the New Murabba review.
        if llm_issue is None and self.llm.is_enabled:
            logger.warning(
                "Topic synthesis fell back to deterministic for topic=%r "
                "(clauses=%d). LLM is enabled but both vision-grounded and "
                "text-only paths returned None — check parse_json_object "
                "warnings above for the raw response, or increase max_tokens "
                "if the JSON is being truncated.",
                topic_label,
                len(clauses),
            )

        if llm_issue:
            reasoning = llm_issue.get("reasoning_summary") or (
                "Generated by topic-aware synthesizer across "
                f"{len(clauses)} related clauses."
            )
            # Read viewed sheets from the per-call payload, not from
            # self.last_viewed_sheets — that path is no longer
            # thread-safe under parallel synthesis.
            viewed_sheets = llm_issue.get("_viewed_sheets") or []
            if viewed_sheets:
                viewed_str = ", ".join(
                    f"{vs.filename} p.{vs.page_number}"
                    for vs in viewed_sheets
                    if getattr(vs, "rendered", False)
                )
                if viewed_str:
                    reasoning = (
                        reasoning.rstrip(".")
                        + f". Vision-grounded — model viewed {viewed_str} "
                        + "before writing this finding."
                    )
            mode = self._verification_mode(llm_issue.get("mode"))
            verdict = self._verdict(llm_issue.get("verdict"), mode)
            issue = ReviewIssue(
                issue_code=f"CIQ-{index:04d}",
                title=llm_issue["title"][:500],
                discipline=llm_issue.get("discipline") or discipline,
                severity=self._severity(llm_issue.get("severity")),
                confidence=confidence,
                status=self._status(llm_issue.get("status"), has_design_evidence),
                applies_because=llm_issue["applies_because"][:2500],
                requirement_summary=llm_issue["requirement_summary"][:2500],
                gap_analysis=llm_issue["gap_analysis"][:2500],
                recommendation=llm_issue["recommendation"][:2500],
                reasoning_summary=reasoning[:2500],
                verification_mode=mode,
                verdict=verdict,
            )
            # Attach so the engine cluster loop can update vision
            # telemetry without touching synthesizer instance state.
            setattr(issue, "_viewed_sheets", viewed_sheets)
            setattr(
                issue,
                "_section_lookups",
                llm_issue.get("_section_lookups") or [],
            )
            return issue

        # Deterministic fallback — combine the clauses into one
        # advisory-level finding so the topic still surfaces even
        # without an LLM. Each clause cite stays as evidence on the
        # finding (caller persists those rows separately).
        joined_titles = " · ".join(
            str(c.get("title") or "(untitled)") for c in clauses[:3]
        )
        title = f"{topic_label} — review against cited clauses"
        return ReviewIssue(
            issue_code=f"CIQ-{index:04d}",
            title=title[:500],
            discipline=discipline,
            severity=(
                IssueSeverity.medium if has_design_evidence else IssueSeverity.advisory
            ),
            confidence=confidence,
            status=(
                IssueStatus.open if has_design_evidence else IssueStatus.needs_more_info
            ),
            applies_because=(
                f"Multiple clauses on '{topic_label}' apply to this submission "
                f"based on the PAR and discipline scope."
            )[:2500],
            requirement_summary=(
                f"Topic spans {len(clauses)} clause(s): {joined_titles}. "
                f"See attached citations."
            )[:2500],
            gap_analysis=(
                "Review each cited clause against the design and confirm "
                "compliance, or request a modification where applicable."
            ),
            recommendation=(
                "Reviewer to verify each cited clause against the design "
                "package, focus on dimensioned requirements, and request "
                "designer response where compliance isn't demonstrated."
            ),
            reasoning_summary=(
                "Deterministic topic synthesis (LLM unavailable). "
                f"{len(clauses)} clauses clustered."
            ),
        )

    def _synthesize_topic_with_llm(
        self,
        topic_label: str,
        clauses: list[dict[str, Any]],
        design_evidence: list[dict[str, Any]],
        discipline: str,
        project_context: str = "",
    ) -> dict[str, Any] | None:
        if not self.llm.is_enabled:
            return None
        from app.services.topic_clusterer import (
            TopicCluster,
            render_cluster_for_prompt,
        )
        # Use the same renderer as the prompt helper for consistency.
        render = render_cluster_for_prompt(
            TopicCluster(topic_id="_synth", label=topic_label, clauses=clauses)
        )
        allowed_citations = self._allowed_citations_block(clauses)
        payload = self.llm.complete_json(
            system=(
                "You are a senior building-code reviewer. You will be "
                "given several CODE CLAUSES on one compliance topic plus "
                "pooled text evidence from the submitted design. Your "
                "job is to GUIDE the design team — connect what the "
                "design content actually shows to specific compliance "
                "questions raised by the clauses, and tell the designer "
                "what to verify, declare, or fix.\n\n"
                "Designs at most stages don't carry every code value "
                "explicitly. Read what IS in the evidence (notes, "
                "schedules, references, sheet titles) and call out what "
                "the designer needs to verify or declare. Approximate "
                "observations grounded in real evidence are fine; "
                "fabricated specifics are not.\n\n"
                "GOOD finding shapes:\n"
                "  ✓ \"General notes reference SBC 304 for concrete but "
                "    don't call out the strength class. Per clause [2], "
                "    specify the concrete grade for each member type.\"\n"
                "  ✓ \"Context document mentions a tower of significant "
                "    height. Per clause [1], buildings exceeding the "
                "    high-rise threshold trigger additional life-safety "
                "    provisions. Confirm the building height and declare "
                "    the high-rise strategy on a code-summary sheet.\"\n"
                "BAD finding shapes — DO NOT produce:\n"
                "  ✗ \"Design does not show X — submit Y package\" with "
                "    no reference to what IS shown.\n"
                "  ✗ \"Reviewer to verify each cited clause against design.\"\n"
                "  ✗ Generic \"submit more documentation\" recommendations.\n"
                "  ✗ Fabricated section numbers, dimensions, or "
                "    measurements not in the supplied clauses or evidence.\n\n"
                "CITATION FIDELITY — CRITICAL.\n"
                "Every section number, standard reference, and code "
                "body you cite must appear verbatim in the supplied "
                "clause text or in the ALLOWED CITATIONS list. Don't "
                "invent plausible-sounding adjacent sections. Don't "
                "default to IBC/NFPA from prior knowledge if the "
                "supplied clauses are SBC or Russian SP/SNiP — those "
                "are explicitly disallowed jurisdictions. Codes that "
                "the supplied clauses incorporate by reference (e.g. "
                "'per NFPA 13' inside an SBC clause) are fair to mention.\n\n"
                "applicable=false: only when the topic is genuinely "
                "irrelevant to anything in the submission (e.g. "
                "commercial kitchen hoods on a structural-only "
                "submission with no kitchens). Return:\n"
                '  {"applicable": false, "reason": "<one sentence>"}\n'
                "and the platform will fold it into a single submission-"
                "completeness summary instead of shipping a vague card. "
                "Do NOT use applicable=false just because you couldn't "
                "find an explicit value — write a guidance finding "
                "grounded in what evidence DOES show.\n\n"
                "Output schema (JSON only, no prose around it) when "
                "applicable=true:\n"
                "{\n"
                '  "applicable": true,\n'
                '  "title": "Short finding title.",\n'
                '  "discipline": "string",\n'
                '  "severity": "critical|high|medium|low|advisory",\n'
                '  "status": "open|needs_more_info",\n'
                '  "applies_because": "Why the clauses apply, ground '
                'in design content.",\n'
                '  "requirement_summary": "What the clauses require. '
                'Use [1], [2] etc.",\n'
                '  "gap_analysis": "Connect what evidence shows to the '
                'requirement. State what\'s confirmed, what\'s missing, '
                'next step.",\n'
                '  "recommendation": "Specific, actionable step.",\n'
                '  "reasoning_summary": "Brief reasoning, 1-2 sentences."\n'
                "}"
            ),
            user=(
                "Produce ONE finding for this entire topic.\n\n"
                f"Discipline hint: {discipline}\n\n"
                + (
                    f"=== PROJECT CONTEXT (top-down read across the package) ===\n"
                    f"{project_context}\n\n"
                    "Use this top-down context to write project-specific "
                    "findings where relevant, not just generic checklist gaps.\n\n"
                    if project_context else ""
                )
                + "ALLOWED CITATIONS — only source documents you may "
                "reference:\n"
                f"{allowed_citations}\n\n"
                "Clauses on this topic (use [1], [2], … in gap_analysis):\n"
                f"{render}\n\n"
                f"Design / context text evidence pooled across the topic:\n{design_evidence[:6]}\n\n"
                "Return JSON only (no prose, no markdown fences)."
            ),
            temperature=0.05,
        )
        # applicable=false sentinel — engine treats this the same as
        # an empty-evidence cluster and rolls it into the consolidated
        # submission-completeness summary finding.
        if isinstance(payload, dict) and payload.get("applicable") is False:
            logger.info(
                "Topic-text synthesis declared not applicable. Reason: %s",
                str(payload.get("reason") or "(none)")[:200],
            )
            return {"_not_applicable": True, "reason": payload.get("reason")}
        required = [
            "title",
            "applies_because",
            "requirement_summary",
            "gap_analysis",
            "recommendation",
        ]
        if not all(str(payload.get(key) or "").strip() for key in required):
            return None
        return payload

    def _synthesize_topic_with_vision_tools(
        self,
        topic_label: str,
        clauses: list[dict[str, Any]],
        design_evidence: list[dict[str, Any]],
        discipline: str,
        submission: Submission,
        vision_budget: int | None,
        project_context: str = "",
    ) -> dict[str, Any] | None:
        """Vision-grounded variant of the topic synth path. Same tool
        loop as the per-clause version, but the user prompt lists
        every clause in the cluster.

        ``project_context`` carries the document-level reading pass's
        observations (notable design choices, cross-references, risks).
        Injected as PROJECT CONTEXT in the user prompt so every finding
        is generated with the same top-down view a senior reviewer has
        after reading the package end-to-end."""
        from app.core.config import settings as _settings
        from app.services.topic_clusterer import (
            TopicCluster,
            render_cluster_for_prompt,
        )
        from app.services.vision_synth_tools import (
            VIEW_DESIGN_SHEET_TOOL_SCHEMA,
            ViewDesignSheetExecutor,
            render_candidate_files_block,
        )
        from app.services.synthesis_tools import (
            LOOKUP_CODE_SECTION_TOOL_SCHEMA,
            LookupCodeSectionExecutor,
            MultiToolExecutor,
        )
        from app.db.session import SessionLocal

        per_finding_cap = _settings.vision_synthesis_max_pages_per_finding
        if vision_budget is not None:
            per_finding_cap = min(per_finding_cap, max(0, vision_budget))
        if per_finding_cap <= 0:
            return None

        view_executor = ViewDesignSheetExecutor(
            submission=submission,
            max_pages=per_finding_cap,
        )
        # SessionLocal lets the lookup tool open its own short-lived
        # session per call — needed because synthesis runs in worker
        # threads and SQLAlchemy sessions aren't thread-safe.
        lookup_executor = LookupCodeSectionExecutor(
            session_factory=SessionLocal,
        )
        tool_executor = MultiToolExecutor()
        tool_executor.register_executor(view_executor, "view_design_sheet")
        tool_executor.register_executor(lookup_executor, "lookup_code_section")

        system = (
            "You are a senior building-code reviewer. Your job is to "
            "GUIDE the design team — connect what the drawings actually "
            "show to specific compliance questions raised by the cited "
            "clauses, and tell the designer what to verify, what to "
            "show, or what to fix.\n\n"
            "Realities of design review you must respect:\n"
            "  - Designs at most stages don't carry every code value "
            "    explicitly. A structural section may not label its "
            "    height in metres; an egress plan may show stairs "
            "    without dimensioning every door. Your finding is still "
            "    valuable: read what IS drawn (geometry, schedules, "
            "    notes, sheet labels, project context) and call out "
            "    what the designer needs to verify or declare to "
            "    demonstrate compliance.\n"
            "  - It is appropriate to say \"the section appears to show "
            "    a tower of roughly X stories\" or \"the schedule "
            "    references SBC 304 but the specific concrete grade "
            "    isn't called out on this sheet\". Approximate "
            "    observations from the drawings are fine — what matters "
            "    is that you ground the finding in something the "
            "    drawings actually show, then ask the right next "
            "    question.\n\n"
            "TOOL USE: call view_design_sheet eagerly for any topic "
            "that could be drawn (egress, accessible clearances, fire "
            "separations, rated assemblies, structural geometry, MEP "
            "schedules, parking layout). Look at what's there. Don't "
            "skip the tool just because you can guess what's likely.\n\n"
            "GOOD finding shapes — these are what the designer can act on:\n"
            "  ✓ \"The submitted structural overall section shows a "
            "    tower-in-cube reading as ~XX stories tall. Per clause [1], "
            "    buildings exceeding the high-rise threshold trigger "
            "    additional life-safety provisions. Confirm the building "
            "    height in metres and declare the resulting high-rise "
            "    strategy on a code-summary sheet.\"\n"
            "  ✓ \"General notes reference SBC 304 for concrete but do "
            "    not call out the specific strength class on this "
            "    sheet. Per clause [2], minimum strength for primary "
            "    structural elements at this scale is typically "
            "    higher than baseline; specify the concrete grade for "
            "    each member type so reviewers can verify compliance.\"\n"
            "  ✓ \"Section shows a clear tower-stem geometry but no "
            "    lateral-system designation is visible. Per clause [4], "
            "    the seismic-force-resisting system must be identified. "
            "    Add an SFRS callout (moment frame, braced frame, shear "
            "    wall, dual system) to the structural notes.\"\n"
            "Notice the pattern: each finding (a) references something "
            "concrete in the drawings, (b) cites the relevant clause, "
            "and (c) gives a specific next action — not 'submit life-"
            "safety package' or 'reviewer to verify'.\n\n"
            "BAD finding shapes — DO NOT produce these:\n"
            "  ✗ \"Design does not show X — submit Y package\" (with no "
            "    reference to what IS shown).\n"
            "  ✗ \"Reviewer to verify each cited clause against design\".\n"
            "  ✗ Generic 'submit more documentation' recommendations.\n"
            "  ✗ Fabricating specific section numbers, dimensions, or "
            "    measurements that aren't in the supplied clauses or "
            "    visible in the design.\n\n"
            "When applicable=false: only when the topic is genuinely "
            "irrelevant to anything in the submission (e.g. you're asked "
            "about commercial kitchen hoods on a structural-only "
            "submission that has no kitchens, no MEP, nothing remotely "
            "kitchen-adjacent). In that case return:\n"
            '  {"applicable": false, "reason": "<one sentence — e.g. '
            "the submission has no MEP/architectural content for this "
            'topic to evaluate against>"}\n'
            "Do NOT use applicable=false just because you couldn't find "
            "an explicit value to verify. Read the drawings, find "
            "something to ground the finding in, and write a guidance "
            "finding instead.\n\n"
            "MODE DECISION — REQUIRED.\n"
            "For every applicable=true finding you ALSO decide which of two "
            "modes the finding belongs to:\n\n"
            "  mode = \"verification\" — the design + cited clauses give you "
            "    enough to render a verdict. You read a concrete value from "
            "    the drawings (a dimension, a declared value, a schedule "
            "    entry, an explicit code-summary fact), the cited clause has "
            "    a clear threshold or rule, and you can compare. Set "
            "    verdict = \"compliant\" | \"non_compliant\" | \"borderline\".\n"
            "    Examples: 'Sheet A-101 shows the most remote point at 47 m '\n"
            "    'from the nearest exit; Group A sprinklered limit per Table\n"
            "    1017.2 is 76 m. Compliant.' OR 'Travel distance reads 92 m;\n"
            "    limit is 76 m. Non-compliant by 16 m.'\n\n"
            "  mode = \"documentation_gap\" — verification isn't possible "
            "    because the document/value the rule needs isn't in the "
            "    package. The design might still be compliant; you just "
            "    can't tell without more drawings or a declaration. Set "
            "    verdict = null. Recommendation describes the specific doc "
            "    the designer needs to add.\n\n"
            "Reach for verification mode WHENEVER you can. The platform's "
            "value to a real reviewer is in verifications, not gaps. Only "
            "fall back to documentation_gap when the package genuinely "
            "doesn't contain what you'd need.\n\n"
            "Output schema (JSON only, no prose around it) when applicable=true:\n"
            "{\n"
            '  "applicable": true,\n'
            '  "mode": "verification" | "documentation_gap",\n'
            '  "verdict": "compliant" | "non_compliant" | "borderline" | null,\n'
            '  "title": "Short finding title.",\n'
            '  "discipline": "string",\n'
            '  "severity": "critical|high|medium|low|advisory",\n'
            '  "status": "open|needs_more_info",\n'
            '  "applies_because": "Why the clauses apply, referencing what '
            'the design shows.",\n'
            '  "requirement_summary": "What the cited clauses require. Use '
            '[1], [2] etc.",\n'
            '  "gap_analysis": "VERIFICATION mode: state the observed value, '
            "the rule's threshold, the comparison, and the verdict. "
            "DOCUMENTATION_GAP mode: state what would be needed to verify "
            'and what is missing.",\n'
            '  "recommendation": "Specific, actionable step. Name the '
            "sheet, schedule, declaration, or detail the designer should "
            'add or revise.",\n'
            '  "reasoning_summary": "Brief reasoning, 1-2 sentences."\n'
            "}\n\n"
            "CITATION FIDELITY — CRITICAL.\n"
            "Every section number, standard reference, and code body you cite "
            "must appear verbatim in the supplied clause text or in the ALLOWED "
            "CITATIONS list in the user message. Two specific failure modes to "
            "avoid:\n"
            "  - Inventing section numbers that sound plausible for the code "
            "    body but aren't in the supplied text. If the supplied clause "
            "    cites SBC 801 §907.2, do NOT invoke §907.5.2.1 or §918.1 "
            "    unless those exact section numbers appear in the supplied text.\n"
            "  - Defaulting to a different jurisdiction's code from prior "
            "    knowledge. The project is governed exclusively by the codes in "
            "    the ALLOWED CITATIONS list. Codes the supplied clauses "
            "    explicitly incorporate by reference (e.g. 'per NFPA 13' inside "
            "    an SBC clause) are fair to mention.\n"
            "If the supplied clauses don't answer the question, set status to "
            "needs_more_info — do not fill the gap with assumed standards.\n\n"
            "TOOL: lookup_code_section.\n"
            "Whenever you want to cite a specific section number, call "
            "lookup_code_section(code, section) FIRST to fetch the verbatim "
            "clause text from the Knowledge Hub. Never recite section content "
            "from prior knowledge — your training data may not match the exact "
            "edition this project is permitted under. If the lookup returns "
            "section_not_found, do NOT cite that section: either pick a "
            "section the tool returned in nearby_sections, or rewrite the "
            "finding without that section reference."
        )

        allowed_citations = self._allowed_citations_block(clauses)
        render = render_cluster_for_prompt(
            TopicCluster(topic_id="_synth", label=topic_label, clauses=clauses)
        )
        # PROJECT CONTEXT block — the document-level reading pass's
        # observations injected here so this finding is generated with
        # a holistic top-down view of the project (not just the few
        # retrieval snippets for this topic). This is the channel that
        # carries project-specific signals like "catwalks at odd levels
        # serve as fire escape routes" — exactly what the static topic
        # taxonomy can't reach.
        project_context_block = (
            f"=== PROJECT CONTEXT (top-down read across the package) ===\n"
            f"{project_context}\n\n"
            "Use the PROJECT CONTEXT to write project-specific findings "
            "where relevant — connecting an observed design choice or "
            "risk to the cited clauses below. If the PROJECT CONTEXT "
            "flags an item directly relevant to this topic, your finding "
            "should reflect that connection rather than producing a "
            "generic checklist gap.\n\n"
        ) if project_context else ""

        user = (
            "Produce ONE finding object covering this entire topic. Reference the "
            "clauses by their bracketed index ([1], [2], …) in gap_analysis.\n\n"
            f"Discipline hint: {discipline}\n\n"
            f"{project_context_block}"
            "ALLOWED CITATIONS — these are the only source documents you may "
            "reference in this finding:\n"
            f"{allowed_citations}\n\n"
            f"=== Topic and clauses ===\n{render}\n\n"
            f"=== Design / context text evidence (pooled across the topic) ===\n"
            f"{design_evidence[:6]}\n\n"
            "=== candidate_files (use file_id + sheet_number with view_design_sheet) ===\n"
            f"{render_candidate_files_block(submission)}\n\n"
            f"You may call view_design_sheet up to {per_finding_cap} time(s) for this finding. "
            "Each call must include a one-sentence `reason`. Return JSON keys: "
            "title, discipline, severity, status, applies_because, "
            "requirement_summary, gap_analysis, recommendation, reasoning_summary."
        )

        try:
            result = self.llm.complete_with_tools(
                system=system,
                messages=[{"role": "user", "content": user}],
                tools=[
                    VIEW_DESIGN_SHEET_TOOL_SCHEMA,
                    LOOKUP_CODE_SECTION_TOOL_SCHEMA,
                ],
                tool_executor=tool_executor,
                max_iterations=_settings.vision_synthesis_max_iterations,
            )
        except Exception:
            logger.exception("Topic vision-grounded synthesis failed")
            return None

        # Stash viewed sheets per-call (not on self) so synthesize_topic
        # can run from multiple threads in parallel without racing on
        # instance state. Mirror to self.last_viewed_sheets for any
        # callers that still read instance state (legacy tests).
        viewed_sheets_local = list(view_executor.viewed)
        self.last_viewed_sheets = viewed_sheets_local
        # Audit trail of the lookup-tool invocations the model made.
        # Persisted alongside the finding so reviewers can see which
        # KB sections the agent grounded its citations against.
        self.last_section_lookups = list(lookup_executor.lookups)

        text = (result.get("final_text") or "").strip()
        if not text:
            return None
        if text.startswith("```"):
            stripped = text.strip("`")
            if stripped.lower().startswith("json"):
                stripped = stripped[4:].lstrip()
            text = stripped.rsplit("```", 1)[0].strip() if "```" in stripped else stripped
        try:
            payload = json.loads(text)
        except Exception:
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                try:
                    payload = json.loads(text[start : end + 1])
                except Exception:
                    return None
            else:
                return None
        if not isinstance(payload, dict):
            return None
        # New "evidence-citing" mode: the model can declare that the
        # design simply doesn't address this topic and ship
        # applicable=false. We treat that the same as an empty-evidence
        # cluster and let the engine consolidate it into the "submission
        # appears incomplete" summary finding rather than shipping a
        # standalone "needs_more_info" card.
        if payload.get("applicable") is False:
            logger.info(
                "Synthesis declared topic not applicable (no concrete "
                "design evidence to evaluate). Reason: %s",
                str(payload.get("reason") or "(none)")[:200],
            )
            return {"_not_applicable": True, "reason": payload.get("reason")}
        required = [
            "title",
            "applies_because",
            "requirement_summary",
            "gap_analysis",
            "recommendation",
        ]
        if not all(str(payload.get(key) or "").strip() for key in required):
            return None
        # Attach the viewed-sheets log on the returned payload so the
        # caller can read it without touching synthesizer instance
        # state. Critical for parallel synthesis safety.
        payload["_viewed_sheets"] = viewed_sheets_local
        payload["_section_lookups"] = list(lookup_executor.lookups)
        return payload

    def _compute_confidence_topic(
        self,
        clauses: list[dict[str, Any]],
        design_evidence: list[dict[str, Any]],
    ) -> float:
        """Confidence for a multi-clause topic finding.

        Uses the average retrieval score across clauses (so a topic
        with many strong matches gets credit, not just the top one)
        and the same evidence-count factor as the per-clause path.
        Bonus for having ≥3 clauses on the topic — that's a sign the
        topic is well-supported by the regulatory corpus.
        """
        if not clauses:
            return 0.55
        scores = [float(c.get("score") or 0.0) for c in clauses]
        avg_score = sum(scores) / len(scores)
        retrieval_factor = min(0.30, max(0.0, avg_score) * 0.5)

        n = len(design_evidence)
        if n >= 3:
            evidence_factor = 0.20
        elif n == 2:
            evidence_factor = 0.15
        elif n == 1:
            evidence_factor = 0.10
        else:
            evidence_factor = 0.0

        # Topic-coverage bonus — reasoning across multiple corroborating
        # clauses is more reliable than reasoning from one.
        coverage_bonus = min(0.05, max(0, len(clauses) - 1) * 0.02)

        base = 0.55
        return round(
            min(0.92, base + retrieval_factor + evidence_factor + coverage_bonus),
            2,
        )

    # ------------------------------------------------------------------
    # Vision-grounded (agentic) synthesis
    # ------------------------------------------------------------------
    # Per finding, hand Claude a `view_design_sheet` tool and let it
    # decide whether to render any of the submission's design pages
    # before writing the finding. For purely text-classificational
    # requirements (occupancy, sprinkler scope) the model returns
    # without calling the tool — same speed/cost as legacy synthesis.
    # For drawn requirements (clearances, distances, paths) it pulls
    # the actual sheet image and grounds the prose against what's
    # drawn, not just against text we OCR'd from the title block.

    def _vision_synthesis_enabled(
        self,
        submission: Submission,
        review_run_vision_budget: int | None,
    ) -> bool:
        """Gate the vision path. Off if disabled in settings, no
        provider tool-use support, no design files, or the per-review
        page budget has already been exhausted by earlier findings."""

        from app.core.config import settings as _settings

        if not _settings.vision_synthesis_enabled:
            return False
        if not self.llm.is_enabled:
            return False
        if not hasattr(self.llm, "complete_with_tools"):
            return False
        if review_run_vision_budget is not None and review_run_vision_budget <= 0:
            return False
        # Need at least one PDF design file for the tool to be useful.
        for f in submission.files:
            if "pdf" in (f.content_type or "").lower():
                return True
        return False

    def _synthesize_with_vision_tools(
        self,
        regulation_result: dict[str, Any],
        design_evidence: list[dict[str, Any]],
        discipline: str,
        submission: Submission,
        vision_budget: int | None,
    ) -> dict[str, Any] | None:
        """Run agentic synthesis with the view_design_sheet tool.

        Returns the same JSON-shaped finding dict the legacy synth
        path returns (so the caller's persistence code is unchanged),
        plus populates ``self.last_viewed_sheets`` with audit records
        the engine writes as extra evidence rows.

        Returns None on any failure — caller falls back to text-only.
        """
        from app.core.config import settings as _settings
        from app.services.vision_synth_tools import (
            VIEW_DESIGN_SHEET_TOOL_SCHEMA,
            ViewDesignSheetExecutor,
            render_candidate_files_block,
        )
        from app.services.synthesis_tools import (
            LOOKUP_CODE_SECTION_TOOL_SCHEMA,
            LookupCodeSectionExecutor,
            MultiToolExecutor,
        )
        from app.db.session import SessionLocal

        # Per-finding cap: respect both the configured ceiling and any
        # remaining run-wide budget. A small finding shouldn't burn the
        # whole review's vision allowance.
        per_finding_cap = _settings.vision_synthesis_max_pages_per_finding
        if vision_budget is not None:
            per_finding_cap = min(per_finding_cap, max(0, vision_budget))
        if per_finding_cap <= 0:
            return None

        view_executor = ViewDesignSheetExecutor(
            submission=submission,
            max_pages=per_finding_cap,
        )
        # Each finding-synthesis runs in its own thread; SessionLocal
        # gives the lookup tool a fresh session it owns + closes.
        lookup_executor = LookupCodeSectionExecutor(
            session_factory=SessionLocal,
        )
        tool_executor = MultiToolExecutor()
        tool_executor.register_executor(view_executor, "view_design_sheet")
        tool_executor.register_executor(lookup_executor, "lookup_code_section")

        system = (
            "You are a senior building-code compliance reviewer producing one structured "
            "finding for a specific code requirement. You have two tools — view_design_sheet "
            "(render a design page) and lookup_code_section (fetch verbatim KB clause text "
            "by section number) — to ground your finding in real evidence rather than "
            "memory.\n\n"
            "Decide per-requirement whether visual review is necessary:\n"
            "  • Use view_design_sheet when the requirement is about something DRAWN — "
            "egress widths, exit access, accessible clearances, ramp slopes, fire "
            "separation distances, rated assemblies, smoke compartments, parking layout, "
            "dimensioned distances.\n"
            "  • Skip view_design_sheet when the requirement is purely textual — occupancy "
            "classification, sprinkler scope, code-summary tables, narrative checks. "
            "The text evidence in the user message already answers those.\n\n"
            "Use lookup_code_section whenever you want to cite a specific section number. "
            "Call it BEFORE writing the citation, not after — your training data may not "
            "match the exact edition this project is permitted under, and the tool will "
            "tell you when a section isn't actually in the loaded code body.\n\n"
            "Hard rules:\n"
            "  - Use ONLY the supplied citation, text evidence, pages you actually "
            "rendered, and clauses you fetched via lookup_code_section. Never invent "
            "values, sheet numbers, measurements, or section numbers.\n"
            "  - If lookup_code_section returns section_not_found, do not cite that "
            "section. Either pick one of the returned nearby_sections or rewrite the "
            "finding without the section reference.\n"
            "  - If after viewing you still cannot tell whether the design complies, "
            "set status to needs_more_info and write the recommendation as a "
            "request for the missing information.\n"
            "  - When you finish, your final assistant message must be JSON ONLY — no "
            "markdown, no commentary outside the JSON object.\n\n"
            "MODE DECISION — REQUIRED.\n"
            "Tag every finding with mode + verdict:\n"
            "  mode = \"verification\" — you observed a concrete value in the "
            "design and can compare to the rule. Set verdict to one of "
            "\"compliant\" | \"non_compliant\" | \"borderline\".\n"
            "  mode = \"documentation_gap\" — verification isn't possible "
            "because the value/document the rule needs isn't in the package. "
            "Set verdict = null.\n"
            "Reach for verification mode whenever you can — that's the "
            "platform's value-add over a checklist. Documentation_gap is "
            "the honest answer when the package genuinely doesn't have what "
            "you need."
        )

        user = (
            "Produce ONE finding object with these keys:\n"
            "  mode, verdict, title, discipline, severity, status, applies_because, "
            "requirement_summary, gap_analysis, recommendation, reasoning_summary\n\n"
            f"Discipline hint: {discipline}\n\n"
            f"=== Regulation citation ===\n"
            f"{regulation_result.get('title')}\n"
            f"{regulation_result.get('snippet')}\n"
            f"Regulation metadata: {regulation_result.get('metadata')}\n\n"
            f"=== Design / context text evidence (already retrieved) ===\n"
            f"{design_evidence[:4]}\n\n"
            "=== candidate_files (use these file_ids when calling view_design_sheet) ===\n"
            f"{render_candidate_files_block(submission)}\n\n"
            f"You may call view_design_sheet up to {per_finding_cap} time(s) for this finding. "
            "Each call must include a one-sentence `reason`. Skip the tool entirely if the "
            "requirement is text-only. Use lookup_code_section freely whenever you want to "
            "ground a section citation in verbatim KB text. After your evidence-gathering "
            "(if any), return the JSON object as your final assistant message."
        )

        try:
            result = self.llm.complete_with_tools(
                system=system,
                messages=[{"role": "user", "content": user}],
                tools=[
                    VIEW_DESIGN_SHEET_TOOL_SCHEMA,
                    LOOKUP_CODE_SECTION_TOOL_SCHEMA,
                ],
                tool_executor=tool_executor,
                max_iterations=_settings.vision_synthesis_max_iterations,
            )
        except Exception:
            logger.exception("Vision-grounded synthesis call failed")
            return None

        # Capture the audit log per-call (not on self) so parallel
        # synthesis doesn't race on instance state. Mirror to self
        # for any legacy callers that still read it.
        viewed_sheets_local = list(view_executor.viewed)
        self.last_viewed_sheets = viewed_sheets_local
        self.last_section_lookups = list(lookup_executor.lookups)

        text = (result.get("final_text") or "").strip()
        if not text:
            return None
        # Strip ``` fences if the model couldn't resist them. Then parse.
        if text.startswith("```"):
            stripped = text.strip("`")
            if stripped.lower().startswith("json"):
                stripped = stripped[4:].lstrip()
            text = stripped.rsplit("```", 1)[0].strip() if "```" in stripped else stripped
        try:
            payload = json.loads(text)
        except Exception:
            # Sometimes the model writes JSON inside an "answer" prose
            # paragraph. Try to find the outer braces.
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                try:
                    payload = json.loads(text[start : end + 1])
                except Exception:
                    return None
            else:
                return None
        if not isinstance(payload, dict):
            return None
        required = [
            "title",
            "applies_because",
            "requirement_summary",
            "gap_analysis",
            "recommendation",
        ]
        if not all(str(payload.get(key) or "").strip() for key in required):
            return None
        # Attach for parallel-safe consumption by the synthesize() caller.
        payload["_viewed_sheets"] = viewed_sheets_local
        payload["_section_lookups"] = list(lookup_executor.lookups)
        return payload

    # ------------------------------------------------------------------
    # Observation-driven synthesis — top-down findings from the
    # project_observer's output.
    # ------------------------------------------------------------------
    # The topic-cluster synthesis path is bottom-up: start from a
    # code clause, find matching evidence, write a finding. That's
    # great for generic checklist items but misses project-specific
    # issues like "removing odd-level catwalks affects fire escape
    # routes" — because no clause talks about catwalks.
    #
    # This method runs the OPPOSITE direction. It takes one
    # observation harvested by project_observer (a notable_design_
    # choice or an identified_risk) and asks the agent to find the
    # relevant code section via lookup_code_section, then write a
    # finding from the observation as the seed. Result is a finding
    # that's grounded in (a) something specific the package actually
    # says, and (b) the verbatim code section the agent fetched.
    #
    # Returns a ReviewIssue ready to go through the same verifier /
    # grounding / critique pipeline as topic-cluster findings, or
    # None when the agent can't identify a relevant code section
    # or the response is malformed.

    def synthesize_from_observation(
        self,
        observation_seed: dict[str, Any],
        *,
        submission: Submission,
        index: int,
        project_context: str = "",
    ) -> ReviewIssue | None:
        """Generate one finding from a single observer-captured signal.

        ``observation_seed`` shape — one of:
          * notable_design_choice: {description, compliance_topics, page,
            source_filename, source_summary, kind="design_choice"}
          * identified_risk: {description, page, source_filename,
            source_summary, kind="risk"}

        These are flattened from project_observations.per_doc by the
        engine before calling. The kind field drives prompt nuance —
        risks usually warrant non_compliant or borderline verdicts;
        design choices more often produce verification or
        documentation_gap depending on what the agent finds via
        lookup_code_section.
        """
        from app.services.synthesis_tools import (
            LOOKUP_CODE_SECTION_TOOL_SCHEMA,
            LookupCodeSectionExecutor,
            MultiToolExecutor,
        )
        from app.db.session import SessionLocal

        if not self.llm.is_enabled or not hasattr(self.llm, "complete_with_tools"):
            return None

        description = str(observation_seed.get("description") or "").strip()
        if not description:
            return None
        compliance_topics = observation_seed.get("compliance_topics") or []
        source_filename = str(observation_seed.get("source_filename") or "")
        source_summary = str(observation_seed.get("source_summary") or "")
        page = observation_seed.get("page")
        kind = str(observation_seed.get("kind") or "design_choice")

        lookup_executor = LookupCodeSectionExecutor(
            session_factory=SessionLocal,
        )
        tool_executor = MultiToolExecutor()
        tool_executor.register_executor(lookup_executor, "lookup_code_section")

        system = (
            "You are a senior building-code reviewer. The platform's "
            "document-level reading pass identified a project-specific "
            "compliance signal — a design choice, an unresolved coordination "
            "item, or a risk the package itself flagged. Your job is to "
            "convert that signal into a structured finding by:\n"
            "  1. Identifying the code section(s) that govern this "
            "     specific item.\n"
            "  2. Calling lookup_code_section(code, section) to fetch the "
            "     verbatim clause text. NEVER cite a section from memory — "
            "     always fetch via the tool. If the tool returns "
            "     section_not_found, pick a section from nearby_sections "
            "     or rewrite without that section reference.\n"
            "  3. Writing a finding that explicitly connects the "
            "     observation to the fetched clause.\n\n"
            "This is NOT a checklist finding. The signal you've been given "
            "is project-specific — name what's specifically going on, cite "
            "the code clause, and state the verdict or the gap.\n\n"
            "MODE DECISION:\n"
            "  mode = \"verification\" — when you have enough to render a "
            "verdict (compliant / non_compliant / borderline). Most "
            "observation-driven findings on identified RISKS land at "
            "non_compliant or borderline because the package itself "
            "flagged the issue.\n"
            "  mode = \"documentation_gap\" — when verifying the observation "
            "against the rule requires a doc that's missing.\n\n"
            "Output schema (JSON only, no markdown):\n"
            "{\n"
            '  "title": "Short, project-specific finding title.",\n'
            '  "discipline": "string",\n'
            '  "severity": "critical|high|medium|low|advisory",\n'
            '  "status": "open|needs_more_info",\n'
            '  "mode": "verification" | "documentation_gap",\n'
            '  "verdict": "compliant" | "non_compliant" | "borderline" | null,\n'
            '  "applies_because": "What about this project triggers the rule, citing the observation source.",\n'
            '  "requirement_summary": "What the cited code section requires (use the verbatim text).",\n'
            '  "gap_analysis": "Connect the observation to the rule. Verification mode: state observed value, threshold, comparison, verdict. Gap mode: state what would be needed.",\n'
            '  "recommendation": "Specific actionable next step. Reference the source file/page.",\n'
            '  "reasoning_summary": "1-2 sentence rationale."\n'
            "}\n"
        )

        topics_str = ", ".join(str(t) for t in compliance_topics) if compliance_topics else "(unspecified)"
        page_str = f" (page {page})" if page else ""
        user = (
            "=== PROJECT OBSERVATION TO ADDRESS ===\n"
            f"Source file: {source_filename}{page_str}\n"
            f"Source document summary: {source_summary[:400]}\n"
            f"Compliance topics flagged: {topics_str}\n"
            f"Kind: {kind}\n\n"
            f"Observation: {description}\n\n"
            + (
                f"=== BROADER PROJECT CONTEXT ===\n{project_context}\n\n"
                if project_context else ""
            )
            + "Now: identify the relevant code section(s) for this specific "
            "observation, fetch their verbatim text via lookup_code_section, "
            "and write the finding. Return JSON only."
        )

        try:
            from app.core.config import settings as _settings
            result = self.llm.complete_with_tools(
                system=system,
                messages=[{"role": "user", "content": user}],
                tools=[LOOKUP_CODE_SECTION_TOOL_SCHEMA],
                tool_executor=tool_executor,
                max_iterations=_settings.vision_synthesis_max_iterations,
            )
        except Exception:
            logger.exception(
                "Observation synthesis call failed for %r",
                description[:80],
            )
            return None

        text = (result.get("final_text") or "").strip()
        if not text:
            return None
        # Strip ``` fences if the model added them.
        if text.startswith("```"):
            stripped = text.strip("`")
            if stripped.lower().startswith("json"):
                stripped = stripped[4:].lstrip()
            text = stripped.rsplit("```", 1)[0].strip() if "```" in stripped else stripped
        try:
            payload = json.loads(text)
        except Exception:
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                try:
                    payload = json.loads(text[start : end + 1])
                except Exception:
                    return None
            else:
                return None
        if not isinstance(payload, dict):
            return None

        required = [
            "title",
            "applies_because",
            "requirement_summary",
            "gap_analysis",
            "recommendation",
        ]
        if not all(str(payload.get(key) or "").strip() for key in required):
            return None

        mode = self._verification_mode(payload.get("mode"))
        verdict = self._verdict(payload.get("verdict"), mode)
        confidence = 0.78  # observation-grounded; concrete source

        # Default discipline — observer's compliance_topics first match,
        # else the discipline implied by the source document.
        chosen_discipline = (
            str(payload.get("discipline") or "").strip()
            or (compliance_topics[0] if compliance_topics else "")
            or "general"
        )

        reasoning = payload.get("reasoning_summary") or (
            f"Observation-driven finding from {source_filename}{page_str}."
        )

        issue = ReviewIssue(
            issue_code=f"CIQ-{index:04d}",
            title=str(payload["title"])[:500],
            discipline=chosen_discipline,
            severity=self._severity(payload.get("severity")),
            confidence=confidence,
            status=self._status(payload.get("status"), has_design_evidence=True),
            applies_because=str(payload["applies_because"])[:2500],
            requirement_summary=str(payload["requirement_summary"])[:2500],
            gap_analysis=str(payload["gap_analysis"])[:2500],
            recommendation=str(payload["recommendation"])[:2500],
            reasoning_summary=str(reasoning)[:2500],
            verification_mode=mode,
            verdict=verdict,
        )
        # Attach lookup audit so the engine can persist tool_lookup
        # IssueEvidence rows alongside this finding.
        setattr(issue, "_section_lookups", list(lookup_executor.lookups))
        # Also stash the observation source so the engine can persist
        # an evidence row pointing at the source document/page.
        setattr(issue, "_observation_source", {
            "filename": source_filename,
            "page": page,
            "kind": kind,
            "description": description,
        })
        # No vision viewing on observation-driven findings (V1 — could
        # add view_design_sheet to this loop in V2 if useful).
        setattr(issue, "_viewed_sheets", [])
        return issue

    def _severity(self, raw: Any) -> IssueSeverity:
        value = str(raw or "medium").lower()
        if value in {item.value for item in IssueSeverity}:
            return IssueSeverity(value)
        return IssueSeverity.medium

    # ------------------------------------------------------------------
    # Verification vs. documentation_gap mode + verdict normalisation
    # ------------------------------------------------------------------
    # Synthesis prompts now ask the agent to tag every finding with a
    # mode + verdict. These helpers normalise the model output to
    # exactly the two values the column accepts, with sane fallbacks
    # for legacy / off-script responses. Defaults to documentation_gap
    # so an unset / unparseable value renders as gap-mode in the
    # report (matching pre-split semantics).

    _ALLOWED_MODES = ("verification", "documentation_gap")
    _ALLOWED_VERDICTS = ("compliant", "non_compliant", "borderline")

    def _verification_mode(self, raw: Any) -> str:
        value = str(raw or "").strip().lower().replace("-", "_")
        if value in self._ALLOWED_MODES:
            return value
        return "documentation_gap"

    def _verdict(self, raw: Any, mode: str) -> str | None:
        if mode != "verification":
            return None
        value = str(raw or "").strip().lower().replace("-", "_")
        # Common alias the model emits.
        aliases = {"compliance": "compliant", "noncompliant": "non_compliant"}
        value = aliases.get(value, value)
        if value in self._ALLOWED_VERDICTS:
            return value
        # Mode said verification but no verdict came back — that's
        # an unfinished verification. Treat as borderline so the
        # split still surfaces it in the verifications bucket
        # rather than collapsing to gap-mode.
        return "borderline"

    def _status(self, raw: Any, has_design_evidence: bool) -> IssueStatus:
        value = str(raw or "").lower()
        if value in {item.value for item in IssueStatus}:
            status = IssueStatus(value)
        else:
            status = IssueStatus.open if has_design_evidence else IssueStatus.needs_more_info
        if not has_design_evidence:
            return IssueStatus.needs_more_info
        return status

    def _compute_confidence(
        self,
        regulation_result: dict[str, Any],
        design_evidence: list[dict[str, Any]],
    ) -> float:
        """Deterministic confidence from observable signals.

        Replaces self-reported LLM confidence, which collapses to "low"
        (0.4) on every finding under our "conservative reviewer" prompt
        and produces the visually broken "every finding is 40%" effect
        the reviewer flagged.

        Components:
          * retrieval_factor — strength of the regulation match.
            BM25 + pgvector + RRF scores from ``HybridRetriever`` land
            in a roughly [0, 0.6] range; we map each unit of score to
            a 0.50 confidence bonus, capped at 0.30.
          * evidence_factor  — design-evidence pairing count. More
            paired snippets ⇒ stronger end-to-end support.

        Downstream caps still apply:
          * IssueVerifier — caps to 0.5 when design evidence is empty.
          * applicability_verifier — caps to 0.55 on missing PAR fields.
          * citation_grounding — caps to 0.5 when falsifiable claims
            aren't present in the cited passage.

        Result range:
          0.55 floor (synthesized + paired but weak retrieval, no extras)
          → ~0.92 ceiling (strong retrieval + 3+ design hits).
        """

        score = float(regulation_result.get("score") or 0.0)
        retrieval_factor = min(0.30, max(0.0, score) * 0.5)

        n = len(design_evidence)
        if n >= 3:
            evidence_factor = 0.20
        elif n == 2:
            evidence_factor = 0.15
        elif n == 1:
            evidence_factor = 0.10
        else:
            evidence_factor = 0.0

        base = 0.55
        return round(min(0.92, base + retrieval_factor + evidence_factor), 2)

    # ------------------------------------------------------------------
    # Deterministic fallback prose (no LLM available)
    # ------------------------------------------------------------------
    # The earlier implementation used the raw retrieval snippet as both the
    # finding title and requirement summary. BM25 often glues neighbouring
    # chunks together, so titles ended up looking like
    # "CHAPTER 10 — MEANS OF EGRESS … CHAPTER 10 — MEANS OF EGRESS …"
    # with table-row noise like "NL NL | NL | NL" leaking through. These
    # helpers produce something a human can scan when no LLM is configured.

    _NL_NOISE_RE = re.compile(r"(\bNL\b\s*\|?\s*){2,}", re.IGNORECASE)
    _TABLE_PIPES_RE = re.compile(r"(\s*\|\s*){2,}")
    # Trailing table-row tail: an optional "Section X.Y" reference followed by
    # two-or-more bare numeric tokens (with optional percent signs). This
    # catches the OCR'd table data (e.g. "Steel storage racks Section 15.5.3.1
    # 4 2 3%") that gets concatenated onto the end of a regulation chunk.
    _TABLE_TAIL_RE = re.compile(
        r"\s+(?:Section\s+[\d.]+\s+)?(?:\d+(?:\.\d+)?\s*%?\s+){1,}\d+(?:\.\d+)?\s*%?\s*$"
    )
    _DASH_HEADER_RE = re.compile(r"^[A-Z\d\s\-—–]+:?\s*")
    _SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

    def _clean_snippet(self, raw: str) -> str:
        """Normalize whitespace, drop table-row noise, and dedupe repeats."""

        if not raw:
            return ""
        text = re.sub(r"\s+", " ", str(raw)).strip()
        text = self._NL_NOISE_RE.sub(" ", text)
        text = self._TABLE_PIPES_RE.sub(" ", text)
        # Run the table-tail pattern twice — the first pass strips a trailing
        # numeric run, but a "Section X.Y" reference can be left behind that
        # also wants trimming.
        text = self._TABLE_TAIL_RE.sub("", text).strip()
        text = re.sub(r"\s+(?:Section|§)\s+[\d.]+\s*$", "", text).strip()
        text = re.sub(r"\s+", " ", text).strip()

        # BM25 can stitch the same passage into the snippet twice. Walk
        # sentences and keep only the unseen ones (case-insensitive on the
        # first 60 chars — enough to catch repeats that differ in trailing
        # punctuation).
        seen: set[str] = set()
        kept: list[str] = []
        for sentence in self._SENTENCE_RE.split(text):
            sentence = sentence.strip()
            if not sentence:
                continue
            key = re.sub(r"[^a-z0-9]+", " ", sentence.lower()).strip()[:60]
            if key in seen:
                continue
            seen.add(key)
            kept.append(sentence)
        return " ".join(kept).strip()

    def _fallback_title(
        self, regulation_result: dict[str, Any], discipline: str
    ) -> str:
        """Build a readable title from regulation metadata when no LLM is on.

        Prefers section number + section title (the most stable identifier
        a reviewer can verify in the source PDF) and falls back to a
        shortened cleaned snippet only when neither is present.
        """

        metadata = regulation_result.get("metadata") or {}
        section = (metadata.get("section_number") or "").strip()
        section_title = (metadata.get("section_title") or "").strip()
        doc_title = (regulation_result.get("title") or "").strip()
        discipline_label = discipline.replace("-", " ").title()

        if section and section_title:
            return f"§ {section} — {section_title}"[:200]
        if section:
            base = doc_title or "Code requirement"
            return f"{base} § {section}"[:200]
        if section_title:
            return section_title[:200]

        cleaned = self._clean_snippet(regulation_result.get("snippet", ""))
        # Try the first sentence of the cleaned text as a title — at least
        # it won't be the doubled chunk text the user was seeing.
        first_sentence = next(
            (s for s in self._SENTENCE_RE.split(cleaned) if s.strip()),
            "",
        )
        if first_sentence:
            trimmed = first_sentence[:140].rstrip(" .,;:-—–")
            return trimmed + ("…" if len(first_sentence) > 140 else "")
        return f"{discipline_label} requirement needs review"

    def _fallback_requirement_summary(
        self, regulation_result: dict[str, Any], cleaned_snippet: str
    ) -> str:
        """Summarize the requirement in 1-3 cleaned sentences."""

        if not cleaned_snippet:
            return (
                "The cited regulation excerpt was unavailable or unreadable. "
                "Open the source document at the cited section and confirm the "
                "requirement applies to this submission."
            )
        sentences = [
            s.strip()
            for s in self._SENTENCE_RE.split(cleaned_snippet)
            if s.strip()
        ]
        out: list[str] = []
        running = 0
        for sentence in sentences:
            if running and running + len(sentence) + 1 > 600:
                break
            out.append(sentence)
            running += len(sentence) + 1
            if len(out) >= 3:
                break
        return " ".join(out) or cleaned_snippet[:600]


class IssueVerifier:
    def verify(self, issue: ReviewIssue, evidence_count: int) -> ReviewIssue | None:
        if evidence_count == 0:
            issue.status = IssueStatus.needs_more_info
            issue.severity = IssueSeverity.advisory
            issue.confidence = min(issue.confidence, 0.5)
            issue.reasoning_summary += " Verification found missing design evidence, so the issue is preserved as needs_more_info."
        if not issue.requirement_summary:
            return None
        return issue


# ---------------------------------------------------------------------------
# Self-critique pass (Track T4) — adversarial second-look
# ---------------------------------------------------------------------------
# After every finding is synthesized, run a second LLM call that
# plays "designer's lawyer" — looks for missed exceptions, alternate
# compliance paths, mis-applied clauses, wrong code editions, etc.
# Returns one of:
#   * uphold   — no problem found; finding stands as-is.
#   * qualify  — finding stands but the reviewer should know about
#                a caveat (appended to recommendation as a note).
#   * reject   — there's a credible reason this finding doesn't
#                apply; demote to needs_more_info, cap confidence,
#                cap severity, write the rejection reason into the
#                reasoning summary.
#
# This is the "is the finding actually correct?" filter that
# reviewers wish AI compliance tools had. Cheap (~one extra LLM
# call per finding) and well-bounded.


@dataclass(frozen=True)
class CritiqueResult:
    """Outcome of the self-critique pass."""

    verdict: str  # "uphold" | "qualify" | "reject"
    reason: str
    qualification: str | None  # qualifying note when verdict == qualify


class IssueCritic:
    """Run a devil's-advocate pass over a synthesized finding.

    Off-switchable via ``settings.critique_enabled``. Falls through
    to "uphold" silently on any LLM error (we don't want a flaky
    critique to mask real findings).
    """

    def __init__(self, llm: LLMProvider | None = None) -> None:
        self.llm = llm or get_llm_provider()

    def critique(
        self,
        issue: ReviewIssue,
        regulation_snippets: list[str],
        design_snippets: list[str],
        par_facts: dict[str, Any] | None = None,
    ) -> CritiqueResult:
        from app.core.config import settings as _settings

        if not getattr(_settings, "critique_enabled", True):
            return CritiqueResult(verdict="uphold", reason="", qualification=None)
        if not self.llm.is_enabled:
            return CritiqueResult(verdict="uphold", reason="", qualification=None)

        system = (
            "You are an experienced design professional reviewing a code "
            "compliance finding that an AI reviewer just wrote about your "
            "project. Your job is to FIND WHAT'S WRONG with it, NOT to "
            "agree with it. Look for:\n"
            "  - missed exceptions in the cited clause or its parent section\n"
            "  - alternative compliance paths the AI didn't consider\n"
            "  - the cited clause being from the wrong code edition or "
            "    inapplicable to this occupancy / construction type\n"
            "  - the finding misreading what the design actually shows\n"
            "  - ambiguous prose that hides an actual gap\n\n"
            "If the finding stands up, return verdict='uphold'. If there's "
            "a real concern but the finding is still substantively right, "
            "return verdict='qualify' with a one-sentence note explaining "
            "the caveat. If the finding shouldn't have been written at all "
            "(missed exception, wrong code, design actually complies), "
            "return verdict='reject' with the reason. Be conservative — "
            "only reject when you have a CONCRETE reason. Generic 'this "
            "might not apply' isn't enough."
        )

        regulation_block = "\n\n".join(s for s in regulation_snippets if s) or "(no regulation snippets)"
        design_block = "\n\n".join(s for s in design_snippets if s) or "(no design snippets)"
        par_block = (
            "\n".join(f"  {k}: {v}" for k, v in (par_facts or {}).items())
            or "  (no PAR facts)"
        )

        user = (
            "FINDING TO CRITIQUE:\n"
            f"  Title: {issue.title}\n"
            f"  Discipline: {issue.discipline}\n"
            f"  Severity: {issue.severity.value}\n"
            f"  Status: {issue.status.value}\n"
            f"  Applies because: {issue.applies_because}\n"
            f"  Requirement summary: {issue.requirement_summary}\n"
            f"  Gap analysis: {issue.gap_analysis}\n"
            f"  Recommendation: {issue.recommendation}\n\n"
            f"PROJECT FACTS (PAR):\n{par_block}\n\n"
            f"REGULATION SNIPPETS THE AI CITED:\n{regulation_block}\n\n"
            f"DESIGN/CONTEXT SNIPPETS THE AI USED:\n{design_block}\n\n"
            "Return strict JSON:\n"
            "{\n"
            '  "verdict": "uphold" | "qualify" | "reject",\n'
            '  "reason": "<short explanation; required for qualify and reject>",\n'
            '  "qualification": "<one-sentence note to append to the '
            'recommendation; required for qualify, null otherwise>"\n'
            "}"
        )

        try:
            payload = self.llm.complete_json(
                system=system, user=user, temperature=0.1
            )
        except Exception:
            logger.exception("Critique pass failed for issue %s", issue.issue_code)
            return CritiqueResult(verdict="uphold", reason="", qualification=None)

        verdict_raw = str(payload.get("verdict") or "").strip().lower()
        if verdict_raw not in {"uphold", "qualify", "reject"}:
            return CritiqueResult(verdict="uphold", reason="", qualification=None)
        reason = str(payload.get("reason") or "").strip()[:1500]
        qual_raw = payload.get("qualification")
        qualification = (
            str(qual_raw).strip()[:1500] if qual_raw and str(qual_raw).strip() else None
        )

        # Defensive parsing: a model that returns "qualify" but no
        # qualification text gets downgraded to "uphold" — qualify is
        # only meaningful when there's an actual caveat to surface.
        if verdict_raw == "qualify" and not qualification:
            return CritiqueResult(
                verdict="uphold", reason=reason, qualification=None
            )
        # Same defensive rule for "reject" without a reason — without
        # a reason there's nothing to log, and silently demoting a
        # finding without a logged reason erodes trust.
        if verdict_raw == "reject" and not reason:
            return CritiqueResult(verdict="uphold", reason="", qualification=None)

        return CritiqueResult(
            verdict=verdict_raw, reason=reason, qualification=qualification
        )

    def apply(self, issue: ReviewIssue, result: CritiqueResult) -> None:
        """Mutate the finding in place based on the critique outcome.

        Always appends a one-line audit trail to ``reasoning_summary``
        — even on uphold — so reviewers can see the critique pass
        actually ran.
        """
        if result.verdict == "uphold":
            issue.reasoning_summary = (
                (issue.reasoning_summary or "").rstrip()
                + " Self-critique pass found no issue with this finding."
            )[:2500]
            return
        if result.verdict == "qualify" and result.qualification:
            # Append to the recommendation so the reviewer sees the
            # caveat where it matters most. Also tag the reasoning.
            issue.recommendation = (
                (issue.recommendation or "").rstrip()
                + "\n\nCaveat (from self-critique): "
                + result.qualification
            )[:2500]
            issue.reasoning_summary = (
                (issue.reasoning_summary or "").rstrip()
                + f" Self-critique qualified this finding: {result.qualification}"
            )[:2500]
            return
        if result.verdict == "reject":
            # Drop the finding entirely. The previous behavior was to
            # demote it (status→needs_more_info, severity→advisory,
            # confidence cap, "potentially incorrect" note) — but in
            # practice this cluttered the reviewer's screen with
            # findings the platform itself didn't believe (out-of-scope
            # commentary, definitions mistaken for requirements,
            # speculation on missing data). On the latest Mukaab run,
            # 5 of 11 shipped findings were reject-verdict findings the
            # critic correctly identified as low-quality. A reject
            # verdict means "the platform's adversarial second look
            # decided this isn't a real finding" — ship it as nothing.
            #
            # Signal back to the caller so the engine can skip
            # persistence rather than committing the row first and
            # trying to delete it.
            setattr(issue, "_critic_rejected", True)
            setattr(issue, "_critic_reject_reason", result.reason or "")
            return


class ReviewEngine:
    def __init__(self, retriever: HybridRetriever) -> None:
        # Premium / analysis tier — used for the platform's user-facing
        # KB Copilot + chat (not directly invoked here, but the
        # provider label gets logged in the trace).
        self.llm = get_llm_provider()
        # Synthesis tier — Sonnet by default. Used for the high-volume
        # finding generation + critique loop. Switching from Opus to
        # Sonnet here is the single biggest review-speed win on small
        # submissions: 30+ Opus calls × 10 sec each → 30+ Sonnet calls
        # × 4 sec each. Same finding quality on this task.
        from app.services.llm import get_synthesis_llm_provider
        synthesis_llm = get_synthesis_llm_provider()
        self.classifier = DocumentClassifier()
        self.planner = ApplicabilityPlanner()
        self.retriever = retriever
        self.design_evidence = DesignEvidenceRetriever(retriever)
        self.synthesizer = IssueSynthesizer(synthesis_llm)
        self.verifier = IssueVerifier()
        self.applicability_verifier = ApplicabilityVerifier()
        # T3: checks that falsifiable tokens in synthesizer output (e.g.
        # "2-hour", "Section 1020.1", "Group H") actually appear in the
        # cited regulation passage and/or the paired design evidence.
        self.grounding_verifier = CitationGroundingVerifier()
        # T4: adversarial second-look on every finding before persistence.
        # Plays designer's lawyer to catch missed exceptions, alternate
        # compliance paths, mis-applied clauses. Demotes findings it can
        # credibly reject; appends a caveat to ones it qualifies. Uses
        # the synthesis tier — same model as synthesis, since critique
        # is a similar "evaluate this against supplied text" task.
        self.critic = IssueCritic(synthesis_llm)

    def run(
        self,
        db: Session,
        review_run: ReviewRun,
        task: Any | None = None,
    ) -> ReviewRun:
        submission = review_run.submission
        trace = WorkflowTrace()
        review_run.status = ProcessingStatus.running
        review_run.stage = "classification"
        review_run.progress = 10
        submission.status = SubmissionStatus.in_review
        db.commit()

        classification = self.classifier.classify(submission)
        submission.inferred_disciplines = classification["disciplines"]
        trace.classification = classification

        # Phase 1 — sheet inventory. Vision-LLM classifies every page
        # in the submission so the planner can scope retrieval to
        # disciplines actually present, instead of fanning out to all
        # 25 topics regardless of what was uploaded. Cached on the
        # submission's fact_model so it only runs once per submission.
        try:
            from app.services.submission_inventory import build_or_load_inventory
            inventory = build_or_load_inventory(db, submission)
            trace.classification = {
                **trace.classification,
                "sheet_inventory_pages": inventory.get("page_count", 0),
                "disciplines_present": inventory.get("disciplines_present", []),
                "review_scope": inventory.get("review_scope", {}),
            }
        except Exception:
            logger.exception(
                "Sheet inventory build failed; falling back to "
                "filename-based discipline classification"
            )

        # Phase 2 — document-level reading pass (project observations).
        # The senior-reviewer's first move: read each fact-bearing
        # narrative end-to-end and build a top-down project understanding.
        # This is what catches project-specific findings the static
        # 28-topic taxonomy can't see — e.g. "catwalk removal affects
        # fire escape route" — because those depend on connecting an
        # engineering decision (in the narrative) to a code requirement
        # (in the taxonomy). Without this pass, the synthesis layer
        # only sees ~500-char retrieval snippets and can't make the
        # connection. Injected into every synthesis prompt as
        # PROJECT CONTEXT below.
        #
        # This loop can take several minutes (12 docs × ~45s per Sonnet
        # call). We pass a heartbeat callback so the run row's progress
        # and stage are updated as each doc is processed, otherwise
        # the UI sits frozen at "Classifying 10%" for the entire pass.
        # Progress is mapped into the 10–22% band, leaving the 22–25%
        # gap for the applicability phase below.
        review_run.stage = "classification:reading_project_docs"
        db.commit()

        def _on_observer_progress(done: int, total: int, message: str) -> None:
            # Linear interpolation across the 10–22 band. Guards against
            # division-by-zero when total==0 (no fact-bearing docs).
            if total <= 0:
                pct = 22
            else:
                pct = 10 + int(round((done / total) * 12))
                pct = max(10, min(22, pct))
            review_run.progress = pct
            review_run.stage = "classification:reading_project_docs"
            review_run.summary = message
            db.commit()

        project_observations = None
        try:
            from app.services.project_observer import (
                build_or_load_project_observations,
            )
            project_observations = build_or_load_project_observations(
                db, submission, on_progress=_on_observer_progress,
            )
            if project_observations.per_doc:
                trace.classification = {
                    **trace.classification,
                    "project_observations_docs_read": len(project_observations.per_doc),
                    "project_observations_facts": list(
                        project_observations.project_facts.keys()
                    ),
                    "project_observations_cross_refs": len(
                        project_observations.cross_references
                    ),
                }
        except Exception:
            logger.exception(
                "Project-observer pass failed; review will run without "
                "PROJECT CONTEXT injection (less project-specific "
                "findings, but doesn't block the pipeline)"
            )

        review_run.stage = "applicability"
        review_run.progress = 25
        # ensure_par_for_review_run silently runs context_extractor when
        # the PAR is missing or empty. This is the platform's main
        # defense against the "user skipped the PAR wizard → 3-finding
        # review" failure pattern. If extraction works, retrieval gets
        # a real fact-grounded query layer; if it fails, we fall through
        # to the topic-driven planner alone, which still works.
        par = ensure_par_for_review_run(db, review_run.submission_id)
        plan = self.planner.plan(submission, par)
        trace.applicability = plan
        # Surface whether auto-extraction supplied the facts so the
        # agent timeline can render a "PAR auto-extracted" pill.
        trace.applicability = {
            **trace.applicability,
            "par_was_auto_extracted": bool(par and par.submission_id == submission.id),
        }
        db.commit()

        review_run.stage = "retrieval"
        review_run.progress = 45
        kb_results: list[dict[str, Any]] = []
        for query in plan["queries"]:
            hits = self.retriever.search_kb(
                db,
                RetrievalQuery(
                    query=query,
                    folder_ids=review_run.selected_kb_folder_ids,
                    discipline_tags=plan["disciplines"],
                    limit=ApplicabilityPlanner.PER_QUERY_LIMIT,
                ),
            )
            kb_results.extend(hit.model_dump() for hit in hits)
        # Dedupe by source_id (each clause counted once even if hit by
        # multiple topic queries) then take the top-N by retrieval score.
        # The cap protects synthesis cost — every surviving clause turns
        # into at minimum one applicability check + one synthesis call,
        # so without a cap a 25-query topic plan could detonate cost.
        deduped = {item["source_id"]: item for item in kb_results}
        kb_results = sorted(
            deduped.values(),
            key=lambda item: item["score"],
            reverse=True,
        )[: ApplicabilityPlanner.TOTAL_CANDIDATE_LIMIT]
        trace.retrieval = {
            "kb_result_count": len(kb_results),
            "queries": plan["queries"],
            "raw_hits_before_dedupe": len(deduped),
            "per_query_limit": ApplicabilityPlanner.PER_QUERY_LIMIT,
            "total_candidate_limit": ApplicabilityPlanner.TOTAL_CANDIDATE_LIMIT,
        }
        db.commit()

        # ------------------------------------------------------------------
        # Applicability verification (Track T2)
        # ------------------------------------------------------------------
        # Drop retrieved requirements whose predicate proves them inapplicable
        # to the submission's PAR. Unknown-applicability items stay in the
        # pool but get tagged so downstream synthesis can cap confidence.
        # ``par`` was already loaded up in the applicability stage above.
        verified = self.applicability_verifier.verify(db, kb_results, par)
        kb_results = verified.kept
        trace.applicability = {
            **trace.applicability,
            "verification": {
                "kept": verified.stats.kept,
                "dropped": verified.stats.dropped,
                "applies": verified.stats.applies,
                "unknown": verified.stats.unknown,
                "dropped_requirements": [
                    {
                        "source_id": r["source_id"],
                        "title": r.get("title"),
                        "section_number": (r.get("metadata") or {}).get("section_number"),
                        "reason": (r.get("metadata") or {}).get("applicability", {}).get("reason"),
                    }
                    for r in verified.dropped
                ],
            },
        }
        db.commit()

        review_run.stage = "synthesis"
        review_run.progress = 70
        issue_index = 1
        # Per-review vision budget — synthesis decrements this every
        # time the model calls view_design_sheet, so a runaway loop on
        # one finding can't drain the whole review's vision allowance.
        from app.core.config import settings as _settings
        from app.services.topic_clusterer import cluster_clauses
        review_vision_budget = (
            _settings.vision_synthesis_max_pages_per_review
            if _settings.vision_synthesis_enabled
            else 0
        )

        # Group surviving clauses into compliance topics. A real plan
        # reviewer thinks topic-by-topic ("egress story", "fire-rating
        # story") not clause-by-clause; clustering matches that and
        # collapses the noisy 1:1 finding count into a coherent set.
        clusters = cluster_clauses(kb_results, review_disciplines=plan["disciplines"])
        trace.retrieval = {
            **trace.retrieval,
            "clusters": [
                {"topic_id": c.topic_id, "label": c.label, "clause_count": len(c.clauses)}
                for c in clusters
            ],
        }

        # Vision telemetry — counts how many findings actually invoked
        # view_design_sheet vs went text-only. Surfaced in trace so we
        # can assert "the model did look at the drawings" instead of
        # taking it on faith. Without this, vision-grounded synthesis
        # is invisible to the reviewer and silently broken if it
        # regresses.
        vision_stats = {
            "findings_total": 0,
            "findings_with_vision": 0,
            "pages_rendered_total": 0,
            "vision_synthesis_enabled": bool(_settings.vision_synthesis_enabled),
            "review_budget_initial": review_vision_budget,
            "review_budget_remaining": review_vision_budget,
            "per_finding_pages": [],  # [{issue_code, pages}]
            # lookup_code_section telemetry — how many times the agent
            # asked the KB for a verbatim clause, and how many of those
            # came back found vs. section_not_found. Tracks whether the
            # tool is actually preventing hallucinated sections.
            "section_lookups_total": 0,
            "section_lookups_found": 0,
            "section_lookups_missing": 0,
            "findings_with_lookups": 0,
        }

        # Track clusters we deferred because the design has no evidence
        # for them. Used at the end to emit ONE consolidated "submission
        # appears incomplete" finding instead of N redundant
        # "needs_more_info, submit X" findings — which is what was
        # making the New Murabba review look unsellable (19 findings,
        # 17 of them all just saying "submit life-safety package").
        deferred_topics: list[dict[str, Any]] = []

        # ------------------------------------------------------------------
        # Phase A — pre-process clusters into "work items" sequentially.
        # Pooling design evidence + scope filtering touches the SQLAlchemy
        # session, so it has to be sequential. The expensive part
        # (synthesis LLM calls) goes parallel in Phase B.
        # ------------------------------------------------------------------
        from app.services.topic_clusterer import OTHER_TOPIC_ID

        work_items: list[dict[str, Any]] = []
        in_scope_set = set(plan.get("disciplines") or [])

        for cluster in clusters:
            # Pool design evidence across every clause in the cluster
            # and dedupe — same source_id+page only contributes once.
            pooled_evidence: list[dict[str, Any]] = []
            seen_evidence: set[tuple[Any, Any]] = set()
            for clause in cluster.clauses:
                ev_list = self.design_evidence.evidence_for_requirement(
                    db, submission, clause["snippet"]
                )
                for ev in ev_list:
                    key = (
                        ev.get("source_id"),
                        (ev.get("metadata") or {}).get("page_number"),
                    )
                    if key in seen_evidence:
                        continue
                    seen_evidence.add(key)
                    pooled_evidence.append(ev)
            pooled_evidence = pooled_evidence[:5]

            discipline = self._discipline_for_result(
                cluster.clauses[0], plan["disciplines"]
            )

            # If the design package has zero evidence, defer.
            if not pooled_evidence:
                deferred_topics.append({
                    "label": cluster.label,
                    "topic_id": cluster.topic_id,
                    "discipline": discipline,
                    "clause_count": len(cluster.clauses),
                    "primary_clause_title": (
                        str(cluster.clauses[0].get("title") or "")
                        if cluster.clauses else ""
                    ),
                })
                continue

            # NEW: out-of-scope OTHER-bucket guard. When a clause falls
            # to OTHER (didn't match any topic seed), the cluster's
            # discipline check from the topic taxonomy doesn't apply.
            # On a structural-only review, an egress clause retrieved
            # by a "construction type" query slips through and ships as
            # a full architectural finding. Defer it instead — the
            # consolidator gets to mention it in the submission-
            # completeness summary, and the reviewer doesn't see an
            # out-of-discipline card.
            if cluster.topic_id == OTHER_TOPIC_ID and in_scope_set:
                clause_tags: set[str] = set()
                for clause in cluster.clauses:
                    meta = clause.get("metadata") or {}
                    for tag in (meta.get("discipline_tags") or []):
                        if isinstance(tag, str):
                            clause_tags.add(tag)
                if clause_tags and not (clause_tags & in_scope_set):
                    deferred_topics.append({
                        "label": cluster.label,
                        "topic_id": cluster.topic_id,
                        "discipline": discipline,
                        "clause_count": len(cluster.clauses),
                        "primary_clause_title": (
                            str(cluster.clauses[0].get("title") or "")
                            if cluster.clauses else ""
                        ),
                        "out_of_scope_reason": (
                            f"clause discipline_tags={sorted(clause_tags)} "
                            f"don't overlap review scope={sorted(in_scope_set)}"
                        ),
                    })
                    continue

            work_items.append({
                "cluster": cluster,
                "pooled_evidence": pooled_evidence,
                "discipline": discipline,
            })

        # ------------------------------------------------------------------
        # Phase B — parallel synthesis. Each work item runs in its own
        # thread, calling self.synthesizer.synthesize_topic. The LLM
        # calls are HTTP-bound so the GIL doesn't hurt; we get near-
        # linear speedup until we hit Anthropic's per-org rate limit.
        # ------------------------------------------------------------------
        # Force-load any SQLAlchemy lazy attrs the synthesizer touches
        # in vision tool calls — accessing them from worker threads
        # would race on the session.
        try:
            list(submission.files or [])
        except Exception:
            pass

        from concurrent.futures import ThreadPoolExecutor

        # Concurrency=4 keeps us well under typical Anthropic Tier
        # limits (most orgs have 50+ RPM headroom). Lower if you
        # see rate-limit errors during synthesis.
        SYNTHESIS_PARALLELISM = 4

        # Per-finding vision page cap stays the same; review-wide
        # budget is enforced post-hoc in Phase C since we can't safely
        # decrement a shared counter across threads without a lock.
        per_item_vision_budget = (
            _settings.vision_synthesis_max_pages_per_finding
            if _settings.vision_synthesis_enabled
            else 0
        )

        # Pre-render the project context once (same for every finding)
        # so the parallel synthesis workers don't each rebuild it.
        project_context_text = ""
        if project_observations is not None and project_observations.per_doc:
            try:
                from app.services.project_observer import (
                    render_project_context_for_prompt,
                )
                project_context_text = render_project_context_for_prompt(
                    project_observations
                )
            except Exception:
                logger.exception("Failed to render project context for prompts")

        def _synthesize_work_item(work: dict[str, Any]) -> Any:
            """Worker that produces the issue for one cluster. Runs in
            a thread, so DON'T touch the SQLAlchemy session here."""
            try:
                # issue_index gets assigned post-hoc in Phase C — pass
                # 0 here as a placeholder.
                return self.synthesizer.synthesize_topic(
                    work["cluster"],
                    work["pooled_evidence"],
                    work["discipline"],
                    0,
                    submission=submission,
                    review_run_vision_budget=per_item_vision_budget,
                    project_context=project_context_text,
                )
            except Exception:
                logger.exception(
                    "Parallel synthesis failed for cluster %r",
                    getattr(work["cluster"], "label", "(unknown)"),
                )
                return None

        if work_items:
            with ThreadPoolExecutor(max_workers=SYNTHESIS_PARALLELISM) as ex:
                synthesized_issues = list(ex.map(_synthesize_work_item, work_items))
        else:
            synthesized_issues = []

        # ------------------------------------------------------------------
        # Quality gate — three filter passes BEFORE persistence:
        #   (a) drop admin / contract-admin findings (page-count
        #       discrepancies, EOR designation, meeting minutes,
        #       interface scope).
        #   (b) drop findings that aren't grounded in any project
        #       element (generic kitchen-hood / workshop boilerplate).
        #   (c) deduplicate near-identical titles within the same
        #       discipline (CIQ-0005 ≈ CIQ-0006 collapses to one).
        # The persistence loop below treats ``None`` slots as
        # "no synthesis content" and rolls them into deferred_topics.
        # We DON'T want filter-rejected findings to resurface in the
        # consolidated submission-completeness rollup, so we track
        # filtered indices separately and skip the deferred-topics
        # append for those.
        # ------------------------------------------------------------------
        filtered_indices: set[int] = set()
        for i, issue in enumerate(synthesized_issues):
            if issue is None:
                continue
            if _looks_like_admin_finding(issue):
                logger.info(
                    "Dropping admin/contract finding (discipline=%r, title=%r)",
                    getattr(issue, "discipline", ""),
                    getattr(issue, "title", "")[:80],
                )
                synthesized_issues[i] = None
                filtered_indices.add(i)
                continue
            if _self_admits_non_finding(issue):
                logger.info(
                    "Dropping self-admitted non-finding (title=%r) — "
                    "agent's own prose disclaims the code basis",
                    getattr(issue, "title", "")[:80],
                )
                synthesized_issues[i] = None
                filtered_indices.add(i)
                continue
            if not _is_grounded_in_project(issue):
                logger.info(
                    "Dropping ungrounded finding — no concrete project "
                    "element (filename / sheet code / page reference) "
                    "in applies_because (title=%r)",
                    getattr(issue, "title", "")[:80],
                )
                synthesized_issues[i] = None
                filtered_indices.add(i)
                continue

        before_dedupe = sum(1 for x in synthesized_issues if x is not None)
        synthesized_issues = _dedupe_by_title(synthesized_issues)
        after_dedupe = sum(1 for x in synthesized_issues if x is not None)
        if before_dedupe != after_dedupe:
            logger.info(
                "Title-similarity dedupe collapsed %d findings to %d",
                before_dedupe, after_dedupe,
            )
        # Slots that were dedupe-killed (None now, but had content
        # before) were duplicates — also flag them as filtered so
        # they don't roll up into deferred_topics.
        for i, issue in enumerate(synthesized_issues):
            if issue is None and i not in filtered_indices and (
                # Cheap re-check: was there content before dedupe?
                # We can't know without re-running; use the simple
                # signal that work_items[i] existed.
                i < len(work_items)
            ):
                # Conservative — only treat as filtered when dedupe
                # ran. before/after diff confirms whether dedupe
                # actually killed anything.
                if before_dedupe != after_dedupe:
                    filtered_indices.add(i)

        # ------------------------------------------------------------------
        # Phase C — process synthesis results sequentially. DB writes,
        # heartbeats, verifier/grounding/critique pipeline, persistence.
        # Issue codes are assigned in cluster order so reviewers see
        # CIQ-0001, CIQ-0002, ... regardless of completion timing.
        # ------------------------------------------------------------------
        for slot_idx, (work, issue) in enumerate(zip(work_items, synthesized_issues)):
            cluster = work["cluster"]
            pooled_evidence = work["pooled_evidence"]
            discipline = work["discipline"]

            # synthesize_topic returns None when the model declared
            # applicable=false on the cluster (no concrete design
            # content to evaluate against). Treat that the same way we
            # treat empty pooled_evidence — defer to the consolidated
            # submission-completeness summary finding so the topic
            # still surfaces, just not as a vague "needs_more_info"
            # card. Without this guard the next line (verifier.verify)
            # would crash with "'NoneType' has no attribute
            # 'requirement_summary'".
            #
            # IMPORTANT — distinguish two None cases:
            #   * Synthesizer returned None (genuinely no evidence) →
            #     legitimately deferred, can roll up into the
            #     submission-completeness summary.
            #   * Quality gate filtered the finding out (admin /
            #     ungrounded / dedupe-duplicate) → must NOT resurface
            #     in the rollup, the user explicitly rejected those.
            if issue is None:
                if slot_idx in filtered_indices:
                    continue
                deferred_topics.append({
                    "label": cluster.label,
                    "topic_id": cluster.topic_id,
                    "discipline": discipline,
                    "clause_count": len(cluster.clauses),
                    "primary_clause_title": (
                        str(cluster.clauses[0].get("title") or "")
                        if cluster.clauses else ""
                    ),
                })
                continue

            # Assign the issue code in cluster order so the reviewer
            # sees stable CIQ-0001, CIQ-0002, ... regardless of which
            # parallel worker finished first.
            issue.issue_code = f"CIQ-{issue_index:04d}"

            # Heartbeat the worker task so the zombie watchdog doesn't
            # falsely reclaim this review during a long synthesis loop.
            # Also bump ``review_run.progress`` linearly across the
            # 70–90 band so the UI shows forward motion as findings
            # land, instead of sitting frozen at 70% for the whole
            # synthesis pass.
            if task is not None:
                try:
                    from datetime import datetime, timezone
                    task.updated_at = datetime.now(timezone.utc)
                    total_findings_planned = max(
                        1, len([w for w in work_items])
                    )
                    pct_band_lo, pct_band_hi = 70, 90
                    pct = pct_band_lo + int(round(
                        (issue_index / total_findings_planned)
                        * (pct_band_hi - pct_band_lo)
                    ))
                    review_run.progress = max(
                        review_run.progress or 0,
                        min(pct_band_hi, pct),
                    )
                    review_run.summary = (
                        f"Drafting finding {issue_index}/"
                        f"{total_findings_planned}: "
                        f"{cluster.label}"[:240]
                    )
                    db.commit()
                except Exception:
                    db.rollback()

            # Read viewed sheets from the issue's per-call attribute,
            # not from synthesizer instance state — under parallel
            # synthesis self.synthesizer.last_viewed_sheets is racy.
            viewed_now = list(getattr(issue, "_viewed_sheets", []))
            pages_rendered_this_finding = sum(
                1 for vs in viewed_now if getattr(vs, "rendered", False)
            )
            review_vision_budget = max(
                0, review_vision_budget - pages_rendered_this_finding
            )

            # Vision telemetry — record per-finding so we can audit
            # which findings actually looked at the drawings.
            vision_stats["findings_total"] += 1
            if pages_rendered_this_finding > 0:
                vision_stats["findings_with_vision"] += 1
            vision_stats["pages_rendered_total"] += pages_rendered_this_finding
            vision_stats["review_budget_remaining"] = review_vision_budget
            vision_stats["per_finding_pages"].append({
                "issue_code": getattr(issue, "issue_code", None),
                "pages": pages_rendered_this_finding,
            })

            # Lookup-tool telemetry — count successful fetches and
            # section_not_found responses so a regression in the tool
            # (or in the KB ingestion that backs it) shows up in the
            # trace immediately.
            lookups_now = list(getattr(issue, "_section_lookups", []) or [])
            if lookups_now:
                vision_stats["findings_with_lookups"] += 1
            for lk in lookups_now:
                vision_stats["section_lookups_total"] += 1
                if lk.get("found"):
                    vision_stats["section_lookups_found"] += 1
                else:
                    vision_stats["section_lookups_missing"] += 1

            verified = self.verifier.verify(issue, len(pooled_evidence))
            if verified is None:
                continue
            verified.review_run_id = review_run.id
            verified.submission_id = review_run.submission_id

            # Applicability provenance — derived from the union of the
            # cluster's clause metadata. If any clause inside the
            # cluster was tagged "unknown_par_field" we cap the whole
            # finding (the topic is uncertain because at least one of
            # its constituent clauses needs more PAR info).
            par_snapshot: dict[str, Any] | None = None
            unknown_fields: list[str] = []
            for clause in cluster.clauses:
                meta = clause.get("metadata") or {}
                if not par_snapshot and meta.get("applicability_snapshot"):
                    par_snapshot = meta["applicability_snapshot"]
                ap = meta.get("applicability") or {}
                if ap.get("status") == "unknown_par_field":
                    for f in ap.get("unknown_fields") or []:
                        if f and f not in unknown_fields:
                            unknown_fields.append(f)
            if par_snapshot:
                verified.applicability_snapshot = par_snapshot
            if unknown_fields:
                verified.confidence = min(verified.confidence, 0.55)
                if verified.status == IssueStatus.open:
                    verified.status = IssueStatus.needs_more_info
                verified.reasoning_summary = (
                    (verified.reasoning_summary or "").rstrip()
                    + " Applicability uncertain: missing PAR fields "
                    + ", ".join(unknown_fields)
                    + "."
                )[:2500]

            # T3: citation grounding — pool every clause's snippet so
            # claims like "Section 1020.1 requires 1-hour" are
            # checked against the union of cited regulation text.
            grounding_result = self.grounding_verifier.verify_issue(
                verified,
                regulation_snippet="\n\n".join(
                    str(c.get("snippet") or "") for c in cluster.clauses
                ),
                design_snippets=[ev.get("snippet", "") for ev in pooled_evidence],
            )

            # Drop findings where the majority of specifics were
            # fabricated. Better to ship 5 trustworthy findings than
            # 19 with hallucinated section numbers and confidence
            # capped at 25%. The grounding verifier's
            # severely_ungrounded flag is set when <35% of claims
            # could be matched to the citation corpus.
            if getattr(grounding_result, "severely_ungrounded", False):
                logger.warning(
                    "Dropping severely-ungrounded finding %r — only %d of "
                    "%d claims grounded. Rather than ship a finding with "
                    "fabricated specifics at low confidence, suppress it.",
                    getattr(verified, "title", "(untitled)"),
                    sum(1 for c in grounding_result.claims if c.grounded),
                    len(grounding_result.claims),
                )
                continue

            # T4: self-critique. Adversarial second-look that demotes
            # findings the critic can credibly reject (missed
            # exceptions, alternate compliance, wrong code edition,
            # design actually complies). Cheap (one extra LLM call)
            # and highly conservative — only acts on verdicts with
            # concrete reasons.
            #
            # Skip critique when the finding already passed grounding
            # AND has high confidence (≥0.8). Those findings are
            # already well-supported by the cited text and the
            # critique pass rarely changes their verdict — saves an
            # LLM round-trip per high-quality finding (10-15 sec each)
            # without measurably affecting reviewer-trusted output.
            verifier_passed = bool(getattr(verified, "verifier_passed", False))
            high_confidence = float(getattr(verified, "confidence", 0.0)) >= 0.8
            if verifier_passed and high_confidence:
                logger.info(
                    "Skipping critique on already-clean finding %r "
                    "(verifier_passed=True, conf=%.2f)",
                    getattr(verified, "title", "(untitled)"),
                    float(getattr(verified, "confidence", 0.0)),
                )
            else:
                critique_result = self.critic.critique(
                    verified,
                    regulation_snippets=[
                        str(c.get("snippet") or "") for c in cluster.clauses
                    ],
                    design_snippets=[ev.get("snippet", "") for ev in pooled_evidence],
                    par_facts=plan.get("par_facts"),
                )
                self.critic.apply(verified, critique_result)

            # Honor the critic's drop signal — when the adversarial
            # second look returns verdict="reject", IssueCritic.apply
            # tags the issue with _critic_rejected=True instead of
            # mutating it. Skip persistence; the topic is silently
            # dropped from the review. (We log it so trace analysis
            # can count drops by reason.)
            if getattr(verified, "_critic_rejected", False):
                logger.info(
                    "Self-critique dropped finding %r: %s",
                    getattr(verified, "title", "(untitled)"),
                    getattr(verified, "_critic_reject_reason", ""),
                )
                continue

            # Heuristic backstop — sometimes the synthesizer itself
            # signals "this isn't a real finding" in its gap_analysis
            # / recommendation prose ("No action required", "Route to
            # the Electrical reviewer", "is a definition, not a
            # requirement", etc.) but the critic's verdict was
            # "uphold" so the drop signal didn't fire. Catch these
            # before they ship as low-confidence noise findings.
            if _looks_like_self_signaled_non_finding(verified):
                logger.info(
                    "Dropping finding the synthesizer self-signaled as "
                    "non-actionable: %r",
                    getattr(verified, "title", "(untitled)"),
                )
                continue

            db.add(verified)
            db.flush()

            # One regulation-evidence row per clause in the cluster.
            # That's the audit trail showing "this finding cites these
            # five clauses on this topic" — exactly what a reviewer
            # needs to verify the AI's reasoning.
            for clause in cluster.clauses:
                clause_meta = clause.get("metadata") or {}
                db.add(
                    IssueEvidence(
                        issue_id=verified.id,
                        evidence_type="regulation",
                        source_id=clause_meta.get("document_id"),
                        source_title=clause.get("title") or "(untitled)",
                        page_number=clause_meta.get("page_number"),
                        section_number=clause_meta.get("section_number"),
                        chunk_id=clause_meta.get("chunk_id"),
                        snippet=clause.get("snippet") or "",
                    )
                )

            for ev in pooled_evidence[:3]:
                db.add(
                    IssueEvidence(
                        issue_id=verified.id,
                        evidence_type="design",
                        source_id=ev["source_id"],
                        source_title=ev["title"],
                        page_number=ev["metadata"].get("page_number"),
                        section_number=None,
                        chunk_id=None,
                        snippet=ev["snippet"] or "Relevant file identified; extractable text was limited.",
                        coordinates=None,
                    )
                )
            # Local alias so the rest of the loop (vision evidence,
            # annotation, bookkeeping) keeps using `evidence` as before.
            evidence = pooled_evidence
            # Vision-grounded evidence — every page the model rendered
            # via view_design_sheet becomes its own audit row so the
            # reviewer can see exactly which sheets the AI inspected
            # before flagging this finding (and why).
            for vs in viewed_now:
                if not getattr(vs, "rendered", False):
                    continue
                db.add(
                    IssueEvidence(
                        issue_id=verified.id,
                        evidence_type="design_visual",
                        source_id=vs.file_id,
                        source_title=vs.filename,
                        page_number=vs.page_number,
                        section_number=None,
                        chunk_id=None,
                        snippet=(
                            f"AI visually inspected this page before writing the finding. "
                            f"Reason: {vs.reason}"
                        )[:1500] if vs.reason else (
                            "AI visually inspected this page before writing the finding."
                        ),
                        coordinates=None,
                    )
                )

            # Section-lookup audit trail. Each lookup_code_section call
            # the agent made gets its own evidence row so the reviewer
            # can see "the AI verified this section actually exists in
            # SBC 801" or "the AI tried to cite §X.Y but it wasn't in
            # the loaded code, so it didn't ship that citation". This
            # is the receipt the agent was actually grounding its work.
            section_lookups_now = list(getattr(issue, "_section_lookups", []) or [])
            for lk in section_lookups_now:
                code_label = str(lk.get("code") or "").strip() or "(unknown code)"
                section_label = str(lk.get("section") or "").strip()
                source_title = str(lk.get("source_title") or "").strip() or code_label
                if lk.get("found"):
                    snippet = (
                        f"AI fetched verbatim §{section_label} from {source_title} "
                        "via lookup_code_section before citing it."
                    )
                else:
                    snippet = (
                        f"AI attempted to cite §{section_label} in {code_label}, but "
                        "the section is not present in the loaded KB. The agent was "
                        "instructed not to ship that citation."
                    )
                db.add(
                    IssueEvidence(
                        issue_id=verified.id,
                        evidence_type="tool_lookup",
                        source_id=None,
                        source_title=source_title[:500],
                        page_number=lk.get("page"),
                        section_number=section_label or None,
                        chunk_id=None,
                        snippet=snippet[:1500],
                        coordinates=None,
                    )
                )
            if not evidence:
                db.add(
                    IssueEvidence(
                        issue_id=verified.id,
                        evidence_type="design",
                        source_id=None,
                        source_title="Uploaded design/context package",
                        page_number=None,
                        section_number=None,
                        chunk_id=None,
                        snippet="No direct design or context evidence was found for this requirement. The issue is therefore marked needs_more_info.",
                        coordinates=None,
                    )
                )
            if evidence:
                top_evidence = evidence[0]
                # Only attach to a submission_file when the evidence actually
                # came from one — regulation chunks can also appear first but
                # wouldn't be viewable in the drawing viewer.
                file_id = (
                    top_evidence["source_id"]
                    if top_evidence.get("source_type") == "submission_file"
                    else None
                )
                db.add(
                    Annotation(
                        submission_id=submission.id,
                        issue_id=verified.id,
                        submission_file_id=file_id,
                        page_number=1,
                        kind="issue_marker",
                        payload={
                            "label": verified.issue_code,
                            "severity": verified.severity.value,
                            "x": 18 + issue_index * 7,
                            "y": 20 + issue_index * 4,
                        },
                    )
                )
            issue_index += 1

        # ------------------------------------------------------------------
        # Phase D — observation-driven synthesis. Top-down pass that
        # converts notable_design_choices and identified_risks captured
        # by project_observer into findings directly. This is the
        # mechanism that ensures the senior-reviewer signals (catwalk-
        # fire-escape, missing referenced plans, project-specific
        # coordination items) ship as findings even when the bottom-
        # up topic-cluster synthesis declined them as not-applicable.
        # ------------------------------------------------------------------
        observation_findings_count = 0
        if project_observations is not None and project_observations.per_doc:
            seeds = self._flatten_observation_seeds(project_observations)
            if seeds:
                logger.info(
                    "Observation-driven synthesis: %d seeds queued",
                    len(seeds),
                )
                # Run in parallel via the same pool size as topic-cluster
                # synthesis. Each seed is one Sonnet call with the
                # lookup_code_section tool — usually 1-3 round-trips,
                # ~10-20 seconds wall time per seed.
                def _synth_one_obs(seed: dict[str, Any]) -> Any:
                    try:
                        return self.synthesizer.synthesize_from_observation(
                            seed,
                            submission=submission,
                            index=0,  # assigned post-hoc below
                            project_context=project_context_text,
                        )
                    except Exception:
                        logger.exception(
                            "Observation synthesis failed for %r",
                            (seed.get("description") or "")[:80],
                        )
                        return None

                with ThreadPoolExecutor(
                    max_workers=SYNTHESIS_PARALLELISM
                ) as ex:
                    obs_issues = list(ex.map(_synth_one_obs, seeds))

                # Apply the same quality gate to observation-driven
                # findings — admin items, self-admitted non-findings,
                # ungrounded prose, and near-duplicates get filtered
                # here too. Without this, the observation path would
                # re-introduce noise that the topic-cluster path now
                # filters out.
                for i, ob_issue in enumerate(obs_issues):
                    if ob_issue is None:
                        continue
                    if _looks_like_admin_finding(ob_issue):
                        logger.info(
                            "Dropping admin observation finding "
                            "(discipline=%r, title=%r)",
                            getattr(ob_issue, "discipline", ""),
                            getattr(ob_issue, "title", "")[:80],
                        )
                        obs_issues[i] = None
                        continue
                    if _self_admits_non_finding(ob_issue):
                        logger.info(
                            "Dropping self-admitted observation finding "
                            "(title=%r)",
                            getattr(ob_issue, "title", "")[:80],
                        )
                        obs_issues[i] = None
                        continue
                    if not _is_grounded_in_project(ob_issue):
                        logger.info(
                            "Dropping ungrounded observation finding "
                            "(title=%r)",
                            getattr(ob_issue, "title", "")[:80],
                        )
                        obs_issues[i] = None

                obs_issues = _dedupe_by_title(obs_issues)

                # Process observation findings sequentially (DB writes,
                # verifier/grounding/critique pipeline). Same shape as
                # topic-cluster Phase C.
                for seed, issue in zip(seeds, obs_issues):
                    if issue is None:
                        continue
                    issue.issue_code = f"CIQ-{issue_index:04d}"

                    # Heartbeat the worker task.
                    if task is not None:
                        try:
                            from datetime import datetime, timezone
                            task.updated_at = datetime.now(timezone.utc)
                            db.commit()
                        except Exception:
                            db.rollback()

                    # Apply verifier — observation findings still need
                    # claims grounded against the cited code section.
                    # Build a minimal regulation_snippet from any
                    # successful lookup.
                    section_lookups = list(getattr(issue, "_section_lookups", []) or [])
                    found_text_blocks = [
                        (lk.get("text") or "")
                        for lk in section_lookups
                        if lk.get("found")
                    ]
                    regulation_snippet = "\n\n".join(
                        b for b in found_text_blocks if b
                    )

                    # Skip the verifier when we have no fetched section
                    # text (the agent didn't successfully look anything
                    # up). Observation findings without verified citations
                    # are weaker but still worth shipping — the source
                    # observation itself is the grounding.
                    verified_issue = issue
                    if regulation_snippet:
                        try:
                            grounding_result = self.grounding_verifier.verify_issue(
                                verified_issue,
                                regulation_snippet=regulation_snippet,
                                design_snippets=[],
                            )
                            if getattr(grounding_result, "severely_ungrounded", False):
                                logger.info(
                                    "Dropping severely-ungrounded "
                                    "observation finding %r",
                                    getattr(verified_issue, "title", "")[:80],
                                )
                                continue
                        except Exception:
                            logger.exception(
                                "Grounding verifier failed on observation "
                                "finding; shipping with default confidence"
                            )

                    verified_issue.review_run_id = review_run.id
                    verified_issue.submission_id = review_run.submission_id

                    db.add(verified_issue)
                    db.flush()

                    # Persist the observation source as evidence so the
                    # report can show "this came from <study> page <N>".
                    obs_source = getattr(verified_issue, "_observation_source", {}) or {}
                    if obs_source.get("filename"):
                        # Resolve the source SubmissionFile to attach as
                        # source_id when we can find it.
                        src_file = None
                        for f_iter in (submission.files or []):
                            if f_iter.filename == obs_source["filename"]:
                                src_file = f_iter
                                break
                        db.add(
                            IssueEvidence(
                                issue_id=verified_issue.id,
                                evidence_type="project_observation",
                                source_id=(src_file.id if src_file else None),
                                source_title=obs_source["filename"],
                                page_number=obs_source.get("page"),
                                section_number=None,
                                chunk_id=None,
                                snippet=(
                                    f"Project observation ({obs_source.get('kind') or 'design_choice'}): "
                                    f"{obs_source.get('description') or ''}"
                                )[:1500],
                                coordinates=None,
                            )
                        )

                    # Persist tool_lookup audit rows for any
                    # lookup_code_section calls the agent made.
                    for lk in section_lookups:
                        section_label = str(lk.get("section") or "").strip()
                        source_title = str(lk.get("source_title") or "").strip()
                        if lk.get("found"):
                            snippet = (
                                f"Observation-driven finding fetched verbatim "
                                f"§{section_label} from {source_title} via "
                                f"lookup_code_section."
                            )
                        else:
                            snippet = (
                                f"Observation-driven finding attempted §{section_label}; "
                                f"section not present in loaded KB — agent reframed "
                                f"without that citation."
                            )
                        db.add(
                            IssueEvidence(
                                issue_id=verified_issue.id,
                                evidence_type="tool_lookup",
                                source_id=None,
                                source_title=(source_title or "Knowledge Hub")[:500],
                                page_number=lk.get("page"),
                                section_number=section_label or None,
                                chunk_id=None,
                                snippet=snippet[:1500],
                                coordinates=None,
                            )
                        )

                    issue_index += 1
                    observation_findings_count += 1

        trace.classification = {
            **trace.classification,
            "observation_findings_count": observation_findings_count,
        }
        db.commit()

        # When ≥3 topics were deferred, a consolidated submission-
        # completeness finding is a strictly better answer than the
        # legacy "review cannot reach a grounded conclusion" fallback —
        # so we run that path and skip the legacy fallback. Otherwise
        # we fall back to the legacy single-issue if literally nothing
        # produced a finding (which is the original scenario the
        # fallback was written for: KB and design totally mismatched
        # for the selected scope).
        #
        # Suppress the consolidator when observation-driven synthesis
        # produced findings — the project-specific coverage means the
        # generic "submission incomplete" placeholder would just
        # crowd out real signal.
        will_emit_completeness = (
            len(deferred_topics) >= 3 and observation_findings_count == 0
        )
        if issue_index == 1 and not will_emit_completeness:
            self._add_no_evidence_issue(db, review_run, plan)
            issue_index += 1

        if will_emit_completeness:
            self._add_submission_completeness_issue(
                db, review_run, deferred_topics, issue_index
            )
            issue_index += 1

        review_run.stage = "verification"
        review_run.progress = 92
        db.commit()

        review_run.status = ProcessingStatus.completed
        review_run.stage = "completed"
        review_run.progress = 100
        review_run.summary = f"Completed review with {len(review_run.issues)} structured issue(s)."
        review_run.trace = {
            "classification": trace.classification,
            "applicability": trace.applicability,
            "retrieval": trace.retrieval,
            "vision": vision_stats,
            "verification": {"policy": "unsupported claims demoted to needs_more_info"},
            "llm": {
                # Analysis-tier model — used by KB Copilot / chat /
                # rerank, NOT by the synthesizer that wrote the
                # findings. Kept for backwards compat with anything
                # reading this field.
                "provider": self.llm.label,
                "enabled": self.llm.is_enabled,
                # Synthesis-tier model — what actually wrote the
                # findings. The trace dump should show this so
                # reviewers know which model produced the prose.
                "synthesis_provider": getattr(
                    self.synthesizer.llm, "label", "unknown"
                ),
                "synthesis_parallelism": 4,
            },
        }
        submission.status = SubmissionStatus.reviewed
        submission.selected_kb_folder_ids = review_run.selected_kb_folder_ids
        db.commit()
        db.refresh(review_run)
        return review_run

    def _discipline_for_result(self, result: dict[str, Any], disciplines: list[str]) -> str:
        text = f"{result.get('snippet', '')} {result.get('title', '')}".lower()
        for discipline in disciplines:
            if any(part in text for part in discipline.split("-")):
                return discipline
        return disciplines[0] if disciplines else "general"

    # Cap on observation-driven findings per submission. Bounds cost
    # (each seed = one Sonnet call with lookup_code_section round-trips)
    # and prevents the report from being drowned in observation findings
    # if the observer was very productive. Risks rank above design
    # choices because risks are usually higher-leverage compliance
    # signals.
    OBSERVATION_FINDING_CAP = 12

    # Building-code-relevant compliance topics. Observation seeds whose
    # compliance_topics don't include AT LEAST ONE of these get filtered
    # out before they hit the synthesizer. Without this filter the
    # observer's "RAK HIMAYA procurement risk" or "structural spec
    # page-count discrepancy" items shipped as findings — they're real
    # project concerns but not building-code compliance issues, so they
    # don't belong in a code review report.
    #
    # The set is deliberately wide: it covers every standard discipline
    # topic the platform reviews. Anything outside this set (procurement,
    # contractual, scheduling, document control, project management) gets
    # dropped — those belong in a different kind of report.
    _CODE_RELEVANT_TOPICS: frozenset[str] = frozenset({
        # Disciplines
        "architectural", "structural", "civil", "mechanical", "electrical",
        "plumbing", "fire-life-safety", "fire", "landscape", "interior",
        "accessibility",
        # Code-area sub-topics commonly emitted by the observer
        "egress", "means-of-egress", "fire-resistance", "fire-rated",
        "fire-separation", "fire-barriers", "smoke-control", "smoke-barriers",
        "occupancy", "occupancy-classification", "construction-type",
        "allowable-area", "allowable-height", "interior-finish",
        "flame-spread", "sprinkler", "sprinklers", "fire-alarm",
        "structural-loads", "load-combinations", "seismic", "wind",
        "foundations", "concrete", "steel", "lateral-system",
        "envelope", "energy", "ventilation", "exhaust", "hvac",
        "plumbing-fixtures", "potable-water", "drainage", "sanitary",
        "lighting", "power", "emergency-power", "egress-illumination",
        "exit-signs", "elevators", "stairs", "ramps", "handrails",
        "guards", "openings", "glazing", "doors", "windows",
        "rated-assemblies", "fire-doors", "smoke-detection",
        "horizontal-exits", "exit-discharge", "common-path",
        "travel-distance", "dead-ends", "panic-hardware",
        "accessible-route", "accessible-means-of-egress", "ada",
        # Coordination items the platform's compliance scope cares about
        "mep-coordination", "fire-coordination",
        # Generic catchalls — fine to keep, but shouldn't be the ONLY tag
        "life-safety", "life_safety", "code-compliance",
    })

    def _flatten_observation_seeds(
        self, project_observations: Any
    ) -> list[dict[str, Any]]:
        """Walk per_doc observations and produce a prioritised list of
        seeds for observation-driven synthesis. Each seed is one
        finding-shaped dict the synthesizer's
        ``synthesize_from_observation`` can consume.

        Priority: identified_risks first (the package itself flagged
        these), then notable_design_choices. Capped at
        OBSERVATION_FINDING_CAP. De-duplicates against descriptions
        we've already seen so a redundant choice across two specs
        only generates one finding."""

        if not project_observations:
            return []

        per_doc = getattr(project_observations, "per_doc", None) or []
        risks: list[dict[str, Any]] = []
        choices: list[dict[str, Any]] = []
        seen_descriptions: set[str] = set()

        def _add(seed: dict[str, Any], bucket: list[dict[str, Any]]) -> None:
            desc = str(seed.get("description") or "").strip()
            if not desc:
                return
            # Filter to building-code-relevant topics. Seeds tagged
            # only with off-topic concerns (procurement, document
            # control, scheduling) get dropped — they're real project
            # issues but not code compliance findings. We keep a seed
            # if AT LEAST ONE of its compliance_topics is in the
            # whitelist, normalising for case + hyphen variants.
            topics = seed.get("compliance_topics") or []
            if topics:
                normalised_topics = {
                    str(t).strip().lower().replace("_", "-")
                    for t in topics
                }
                if not normalised_topics & self._CODE_RELEVANT_TOPICS:
                    logger.info(
                        "Dropping off-topic observation seed (topics=%r): %r",
                        topics, desc[:100],
                    )
                    return
            # Cheap dedupe — case-insensitive prefix match catches
            # near-duplicate descriptions ("Catwalks at odd levels..." in
            # multiple specs).
            normalised = desc[:120].lower()
            if normalised in seen_descriptions:
                return
            seen_descriptions.add(normalised)
            bucket.append(seed)

        for d in per_doc:
            filename = getattr(d, "filename", "") or ""
            doc_summary = getattr(d, "summary", "") or ""
            for r in (getattr(d, "identified_risks", None) or [])[:5]:
                if not isinstance(r, dict):
                    continue
                _add({
                    "description": r.get("description") or "",
                    "compliance_topics": r.get("compliance_topics") or [],
                    "page": r.get("page"),
                    "source_filename": filename,
                    "source_summary": doc_summary,
                    "kind": "risk",
                }, risks)
            for c in (getattr(d, "notable_design_choices", None) or [])[:5]:
                if not isinstance(c, dict):
                    continue
                _add({
                    "description": c.get("description") or "",
                    "compliance_topics": c.get("compliance_topics") or [],
                    "page": c.get("page"),
                    "source_filename": filename,
                    "source_summary": doc_summary,
                    "kind": "design_choice",
                }, choices)

        ordered = risks + choices
        return ordered[: self.OBSERVATION_FINDING_CAP]

    def _add_submission_completeness_issue(
        self,
        db: Session,
        review_run: ReviewRun,
        deferred_topics: list[dict[str, Any]],
        issue_index: int,
    ) -> None:
        """Emit ONE consolidated finding for topics that retrieved
        applicable code clauses but had no corresponding design
        evidence. Replaces the cluster of 15-19 redundant
        "needs_more_info — submit X package" findings that previously
        dominated reviews of sparse / structural-only submissions and
        made the platform look like noise.
        """
        # Group deferred topics by discipline so the recommendation
        # reads as "submit fire-life-safety + mechanical packages"
        # rather than a flat 15-bullet list.
        by_discipline: dict[str, list[str]] = {}
        for t in deferred_topics:
            disc = t.get("discipline") or "general"
            by_discipline.setdefault(disc, []).append(t["label"])

        discipline_lines: list[str] = []
        for disc, labels in sorted(by_discipline.items()):
            unique_labels = sorted(set(labels))
            shown = ", ".join(unique_labels[:8])
            if len(unique_labels) > 8:
                shown += f" (+{len(unique_labels) - 8} more)"
            discipline_lines.append(f"- {disc}: {shown}")
        formatted_topics = "\n".join(discipline_lines)

        n = len(deferred_topics)
        primary_discipline = (
            sorted(by_discipline.items(), key=lambda kv: -len(kv[1]))[0][0]
            if by_discipline
            else "general"
        )

        issue = ReviewIssue(
            review_run_id=review_run.id,
            submission_id=review_run.submission_id,
            issue_code=f"CIQ-{issue_index:04d}",
            title="Submission package appears incomplete — additional drawings & narratives required",
            discipline=primary_discipline,
            severity=IssueSeverity.medium,
            confidence=0.85,
            status=IssueStatus.needs_more_info,
            applies_because=(
                f"The selected code pack produced applicable requirements "
                f"on {n} compliance topics that the current submission "
                f"package does not address. The retrieved clauses are "
                f"valid; the design package does not yet include the "
                f"sheets, schedules, or narratives needed to evaluate them."
            )[:2500],
            requirement_summary=(
                "A complete code review requires architectural / "
                "life-safety / MEP / structural drawings sufficient to "
                "evaluate compliance against the applicable code "
                "requirements. The current submission does not cover "
                f"{n} compliance topics that the code pack flagged as "
                "applicable to this project."
            )[:2500],
            gap_analysis=(
                "The following compliance topics retrieved applicable "
                "code clauses but no corresponding design evidence was "
                "found in the submitted documents:\n\n"
                f"{formatted_topics}\n\n"
                "Without the corresponding drawings, schedules, and "
                "narratives, none of these topics can be reviewed for "
                "compliance."
            )[:2500],
            recommendation=(
                "Submit a complete review package including: a code "
                "summary / life-safety sheet, occupant load and egress "
                "calculations, fire-resistance-rated assembly schedules, "
                "MEP drawings + schedules where flagged above, and any "
                "discipline-specific narrative the topics above call out. "
                "Once submitted, re-run the review."
            )[:2500],
            reasoning_summary=(
                f"Consolidated {n} 'no design evidence' topics into one "
                "submission-completeness finding rather than emit a "
                "redundant per-topic 'needs_more_info' for each. The "
                "reviewer sees one structured list of what's missing "
                "instead of N near-duplicate cards. This is the "
                "platform's sparse-submission policy."
            )[:2500],
        )
        db.add(issue)
        db.flush()
        db.commit()

    def _add_no_evidence_issue(self, db: Session, review_run: ReviewRun, plan: dict[str, Any]) -> None:
        issue = ReviewIssue(
            review_run_id=review_run.id,
            submission_id=review_run.submission_id,
            issue_code="CIQ-0001",
            title="Review cannot reach a grounded conclusion from the selected code pack",
            discipline=(plan.get("disciplines") or ["general"])[0],
            severity=IssueSeverity.advisory,
            confidence=0.42,
            status=IssueStatus.needs_more_info,
            applies_because="The uploaded package and selected regulations did not produce traceable matching requirements and design evidence.",
            requirement_summary="No sufficiently relevant requirement was retrieved from the selected folders.",
            gap_analysis="The system cannot establish a compliance gap without a traceable regulation citation and corresponding design evidence.",
            recommendation="Upload a more specific regulation document, select the applicable code pack, or add project context clarifying occupancy, system type, and scope.",
            reasoning_summary="Verification prevented unsupported pass/fail conclusions.",
        )
        db.add(issue)
        db.flush()
        db.add(
            IssueEvidence(
                issue_id=issue.id,
                evidence_type="regulation",
                source_id=None,
                source_title="Selected code pack",
                page_number=None,
                section_number=None,
                chunk_id=None,
                snippet="No sufficiently relevant regulation chunk was retrieved from the selected folders.",
            )
        )
        db.add(
            IssueEvidence(
                issue_id=issue.id,
                evidence_type="design",
                source_id=None,
                source_title="Uploaded design/context package",
                page_number=None,
                section_number=None,
                chunk_id=None,
                snippet="No matching design evidence could be paired with a retrieved regulation requirement.",
            )
        )
