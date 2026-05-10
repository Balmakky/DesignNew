"""Unit tests for the topic clusterer.

Routing is deterministic and lexical, so we can lock in expected
behaviour with synthetic clauses. These tests act as the regression
fence against accidental seed/keyword changes that would silently
re-route real findings.
"""

from __future__ import annotations

from app.services.topic_clusterer import (
    OTHER_TOPIC_ID,
    TopicCluster,
    cluster_clauses,
    render_cluster_for_prompt,
)


def _clause(title: str, snippet: str = "", **metadata) -> dict:
    return {
        "title": title,
        "snippet": snippet,
        "metadata": metadata,
        "score": 0.4,
    }


# ---------------------------------------------------------------------------
# Routing — happy paths
# ---------------------------------------------------------------------------


def test_egress_capacity_clauses_cluster_together():
    clauses = [
        _clause(
            "IBC 1004.5 Occupant Load Factors",
            "The occupant load factor for offices is 100 sq ft per person.",
        ),
        _clause(
            "IBC 1005.3 Egress Capacity",
            "Egress capacity per occupant is computed using the occupant load.",
        ),
    ]
    clusters = cluster_clauses(clauses, review_disciplines=["fire-life-safety"])
    by_topic = {c.topic_id: c for c in clusters}
    assert "egress_capacity" in by_topic
    # Both clauses should land in the same egress_capacity cluster
    assert len(by_topic["egress_capacity"].clauses) == 2


def test_sprinkler_clause_routes_to_sprinklers_topic():
    clauses = [
        _clause(
            "NFPA 13 Sprinkler Density",
            "Ordinary hazard group 1 design density per NFPA 13.",
        ),
    ]
    clusters = cluster_clauses(clauses, review_disciplines=["fire-life-safety"])
    assert any(c.topic_id == "sprinklers" for c in clusters)


def test_atrium_clause_routes_to_smoke_control():
    clauses = [
        _clause(
            "IBC 405 Atrium Smoke Control",
            "An engineered smoke control system is required for atria connecting more than two stories.",
        ),
    ]
    clusters = cluster_clauses(clauses, review_disciplines=["fire-life-safety"])
    assert any(c.topic_id == "smoke_control" for c in clusters)


# ---------------------------------------------------------------------------
# Routing — discipline scoping
# ---------------------------------------------------------------------------


def test_accessibility_topic_blocked_when_review_is_fire_only():
    """A clause that mentions ramp slope shouldn't route to
    accessible_routes if accessibility is out of scope for this
    review — it should instead fall through to 'other' (or to a
    fire-discipline topic if its keywords also match one)."""
    clauses = [
        _clause(
            "ANSI A117.1 Running Slope",
            "Accessible routes shall have a maximum running slope of 1:20.",
        ),
    ]
    clusters = cluster_clauses(
        clauses, review_disciplines=["fire-life-safety"]
    )
    topic_ids = [c.topic_id for c in clusters]
    assert "accessible_routes" not in topic_ids


def test_empty_review_disciplines_means_no_scoping():
    """Passing an empty discipline list shouldn't disqualify any
    topic — useful for ad-hoc / debug runs."""
    clauses = [
        _clause(
            "ANSI A117.1 Running Slope",
            "Accessible routes shall have a maximum running slope of 1:20.",
        ),
    ]
    clusters = cluster_clauses(clauses, review_disciplines=[])
    assert any(c.topic_id == "accessible_routes" for c in clusters)


# ---------------------------------------------------------------------------
# The "no overlap" stay-where-you-are case
# ---------------------------------------------------------------------------


def test_unmatched_clauses_land_in_other():
    clauses = [
        _clause(
            "Some unrelated boilerplate",
            "This snippet does not contain any compliance keywords at all.",
        ),
    ]
    clusters = cluster_clauses(clauses, review_disciplines=["fire-life-safety"])
    assert any(c.topic_id == OTHER_TOPIC_ID for c in clusters)


# ---------------------------------------------------------------------------
# Word-boundary matching — guards against substring double-counts
# ---------------------------------------------------------------------------


def test_seeds_match_on_word_boundaries():
    """A clause that says 'stairways' once shouldn't out-vote a
    clause that says 'occupant load factor' once just because both
    'stair' and 'stairway' substring-match the word 'stairways'."""
    only_stairs = [_clause("Stair Detail", "Stairways shall comply.")]
    occupant_factor = [
        _clause(
            "Occupant Load Factor",
            "Occupant load factor for assembly is 7 sq ft per person.",
        )
    ]
    c1 = cluster_clauses(only_stairs, review_disciplines=["fire-life-safety"])
    c2 = cluster_clauses(occupant_factor, review_disciplines=["fire-life-safety"])
    assert any(c.topic_id == "stairs_and_ramps" for c in c1)
    assert any(c.topic_id == "egress_capacity" for c in c2)


# ---------------------------------------------------------------------------
# Render-for-prompt formatting
# ---------------------------------------------------------------------------


def test_render_cluster_includes_indexed_clauses():
    cluster = TopicCluster(
        topic_id="egress_capacity",
        label="Egress capacity & occupant load",
        clauses=[
            _clause(
                "IBC 1004.5 Occupant Load Factors",
                "Occupant load factor 100 sq ft per person.",
                section_number="1004.5",
                page_number=248,
            ),
            _clause(
                "IBC 1005.3.1 Egress Capacity",
                "Egress capacity per occupant.",
                section_number="1005.3.1",
            ),
        ],
    )
    rendered = render_cluster_for_prompt(cluster)
    assert "Topic: Egress capacity & occupant load" in rendered
    assert "[1] IBC 1004.5 Occupant Load Factors" in rendered
    assert "[2] IBC 1005.3.1 Egress Capacity" in rendered
    assert "§1004.5" in rendered
    assert "p.248" in rendered
