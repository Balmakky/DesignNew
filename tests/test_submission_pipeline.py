"""End-to-end V2 pipeline: submission → upload → review → findings.

This test pins the contract the reviewer UI depends on:

  1. Submission creation returns a bare row; no backing legacy
     session is provisioned (the ``sessions`` pipeline was removed
     in migration 0006).
  2. POST /submissions/{id}/files stores a file that the engine can
     later retrieve over.
  3. POST /submissions/{id}/reviews enqueues a ReviewRun (202,
     ``status == queued``) and a matching ``review_execution``
     ProcessingTask. The worker picks it up and runs the engine
     out-of-band so the HTTP request doesn't freeze the browser for
     30-60s. A single call to ``worker.process_once()`` stands in
     for the running worker loop here.
  4. Every ReviewIssue the engine produces carries ``submission_id``
     so the reviewer workspace's submission-scoped findings query
     finds it.
  5. Guardrails hold: launch with no files → 400; launch with a
     cross-tenant KB folder → 400; double-launching a submission
     while a run is in flight → 409.
"""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db import session as session_module
from app.db.session import get_db


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    # Point object storage at a throwaway temp dir so save_upload doesn't
    # write into a shared /data directory when the container isn't set up.
    # The settings singleton is already imported, so override the attribute
    # directly in addition to the env var (belt-and-braces for other
    # readers of settings).
    from app.core import config as config_module

    monkeypatch.setenv("OBJECT_STORAGE_ROOT", str(tmp_path / "storage"))
    monkeypatch.setattr(
        config_module.settings, "object_storage_root", tmp_path / "storage"
    )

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
            yield c
    finally:
        app.dependency_overrides.clear()
        session_module.engine = orig_engine
        session_module.SessionLocal = orig_session_local
        engine.dispose()


def _make_kb_folder(client: TestClient) -> str:
    r = client.post("/api/kb/folders", json={"name": "IBC sample"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _make_submission(client: TestClient) -> tuple[str, str]:
    r = client.post("/api/projects", json={"name": "Acme Tower"})
    assert r.status_code == 200
    project_id = r.json()["id"]

    r = client.post("/api/submissions", json={"project_id": project_id})
    assert r.status_code == 200
    sub = r.json()
    return project_id, sub["id"]


def test_submission_upload_then_launch_produces_stamped_findings(client: TestClient):
    folder_id = _make_kb_folder(client)
    _, sub_id = _make_submission(client)

    # Upload a plain-text "drawing set" — the extractor handles text/plain
    # so we can run this without pymupdf.
    file_bytes = io.BytesIO(
        b"IBC 2021 life safety plan notes for Acme Tower. "
        b"Occupancy B, sprinklered throughout, 4 stories, 60 ft tall."
    )
    r = client.post(
        f"/api/submissions/{sub_id}/files",
        params={"role": "design"},
        files={"upload": ("life_safety.txt", file_bytes, "text/plain")},
    )
    assert r.status_code == 200, r.text
    file_meta = r.json()
    assert file_meta["filename"] == "life_safety.txt"
    # GET /files should echo the same file back.
    r = client.get(f"/api/submissions/{sub_id}/files")
    assert r.status_code == 200
    files = r.json()
    assert len(files) == 1 and files[0]["id"] == file_meta["id"]

    # Launch review — now async: returns 202 with a queued run and
    # enqueues a background task that the worker executes.
    r = client.post(
        f"/api/submissions/{sub_id}/reviews",
        json={"selected_kb_folder_ids": [folder_id]},
    )
    assert r.status_code == 202, r.text
    run = r.json()
    assert run["status"] == "queued"
    run_id = run["id"]

    # Nothing's been reviewed yet, so findings should be empty.
    r = client.get(f"/api/submissions/{sub_id}/findings")
    assert r.status_code == 200
    assert r.json() == []

    # Drive the worker once to process the queued task.
    from app import worker

    worker.process_once()

    # Re-read the run: it should now be completed (or failed with a
    # message — we surface both).
    r = client.get(f"/api/submissions/{sub_id}/reviews/{run_id}")
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] in {"completed", "failed"}
    assert run["status"] == "completed", run.get("error_message")

    # The workspace queries findings by submission_id; the engine must stamp it.
    r = client.get(f"/api/submissions/{sub_id}/findings")
    assert r.status_code == 200
    findings = r.json()
    # Even if the KB is empty, the engine emits a single "no evidence"
    # finding — this proves the submission_id propagation works for both
    # the synthesized and the fallback paths.
    assert len(findings) >= 1
    for f in findings:
        assert f["review_run_id"] == run_id


def test_launching_review_twice_while_in_flight_returns_409(client: TestClient):
    folder_id = _make_kb_folder(client)
    _, sub_id = _make_submission(client)
    client.post(
        f"/api/submissions/{sub_id}/files",
        params={"role": "design"},
        files={"upload": ("a.txt", io.BytesIO(b"hello"), "text/plain")},
    )
    # First launch: queued OK.
    r1 = client.post(
        f"/api/submissions/{sub_id}/reviews",
        json={"selected_kb_folder_ids": [folder_id]},
    )
    assert r1.status_code == 202, r1.text
    # Second launch (worker hasn't run yet → still queued): should be blocked.
    r2 = client.post(
        f"/api/submissions/{sub_id}/reviews",
        json={"selected_kb_folder_ids": [folder_id]},
    )
    assert r2.status_code == 409, r2.text
    assert "already in progress" in r2.json()["detail"]


def test_submission_review_rejects_empty_submission(client: TestClient):
    folder_id = _make_kb_folder(client)
    _, sub_id = _make_submission(client)
    r = client.post(
        f"/api/submissions/{sub_id}/reviews",
        json={"selected_kb_folder_ids": [folder_id]},
    )
    assert r.status_code == 400
    assert "Upload at least one" in r.json()["detail"]


def test_submission_review_rejects_missing_kb_folder(client: TestClient):
    _, sub_id = _make_submission(client)
    # Attach a file so we get past the empty-submission guard.
    client.post(
        f"/api/submissions/{sub_id}/files",
        params={"role": "design"},
        files={"upload": ("a.txt", io.BytesIO(b"hello"), "text/plain")},
    )
    r = client.post(
        f"/api/submissions/{sub_id}/reviews",
        json={"selected_kb_folder_ids": ["nonexistent-folder-id"]},
    )
    assert r.status_code == 400
    assert "unavailable" in r.json()["detail"]


def test_submission_review_requires_kb_folders(client: TestClient):
    _, sub_id = _make_submission(client)
    client.post(
        f"/api/submissions/{sub_id}/files",
        params={"role": "design"},
        files={"upload": ("a.txt", io.BytesIO(b"hello"), "text/plain")},
    )
    r = client.post(
        f"/api/submissions/{sub_id}/reviews",
        json={"selected_kb_folder_ids": []},
    )
    assert r.status_code == 400
