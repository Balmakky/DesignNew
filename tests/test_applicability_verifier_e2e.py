"""End-to-end-ish accuracy test for Track T2.

Proves the core accuracy claim of T2: a requirement whose predicate only
scopes to Group H cannot become a finding on a Group B office submission.

This test deliberately stays below the HTTP layer — it builds real DB rows
(Organization, Project, Submission, PAR, KbFolder/Document/Version/Chunk/
Requirement), wraps a representative retrieval result for each requirement
as a dict (matching ``SearchResult.model_dump()`` shape), and runs them
through ``ApplicabilityVerifier.verify`` directly. That is the exact
invocation the ReviewEngine uses between retrieval dedup and synthesis,
so the outcome is faithful to what production review runs will see.

Why not spin up the full ReviewEngine? The retriever + LLM paths require
real embeddings / OpenAI which this test shouldn't depend on. The accuracy
contract we care about lives entirely in the verifier.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.models import (
    ApplicabilityRecord,
    KbChunk,
    KbDocument,
    KbDocumentVersion,
    KbFolder,
    KbRequirement,
    Organization,
    Project,
    ProjectPhase,
    SprinklerStatus,
    Submission,
    SubmissionStatus,
    User,
)
from app.services.applicability_verifier import (
    STATUS_APPLIES,
    STATUS_DROPPED,
    STATUS_UNKNOWN,
    ApplicabilityVerifier,
    par_for_review_run,
)


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, future=True)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def seeded(db: Session) -> dict:
    """Seed an org, a Group B submission with a filled PAR, and three KB
    requirements whose predicates scope to universal / Group H / high-rise.
    """
    org = Organization(name="Acme Engineering", slug="acme")
    db.add(org)
    db.flush()
    user = User(email="reviewer@acme.test", display_name="Dana Reviewer")
    db.add(user)
    db.flush()

    project = Project(
        organization_id=org.id,
        name="Office Fit-out",
        created_by_id=user.id,
        phase=ProjectPhase.design_development,
    )
    db.add(project)
    db.flush()

    submission = Submission(
        project_id=project.id,
        label="S-001",
        status=SubmissionStatus.in_review,
    )
    db.add(submission)
    db.flush()

    # Group B, 3 stories, sprinklered, no hazmat.
    par = ApplicabilityRecord(
        project_id=project.id,
        submission_id=submission.id,
        occupancy="B",
        construction_type="II-B",
        sprinklered=SprinklerStatus.full,
        height_ft=45.0,
        stories=3,
        area_sqft=12000.0,
        fire_separation_ft=30.0,
        hazardous_materials=False,
    )
    db.add(par)
    db.flush()

    folder = KbFolder(
        organization_id=org.id,
        name="Test Code Pack",
        code_family="SBC",
        version="test",
    )
    db.add(folder)
    db.flush()
    doc = KbDocument(folder_id=folder.id, title="Life Safety — Test", code_family="SBC")
    db.add(doc)
    db.flush()
    version = KbDocumentVersion(
        document_id=doc.id,
        version_label="v1",
        source_filename="test.txt",
        content_type="text/plain",
        storage_key="test/life-safety.txt",
    )
    db.add(version)
    db.flush()

    def _req(key: str, title: str, text: str, predicate: dict) -> KbRequirement:
        chunk = KbChunk(
            document_version_id=version.id,
            chunk_index=0,
            text=text,
            page_number=1,
            section_number=key,
            section_title=title,
            discipline_tags=["fire-life-safety"],
        )
        db.add(chunk)
        db.flush()
        req = KbRequirement(
            document_version_id=version.id,
            chunk_id=chunk.id,
            requirement_key=key,
            summary=text[:120],
            normative_text=text,
            applicability={"discipline": "fire-life-safety"},
            applicability_predicate=predicate,
            discipline_tags=["fire-life-safety"],
            confidence=0.8,
        )
        db.add(req)
        db.flush()
        return req

    universal = _req(
        "1004.1",
        "Occupancy and egress — general",
        "All buildings shall identify occupancy classification and provide conforming exits.",
        {},
    )
    h_only = _req(
        "307.1",
        "Group H hazmat",
        "Group H includes hazardous materials exceeding maximum allowable quantities.",
        {"any": [
            {"eq": {"field": "occupancy", "value": "H"}},
            {"eq": {"field": "hazardous_materials", "value": True}},
        ]},
    )
    high_rise = _req(
        "403.2",
        "High-rise construction",
        "Buildings with occupied floors > 75 ft shall comply with high-rise provisions.",
        {"gt": {"field": "height_ft", "value": 75}},
    )
    unsprinklered_only = _req(
        "1028.1",
        "Unsprinklered egress width",
        "Unsprinklered buildings use 0.3 in/occupant for stair egress.",
        # PAR.sprinklered normalizes to the SprinklerStatus.value string.
        {"eq": {"field": "sprinklered", "value": "none"}},
    )

    db.commit()
    return {
        "org": org,
        "project": project,
        "submission": submission,
        "par": par,
        "requirements": {
            "universal": universal,
            "h_only": h_only,
            "high_rise": high_rise,
            "unsprinklered_only": unsprinklered_only,
        },
    }


def _search_result(req: KbRequirement, score: float = 0.8) -> dict:
    """Shape-match the dict that ``SearchResult.model_dump()`` produces inside
    the review engine's retrieval loop.
    """
    return {
        "source_type": "kb_requirement",
        "source_id": req.id,
        "title": req.summary,
        "snippet": req.normative_text,
        "score": score,
        "metadata": {
            "section_number": req.requirement_key,
            "document_version_id": req.document_version_id,
            "chunk_id": req.chunk_id,
        },
    }


# ---------------------------------------------------------------------------
# The core accuracy assertion
# ---------------------------------------------------------------------------


def test_group_b_submission_drops_group_h_and_high_rise(
    db: Session, seeded: dict
) -> None:
    """On a Group B submission, the verifier must drop H-only and high-rise
    requirements while keeping universal ones. This is the headline T2 claim.
    """
    verifier = ApplicabilityVerifier()
    par = seeded["par"]
    reqs = seeded["requirements"]

    results = [
        _search_result(reqs["universal"]),
        _search_result(reqs["h_only"]),
        _search_result(reqs["high_rise"]),
        _search_result(reqs["unsprinklered_only"]),
    ]

    verified = verifier.verify(db, results, par)

    kept_ids = {r["source_id"] for r in verified.kept}
    dropped_ids = {r["source_id"] for r in verified.dropped}

    # Universal requirement survives.
    assert reqs["universal"].id in kept_ids
    # H-only was dropped — this is the finding we never want to emit.
    assert reqs["h_only"].id in dropped_ids
    # High-rise was dropped — building is only 3 stories, 45 ft.
    assert reqs["high_rise"].id in dropped_ids
    # Unsprinklered-only was dropped — building IS fully sprinklered.
    assert reqs["unsprinklered_only"].id in dropped_ids

    assert verified.stats.kept == 1
    assert verified.stats.dropped == 3
    assert verified.stats.applies == 1
    assert verified.stats.unknown == 0


def test_kept_results_carry_applicability_snapshot(db: Session, seeded: dict) -> None:
    """Every surviving result must carry the PAR snapshot in metadata so the
    ReviewIssue.applicability_snapshot column can be populated downstream.
    """
    verifier = ApplicabilityVerifier()
    results = [_search_result(seeded["requirements"]["universal"])]

    verified = verifier.verify(db, results, seeded["par"])
    assert verified.kept, "universal requirement should have been kept"

    meta = verified.kept[0]["metadata"]
    snapshot = meta.get("applicability_snapshot")
    assert snapshot is not None
    assert snapshot["occupancy"] == "B"
    # SprinklerStatus.full normalizes to its enum .value string ("full").
    assert snapshot["sprinklered"] == "full"
    assert meta["applicability"]["status"] == STATUS_APPLIES


def test_dropped_results_carry_reason(db: Session, seeded: dict) -> None:
    verifier = ApplicabilityVerifier()
    results = [_search_result(seeded["requirements"]["h_only"])]

    verified = verifier.verify(db, results, seeded["par"])
    assert verified.dropped, "H-only requirement should have been dropped"

    meta = verified.dropped[0]["metadata"]
    assert meta["applicability"]["status"] == STATUS_DROPPED
    assert meta["applicability"]["reason"], "drop reason must be populated"


def test_missing_par_field_marks_unknown_and_keeps(db: Session, seeded: dict) -> None:
    """A predicate that references a field the PAR hasn't filled must not hard-
    drop the requirement; it should mark it unknown so synthesis can cap
    confidence and the reviewer can supply the missing field.
    """
    # Author a synthetic requirement whose predicate references a PAR field
    # the seed deliberately didn't fill (construction_type is filled — use
    # `area_sqft > 99999` on a PAR where we strip the field to simulate
    # missingness). We'll pass a modified PAR dict rather than mutating the ORM row.
    req = seeded["requirements"]["universal"]
    # Swap predicate for one that needs a field we'll omit from the PAR snapshot.
    req.applicability_predicate = {"gt": {"field": "fire_separation_ft", "value": 100}}
    db.flush()

    # Build a PAR snapshot that does NOT set fire_separation_ft.
    par_dict = {"occupancy": "B", "sprinklered": True, "stories": 3}
    verifier = ApplicabilityVerifier()
    verified = verifier.verify(db, [_search_result(req)], par_dict)

    assert len(verified.kept) == 1
    meta = verified.kept[0]["metadata"]
    assert meta["applicability"]["status"] == STATUS_UNKNOWN
    assert "fire_separation_ft" in meta["applicability"]["unknown_fields"]


def test_non_requirement_results_pass_through_untouched(
    db: Session, seeded: dict
) -> None:
    """kb_chunk hits carry advisory content; the verifier must not drop them
    just because they lack a predicate.
    """
    verifier = ApplicabilityVerifier()
    chunk_result = {
        "source_type": "kb_chunk",
        "source_id": "chunk-xyz",
        "title": "Design guidance",
        "snippet": "Consider smoke control per engineered design.",
        "score": 0.5,
        "metadata": {"page_number": 4},
    }

    verified = verifier.verify(db, [chunk_result], seeded["par"])
    assert len(verified.kept) == 1
    assert verified.kept[0]["source_id"] == "chunk-xyz"
    assert verified.kept[0]["metadata"]["applicability"]["status"] == STATUS_APPLIES


# ---------------------------------------------------------------------------
# par_for_review_run resolution
# ---------------------------------------------------------------------------


def test_par_for_review_run_prefers_submission_scope(
    db: Session, seeded: dict
) -> None:
    submission = seeded["submission"]
    resolved = par_for_review_run(db, submission.id)
    assert resolved is not None
    assert resolved.submission_id == submission.id


def test_par_for_review_run_falls_back_to_project_par(
    db: Session, seeded: dict
) -> None:
    # Delete the submission-scoped PAR and insert a project-level default.
    db.delete(seeded["par"])
    db.flush()

    project_par = ApplicabilityRecord(
        project_id=seeded["project"].id,
        submission_id=None,
        occupancy="B",
    )
    db.add(project_par)
    db.commit()

    resolved = par_for_review_run(db, seeded["submission"].id)
    assert resolved is not None
    assert resolved.submission_id is None
    assert resolved.occupancy == "B"


def test_par_for_review_run_handles_legacy_no_submission(db: Session) -> None:
    # Legacy session-based reviews: submission_id is None → no PAR resolves.
    assert par_for_review_run(db, None) is None
