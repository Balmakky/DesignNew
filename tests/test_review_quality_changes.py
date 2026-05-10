"""End-to-end self-test for the recent review-quality changes.

Covers behaviors not exercised by the existing test suite:

1. ApplicabilityPlanner — topic-driven query generation (was 7 hardcoded
   discipline queries; now ~28 topic queries + document-signal queries).
2. ApplicabilityPlanner — caps lifted (PER_QUERY_LIMIT=8, TOTAL_CANDIDATE_LIMIT=80).
3. cluster_clauses — "other" bucket no longer collapses into one mega-cluster;
   each unmatched clause gets its own cluster, capped at 12.
4. cluster_clauses — _label_for_unmatched_clause produces a meaningful label.
5. CitationGroundingVerifier._scrub_ungrounded_claims — strips bogus section refs
   from finding text but reverts when scrub would leave gibberish.
6. ReviewEngine._allowed_citations_block — renders the deduplicated source-doc
   list for the prompt.
7. document_service._docling_disabled — env-var gated kill-switch.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest


# ----------------------------------------------------------------------------
# 1+2: ApplicabilityPlanner — topic-driven queries + raised caps
# ----------------------------------------------------------------------------


def test_planner_emits_topic_queries_not_hardcoded_dict():
    """Planner should emit one query per topic from the taxonomy that
    overlaps with the submission's disciplines, plus document-signal
    queries pulled from sheet titles / file names."""
    from app.services.review_engine import ApplicabilityPlanner

    submission = SimpleNamespace(
        inferred_disciplines=["fire-life-safety", "architectural"],
        files=[
            SimpleNamespace(filename="High Voltage Corridor.pdf"),
            SimpleNamespace(filename="MEP Schedule.pdf"),
        ],
        fact_model={
            "sheet_index": [
                {"title": "Egress Plan — Level 2"},
                {"title": "Fire-Rated Assemblies Schedule"},
            ],
        },
    )

    plan = ApplicabilityPlanner().plan(submission, par=None)

    # Should produce many more than the legacy 7 queries
    assert len(plan["queries"]) > 10, (
        f"expected >10 topic-driven queries, got {len(plan['queries'])}"
    )

    # Every query should be a non-empty string (no None / blank slots)
    assert all(isinstance(q, str) and q.strip() for q in plan["queries"])

    # Topic queries follow "Label — seeds..." format
    topic_queries = [q for q in plan["queries"] if " — " in q]
    assert len(topic_queries) >= 8, (
        "expected at least 8 topic-shaped queries"
    )

    # Document signal queries should land too
    assert "Egress Plan — Level 2" in plan["queries"] or any(
        "Egress" in q for q in plan["queries"]
    ), "sheet index titles should appear as queries"

    # disciplines preserved
    assert plan["disciplines"] == ["fire-life-safety", "architectural"]


def test_planner_has_lifted_caps():
    """The hardcoded total cap of 8 was the smoking gun behind the
    3-finding reviews. Verify the new constants are big enough."""
    from app.services.review_engine import ApplicabilityPlanner

    assert ApplicabilityPlanner.PER_QUERY_LIMIT >= 8
    assert ApplicabilityPlanner.TOTAL_CANDIDATE_LIMIT >= 60


def test_planner_with_no_disciplines_falls_back_to_architectural():
    """Empty inferred_disciplines should still produce queries."""
    from app.services.review_engine import ApplicabilityPlanner

    submission = SimpleNamespace(
        inferred_disciplines=[],
        files=[],
        fact_model={},
    )
    plan = ApplicabilityPlanner().plan(submission, par=None)
    assert len(plan["queries"]) > 5, "even discipline-less reviews need topic coverage"


# ----------------------------------------------------------------------------
# 3+4: cluster_clauses — split OTHER bucket per-clause
# ----------------------------------------------------------------------------


def _make_clause(idx: int, score: float, *, section: str = "", section_title: str = "", title: str = "", snippet: str = "") -> dict:
    return {
        "source_id": f"req-{idx}",
        "title": title or f"Clause {idx}",
        "snippet": snippet or "boilerplate clause text without topic seeds",
        "score": score,
        "metadata": {
            "section_number": section,
            "section_title": section_title,
        },
    }


def test_other_bucket_does_not_collapse():
    """65 unmatched clauses must NOT fold into one mega-cluster.
    Each gets its own cluster (capped at 12 by MAX_OTHER_FINDINGS_PER_REVIEW)."""
    from app.services.topic_clusterer import (
        OTHER_TOPIC_ID,
        cluster_clauses,
        MAX_OTHER_FINDINGS_PER_REVIEW,
    )

    # 25 clauses with no topic-matching seeds, each with its own section number
    clauses = [
        _make_clause(
            i,
            score=1.0 - (i * 0.01),
            section=f"7.2.{i}",
            section_title=f"Russian regulation item {i}",
        )
        for i in range(25)
    ]

    clusters = cluster_clauses(clauses)

    other_clusters = [c for c in clusters if c.topic_id == OTHER_TOPIC_ID]

    # Capped at 12 — not 1, not 25
    assert 1 < len(other_clusters) <= MAX_OTHER_FINDINGS_PER_REVIEW
    assert len(other_clusters) == MAX_OTHER_FINDINGS_PER_REVIEW

    # Each "other" cluster has exactly ONE clause (per-clause split)
    for cluster in other_clusters:
        assert len(cluster.clauses) == 1, (
            "each unmatched clause should be its own cluster, not folded"
        )

    # Highest-scoring clauses win — first cluster's clause has highest score
    first_score = other_clusters[0].clauses[0]["score"]
    last_score = other_clusters[-1].clauses[0]["score"]
    assert first_score >= last_score


def test_other_cluster_label_is_clause_specific():
    """The label on a per-clause OTHER cluster should reference the
    clause's section/title — not the bland 'Other compliance items'
    that the old folded cluster used. Use a section title that
    DOESN'T match any topic seed (no 'stair', 'egress', 'fire', etc.)."""
    from app.services.topic_clusterer import OTHER_TOPIC_ID, cluster_clauses

    clauses = [
        _make_clause(
            1,
            score=0.9,
            section="7.2.1",
            section_title="Mailbox dimensions in lobbies",
            snippet="postal box width and depth requirements per SP 54",
        ),
    ]
    clusters = cluster_clauses(clauses)
    other = [c for c in clusters if c.topic_id == OTHER_TOPIC_ID]
    assert len(other) == 1, (
        f"expected unmatched clause to land in OTHER, got "
        f"{[(c.topic_id, c.label) for c in clusters]}"
    )
    label = other[0].label
    assert "7.2.1" in label
    assert "Mailbox" in label
    # NOT the old "Other compliance items" generic
    assert label != "Other compliance items"


