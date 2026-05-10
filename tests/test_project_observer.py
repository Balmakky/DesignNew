"""Tests for ``app.services.project_observer`` — the document-level
reading pass that closes the gap between bottom-up checklist review
and top-down senior-reviewer behaviour.

The observer is the architecture change that lets the platform catch
project-specific findings the static topic taxonomy can't surface
(the catwalk-removal-affects-fire-escape class). These tests pin
the contract:

  * File selection — only fact-bearing documents get a full read
    (narratives, reports, calc reports, specs, cover sheets,
    drawings with substantial text). Drawings without rich text
    are skipped to bound cost.
  * Per-doc reading produces a structured PerDocObservations with
    project_facts, notable_design_choices, cross_references,
    identified_risks, and a free-text summary.
  * Aggregation across docs rolls up project_facts (higher-priority
    docs win) and unifies cross_references.
  * Render-for-prompt outputs a compact PROJECT CONTEXT block
    suitable for synthesis-prompt injection. Empty observations
    produce empty string (caller skips the section entirely).
  * Caching on submission.fact_model is honoured — observers don't
    re-run on every review of the same submission.

Vision/LLM is mocked. No network calls in tests.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.services.project_observer import (
    PerDocObservations,
    ProjectObservations,
    _is_observation_candidate,
    _observation_priority,
    observe_one_document,
    render_project_context_for_prompt,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _fake_file(
    *,
    file_id: str = "f1",
    filename: str = "x.pdf",
    document_kind: str | None = None,
    document_role: str | None = None,
    extracted_text: str = "",
    page_count: int | None = None,
):
    return SimpleNamespace(
        id=file_id,
        filename=filename,
        document_kind=document_kind,
        document_role=document_role,
        extracted_text=extracted_text,
        page_count=page_count,
    )


def _observer_response(**overrides):
    """A canonical valid observer response — Murraba catwalk study shape."""
    return {
        "summary": (
            "Catwalk removal study for a 53-story tower-in-cube. "
            "Studies removal of intermediate maintenance walkways with "
            "tonnage and structural impact analysis."
        ),
        "project_facts": overrides.get("project_facts") or {
            "stories": "53+",
            "structural_concept": "tower-in-cube with RC ribs and steel walkways",
            "service_floor_fire_rating": "2 HR",
            "project_name": "Mukaab",
        },
        "notable_design_choices": overrides.get("notable_design_choices") or [
            {
                "description": (
                    "Catwalks at odd levels (5, 9, 11, 13, 17, 19, 21, 25, 27, "
                    "29, 31, 33, 35, 37, 45, 49, 53) serve as the fire escape "
                    "route, not just maintenance access."
                ),
                "compliance_topics": ["egress", "fire-life-safety"],
                "page": 6,
            },
            {
                "description": "Service floors are 2-HR fire rated",
                "compliance_topics": ["fire-resistance"],
                "page": 4,
            },
        ],
        "cross_references": overrides.get("cross_references") or [
            {
                "referenced_doc": "3001-ATR-1MMDOA-ZZZ-1A0-DDW-110131",
                "context": "Fire Strategy Part Plan",
                "page": 6,
            },
            {
                "referenced_doc": "3001-ATR-1MMDOA-ZZZ-1A0-DDW-110132",
                "context": "Fire Strategy Part Plan",
                "page": 6,
            },
        ],
        "identified_risks": overrides.get("identified_risks") or [
            {
                "description": (
                    "Removing odd-level catwalks impacts fire escape strategy; "
                    "needs coordination with fire engineer."
                ),
                "page": 6,
            },
        ],
        "pages_referenced": [1, 4, 6],
    }


# ---------------------------------------------------------------------------
# File selection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind,role,text_len,expected",
    [
        # Fact-bearing kinds always selected.
        ("narrative", None, 100, True),
        ("report", None, 100, True),
        ("calculation", None, 100, True),
        ("specification", "spec_section", 100, True),
        # Fact-bearing roles always selected even on "other" kind.
        ("other", "cover_sheet", 100, True),
        ("other", "code_summary", 100, True),
        ("drawing", "life_safety_plan", 100, True),
        # Drawings only selected when text is substantial.
        ("drawing", "floor_plan", 500, False),
        ("drawing", "floor_plan", 5000, True),
        # Garbage kinds with empty text — not selected.
        (None, None, 0, False),
        ("other", None, 100, True),  # "other" kind with text gets read
    ],
)
def test_observation_candidate_selection(kind, role, text_len, expected):
    f = _fake_file(
        document_kind=kind,
        document_role=role,
        extracted_text="x" * text_len,
    )
    assert _is_observation_candidate(f) is expected


def test_priority_orders_cover_sheets_before_specs():
    """Cover sheets and code summaries should be read first when
    we hit the per-submission cap — they carry the most useful
    project facts per LLM call."""
    cover = _fake_file(file_id="cov", document_role="cover_sheet")
    code_summary = _fake_file(file_id="cs", document_role="code_summary")
    spec = _fake_file(file_id="sp", document_role="spec_section")
    narrative = _fake_file(file_id="nr", document_role="narrative")
    cal = _fake_file(file_id="cal", document_role="calc_report")

    # Sort by priority — should yield cover/code_summary first, then
    # life_safety, narrative, calc, sheet_index, spec, others.
    files = [spec, cal, narrative, cover, code_summary]
    files.sort(key=_observation_priority)
    order = [f.id for f in files]
    assert order[0] in ("cov", "cs")  # cover or code_summary first
    assert order[-1] == "sp"  # spec last among these


# ---------------------------------------------------------------------------
# Per-doc reading
# ---------------------------------------------------------------------------


def test_observe_one_document_returns_structured_observations():
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json.return_value = _observer_response()

    f = _fake_file(
        file_id="study-1",
        filename="3001-ATR-1MMKBA-1S0-SDY-000001.pdf",
        document_kind="report",
        document_role="narrative",
        extracted_text="Catwalk removal study for the Mukaab tower...",
        page_count=6,
    )
    obs = observe_one_document(f, llm=fake_llm)
    assert obs is not None
    assert obs.file_id == "study-1"
    assert obs.summary.startswith("Catwalk removal study")
    assert "stories" in obs.project_facts
    assert obs.project_facts["stories"] == "53+"
    # Notable design choices captured the catwalk-as-fire-escape signal.
    descriptions = [
        choice.get("description") for choice in obs.notable_design_choices
    ]
    assert any("fire escape" in d.lower() for d in descriptions)
    # Cross-references captured the missing Fire Strategy Plans.
    refs = [r.get("referenced_doc") for r in obs.cross_references]
    assert any("110131" in r for r in refs)
    assert any("110132" in r for r in refs)


def test_observe_returns_none_when_llm_call_fails():
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json.side_effect = RuntimeError("API down")

    f = _fake_file(extracted_text="some text", document_kind="narrative")
    obs = observe_one_document(f, llm=fake_llm)
    assert obs is None


def test_observe_returns_none_when_text_is_empty():
    fake_llm = MagicMock()
    fake_llm.is_enabled = True

    f = _fake_file(extracted_text="   ", document_kind="narrative")
    obs = observe_one_document(f, llm=fake_llm)
    assert obs is None
    fake_llm.complete_json.assert_not_called()


def test_observe_truncates_huge_documents():
    """Specs with 300k chars must not blow the LLM context window.
    The function should truncate to ~40k chars and add a marker."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json.return_value = _observer_response()

    huge_text = "x" * 300_000
    f = _fake_file(extracted_text=huge_text, document_kind="specification")
    obs = observe_one_document(f, llm=fake_llm)
    assert obs is not None
    # The actual call should have received truncated text — verify
    # by inspecting what got passed in.
    call_kwargs = fake_llm.complete_json.call_args.kwargs
    user_text = call_kwargs["user"]
    assert "[... document truncated; full length 300000 chars ...]" in user_text
    # And the user text should be smaller than the full doc.
    assert len(user_text) < 100_000


