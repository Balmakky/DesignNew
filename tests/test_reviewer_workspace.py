"""Integration test for the reviewer workspace API surface (Track T4).

Exercises ``GET /submissions/{id}/findings`` + ``POST /findings/{id}/decisions``
end-to-end against an in-memory SQLite stand-in for Postgres. We rely on
FastAPI dependency overrides to inject both the DB and the auth context,
which keeps us from mutating module-level state at import time.

We deliberately don't run the real review engine — that path needs
embeddings and an LLM provider. Instead we seed fabricated
``ReviewIssue`` rows carrying realistic grounding + applicability JSON
and assert the API serialises them faithfully.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.main import app
from app.api.deps import current_auth
from app.db.session import get_db
from app.models import (
    IssueSeverity,
    IssueStatus,
    Membership,
    Organization,
    ProcessingStatus,
    Project,
    ProjectPhase,
    ReviewIssue,
    ReviewRun,
    Submission,
    SubmissionStatus,
    User,
)
from app.services.auth import AuthContext


@pytest.fixture()
def seeded_client():
    """Return a TestClient backed by an in-memory SQLite DB pre-seeded
    with one org, one user, one project/submission, and two findings
    (one grounded, one ungrounded)."""

    engine = create_engine(
        "sqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, future=True)

    org_id: str
    user_id: str
    submission_id: str

    with SessionLocal() as db:
        org = Organization(name="Acme Reviewers", slug="acme")
        db.add(org)
        db.flush()
        user = User(email="dana@example.com", display_name="Dana Reviewer")
        db.add(user)
        db.flush()
        db.add(Membership(organization_id=org.id, user_id=user.id, role="admin"))

        project = Project(
            name="Riverside Offices",
            organization_id=org.id,
            created_by_id=user.id,
            phase=ProjectPhase.construction_documents,
        )
        db.add(project)
        db.flush()

        submission = Submission(
            project_id=project.id,
            label="S-001",
            received_at=datetime.utcnow(),
            status=SubmissionStatus.in_review,
        )
        db.add(submission)
        db.flush()

        run = ReviewRun(
            submission_id=submission.id,
            selected_kb_folder_ids=[],
            status=ProcessingStatus.completed,
            stage="completed",
            progress=100,
        )
        db.add(run)
        db.flush()

        grounded = ReviewIssue(
            review_run_id=run.id,
            submission_id=submission.id,
            issue_code="CIQ-0001",
            title="Stair enclosure rating per Section 1020.1",
            discipline="fire_life_safety",
            severity=IssueSeverity.high,
            confidence=0.82,
            status=IssueStatus.open,
            applies_because="Group B office per PAR.",
            requirement_summary="Section 1020.1 requires a 2-hour rated stair enclosure.",
            gap_analysis="Drawings reviewed.",
            recommendation="Confirm rating on sheet A-301.",
            reasoning_summary="Synthesised and grounded.",
            verifier_passed=True,
            clause_quote="Section 1020.1 requires a 2-hour rated stair enclosure.",
            applicability_snapshot={"occupancy": "B", "stories": 3},
            grounding_report={
                "grounded": True,
                "best_quote": "Section 1020.1 requires a 2-hour rated stair enclosure.",
                "claims": [
                    {"text": "Section 1020.1", "grounded": True, "quote": "..."},
                    {"text": "2-hour", "grounded": True, "quote": "..."},
                ],
                "ungrounded": [],
            },
            decision="open",
        )
        ungrounded = ReviewIssue(
            review_run_id=run.id,
            submission_id=submission.id,
            issue_code="CIQ-0002",
            title="Fabricated corridor width",
            discipline="egress",
            severity=IssueSeverity.medium,
            confidence=0.48,
            status=IssueStatus.needs_more_info,
            applies_because="Group B office per PAR.",
            requirement_summary="Corridor shall be 60 inches wide.",
            gap_analysis="Sheet does not show width.",
            recommendation="Provide dim string on plan.",
            reasoning_summary=(
                "Citation grounding failed: the cited passage does not contain "
                "the following specifics used in this finding: 60 inches."
            ),
            verifier_passed=False,
            clause_quote=None,
            applicability_snapshot={"occupancy": "B"},
            grounding_report={
                "grounded": False,
                "best_quote": None,
                "claims": [{"text": "60 inches", "grounded": False, "quote": None}],
                "ungrounded": ["60 inches"],
            },
            decision="open",
        )
        db.add_all([grounded, ungrounded])
        db.commit()

        org_id = org.id
        user_id = user.id
        submission_id = submission.id

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_auth():
        db = SessionLocal()
        try:
            org = db.get(Organization, org_id)
            user = db.get(User, user_id)
            return AuthContext(user=user, organization=org)
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[current_auth] = _override_auth

    client = TestClient(app)
    client.submission_id = submission_id  # type: ignore[attr-defined]
    try:
        yield client
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_findings_endpoint_returns_both_findings(seeded_client):
    resp = seeded_client.get(
        f"/api/submissions/{seeded_client.submission_id}/findings"
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data) == 2
    codes = {f["issue_code"] for f in data}
    assert codes == {"CIQ-0001", "CIQ-0002"}


def test_findings_include_grounding_and_applicability(seeded_client):
    resp = seeded_client.get(
        f"/api/submissions/{seeded_client.submission_id}/findings"
    )
    assert resp.status_code == 200

    by_code = {f["issue_code"]: f for f in resp.json()}

    grounded = by_code["CIQ-0001"]
    assert grounded["verifier_passed"] is True
    assert grounded["grounding_report"]["grounded"] is True
    assert grounded["grounding_report"]["ungrounded"] == []
    assert grounded["applicability_snapshot"]["occupancy"] == "B"
    assert grounded["clause_quote"].startswith("Section 1020.1")

    ungrounded = by_code["CIQ-0002"]
    assert ungrounded["verifier_passed"] is False
    assert "60 inches" in ungrounded["grounding_report"]["ungrounded"]
    assert ungrounded["clause_quote"] is None


def test_decision_records_round_trip(seeded_client):
    findings = seeded_client.get(
        f"/api/submissions/{seeded_client.submission_id}/findings"
    ).json()
    target = next(f for f in findings if f["issue_code"] == "CIQ-0001")

    resp = seeded_client.post(
        f"/api/findings/{target['id']}/decisions",
        json={"decision": "accepted", "reason": "Sheet A-301 confirms rating."},
    )
    assert resp.status_code == 200, resp.text

    updated = seeded_client.get(
        f"/api/submissions/{seeded_client.submission_id}/findings"
    ).json()
    target_after = next(f for f in updated if f["issue_code"] == "CIQ-0001")
    assert target_after["decision"] == "accepted"
    assert target_after["decision_reason"] == "Sheet A-301 confirms rating."

    trail = seeded_client.get(f"/api/findings/{target['id']}/decisions").json()
    assert len(trail) == 1
    assert trail[0]["decision"] == "accepted"