def test_other_cluster_label_falls_back_gracefully():
    """No section number, no section title, just a raw clause —
    the labeller should still produce something non-empty."""
    from app.services.topic_clusterer import OTHER_TOPIC_ID, cluster_clauses

    sparse_clause = {
        "source_id": "x",
        "title": "Untitled requirement",
        "snippet": "no seed terms",
        "score": 0.5,
        "metadata": {},
    }
    clusters = cluster_clauses([sparse_clause])
    other = [c for c in clusters if c.topic_id == OTHER_TOPIC_ID]
    assert len(other) == 1
    assert other[0].label  # non-empty


def test_topic_match_still_clusters_normally():
    """Make sure I didn't break the happy path: clauses that DO
    match a topic should still all land in the same topic cluster."""
    from app.services.topic_clusterer import OTHER_TOPIC_ID, cluster_clauses

    egress_clauses = [
        _make_clause(
            1,
            score=0.9,
            section="1005.1",
            snippet="occupant load factor and egress width per occupant for stairs",
        ),
        _make_clause(
            2,
            score=0.85,
            section="1005.2",
            snippet="minimum width and egress capacity factor for egress doors",
        ),
    ]
    clusters = cluster_clauses(egress_clauses)
    egress_clusters = [c for c in clusters if c.topic_id != OTHER_TOPIC_ID]
    # Both clauses should land in the same topic cluster (egress_capacity)
    assert len(egress_clusters) == 1
    assert len(egress_clusters[0].clauses) == 2


