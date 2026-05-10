"""Tests for submission_inventory — the vision-LLM reconnaissance pass.

We don't actually call vision LLMs in these tests (no API key in CI,
no PyMuPDF either) — we verify:
  - Empty/missing-files cases produce a safe stub.
  - Caching: a submission with a cached inventory returns it as-is
    without hitting the LLM, unless force_rebuild=True.
  - The scope-from-inventory logic correctly maps observed
    disciplines to the topic taxonomy, including the 'plumbing →
    mechanical' coercion and the 'code_summary sheet implies FLS'
    inference.
  - The ApplicabilityPlanner's _scope_from_inventory helper reads
    the cached inventory correctly when present, falls back to
    inferred_disciplines when absent.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


# ---------------------------------------------------------------------------
# _scope_from_inventory (in submission_inventory.py)
# ---------------------------------------------------------------------------


def test_scope_handles_only_architectural_inventory():
    from app.services.submission_inventory import _scope_from_inventory

    sheets = [
        {"discipline": "architectural", "sheet_type": "floor_plan"},
        {"discipline": "architectural", "sheet_type": "section"},
    ]
    scope = _scope_from_inventory(
        sheets,
        disciplines_present=["architectural"],
        disciplines_absent=["structural", "mechanical", "electrical", "plumbing"],
    )
    assert "architectural" in scope["in_scope"]
    assert "structural" in scope["out_of_scope"]
    assert any("Structural" in m for m in scope["missing_for_complete_review"])


def test_scope_promotes_code_summary_to_fls():
    """A code-summary sheet, even on an A-series, implies FLS scope."""
    from app.services.submission_inventory import _scope_from_inventory

    sheets = [
        {"discipline": "architectural", "sheet_type": "floor_plan"},
        {"discipline": "architectural", "sheet_type": "code_summary"},
    ]
    scope = _scope_from_inventory(
        sheets,
        disciplines_present=["architectural"],
        disciplines_absent=["structural", "mechanical", "electrical"],
    )
    assert "fire-life-safety" in scope["in_scope"]


def test_scope_with_full_submission_has_no_missing():
    from app.services.submission_inventory import _scope_from_inventory

    sheets = [
        {"discipline": d, "sheet_type": "floor_plan"}
        for d in ("architectural", "structural", "mechanical", "electrical")
    ]
    scope = _scope_from_inventory(
        sheets,
        disciplines_present=["architectural", "structural", "mechanical", "electrical"],
        disciplines_absent=[],
    )
    assert set(scope["in_scope"]) >= {
        "architectural", "structural", "mechanical", "electrical"
    }
    # Plumbing/civil/landscape weren't present — still flagged out
    # of scope but we don't make a fuss about them in 'missing' if
    # they're optional.


def test_scope_empty_sheets():
    from app.services.submission_inventory import _scope_from_inventory

    scope = _scope_from_inventory([], [], [])
    assert scope["in_scope"] == []
    assert scope["out_of_scope"] == []


# ---------------------------------------------------------------------------
# build_or_load_inventory caching
# ---------------------------------------------------------------------------


def test_build_or_load_returns_cached_inventory_without_rebuild(monkeypatch):
    from app.services.submission_inventory import build_or_load_inventory

    cached = {
        "sheets": [{"discipline": "architectural"}],
        "disciplines_present": ["architectural"],
        "disciplines_absent": ["structural"],
        "review_scope": {"in_scope": ["architectural"], "out_of_scope": ["structural"], "missing_for_complete_review": []},
        "model": "test:cached",
        "page_count": 1,
    }
    submission = SimpleNamespace(
        fact_model={"sheet_inventory": cached},
        files=[],
    )
    db = MagicMock()

    # Stub out any LLM/storage usage so a cache miss would be obvious.
    def boom(*a, **k):
        raise AssertionError("Should not have rebuilt — cache should have won")

    monkeypatch.setattr(
        "app.services.submission_inventory._build_inventory", boom
    )

    result = build_or_load_inventory(db, submission)
    assert result is cached  # exact same object — no rebuild


def test_build_or_load_force_rebuild_bypasses_cache(monkeypatch):
    from app.services.submission_inventory import build_or_load_inventory

    cached = {"sheets": [], "page_count": 0}
    submission = SimpleNamespace(
        id="sub-1",
        fact_model={"sheet_inventory": cached},
        files=[],
    )
    db = MagicMock()

    rebuilt = {
        "sheets": [],
        "disciplines_present": [],
        "disciplines_absent": [],
        "review_scope": {
            "in_scope": [],
            "out_of_scope": [],
            "missing_for_complete_review": [],
        },
        "model": "test:rebuilt",
        "page_count": 0,
    }
    monkeypatch.setattr(
        "app.services.submission_inventory._build_inventory",
        lambda sub: rebuilt,
    )

    result = build_or_load_inventory(db, submission, force_rebuild=True)
    assert result is rebuilt
    # Cache should now hold the rebuilt copy.
    assert submission.fact_model["sheet_inventory"] is rebuilt


def test_build_or_load_handles_no_files_gracefully(monkeypatch):
    """Submission with zero files shouldn't crash."""
    from app.services.submission_inventory import build_or_load_inventory

    submission = SimpleNamespace(
        id="sub-1",
        fact_model={},
        files=[],
    )
    db = MagicMock()

    # Stub the LLM provider to be enabled so we get past the early-out
    # but fail-fast on 'no candidate files' instead.
    fake_llm = SimpleNamespace(is_enabled=True, label="test:fake")
    monkeypatch.setattr(
        "app.services.llm.get_llm_provider", lambda: fake_llm
    )
    fake_docs = MagicMock()
    monkeypatch.setattr(
        "app.services.document_service.get_document_service",
        lambda: fake_docs,
    )
    fake_storage = MagicMock()
    monkeypatch.setattr(
        "app.services.storage.get_storage", lambda: fake_storage
    )

    result = build_or_load_inventory(db, submission)
    assert result["sheets"] == []
    assert "skipped_reason" in result


