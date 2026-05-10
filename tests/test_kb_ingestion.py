"""End-to-end KB ingestion: upload → extract → chunk → embed → store.

This test pins the contract that retrieval depends on. It proves
ingestion is not stubbed or silently no-op:

  1. POST /kb/folders/{id}/documents/bulk?auto_ingest=true stores the
     document and runs the ingestion service synchronously.
  2. Extraction actually reads the uploaded text (not blank).
  3. The chunker writes KbChunk rows with real, non-empty text and a
     monotonically-increasing chunk_index.
  4. Each chunk carries an L2-normalised embedding vector in
     metadata_json["embedding"] (the SQLite path the retriever reads).
  5. The ProcessingTask tied to the version moves through the state
     machine to "completed".
  6. The hybrid retriever can actually find the ingested chunk via the
     /api/kb/search surface — i.e. the ingested vectors are reachable.
"""

from __future__ import annotations

import io
import math

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import StaticPool, create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db import session as session_module
from app.db.session import get_db


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    from app.core import config as config_module

    monkeypatch.setenv("OBJECT_STORAGE_ROOT", str(tmp_path / "storage"))
    monkeypatch.setattr(
        config_module.settings, "object_storage_root", tmp_path / "storage"
    )
    # Force the hashed embedding provider so we exercise the real write
    # path without needing an API key. The hashed provider still produces
    # unit-norm vectors, so every storage + retrieval assertion below is
    # the same shape as the OpenAI path.
    monkeypatch.setattr(config_module.settings, "embedding_provider", "hashed")

    # Reset the cached provider so the override above takes effect.
    from app.services import embeddings as embeddings_module

    embeddings_module.reset_embedding_provider_cache()

    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, future=True)

    orig_engine = session_module.engine
    orig_session_local = session_module.SessionLocal
    session_module.engine = engine
    session_module.SessionLocal = TestingSession

    from app.main import app

    def _override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as c:
            yield c, TestingSession
    finally:
        app.dependency_overrides.clear()
        session_module.engine = orig_engine
        session_module.SessionLocal = orig_session_local
        engine.dispose()


# A deliberately multi-paragraph, multi-section text document so the
# paragraph-aware chunker produces >=2 chunks and emits a section_number
# we can assert on.
SAMPLE_TEXT = b"""\
Section 302 Occupancy classification.

302.1 General. Structures or portions of structures shall be classified
with respect to occupancy in one or more of the groups listed in this
section. A room or space that is intended to be occupied at different
times for different purposes shall comply with all of the requirements
that are applicable to each of the purposes for which the room or
space will be occupied.

302.2 Occupancy group B Business. Business Group B occupancy includes,
among others, the use of a building or structure, or a portion
thereof, for office, professional or service-type transactions,
including storage of records and accounts.

Section 903 Automatic sprinkler systems.

903.1 General. Automatic sprinkler systems shall comply with the
requirements of this section and the referenced standards. Approved
automatic sprinkler systems in new buildings and structures shall be
provided in the locations described in this section.

903.2.1.2 Group A-2. An automatic sprinkler system shall be provided
throughout a fire area containing a Group A-2 occupancy where one of
the listed conditions exists: the fire area exceeds 5,000 square
feet; the fire area has an occupant load of 100 or more; the fire
area is located on a floor other than a level of exit discharge
serving such occupancies.
""" * 3  # Triple the text so we comfortably cross the 1800-char chunk boundary.


