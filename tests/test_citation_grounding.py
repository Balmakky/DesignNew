"""Tests for the citation grounding verifier (Track T3).

The verifier is the second half of the accuracy program. Track T2 made
sure we don't evaluate requirements that don't apply; this track makes
sure that when we *do* write a finding, the concrete, falsifiable numbers
and section labels in that finding are actually present in the cited
regulation passage (or the paired design evidence).

We exercise three layers here:

1. Pure extraction — does ``extract_claims`` capture the right tokens?
2. Matching — does the verifier agree that, say, "Section 1020.1" in the
   finding matches the regulation snippet that contains "Section 1020.1"
   while rejecting a hallucinated section number?
3. Issue mutation — when grounding fails, does it actually cap confidence,
   flip status to needs_more_info, and leave ``grounding_report`` on the
   issue for the reviewer UI to surface?

These tests stay in-process (no DB, no HTTP) — grounding is a pure
function of prose plus corpus, so the tests should be too.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.citation_grounding import (
    CitationGroundingVerifier,
    extract_claims,
)


# ---------------------------------------------------------------------------
# 1. Extraction
# ---------------------------------------------------------------------------


def test_extract_measurements():
    text = "Stair enclosures shall be 2-hour rated and the minimum width is 44 inches."
    claims = extract_claims(text)
    assert "2-hour" in claims
    assert "44 inches" in claims


def test_extract_code_sections_and_bare_numbers():
    text = (
        "Per Section 1020.1 and bare reference 403.2.1 this condition applies."
    )
    claims = extract_claims(text)
    assert any("1020.1" in c for c in claims)
    assert "403.2.1" in claims


def test_extract_occupancy_and_construction():
    text = "Group H-2 projects in Type I-A construction must..."
    claims = extract_claims(text)
    assert any(c.lower().startswith("group h") for c in claims)
    assert any("i-a" in c.lower() for c in claims)


def test_extract_deduplicates_case_insensitively_but_preserves_first():
    text = "Section 1020.1 — again, Section 1020.1 applies here."
    claims = extract_claims(text)
    # Both spellings produce the same normalized claim; the extractor
    # only records the first one.
    assert claims.count("Section 1020.1") == 1


def test_extract_ignores_plain_years():
    """Plain 4-digit integers like '2024' are not claims — they'd trigger
    false negatives on every finding otherwise."""

    claims = extract_claims("Per the 2024 edition, stairs must be 44 inches wide.")
    assert "2024" not in claims
    assert "44 inches" in claims


# ---------------------------------------------------------------------------
# 2. Matching
# ---------------------------------------------------------------------------


def test_verify_text_all_grounded():
    verifier = CitationGroundingVerifier()
    claim_text = "Per Section 1020.1, stair enclosures shall be 2-hour rated."
    regulation = (
        "Section 1020.1: Stair enclosures shall have a minimum 2-hour "
        "fire-resistance rating..."
    )
    result = verifier.verify_text(claim_text, [regulation])
    assert result.grounded is True
    assert result.ungrounded == []
    assert result.best_quote is not None
    assert "1020.1" in result.best_quote


def test_verify_text_hallucinated_hours_fails():
    """The finding says 3-hour but the citation only says 1-hour."""

    verifier = CitationGroundingVerifier()
    claim_text = "Stair enclosures shall be 3-hour rated per the referenced section."
    regulation = (
        "Section 1020.1: Stair enclosures shall have a minimum 1-hour "
        "fire-resistance rating."
    )
    result = verifier.verify_text(claim_text, [regulation])
    assert result.grounded is False
    assert "3-hour" in result.ungrounded


def test_verify_text_tolerates_unit_aliases():
    """'2 hour' in the source must match '2-hour' in the finding."""

    verifier = CitationGroundingVerifier()
    claim_text = "Rating shall be 2-hour."
    regulation = "Rating shall be 2 hour minimum."
    result = verifier.verify_text(claim_text, [regulation])
    assert result.grounded is True


def test_verify_text_spans_design_evidence():
    """A claim that isn't in the regulation snippet but IS in the paired
    design evidence still counts as grounded — both are citations."""

    verifier = CitationGroundingVerifier()
    claim_text = "Drawings show a 44 inch corridor width."
    regulation = "Corridor widths per Chapter 10."
    design_snippet = "Sheet A-301 notes clear corridor width = 44 inch."
    result = verifier.verify_text(claim_text, [regulation, design_snippet])
    assert result.grounded is True


def test_verify_text_empty_claims_is_trivially_grounded():
    """Prose with no falsifiable claims (pure English) has nothing to
    verify, which is counted as grounded. We don't want qualitative
    summaries to get demoted just because they didn't mention a number."""

    verifier = CitationGroundingVerifier()
    result = verifier.verify_text("Confirm that egress is adequate.", ["anything"])
    assert result.grounded is True
    assert result.claims == []