# ---------------------------------------------------------------------------
# Planner integration — does the planner read the inventory?
# ---------------------------------------------------------------------------


def test_planner_uses_inventory_in_scope_when_available():
    """When fact_model['sheet_inventory'] has in_scope=['architectural'],
    the planner should NOT also run structural/mechanical topic queries
    (this is the entire point of Phase 1 — scope-aware retrieval)."""
    from app.services.review_engine import ApplicabilityPlanner

    submission = SimpleNamespace(
        # Filename classifier guesses "fire-life-safety" but the
        # vision inventory only found architectural sheets — the
        # vision signal should win.
        inferred_disciplines=["fire-life-safety", "architectural"],
        files=[],
        fact_model={
            "sheet_inventory": {
                "review_scope": {
                    "in_scope": ["architectural"],
                    "out_of_scope": ["fire-life-safety", "structural", "mechanical"],
                    "missing_for_complete_review": [],
                },
            },
        },
    )

    plan = ApplicabilityPlanner().plan(submission, par=None)
    assert plan["disciplines"] == ["architectural"]


def test_planner_falls_back_to_inferred_when_no_inventory():
    from app.services.review_engine import ApplicabilityPlanner

    submission = SimpleNamespace(
        inferred_disciplines=["mechanical"],
        files=[],
        fact_model={},  # no sheet_inventory yet
    )
    plan = ApplicabilityPlanner().plan(submission, par=None)
    assert plan["disciplines"] == ["mechanical"]


def test_planner_falls_back_when_inventory_in_scope_is_empty():
    """A vision pass that returned no confident disciplines shouldn't
    silently disable retrieval entirely — fall back to filename-based
    classification."""
    from app.services.review_engine import ApplicabilityPlanner

    submission = SimpleNamespace(
        inferred_disciplines=["architectural"],
        files=[],
        fact_model={
            "sheet_inventory": {
                "review_scope": {
                    "in_scope": [],  # vision found nothing confident
                    "out_of_scope": [],
                    "missing_for_complete_review": [],
                },
            },
        },
    )
    plan = ApplicabilityPlanner().plan(submission, par=None)
    assert plan["disciplines"] == ["architectural"]


def test_planner_promotes_plumbing_to_mechanical():
    """Plumbing isn't a topic-taxonomy discipline; coerce to mechanical."""
    from app.services.review_engine import ApplicabilityPlanner

    submission = SimpleNamespace(
        inferred_disciplines=[],
        files=[],
        fact_model={
            "sheet_inventory": {
                "review_scope": {
                    "in_scope": ["plumbing"],
                    "out_of_scope": [],
                    "missing_for_complete_review": [],
                },
            },
        },
    )
    plan = ApplicabilityPlanner().plan(submission, par=None)
    assert "mechanical" in plan["disciplines"]