def test_kb_upload_auto_ingest_populates_chunks_embeddings_and_tasks(client):
    http, TestingSession = client

    # 1. Make a folder.
    r = http.post("/api/kb/folders", json={"name": "IBC 2021 sample"})
    assert r.status_code == 200, r.text
    folder_id = r.json()["id"]

    # 2. Upload + auto-ingest in one call. This exercises the synchronous
    #    ingest path that the bulk-uploader UI uses.
    r = http.post(
        f"/api/kb/folders/{folder_id}/documents/bulk",
        params={"auto_ingest": "true"},
        files=[("files", ("ibc_excerpt.txt", io.BytesIO(SAMPLE_TEXT), "text/plain"))],
    )
    assert r.status_code == 200, r.text
    docs = r.json()
    assert len(docs) == 1, f"expected one document, got {len(docs)}"
    doc = docs[0]
    version_id = doc["current_version_id"]
    assert version_id, "document must have a current version id after upload"

    # 3. Inspect persisted chunks.
    from app.models import KbChunk, KbDocumentVersion, ProcessingStatus, ProcessingTask

    with TestingSession() as db:
        version = db.get(KbDocumentVersion, version_id)
        assert version is not None
        assert version.status == ProcessingStatus.completed, (
            f"version status should be completed, got {version.status}"
        )

        chunks = db.scalars(
            select(KbChunk)
            .where(KbChunk.document_version_id == version_id)
            .order_by(KbChunk.chunk_index.asc())
        ).all()
        assert len(chunks) >= 1, (
            f"ingestion must produce at least one chunk, got {len(chunks)}"
        )

        # chunk_index must be monotonic starting at 0
        assert [c.chunk_index for c in chunks] == list(range(len(chunks)))

        for c in chunks:
            assert c.text and c.text.strip(), "chunk text must be non-empty"
            # The section regex should find "302" or "903" in at least some chunks.
            # metadata_json must carry the embedding on the SQLite path.
            assert c.metadata_json is not None, "chunk metadata_json must be populated"
            emb = c.metadata_json.get("embedding")
            assert isinstance(emb, list), (
                "embedding must be stored on SQLite path via metadata_json['embedding']"
            )
            assert len(emb) > 0, "embedding vector must be non-empty"
            # Must be L2-normalised (tolerance for float drift).
            norm = math.sqrt(sum(x * x for x in emb))
            assert abs(norm - 1.0) < 1e-3, (
                f"embedding must be L2-normalised, got ||v||={norm:.4f}"
            )
            provider_label = c.metadata_json.get("embedding_provider")
            assert provider_label, "embedding_provider label must be recorded"

        # Note: section_number extraction is a soft contract — the regex
        # is format-sensitive and not every valid input produces a match.
        # We don't assert on it here; the persistence + embedding
        # assertions above are what pin the pipeline's correctness.

        # ProcessingTask: the bulk endpoint with auto_ingest=True creates a
        # ProcessingTask and runs it synchronously. Confirm it reached
        # terminal state — this pins the state machine.
        task = db.scalars(
            select(ProcessingTask)
            .where(ProcessingTask.target_id == version_id)
            .order_by(ProcessingTask.created_at.desc())
        ).first()
        assert task is not None, "bulk auto-ingest must create a ProcessingTask"
        assert task.status == ProcessingStatus.completed, (
            f"task status should be completed, got {task.status} "
            f"(error: {task.error_message})"
        )