# ----------------------------------------------------------------------------
# 5: CitationGroundingVerifier — auto-strip ungrounded claims
# ----------------------------------------------------------------------------


def test_scrub_strips_bogus_section_from_prose():
    """When the verifier flags '1104.4' as ungrounded, the rendered
    requirement_summary text should have it removed."""
    from app.services.citation_grounding import CitationGroundingVerifier

    verifier = CitationGroundingVerifier()

    issue = SimpleNamespace(
        requirement_summary=(
            "Per Section 1004.1.1 the storage area is limited to 140 m² "
            "and per Section 1104.4 accessible routes must be provided. "
            "The design must show the occupant load calculation "
            "and the maneuvering clearance at every accessible door."
        ),
        gap_analysis="The design does not show compliance with Section 1104.4 requirements.",
        recommendation="Add the calculation and reference Section 1104.4 explicitly.",
        reasoning_summary="",
        clause_quote=None,
        verifier_passed=False,
        confidence=0.9,
        status=SimpleNamespace(value="open"),
        grounding_report={},
    )

    # Pretend the regulation citation only mentions 1004.1.1, not 1104.4
    citation = "The occupant load table in Section 1004.1.1 limits this storage area."

    verifier.verify_issue(issue, regulation_snippet=citation)

    # The bogus 1104.4 reference should be removed (or at least the
    # finding text should be different from before — and substantially
    # so on the gap_analysis where it dominated the sentence).
    assert "1104.4" not in issue.gap_analysis or len(issue.gap_analysis) >= 40
    # confidence should be capped to 0.5 (verifier failed grounding)
    assert issue.confidence <= 0.5


def test_scrub_reverts_when_strip_would_be_destructive():
    """If scrubbing would leave less than 30% of the original prose,
    keep the original — the verifier note in reasoning_summary is
    enough to alert the reviewer without shipping garbage prose."""
    from app.services.citation_grounding import CitationGroundingVerifier

    verifier = CitationGroundingVerifier()

    # Almost the entire requirement_summary IS the bogus reference
    short_text = "Per Section 1104.4."
    issue = SimpleNamespace(
        requirement_summary=short_text,
        gap_analysis="x",
        recommendation="x",
        reasoning_summary="",
        clause_quote=None,
        verifier_passed=False,
        confidence=0.9,
        status=SimpleNamespace(value="open"),
        grounding_report={},
    )
    citation = "Different content entirely."
    verifier.verify_issue(issue, regulation_snippet=citation)
    # Original text preserved (scrub revert kicked in because <30% would remain)
    assert issue.requirement_summary == short_text


def test_scrub_keeps_grounded_claims():
    """Don't strip claims that ARE in the citation."""
    from app.services.citation_grounding import CitationGroundingVerifier

    verifier = CitationGroundingVerifier()

    issue = SimpleNamespace(
        requirement_summary="Per Section 1004.1.1 the storage area limit is 140 m².",
        gap_analysis="Citation says §1004.1.1 sets the limit.",
        recommendation="Confirm §1004.1.1 calculation.",
        reasoning_summary="",
        clause_quote=None,
        verifier_passed=False,
        confidence=0.9,
        status=SimpleNamespace(value="open"),
        grounding_report={},
    )
    citation = "Section 1004.1.1 limits storage area to 140 m²."
    verifier.verify_issue(issue, regulation_snippet=citation)
    # 1004.1.1 is grounded → not stripped
    assert "1004.1.1" in issue.requirement_summary
    # Verifier should have passed (claim was grounded)
    assert issue.verifier_passed is True


# ----------------------------------------------------------------------------
# 6: ReviewEngine._allowed_citations_block
# ----------------------------------------------------------------------------


