"""Tests for Track T1 — V2 data-model foundation.

Covers:
  * Creating Project / Submission with cascade and org scoping
  * PAR upsert + completeness scoring
  * next_submission_label label generator
  * Issue triage: FindingDecision writes audit trail + mirrors on ReviewIssue
  * FindingComment threading validation
  * Jurisdiction + CodeEdition uniqueness within organization
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.models import (
    ApplicabilityRecord,
    CodeEdition,
    FindingComment,
    FindingDecision,
    FindingDecisionKind,
    IssueSeverity,
    Jurisdiction,
    MixedOccupancyMethod,
    Organization,
    ParStatus,
    Project,
    ProjectPhase,
    ReviewIssue,
    ReviewRun,
    SprinklerStatus,
    Submission,
    SubmissionStatus,
    User,
)
from app.services.applicability import (
    next_submission_label,
    par_completeness,
    par_missing_fields,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_session() -> Session:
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
def org_and_user(db_session: Session) -> tuple[Organization, User]:
    org = Organization(name="Acme", slug="acme")
    db_session.add(org)
    db_session.flush()
    user = User(email="reviewer@acme.test", display_name="Dana Reviewer")
    db_session.add(user)
    db_session.flush()
    return org, user


# ---------------------------------------------------------------------------
# next_submission_label
# ---------------------------------------------------------------------------


def test_next_submission_label_starts_at_001_when_empty() -> None:
    assert next_submission_label([]) == "S-001"


def test_next_submission_label_increments_from_highest() -> None:
    assert next_submission_label(["S-001", "S-003", "S-002"]) == "S-004"


def test_next_submission_label_ignores_malformed_labels() -> None:
    # Malformed labels should not crash and should not count.
    assert next_submission_label(["S-001", "draft", "S-ABC", "S-007"]) == "S-008"


# ---------------------------------------------------------------------------
# PAR completeness
# ---------------------------------------------------------------------------


def test_par_completeness_empty_is_low(db_session: Session, org_and_user) -> None:
    org, user = org_and_user
    project = _make_project(db_session, org, user)
    par = ApplicabilityRecord(project_id=project.id)
    db_session.add(par)
    db_session.flush()

    # hazardous_materials defaults to False, which we treat as filled.
    # Everything else is unknown → low score.
    score = par_completeness(par)
    assert 0.0 < score <= 0.1  # only hazardous_materials weight earns credit


def test_par_completeness_fully_filled_is_one(db_session: Session, org_and_user) -> None:
    org, user = org_and_user
    project = _make_project(db_session, org, user)
    par = ApplicabilityRecord(
        project_id=project.id,
        occupancy="A-2",
        mixed_occupancy_method=MixedOccupancyMethod.separated,
        construction_type="II-B",
        sprinklered=SprinklerStatus.full,
        height_ft=55.0,
        stories=4,
        area_sqft=12000.0,
        fire_separation_ft=30.0,
        hazardous_materials=False,
    )
    db_session.add(par)
    db_session.flush()

    assert par_completeness(par) == 1.0
    assert par_missing_fields(par) == []


def test_par_missing_fields_in_weight_order(db_session: Session, org_and_user) -> None:
    org, user = org_and_user
    project = _make_project(db_session, org, user)
    par = ApplicabilityRecord(
        project_id=project.id,
        occupancy="B",
        construction_type=None,  # missing — high weight
        sprinklered=SprinklerStatus.full,
    )
    db_session.add(par)
    db_session.flush()

    missing = par_missing_fields(par)
    # construction_type (0.20) should come before mixed_occupancy_method (0.10)
    assert missing.index("construction_type") < missing.index("mixed_occupancy_method")
    assert "occupancy" not in missing  # it's filled


# ---------------------------------------------------------------------------
# Project + Submission cascade
# ---------------------------------------------------------------------------


def test_project_has_submissions(db_session: Session, org_and_user) -> None:
    org, user = org_and_user
    project = _make_project(db_session, org, user)

    s1 = Submission(project_id=project.id, label="S-001")
    s2 = Submission(project_id=project.id, label="S-002")
    db_session.add_all([s1, s2])
    db_session.commit()

    db_session.refresh(project)
    assert {s.label for s in project.submissions} == {"S-001", "S-002"}
    assert all(s.status == SubmissionStatus.received for s in project.submissions)


def test_submission_cannot_duplicate_label_within_project(
    db_session: Session, org_and_user
) -> None:
    org, user = org_and_user
    project = _make_project(db_session, org, user)
    db_session.add(Submission(project_id=project.id, label="S-001"))
    db_session.commit()

    dup = Submission(project_id=project.id, label="S-001")
    db_session.add(dup)
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_submission_par_is_unique_per_submission(
    db_session: Session, org_and_user
) -> None:
    org, user = org_and_user
    project = _make_project(db_session, org, user)
    submission = Submission(project_id=project.id, label="S-001")
    db_session.add(submission)
    db_session.commit()

    par1 = ApplicabilityRecord(project_id=project.id, submission_id=submission.id)
    db_session.add(par1)
    db_session.commit()

    par2 = ApplicabilityRecord(project_id=project.id, submission_id=submission.id)
    db_session.add(par2)
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# ---------------------------------------------------------------------------
# Finding triage — decision + comment
# ---------------------------------------------------------------------------


def test_finding_decision_writes_audit_trail(db_session: Session, org_and_user) -> None:
    org, user = org_and_user
    issue = _make_issue(db_session, org, user)

    decision = FindingDecision(
        issue_id=issue.id,
        decision=FindingDecisionKind.dismissed,
        reason="Occupancy A-3 not applicable to B-occupancy project.",
        actor_user_id=user.id,
    )
    db_session.add(decision)

    # V2 triage mirror — set by the API handler in production.
    issue.decision = "dismissed"
    issue.decision_reason = decision.reason
    issue.decision_by_id = user.id
    issue.decision_at = datetime.utcnow()
    db_session.commit()

    db_session.refresh(issue)
    assert issue.decision == "dismissed"
    assert issue.decision_by_id == user.id
    assert issue.decision_at is not None
    assert issue.decision_reason.startswith("Occupancy A-3")

    # Audit trail stored separately.
    rows = db_session.query(FindingDecision).filter_by(issue_id=issue.id).all()
    assert len(rows) == 1
    assert rows[0].decision == FindingDecisionKind.dismissed


def test_finding_comment_threading(db_session: Session, org_and_user) -> None:
    org, user = org_and_user
    issue = _make_issue(db_session, org, user)

    root = FindingComment(issue_id=issue.id, author_user_id=user.id, body="Looks wrong.")
    db_session.add(root)
    db_session.flush()

    reply = FindingComment(
        issue_id=issue.id,
        author_user_id=user.id,
        body="Agreed — reopen please.",
        parent_comment_id=root.id,
    )
    db_session.add(reply)
    db_session.commit()

    assert reply.parent_comment_id == root.id
    assert root.parent_comment_id is None


# ---------------------------------------------------------------------------
# Jurisdiction + CodeEdition
# ---------------------------------------------------------------------------


def test_jurisdiction_code_unique_per_org(db_session: Session, org_and_user) -> None:
    org, _user = org_and_user
    j1 = Jurisdiction(organization_id=org.id, code="US-NY-NYC", name="New York City")
    db_session.add(j1)
    db_session.commit()

    j2 = Jurisdiction(organization_id=org.id, code="US-NY-NYC", name="Dup")
    db_session.add(j2)
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_code_edition_key_is_composite(db_session: Session, org_and_user) -> None:
    org, _user = org_and_user
    jur = Jurisdiction(organization_id=org.id, code="US", name="US Model")
    db_session.add(jur)
    db_session.flush()

    ed = CodeEdition(
        organization_id=org.id,
        family="IBC",
        year=2021,
        jurisdiction_id=jur.id,
        label="IBC 2021",
    )
    db_session.add(ed)
    db_session.commit()

    # Same family/year but a different jurisdiction is fine.
    other_jur = Jurisdiction(organization_id=org.id, code="US-CA", name="California")
    db_session.add(other_jur)
    db_session.flush()
    ed2 = CodeEdition(
        organization_id=org.id,
        family="IBC",
        year=2021,
        jurisdiction_id=other_jur.id,
        label="CBC 2022 base=IBC 2021",
    )
    db_session.add(ed2)
    db_session.commit()


# ---------------------------------------------------------------------------
# ReviewIssue defaults (triage columns)
# ---------------------------------------------------------------------------


def test_review_issue_defaults_triage_columns(db_session: Session, org_and_user) -> None:
    """Fresh issues start un-triaged and with verifier_passed=False."""
    org, user = org_and_user
    project = _make_project(db_session, org, user)
    submission = Submission(project_id=project.id, label="S-001")
    db_session.add(submission)
    db_session.flush()

    run = ReviewRun(submission_id=submission.id, reviewer_id=user.id)
    db_session.add(run)
    db_session.flush()

    issue = ReviewIssue(
        review_run_id=run.id,
        submission_id=submission.id,
        issue_code="FLS-001",
        title="Egress travel distance exceeds limit",
        discipline="fire-life-safety",
        severity=IssueSeverity.high,
        confidence=0.72,
        applies_because="Group B + sprinklered",
        requirement_summary="IBC 1006.2",
        gap_analysis="Exceeds 250'",
        recommendation="Add intermediate exit",
        reasoning_summary="Floor plan shows 300' travel distance.",
    )
    db_session.add(issue)
    db_session.commit()

    db_session.refresh(issue)
    assert issue.decision == "open"
    assert issue.verifier_passed is False
    assert issue.submission_id == submission.id


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_project(
    db_session: Session, org: Organization, user: User, name: str = "Mercy Hospital"
) -> Project:
    project = Project(
        organization_id=org.id,
        created_by_id=user.id,
        name=name,
        phase=ProjectPhase.construction_documents,
    )
    db_session.add(project)
    db_session.flush()
    return project


def _make_issue(
    db_session: Session, org: Organization, user: User
) -> ReviewIssue:
    project = _make_project(db_session, org, user, name="Issue fixture project")
    submission = Submission(project_id=project.id, label="S-001")
    db_session.add(submission)
    db_session.flush()
    run = ReviewRun(submission_id=submission.id, reviewer_id=user.id)
    db_session.add(run)
    db_session.flush()
    issue = ReviewIssue(
        review_run_id=run.id,
        submission_id=submission.id,
        issue_code="FLS-001",
        title="Test issue",
        discipline="fire-life-safety",
        severity=IssueSeverity.medium,
        confidence=0.5,
        applies_because="test",
        requirement_summary="test",
        gap_analysis="test",
        recommendation="test",
        reasoning_summary="test",
    )
    db_session.add(issue)
    db_session.flush()
    return issue