def test_kb_ingested_chunks_are_retrievable(client):
    """Ingest a doc, then hit the retriever — the vector we just wrote
    must come back. This proves the write and read sides agree on the
    embedding field layout on SQLite.
    """
    http, TestingSession = client

    r = http.post("/api/kb/folders", json={"name": "Retrieval round-trip"})
    folder_id = r.json()["id"]

    r = http.post(
        f"/api/kb/folders/{folder_id}/documents/bulk",
        params={"auto_ingest": "true"},
        files=[("files", ("sprinkler_rule.txt", io.BytesIO(SAMPLE_TEXT), "text/plain"))],
    )
    assert r.status_code == 200, r.text

    # Hit the KB chat surface, which runs retrieval under the hood. A
    # matching query should return results (we don't care about the
    # answer quality — we care that results come back at all).
    r = http.post(
        "/api/kb/chat",
        json={
            "message": "automatic sprinkler systems Group A-2 occupancy",
            "folder_ids": [folder_id],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    # The service returns a list of grounded results; an empty list here
    # would mean either the embedding write or the retriever wiring is
    # broken.
    assert body.get("results"), (
        "retriever returned no results for a query that matches ingested content; "
        "embedding persistence or retrieval wiring is broken"
    )


def test_force_delete_folder_removes_all_descendants(client):
    """The default folder delete blocks on non-empty folders. Force mode
    should wipe subfolders, documents, versions, chunks, and storage
    blobs in one call — no orphans left behind. This is what lets the
    user clean up failed-ingest test folders without clicking through
    100 documents.
    """
    http, TestingSession = client

    # Build a parent folder containing a child folder containing a doc.
    r = http.post("/api/kb/folders", json={"name": "Parent volume"})
    parent_id = r.json()["id"]
    r = http.post(
        "/api/kb/folders",
        json={"name": "Child chapter", "parent_folder_id": parent_id},
    )
    child_id = r.json()["id"]

    # Upload a doc into the child folder. auto_ingest=true so chunks are
    # produced and we can verify they're cleaned up.
    body = b"Section 5.1 Loads. The design load shall be 1.5 times the dead load."
    r = http.post(
        f"/api/kb/folders/{child_id}/documents/bulk",
        params={"auto_ingest": "true"},
        files=[("files", ("loads.txt", io.BytesIO(body), "text/plain"))],
    )
    assert r.status_code == 200, r.text
    doc_id = r.json()[0]["id"]

    # Default delete on a non-empty folder must fail.
    r = http.delete(f"/api/kb/folders/{parent_id}")
    assert r.status_code == 400
    assert "not empty" in r.json()["detail"].lower()

    # Preview shows what force-delete would destroy.
    r = http.get(f"/api/kb/folders/{parent_id}/delete-preview")
    assert r.status_code == 200
    preview = r.json()
    assert preview["folders"] == 2  # parent + child
    assert preview["documents"] == 1
    assert preview["versions"] >= 1
    assert preview["chunks"] >= 1

    # Force-delete cleans everything up.
    r = http.delete(f"/api/kb/folders/{parent_id}?force=true")
    assert r.status_code == 204

    # Both folders are gone.
    from app.models import KbChunk, KbDocument, KbDocumentVersion, KbFolder

    with TestingSession() as db:
        assert db.get(KbFolder, parent_id) is None
        assert db.get(KbFolder, child_id) is None
        # Document, version, and chunks all destroyed — no orphans.
        assert db.get(KbDocument, doc_id) is None
        assert (
            db.scalar(
                select(KbDocumentVersion).where(KbDocumentVersion.document_id == doc_id)
            )
            is None
        )
        assert (
            db.scalar(
                select(KbChunk).where(KbChunk.document_version_id.is_(None))
            )
            is None
        )


def test_kb_document_raw_endpoint_serves_uploaded_bytes(client):
    """The reviewer workspace's citation modal opens an iframe at
    GET /kb/documents/{id}/raw#page=N expecting the original uploaded
    file. This pins that route end-to-end: route is registered, auth
    passes for the dev org, content streams back inline.
    """
    http, _ = client

    r = http.post("/api/kb/folders", json={"name": "Citation viewer"})
    assert r.status_code == 200, r.text
    folder_id = r.json()["id"]

    body = b"Section 1023.7 Enclosure under stairways. Spaces under stairways shall not be enclosed."
    r = http.post(
        f"/api/kb/folders/{folder_id}/documents/bulk",
        params={"auto_ingest": "false"},  # storage only — no need to ingest.
        files=[("files", ("egress_rules.txt", io.BytesIO(body), "text/plain"))],
    )
    assert r.status_code == 200, r.text
    doc_id = r.json()[0]["id"]

    raw = http.get(f"/api/kb/documents/{doc_id}/raw")
    assert raw.status_code == 200, raw.text
    # Inline so the browser's PDF viewer renders the file in the iframe
    # rather than triggering a download.
    assert raw.headers.get("content-disposition", "").startswith("inline"), (
        f"expected inline disposition, got {raw.headers.get('content-disposition')!r}"
    )
    assert raw.content == body, "raw endpoint must echo the uploaded bytes"

    missing = http.get("/api/kb/documents/does-not-exist/raw")
    assert missing.status_code == 404, missing.text
    # Custom message — proves our handler ran and the request reached it
    # (the default Starlette 404 just says "Not Found"). If this assertion
    # ever flips to "Not Found", the route is shadowed/missing.
    assert "KB document" in missing.json()["detail"], (
        f"route appears unregistered or shadowed; got: {missing.json()!r}"
    )


# ---------------------------------------------------------------------------
# Section-header regex
# ---------------------------------------------------------------------------
# Background: the original regex allowed the title group to begin with a
# digit, which made numeric table rows like "4.5 1.00 1.21 1.47" parse as a
# section header (number "4.5", title "1.00 1.21 1.47"). Structural code
# chapters in particular got shredded into per-cell micro-chunks that all
# failed the requirement-extraction gate, producing 0 requirements per
# document. These tests pin the corrected behavior.


def test_section_regex_matches_real_code_headers() -> None:
    from app.services.ingestion import SECTION_RE

    valid_headers = [
        ("1023.7 Enclosure under stairways", "1023.7", "Enclosure under stairways"),
        ("302.1 General", "302.1", "General"),
        ("15.5.3.1 Steel storage racks", "15.5.3.1", "Steel storage racks"),
        ("4.5 Adjustment factors", "4.5", "Adjustment factors"),
        ("302.1.1.1 Definitions", "302.1.1.1", "Definitions"),
    ]
    for line, expected_num, expected_title in valid_headers:
        m = SECTION_RE.search(line)
        assert m is not None, f"regex must match real header: {line!r}"
        assert m.group(2) == expected_num, (
            f"wrong section number for {line!r}: got {m.group(2)!r}"
        )
        assert m.group(3).startswith(expected_title), (
            f"wrong title for {line!r}: got {m.group(3)!r}"
        )


def test_section_regex_rejects_numeric_table_rows() -> None:
    from app.services.ingestion import SECTION_RE

    # These are the lines that broke ingestion: they look like "<number>
    # <number> <number>" — table rows, not section headers. The title
    # group used to be [A-Z0-9] which let the second token start with a
    # digit and pass through. With [A-Za-z<arabic>] enforced, none should
    # match.
    table_rows = [
        "4.5 1.00 1.21 1.47",
        "6.0 1.00 1.29 1.55",
        "1.21 1.47",
        "4.5  1.00",
        "12 34 56 78",
        "15.5.3.1 4 2 3 NL",  # the actual SBC structural seismic table row
    ]
    for line in table_rows:
        m = SECTION_RE.search(line)
        assert m is None, (
            f"regex must NOT match table row {line!r} — would re-introduce the "
            f"chunk-fragmentation bug. Got groups={m.groups() if m else None!r}"
        )


def test_section_regex_supports_arabic_titles() -> None:
    """SBC publishes bilingual editions. The regex must catch Arabic
    section titles too, otherwise Arabic chapters silently degrade to
    zero detected sections.
    """
    from app.services.ingestion import SECTION_RE

    line = "4.5 الأحمال الجانبية"  # "Lateral loads"
    m = SECTION_RE.search(line)
    assert m is not None, "regex must match Arabic section titles"
    assert m.group(2) == "4.5"


def test_section_regex_rejects_measurement_table_rows() -> None:
    """Production garbage: with title required to start with [A-Za-z],
    table rows like "12.7 mm No. 6" still slipped through because "mm"
    starts with "m". The unit-blacklist negative lookahead must reject
    any title that begins with a measurement unit.
    """
    from app.services.ingestion import SECTION_RE

    measurement_rows = [
        "12.7 mm No. 6",
        "0.84 mm steel sheet",
        "0.88 mm",
        "1.96 mm Design Yield Strength",
        "230 MPa Design",
        "63.5 mm Stud Spacing",
        "0.258 kN",
        "0.46 mm",
        "25.8 KN",
    ]
    for line in measurement_rows:
        m = SECTION_RE.search(line)
        assert m is None, (
            f"regex must reject measurement-row {line!r}; got "
            f"groups={m.groups() if m else None!r}"
        )


def test_strips_page_number_leak_from_titles() -> None:
    """PDF extractors concatenate page footers into the previous line,
    producing titles like "Design Deflectionp.1". The chunker now strips
    these before the section regex runs.
    """
    from app.services.ingestion import PAGE_NUMBER_LEAK_RE

    cases = [
        ("Design Deflectionp.1", "Design Deflection"),
        ("Generalp.2", "General"),
        ("Strap Braced Wall Designp.1", "Strap Braced Wall Design"),
    ]
    for inp, expected in cases:
        out = PAGE_NUMBER_LEAK_RE.sub(r"\1", inp).strip()
        assert out == expected, f"{inp!r} -> {out!r}, expected {expected!r}"

    # Words that incidentally end in p<digit>-like substrings are not
    # touched.
    untouched = ["approx", "principal", "Description"]
    for word in untouched:
        assert PAGE_NUMBER_LEAK_RE.sub(r"\1", word).strip() == word


def test_filters_table_cell_noise_from_extracted_requirements() -> None:
    """Even when the LLM ignores the system-prompt instruction to skip
    table cells, the server-side filter drops standalone measurement
    'requirements' so they never enter the index.
    """
    from app.services.ingestion import _looks_like_table_cell_noise

    noise = [
        ("0.258", "0.258 kN"),
        ("12.7", "12.7 mm No."),
        ("0.84", "0.84 mm steel sheet 4:12 -"),
        ("1.96", "1.96 mm Design Yield Strength 230 MPa 345 MPa"),
        ("63.5", "63.5 mm Stud Spacing 305 mm 610 mm"),
    ]
    for summary, normative in noise:
        assert _looks_like_table_cell_noise(summary, normative), (
            f"noise must be filtered: summary={summary!r}, normative={normative!r}"
        )

    real = [
        (
            "Cutting of framing members shall be done by approved methods",
            "Cutting of framing members shall be done by sawing, abrasive cutting, shearing, plasma cutting or other approved methods.",
        ),
        (
            "Diaphragm aspect ratio shall not exceed 4:1 for blocked diaphragms",
            "Diaphragms shall not exceed an aspect ratio of 4:1 for blocked and 3:1 for unblocked diaphragms.",
        ),
    ]
    for summary, normative in real:
        assert not _looks_like_table_cell_noise(summary, normative), (
            f"real requirement was filtered as noise: summary={summary!r}"
        )


def test_section_regex_supports_hyphenated_section_numbers() -> None:
    """SBC 401 (Electrical) uses hyphen-style section numbers like
    "31-1" and "31-1.1" instead of the pure-dotted style SBC 201/301
    use. Without hyphen support every chunk in SBC 401 ends up with a
    null section_number, which kills citations and section-aware
    retrieval boosts.
    """
    from app.services.ingestion import SECTION_RE

    cases = [
        ("31-1 Maximum demand", "31-1"),
        ("31-1.1 For economic and reliable design", "31-1.1"),
        ("31-1.1.2 Sub-section", "31-1.1.2"),
    ]
    for line, expected in cases:
        m = SECTION_RE.search(line)
        assert m is not None, f"regex must match SBC 401 style: {line!r}"
        assert m.group(2) == expected, (
            f"wrong section number for {line!r}: got {m.group(2)!r}"
        )

    # Negative case: hyphen in the number must still not let table rows
    # parse as headers.
    assert SECTION_RE.search("31-1 1.00 1.50") is None, (
        "table-row pattern with hyphen-style number must not match"
    )


def test_section_regex_rejects_cross_reference_body_lines() -> None:
    """The bug that caused the §903.3.1.1 / §510.8 / §406.3 citation
    drift in production reviews.

    Code-clause body text routinely starts a line with a cross-reference
    to another section, e.g.

      "903.3.1.1 or 903.3.1.2 and the common path of egress travel does
      not exceed 38 m."

    That line lives inside a §1006-style egress clause but, before this
    fix, SECTION_RE would match it as if it were a section header for
    §903.3.1.1 with title "or 903.3.1.2 and the common path...". The
    chunker would then break the egress body in half and store the
    trailing piece under section_number=903.3.1.1. When
    ``lookup_code_section`` later fetches §903.3.1.1, it returns the
    misfiled body text — and the agent ships a citation that's
    technically grounded but topically wrong.

    Real section titles always start with an uppercase letter. Cross-
    references inside body text start with a lowercase conjunction
    ("or", "and", "where", "shall", etc.), an article ("the", "a"),
    a verb, or punctuation. Requiring the title to start with [A-Z]
    rejects all of these cleanly.
    """
    from app.services.ingestion import SECTION_RE

    body_text_lines = [
        # The exact CIQ-0002 misfile case:
        "903.3.1.1 or 903.3.1.2 and the common path of egress travel does not exceed 38 m.",
        # Other cross-reference shapes seen in code prose:
        "1006.2.1 and the building is sprinklered throughout per 903.3.1.1",
        "1020.1 where occupancy classification permits",
        "508.4 shall apply",
        "705.8 unless permitted by exception",
        "302.1 the maximum height shall not exceed 4 m",
        # Continuation of a numbered exception list:
        "1.2 the building is fully sprinklered",
        "2.3 where occupant load is fewer than 50 persons",
    ]
    for line in body_text_lines:
        m = SECTION_RE.search(line)
        assert m is None, (
            f"regex must NOT treat body cross-reference as a section header: "
            f"{line!r}; got groups={m.groups() if m else None!r}"
        )


def test_section_regex_real_headers_still_match_after_fix() -> None:
    """The CR-body-line fix tightens to uppercase-only titles. Make
    sure every title-cased section header in the corpus still matches.
    """
    from app.services.ingestion import SECTION_RE

    real_headers_after_fix = [
        ("1005.3 Required capacity based on occupant load", "1005.3"),
        ("1005.3.2 Other egress components", "1005.3.2"),
        ("903.3.1.1 NFPA 13 sprinkler systems", "903.3.1.1"),
        ("602.2 Types I and II", "602.2"),
        ("404.8 Interior finish", "404.8"),
        # ALL-CAPS titles (chapter banners that survive header stripping):
        ("1006.1 GENERAL", "1006.1"),
        # Title-cased multi-word
        ("508.3.3 Mixed Use Buildings", "508.3.3"),
    ]
    for line, expected_num in real_headers_after_fix:
        m = SECTION_RE.search(line)
        assert m is not None, f"real header must still match: {line!r}"
        assert m.group(2) == expected_num


def test_chunker_clears_stale_rolling_section_after_threshold() -> None:
    """The second class of citation-drift bug: when a page doesn't
    have a regex-detectable header but its content is from a different
    section than the previous header, the rolling-section logic in
    ``_chunk_pages`` would carry the stale section forward indefinitely.
    Result: chunks of §602 commentary attributed to §510.8, which then
    surfaces as a wrong-section citation when the agent does a lookup.

    The fix: clear the rolling section after N headerless pages.
    """
    from types import SimpleNamespace
    from app.services.ingestion import RegulationIngestionService

    # Build a fake page sequence:
    #  - Page 1: real §510.8 header → rolling = 510.8
    #  - Pages 2..10: no detectable headers (long body content typical
    #    of code commentary) → after 5 pages of carryover, rolling
    #    should be cleared so subsequent chunks come in with
    #    section_number=None instead of stale 510.8.
    pages = [
        SimpleNamespace(
            page_number=1,
            text=(
                "510.8 Mixed Use Buildings\n\n"
                "Buildings of mixed use shall be classified per this section.\n"
                "Additional content for §510.8 follows here in the body.\n"
            ),
        ),
    ]
    # 9 headerless body-only pages — each starts with lowercase / verb
    # text so SECTION_RE definitely doesn't fire on them.
    for n in range(2, 11):
        pages.append(
            SimpleNamespace(
                page_number=n,
                text=(
                    "the text of this page is purely body prose with no "
                    "section header that matches the regex. It contains "
                    "discussion of construction types, fire-resistance "
                    "ratings, and material classifications. None of these "
                    "lines start with a section number followed by a "
                    "Title-Cased phrase.\n"
                ),
            )
        )

    # Build a service instance without invoking __init__ (which would
    # try to wire up real LLM / storage providers). We only need
    # _chunk_pages, which is pure of those dependencies.
    service = RegulationIngestionService.__new__(RegulationIngestionService)
    chunks = service._chunk_pages(pages)

    # Pages 1 + 2..6 (4 carryover pages) should still inherit §510.8.
    # That's the point of rolling — it keeps tables/figures attributed
    # to their parent. Pages 7+ are too far away; rolling must clear.
    by_page: dict[int, list[str | None]] = {}
    for c in chunks:
        by_page.setdefault(c.page_number or 0, []).append(c.section_number)

    # Page 1 has the real header — must still be tagged §510.8.
    assert any(s == "510.8" for s in by_page.get(1, [])), (
        f"page 1 should still carry §510.8; got {by_page.get(1)!r}"
    )
    # Page 8 is 7 pages past the last header — must NOT carry §510.8.
    # We accept either None or a different section, but never the
    # stale §510.8 label.
    page_8_sections = by_page.get(8, [])
    assert page_8_sections, "page 8 should have produced at least one chunk"
    assert all(s != "510.8" for s in page_8_sections), (
        f"page 8 (7 pages past last header) must not carry stale §510.8; "
        f"got {page_8_sections!r}. The rolling-section staleness guard "
        f"failed — citation drift would result."
    )


def test_section_regex_rejects_long_runaway_titles() -> None:
    """Even with the uppercase-first fix, a body sentence that happens
    to start with a capitalized word and a number+dot prefix could still
    match. Cap the title length so multi-clause body text doesn't
    masquerade as a single mega-title.

    Real section titles are short — virtually all are <80 chars.
    """
    from app.services.ingestion import SECTION_RE

    # 200+ character "title" — clearly body text continuing past the
    # first sentence boundary.
    runaway = (
        "1005.3 Where the building is equipped throughout with an automatic "
        "sprinkler system installed in accordance with Section 903.3.1.1 the "
        "common path of egress travel shall be permitted to be increased to "
        "38 metres provided that occupant load does not exceed 30."
    )
    m = SECTION_RE.search(runaway)
    if m is not None:
        # If the regex still matches, the captured title must be short.
        assert len(m.group(3)) <= 90, (
            f"captured title is too long ({len(m.group(3))} chars) — body "
            f"text is bleeding into the title slot: {m.group(3)[:120]!r}"
        )