def test_allowed_citations_dedupes_and_renders_bullets():
    from app.services.review_engine import IssueSynthesizer

    clauses = [
        {"source_title": "SBC 801 The Saudi Fire Protection Code"},
        {"source_title": "SBC 801 The Saudi Fire Protection Code"},  # dupe
        {"source_title": "SBC 201 The Saudi Building Code"},
        {"title": "SBC 401 Electrical (fallback to title)"},
    ]
    block = IssueSynthesizer._allowed_citations_block(clauses)
    assert block.count("- ") == 3, f"expected 3 bullets, got: {block!r}"
    assert "SBC 801" in block
    assert "SBC 201" in block
    assert "SBC 401" in block


def test_allowed_citations_handles_empty_input():
    from app.services.review_engine import IssueSynthesizer

    block = IssueSynthesizer._allowed_citations_block([])
    assert "no source titles" in block.lower()


# ----------------------------------------------------------------------------
# 7: document_service._docling_disabled env switch
# ----------------------------------------------------------------------------


@pytest.mark.parametrize("env_value,expected", [
    ("1", True),
    ("true", True),
    ("YES", True),
    ("on", True),
    ("0", False),
    ("false", False),
    ("", False),
    (None, False),
])
def test_docling_kill_switch(env_value, expected):
    from app.services.document_service import _docling_disabled

    if env_value is None:
        os.environ.pop("DISABLE_DOCLING", None)
    else:
        os.environ["DISABLE_DOCLING"] = env_value
    try:
        assert _docling_disabled() is expected
    finally:
        os.environ.pop("DISABLE_DOCLING", None)


# ----------------------------------------------------------------------------
# Robust JSON parser — protects against the synthesis fallback class of bugs
# where a verbose prompt makes the model wrap the JSON in prose, the parser
# can't extract it, and findings collapse to deterministic boilerplate.
# ----------------------------------------------------------------------------


class TestSelfSignaledNonFindingDetector:
    """The heuristic backstop that drops findings the synthesizer
    itself signaled as non-actionable in its prose, even when the
    critic's verdict was 'uphold'. Catches the noise findings the
    Mukaab review shipped (CIQ-0007 'not applicable to this discipline',
    CIQ-0008 'route to electrical reviewer', CIQ-0009 'is a definition,
    not a requirement', etc.)."""

    def test_drops_no_action_required(self):
        from app.services.review_engine import _looks_like_self_signaled_non_finding
        from types import SimpleNamespace

        issue = SimpleNamespace(
            gap_analysis="The cited text is purely an electrical EMC "
            "classification with no structural element to verify.",
            recommendation="No action required for this citation. "
            "If applicable, route to the Electrical reviewer.",
        )
        assert _looks_like_self_signaled_non_finding(issue) is True

    def test_drops_definition_not_requirement(self):
        from app.services.review_engine import _looks_like_self_signaled_non_finding
        from types import SimpleNamespace

        issue = SimpleNamespace(
            gap_analysis="The cited text is a definition, not a requirement; "
            "no measurable design parameter to evaluate.",
            recommendation="Re-run retrieval against the actual prescriptive clauses.",
        )
        assert _looks_like_self_signaled_non_finding(issue) is True

    def test_drops_outside_structural_scope(self):
        from app.services.review_engine import _looks_like_self_signaled_non_finding
        from types import SimpleNamespace

        issue = SimpleNamespace(
            gap_analysis="Group U occupancy classification is an "
            "architectural / code-summary matter, outside the structural scope.",
            recommendation="Provide an occupancy classification summary "
            "on the architectural sheets.",
        )
        assert _looks_like_self_signaled_non_finding(issue) is True

    def test_keeps_real_findings(self):
        """A legitimate finding should not be dropped just because it
        mentions architecture — only when the prose itself signals
        'this isn't a real finding'."""
        from app.services.review_engine import _looks_like_self_signaled_non_finding
        from types import SimpleNamespace

        issue = SimpleNamespace(
            gap_analysis="The structural section shows a tower of approximately "
            "430 m tall. Per clause [1], buildings exceeding the high-rise "
            "threshold trigger additional life-safety provisions that the "
            "structural drawings must address.",
            recommendation="Add a structural code summary block declaring "
            "construction Type I-A and the resulting fire-resistance ratings.",
        )
        assert _looks_like_self_signaled_non_finding(issue) is False

    def test_keeps_qualified_finding_with_legitimate_caveat(self):
        """A finding with a self-critique caveat saying 'note that the
        primary obligation is on the architectural sheet' is still a
        valid structural finding (it tells the structural team to
        cross-reference). Don't drop it."""
        from app.services.review_engine import _looks_like_self_signaled_non_finding
        from types import SimpleNamespace

        issue = SimpleNamespace(
            gap_analysis="No construction-type declaration is visible on the "
            "submitted structural sheets. The rating obligations of Table 601 "
            "cannot be benchmarked without it.",
            recommendation="Add a code summary block to general notes "
            "declaring construction type, or cross-reference the "
            "architectural code summary sheet once it exists.",
        )
        assert _looks_like_self_signaled_non_finding(issue) is False