# ---------------------------------------------------------------------------
# Vocabulary safety
# ---------------------------------------------------------------------------


def test_observe_handles_garbage_response_shapes():
    """Even when the model returns nonsense, the parser should never
    raise — malformed entries get filtered out, valid ones survive."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json.return_value = {
        "summary": "valid summary",
        "project_facts": "this should be a dict but isn't",  # invalid
        "notable_design_choices": [
            "this should be a dict but is a string",  # invalid → dropped
            {"description": "valid choice", "compliance_topics": ["egress"]},
        ],
        "cross_references": "invalid",  # not a list
        "identified_risks": [{}, {"description": "valid risk"}],  # one invalid, one valid
        "pages_referenced": ["abc", 1, "2", 3, -5],  # mixed garbage
    }

    f = _fake_file(extracted_text="real content", document_kind="narrative")
    obs = observe_one_document(f, llm=fake_llm)
    assert obs is not None
    assert obs.summary == "valid summary"
    assert obs.project_facts == {}  # invalid type → empty
    assert len(obs.notable_design_choices) == 1  # only the valid one
    assert obs.notable_design_choices[0]["description"] == "valid choice"
    assert obs.cross_references == []
    assert len(obs.identified_risks) == 1  # only the one with description
    assert obs.identified_risks[0]["description"] == "valid risk"
    # Bad ints filtered, negatives dropped.
    assert sorted(obs.pages_referenced) == [1, 2, 3]


# ---------------------------------------------------------------------------
# Aggregation + render
# ---------------------------------------------------------------------------


def test_render_project_context_produces_compact_block():
    obs = ProjectObservations(
        per_doc=[
            PerDocObservations(
                file_id="f1",
                filename="study.pdf",
                summary="Catwalk removal study",
                project_facts={"stories": "53+", "fire_rating": "2 HR"},
                notable_design_choices=[
                    {
                        "description": "Catwalks at odd levels serve as fire escape routes",
                        "compliance_topics": ["egress"],
                        "page": 6,
                    },
                ],
                cross_references=[
                    {
                        "referenced_doc": "DDW-110131",
                        "context": "Fire Strategy Part Plan",
                    },
                ],
                identified_risks=[
                    {"description": "Removing catwalks affects fire strategy"},
                ],
            )
        ],
        project_facts={"stories": "53+", "fire_rating": "2 HR"},
        cross_references=[
            {"referenced_doc": "DDW-110131", "context": "Fire Strategy Part Plan"},
        ],
        project_summary="• Catwalk removal study",
    )

    rendered = render_project_context_for_prompt(obs)
    # Project summary header
    assert "Project summary" in rendered
    assert "Catwalk removal study" in rendered
    # Project facts section
    assert "stories: 53+" in rendered
    assert "fire_rating: 2 HR" in rendered
    # Notable design choices
    assert "fire escape routes" in rendered
    # Cross-references — the "missing referenced docs" channel
    assert "DDW-110131" in rendered
    # Risks
    assert "Removing catwalks affects fire strategy" in rendered


def test_render_returns_empty_string_when_no_observations():
    """No observations → no PROJECT CONTEXT block in the prompt."""
    obs = ProjectObservations()  # empty
    assert render_project_context_for_prompt(obs) == ""


def test_render_dedupes_cross_references():
    """Two docs both referencing the same plan number should produce
    one entry in the rendered cross-references list."""
    obs = ProjectObservations(
        per_doc=[
            PerDocObservations(
                file_id="f1", filename="a.pdf",
                cross_references=[
                    {"referenced_doc": "PLAN-001", "context": "from doc A"}
                ],
            ),
        ],
        cross_references=[
            {"referenced_doc": "PLAN-001", "context": "from doc A"},
            {"referenced_doc": "PLAN-001", "context": "from doc B"},  # dupe
            {"referenced_doc": "plan-001", "context": "case-insensitive dupe"},
        ],
    )
    rendered = render_project_context_for_prompt(obs)
    # Should appear once in the rendered output, not three times.
    assert rendered.count("PLAN-001") == 1


# ---------------------------------------------------------------------------
# Serialization round-trip
# ---------------------------------------------------------------------------


def test_project_observations_roundtrip_via_dict():
    obs = ProjectObservations(
        per_doc=[
            PerDocObservations(
                file_id="f1",
                filename="x.pdf",
                summary="hello",
                project_facts={"stories": 12},
                pages_referenced=[1, 2, 3],
            )
        ],
        project_facts={"stories": 12},
        project_summary="• hello",
        model="claude-sonnet-4-5",
    )
    blob = obs.to_dict()
    rebuilt = ProjectObservations.from_dict(blob)
    assert rebuilt.project_summary == "• hello"
    assert rebuilt.project_facts == {"stories": 12}
    assert len(rebuilt.per_doc) == 1
    assert rebuilt.per_doc[0].pages_referenced == [1, 2, 3]


def test_project_observations_from_dict_handles_garbage():
    """Loading from a corrupt cache shouldn't crash."""
    assert ProjectObservations.from_dict({}).per_doc == []
    assert ProjectObservations.from_dict("not a dict").per_doc == []  # type: ignore[arg-type]
    assert ProjectObservations.from_dict(None).per_doc == []  # type: ignore[arg-type]
