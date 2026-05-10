"""End-to-end API tests for Track T1 V2 routes.

Boots a FastAPI TestClient against an in-memory SQLite database and
exercises the project → submission → PAR → finding-decision path.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db import session as session_module
from app.db.session import get_db


@pytest.fixture
def client() -> TestClient:
    # Shared in-memory database across all connections for the lifetime of
    # this test (StaticPool gives one connection; check_same_thread=False
    # lets FastAPI's thread pool reuse it).
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, future=True)

    # Swap the production engine/SessionLocal so main.py's @app.on_event
    # startup creates tables + dev context on *this* engine.
    orig_engine = session_module.engine
    orig_session_local = session_module.SessionLocal
    session_module.engine = engine
    session_module.SessionLocal = TestingSession

    # Import app only after the engine swap so startup binds correctly.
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
            yield c
    finally:
        app.dependency_overrides.clear()
        session_module.engine = orig_engine
        session_module.SessionLocal = orig_session_local
        engine.dispose()


def test_full_project_submission_par_flow(client: TestClient) -> None:
    # Create a jurisdiction.
    r = client.post(
        "/api/jurisdictions",
        json={"code": "US-NY-NYC", "name": "New York City"},
    )
    assert r.status_code == 200, r.text
    jur_id = r.json()["id"]

    # Create a code edition.
    r = client.post(
        "/api/code-editions",
        json={
            "family": "IBC",
            "year": 2021,
            "jurisdiction_id": jur_id,
            "label": "IBC 2021 (NYC)",
        },
    )
    assert r.status_code == 200, r.text
    edition_id = r.json()["id"]

    # Create a project.
    r = client.post(
        "/api/projects",
        json={
            "name": "Mercy Hospital — Phase 2",
            "project_number": "2026-0142",
            "address": "300 W 22nd St, New York, NY",
            "jurisdiction_id": jur_id,
            "code_edition_id": edition_id,
            "phase": "construction_documents",
            "owner_name": "Mercy Health",
        },
    )
    assert r.status_code == 200, r.text
    project = r.json()
    project_id = project["id"]
    assert project["name"] == "Mercy Hospital — Phase 2"
    assert len(project["members"]) == 1
    assert project["members"][0]["role"] == "owner"

    # List projects.
    r = client.get("/api/projects")
    assert r.status_code == 200
    assert any(p["id"] == project_id for p in r.json())

    # Create a submission (auto-labelled).
    r = client.post(
        "/api/submissions",
        json={"project_id": project_id, "description": "100% CDs"},
    )
    assert r.status_code == 200, r.text
    sub = r.json()
    assert sub["label"] == "S-001"

    # Second submission auto-increments.
    r = client.post("/api/submissions", json={"project_id": project_id})
    assert r.status_code == 200
    assert r.json()["label"] == "S-002"

    # Upsert PAR on the first submission.
    first_sub_id = sub["id"]
    r = client.put(
        f"/api/submissions/{first_sub_id}/par",
        json={
            "occupancy": "I-2",
            "construction_type": "I-A",
            "sprinklered": "full",
            "mixed_occupancy_method": "separated",
            "height_ft": 85.0,
            "stories": 6,
            "area_sqft": 120000.0,
            "fire_separation_ft": 30.0,
        },
    )
    assert r.status_code == 200, r.text
    par = r.json()
    assert par["occupancy"] == "I-2"
    assert par["completeness_score"] == 1.0
    assert par["status"] == "draft"

    # Mark PAR ready.
    r = client.put(
        f"/api/submissions/{first_sub_id}/par",
        json={"status": "ready"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ready"

    # Read back.
    r = client.get(f"/api/submissions/{first_sub_id}/par")
    assert r.status_code == 200
    assert r.json()["status"] == "ready"


def test_copy_par_from_project(client: TestClient) -> None:
    # Create project.
    r = client.post("/api/projects", json={"name": "Office TI"})
    project_id = r.json()["id"]

    # Write a project-level PAR.
    r = client.put(
        f"/api/projects/{project_id}/par",
        json={"occupancy": "B", "sprinklered": "full", "construction_type": "II-B"},
    )
    assert r.status_code == 200
    assert r.json()["occupancy"] == "B"

    # Create submission, copy from project.
    r = client.post("/api/submissions", json={"project_id": project_id})
    sub_id = r.json()["id"]

    r = client.post(f"/api/submissions/{sub_id}/par/copy-from-project")
    assert r.status_code == 200
    par = r.json()
    assert par["occupancy"] == "B"
    assert par["sprinklered"] == "full"
    assert par["submission_id"] == sub_id


def test_submissions_scoped_to_project(client: TestClient) -> None:
    # Two projects, one submission each.
    r = client.post("/api/projects", json={"name": "Project A"})
    pa = r.json()["id"]
    r = client.post("/api/projects", json={"name": "Project B"})
    pb = r.json()["id"]

    client.post("/api/submissions", json={"project_id": pa})
    client.post("/api/submissions", json={"project_id": pb})

    r = client.get("/api/submissions", params={"project_id": pa})
    assert len(r.json()) == 1
    assert r.json()[0]["project_id"] == pa


def test_duplicate_submission_label_rejected(client: TestClient) -> None:
    r = client.post("/api/projects", json={"name": "Project A"})
    pid = r.json()["id"]

    r = client.post(
        "/api/submissions", json={"project_id": pid, "label": "S-CUSTOM"}
    )
    assert r.status_code == 200

    r = client.post(
        "/api/submissions", json={"project_id": pid, "label": "S-CUSTOM"}
    )
    assert r.status_code == 409


def test_legacy_sessions_route_still_works(client: TestClient) -> None:
    """Track T1 is additive — /api/sessions must keep working."""
    r = client.get("/api/sessions")
    assert r.status_code == 200
    assert isinstance(r.json(), list)

    r = client.post("/api/sessions", json={"name": "Legacy smoke"})
    assert r.status_code == 200
    assert r.json()["name"] == "Legacy smoke"