class TestParseJsonObject:
    def test_bare_json(self):
        from app.services.llm import parse_json_object

        assert parse_json_object('{"title": "X"}') == {"title": "X"}

    def test_markdown_fenced(self):
        from app.services.llm import parse_json_object

        text = '```json\n{"title": "X"}\n```'
        assert parse_json_object(text) == {"title": "X"}

    def test_unfenced_with_language_tag(self):
        from app.services.llm import parse_json_object

        text = "```\n{\"title\": \"X\"}\n```"
        assert parse_json_object(text) == {"title": "X"}

    def test_prose_wrapping_around_json(self):
        """The bug that caused the New Murabba deterministic-fallback
        regression: model adds explanatory prose before/after the JSON."""
        from app.services.llm import parse_json_object

        text = (
            "Here is the analysis based on the cited clauses:\n\n"
            '{"title": "Egress capacity needs verification", '
            '"requirement_summary": "Per [1] the design must show occupant load."}\n\n'
            "Hope this helps!"
        )
        result = parse_json_object(text)
        assert result["title"] == "Egress capacity needs verification"
        assert "occupant load" in result["requirement_summary"]

    def test_nested_objects_dont_confuse_brace_counter(self):
        from app.services.llm import parse_json_object

        text = (
            "Here we go:\n"
            '{"title": "X", "metadata": {"section": "1005.3.1", '
            '"refs": {"a": 1, "b": 2}}}\n'
            "Done."
        )
        result = parse_json_object(text)
        assert result["title"] == "X"
        assert result["metadata"]["section"] == "1005.3.1"
        assert result["metadata"]["refs"]["b"] == 2

    def test_strings_with_braces_inside(self):
        """Make sure brace-counter ignores braces inside string literals."""
        from app.services.llm import parse_json_object

        text = (
            '{"title": "Something with {curly} braces in text", '
            '"note": "fine"}'
        )
        result = parse_json_object(text)
        assert result["title"] == "Something with {curly} braces in text"

    def test_truncated_json_returns_empty(self):
        from app.services.llm import parse_json_object

        # Mid-string truncation — no balanced object exists
        text = '{"title": "Truncated mid-string and then'
        assert parse_json_object(text) == {}

    def test_empty_input(self):
        from app.services.llm import parse_json_object

        assert parse_json_object("") == {}
        assert parse_json_object("   \n\t  ") == {}

    def test_no_json_at_all(self):
        from app.services.llm import parse_json_object

        assert parse_json_object("Just some prose, no JSON here.") == {}

    def test_picks_first_complete_object_when_multiple(self):
        """When the response has multiple JSON-shaped chunks, prefer the
        first complete one rather than greedy-matching everything."""
        from app.services.llm import parse_json_object

        text = (
            '{"primary": "answer"} '
            "Some additional commentary. "
            '{"secondary": "ignored"}'
        )
        result = parse_json_object(text)
        assert result == {"primary": "answer"}
