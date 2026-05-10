"""Tests for the observation-driven synthesis path.

The May 2026 ``synthesize_from_observation`` method on IssueSynthesizer
takes a single observation captured by project_observer (a notable
design choice or an identified risk) and turns it into a finding by
asking the agent to fetch the relevant code section via
lookup_code_section. This is the "top-down" half of the review — the
mechanism that ships project-specific findings the bottom-up topic-
cluster synthesis can't reach.

Pipeline integration is exercised in two tests:
  * The seed-flattening helper produces a prioritised list of
    observation seeds (risks before design choices, deduplicated).
  * Mocked end-to-end — feed an observation seed through the
    synthesizer with mocked LLM and verify the resulting ReviewIssue
    has the expected fields populated.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# _flatten_observation_seeds — ordering + dedupe
# ---------------------------------------------------------------------------


def test_flatten_seeds_prioritises_risks_over_choices():
    from app.services.review_engine import ReviewEngine
    from app.services.project_observer import (
        PerDocObservations,
        ProjectObservations,
    )

    engine = ReviewEngine.__new__(ReviewEngine)  # bypass __init__
    obs = ProjectObservations(
        per_doc=[
            PerDocObservations(
                file_id="f1",
                filename="study.pdf",
                summary="study",
                notable_design_choices=[
                    {"description": "Notable choice A", "compliance_topics": ["egress"]},
                ],
                identified_risks=[
                    {"description": "Risk A — fire strategy", "compliance_topics": ["fire"]},
                    {"description": "Risk B — egress impact", "compliance_topics": ["egress"]},
                ],
            ),
        ],
    )
    seeds = engine._flatten_observation_seeds(obs)
    # Risks come first.
    kinds = [s["kind"] for s in seeds]
    assert kinds.index("risk") < kinds.index("design_choice")
    # All three captured.
    assert len(seeds) == 3
    descriptions = {s["description"] for s in seeds}
    assert "Risk A — fire strategy" in descriptions
    assert "Risk B — egress impact" in descriptions
    assert "Notable choice A" in descriptions


def test_flatten_seeds_dedupes_identical_descriptions():
    """If two source docs flagged the same notable choice, only one
    seed should make it through — observation-driven synthesis would
    otherwise produce duplicate findings."""
    from app.services.review_engine import ReviewEngine
    from app.services.project_observer import (
        PerDocObservations,
        ProjectObservations,
    )

    engine = ReviewEngine.__new__(ReviewEngine)
    same_desc = "Catwalks at odd levels serve as fire escape routes"
    obs = ProjectObservations(
        per_doc=[
            PerDocObservations(
                file_id="f1",
                filename="study.pdf",
                summary="study",
                notable_design_choices=[
                    {"description": same_desc, "compliance_topics": ["egress"]},
                ],
            ),
            PerDocObservations(
                file_id="f2",
                filename="spec.pdf",
                summary="spec",
                notable_design_choices=[
                    # Same description in another doc — should be deduplicated.
                    {"description": same_desc, "compliance_topics": ["egress"]},
                ],
            ),
        ],
    )
    seeds = engine._flatten_observation_seeds(obs)
    assert len(seeds) == 1
    assert seeds[0]["source_filename"] == "study.pdf"


def test_flatten_seeds_caps_at_finite_count():
    """Cap protects against runaway cost when the observer captured
    many items. The ordering guarantee means risks survive the cap
    over choices."""
    from app.services.review_engine import ReviewEngine
    from app.services.project_observer import (
        PerDocObservations,
        ProjectObservations,
    )

    engine = ReviewEngine.__new__(ReviewEngine)
    cap = engine.OBSERVATION_FINDING_CAP

    docs = []
    for i in range(20):
        docs.append(PerDocObservations(
            file_id=f"f{i}",
            filename=f"doc{i}.pdf",
            summary="x",
            notable_design_choices=[
                {"description": f"Design choice number {i}", "compliance_topics": []},
            ],
            identified_risks=[
                {"description": f"Risk number {i}", "compliance_topics": []},
            ],
        ))
    obs = ProjectObservations(per_doc=docs)
    seeds = engine._flatten_observation_seeds(obs)
    assert len(seeds) == cap
    # Risks should fill the cap before any design_choice — there are
    # 20 risks vs cap of ~12, so 0 design_choices survive.
    kinds = [s["kind"] for s in seeds]
    assert all(k == "risk" for k in kinds)


def test_flatten_seeds_handles_empty_observations():
    from app.services.review_engine import ReviewEngine
    engine = ReviewEngine.__new__(ReviewEngine)
    assert engine._flatten_observation_seeds(None) == []


def test_flatten_seeds_skips_garbage_entries():
    """Observer responses sometimes contain malformed entries —
    flatten should drop them, not raise."""
    from app.services.review_engine import ReviewEngine
    from app.services.project_observer import (
        PerDocObservations,
        ProjectObservations,
    )

    engine = ReviewEngine.__new__(ReviewEngine)
    obs = ProjectObservations(
        per_doc=[
            PerDocObservations(
                file_id="f1",
                filename="x.pdf",
                summary="",
                notable_design_choices=[
                    {"description": ""},  # empty desc — dropped
                    "not a dict",  # type: ignore[list-item] — dropped
                    {"description": "Real choice", "compliance_topics": ["egress"]},
                ],
                identified_risks=[
                    {},  # no description — dropped
                ],
            ),
        ],
    )
    seeds = engine._flatten_observation_seeds(obs)
    assert len(seeds) == 1
    assert seeds[0]["description"] == "Real choice"


# ---------------------------------------------------------------------------
# synthesize_from_observation — end-to-end (mocked LLM)
# ---------------------------------------------------------------------------


def _good_observation_response():
    """A canonical valid observation-finding JSON the agent would return."""
    return {
        "title": "Catwalk removal at odd levels conflicts with fire escape strategy",
        "discipline": "fire-life-safety",
        "severity": "high",
        "status": "open",
        "mode": "documentation_gap",
        "verdict": None,
        "applies_because": (
            "The catwalk-removal study (page 6) explicitly states the proposed "
            "removal of odd-level catwalks impacts the fire escape strategy. "
            "Per SBC 801 §1006.2.1, exit access from the most remote point must "
            "be maintained."
        ),
        "requirement_summary": (
            "Per SBC 801 §1006.2.1, the means of egress must provide travel "
            "distance within Table 1006.2.1 limits."
        ),
        "gap_analysis": (
            "The structural removal proposal severs the egress route at odd "
            "levels. Fire Strategy Plans 110131/110132 are referenced but not "
            "uploaded — coordination required before approval."
        ),
        "recommendation": (
            "Coordinate the catwalk-removal proposal with the fire engineer; "
            "submit revised Fire Strategy Part Plans 110131 and 110132 showing "
            "the alternate egress route at odd levels with maintained MEP "
            "access."
        ),
        "reasoning_summary": (
            "Project-specific issue tying structural change to life-safety code."
        ),
    }


def test_synthesize_from_observation_produces_review_issue():
    from app.services.review_engine import IssueSynthesizer
    from app.models import ReviewIssue

    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_with_tools.return_value = {
        "final_text": __import__("json").dumps(_good_observation_response()),
    }

    syn = IssueSynthesizer(llm=fake_llm)

    seed = {
        "description": (
            "Removing odd-level catwalks impacts fire escape strategy"
        ),
        "compliance_topics": ["egress", "fire-life-safety"],
        "page": 6,
        "source_filename": "3001-ATR-1MMKBA-1S0-SDY-000001.pdf",
        "source_summary": "Catwalk removal study for the Mukaab tower",
        "kind": "risk",
    }
    submission = SimpleNamespace(id="sub-1", files=[])

    issue = syn.synthesize_from_observation(
        seed,
        submission=submission,
        index=7,
        project_context="(test context)",
    )

    assert issue is not None
    assert isinstance(issue, ReviewIssue)
    assert issue.issue_code == "CIQ-0007"
    assert issue.title.startswith("Catwalk removal")
    assert issue.discipline == "fire-life-safety"
    assert issue.verification_mode == "documentation_gap"
    assert issue.verdict is None
    assert "fire escape" in issue.applies_because.lower()
    # Observation source attached for downstream evidence-row creation.
    src = getattr(issue, "_observation_source", {})
    assert src["filename"] == "3001-ATR-1MMKBA-1S0-SDY-000001.pdf"
    assert src["page"] == 6
    assert src["kind"] == "risk"


def test_synthesize_from_observation_returns_none_when_llm_unavailable():
    from app.services.review_engine import IssueSynthesizer
    fake_llm = MagicMock()
    fake_llm.is_enabled = False

    syn = IssueSynthesizer(llm=fake_llm)
    seed = {"description": "x", "kind": "risk", "source_filename": "y.pdf"}
    submission = SimpleNamespace(id="sub-2", files=[])
    assert syn.synthesize_from_observation(
        seed, submission=submission, index=1
    ) is None


def test_synthesize_from_observation_ignores_empty_seed():
    from app.services.review_engine import IssueSynthesizer
    fake_llm = MagicMock()
    fake_llm.is_enabled = True

    syn = IssueSynthesizer(llm=fake_llm)
    submission = SimpleNamespace(id="sub-3", files=[])
    # Empty description — synthesizer should refuse without ever
    # making an LLM call.
    seed = {"description": "  ", "kind": "risk"}
    assert syn.synthesize_from_observation(
        seed, submission=submission, index=1
    ) is None
    fake_llm.complete_with_tools.assert_not_called()


def test_synthesize_from_observation_drops_malformed_response():
    """LLM returns something that doesn't parse to JSON — synth
    should return None, not crash."""
    from app.services.review_engine import IssueSynthesizer
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_with_tools.return_value = {
        "final_text": "this is not json at all"
    }

    syn = IssueSynthesizer(llm=fake_llm)
    seed = {
        "description": "valid description",
        "kind": "risk",
        "source_filename": "x.pdf",
    }
    submission = SimpleNamespace(id="sub-4", files=[])
    assert syn.synthesize_from_observation(
        seed, submission=submission, index=1
    ) is None