# ---------------------------------------------------------------------------
# 3. Issue mutation
# ---------------------------------------------------------------------------


class _FakeStatus:
    """Stand-in for app.models.IssueStatus to avoid importing the real
    enum at test-collection time — the verifier only looks at ``.value``."""

    def __init__(self, value: str) -> None:
        self.value = value


def _make_issue(**overrides):
    defaults = dict(
        requirement_summary="",
        gap_analysis="",
        recommendation="",
        reasoning_summary="Synthesized from retrieved citation.",
        confidence=0.82,
        status=_FakeStatus("open"),
        verifier_passed=False,
        clause_quote=None,
        grounding_report={},
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_verify_issue_grounded_keeps_confidence():
    issue = _make_issue(
        requirement_summary="Per Section 1020.1 stair shall be 2-hour rated.",
    )
    verifier = CitationGroundingVerifier()
    verifier.verify_issue(
        issue,
        regulation_snippet="Section 1020.1 requires a 2-hour rated stair enclosure.",
    )
    assert issue.verifier_passed is True
    assert issue.confidence == 0.82
    assert issue.status.value == "open"
    assert issue.clause_quote and "1020.1" in issue.clause_quote
    assert issue.grounding_report["grounded"] is True


def test_verify_issue_ungrounded_demotes_status_and_confidence():
    issue = _make_issue(
        requirement_summary="Stair enclosure shall be 4-hour rated.",
        gap_analysis="Drawings show only 1-hour rating.",
    )
    verifier = CitationGroundingVerifier()
    verifier.verify_issue(
        issue,
        regulation_snippet="Section 1020.1 requires a 2-hour rated stair enclosure.",
        design_snippets=["Sheet A-301: fire rating 1-hour."],
    )
    assert issue.verifier_passed is False
    assert issue.confidence <= 0.5
    # Originally "open" must flip to "needs_more_info" — reviewer attention.
    from app.models import IssueStatus

    assert issue.status == IssueStatus.needs_more_info
    assert "4-hour" in issue.grounding_report["ungrounded"]
    assert "Citation grounding failed" in issue.reasoning_summary


def test_verify_issue_respects_reviewer_decision():
    """If a reviewer already resolved or dismissed the finding, the
    verifier must not reopen it. We still record the grounding report
    and cap confidence so reports show the full picture."""

    issue = _make_issue(
        requirement_summary="Stair enclosure shall be 4-hour rated.",
        status=_FakeStatus("resolved"),
        confidence=0.9,
    )
    verifier = CitationGroundingVerifier()
    verifier.verify_issue(
        issue,
        regulation_snippet="Section 1020.1 requires a 2-hour rated stair enclosure.",
    )
    assert issue.status.value == "resolved"  # untouched
    assert issue.confidence <= 0.5
    assert issue.verifier_passed is False


def test_verify_issue_handles_models_without_grounding_column():
    """Older test fixtures or minimal mocks may not have
    ``grounding_report`` — the verifier must not crash on them."""

    class _NoColumnIssue:
        def __init__(self):
            self.requirement_summary = "Per Section 1020.1 stair shall be 2-hour rated."
            self.gap_analysis = ""
            self.recommendation = ""
            self.reasoning_summary = ""
            self.confidence = 0.8
            self.status = _FakeStatus("open")
            self.verifier_passed = False
            self.clause_quote = None

        def __setattr__(self, name, value):
            if name == "grounding_report":
                raise AttributeError("no such column")
            object.__setattr__(self, name, value)

    issue = _NoColumnIssue()
    verifier = CitationGroundingVerifier()
    # Should not raise.
    result = verifier.verify_issue(
        issue,
        regulation_snippet="Section 1020.1 requires a 2-hour rated stair enclosure.",
    )
    assert result.grounded is True
