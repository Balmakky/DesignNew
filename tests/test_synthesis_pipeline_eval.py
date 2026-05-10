"""End-to-end eval for the new synthesis pipeline.

We can't exercise the live-LLM paths in unit tests, but we CAN
exercise:

  * Topic clustering — given a fixture set of retrieval results, are
    they grouped into the topics we expect?
  * Topic-aware synthesis — does ``synthesize_topic`` emit a single
    ReviewIssue for a multi-clause cluster (deterministic-fallback
    branch when the LLM is absent)?
  * Single-clause delegation — does a 1-clause cluster route through
    the per-clause path so the legacy 1:1 behaviour is preserved
    for unmatched ("other") clauses?
  * Critique apply() — already covered in test_issue_critic.py; this
    file checks the integration boundaries.

This is the regression fence we run before / after every change to
the engine. The asserts are intentionally narrow — exact prose
text changes when prompts evolve, but structural invariants
(cluster count, finding count, evidence types) shouldn't.
"""

from __future__ import annotations

from app.models import IssueSeverity, IssueStatus
from app.services.review_engine import IssueSynthesizer
from app.services.topic_clusterer import (
    OTHER_TOPIC_ID,
    TopicCluster,
    cluster_clauses,
)


def _clause(
    title: str, snippet: str, *, score: float = 0.4, **metadata
) -> dict:
    return {
        "title": title,
        "snippet": snippet,
        "metadata": metadata,
        "score": score,
        "source_type": "kb_requirement",
        "source_id": metadata.get("chunk_id") or title.replace(" ", "-"),
    }


# ---------------------------------------------------------------------------
# Pipeline shape — clustering reduces 6 clauses to a smaller set of topics
# ---------------------------------------------------------------------------


def test_clustering_reduces_clause_count_to_topic_count():
    """The whole point of topic clustering: 5 fire-related clauses
    should NOT produce 5 findings. They cluster into a smaller
    number of topic-level findings.

    With the fixture below:
      - Two egress-capacity clauses → 1 cluster
      - Two travel-distance / dead-end clauses → 1 cluster
      - One sprinkler clause → 1 cluster
    """
    clauses = [
        _clause(
            "IBC 1004.5 Occupant Load Factors",
            "The occupant load factor for offices is 100 sq ft per person.",
        ),
        _clause(
            "IBC 1005.3 Egress Capacity",
            "Egress capacity per occupant is computed using the occupant load.",
        ),
        _clause(
            "IBC 1006.2.1 Common Path of Egress",
            "Common path of egress travel shall not exceed 75 feet.",
        ),
        _clause(
            "IBC 1006.3 Dead-End Corridors",
            "Dead-end corridors shall not exceed 20 feet.",
        ),
        _clause(
            "NFPA 13 Sprinkler Density",
            "Ordinary hazard group 1 design density per NFPA 13 sprinkler.",
        ),
    ]

    clusters = cluster_clauses(
        clauses, review_disciplines=["fire-life-safety"]
    )
    by_id = {c.topic_id: c for c in clusters}

    # We get fewer clusters than clauses — that's the win.
    assert len(clusters) < len(clauses), (
        "topic clustering should collapse multiple clauses on one "
        "topic into one cluster, not produce 1 cluster per clause"
    )
    assert "egress_capacity" in by_id
    assert len(by_id["egress_capacity"].clauses) >= 2
    assert "egress_paths" in by_id
    assert len(by_id["egress_paths"].clauses) >= 2
    assert "sprinklers" in by_id


# ---------------------------------------------------------------------------
# Multi-clause cluster → one finding (deterministic fallback)
# ---------------------------------------------------------------------------


def test_multi_clause_cluster_synthesizes_a_single_topic_finding():
    """When the LLM is absent, ``synthesize_topic`` should still
    return ONE ReviewIssue for a multi-clause cluster — using the
    deterministic-fallback prose. The reviewer never sees N findings
    for what the clusterer treated as a single topic."""

    # Bypass __init__ so we don't touch the LLM provider singleton.
    synth = IssueSynthesizer.__new__(IssueSynthesizer)
    # Stub a llm attribute that reports as disabled — forces the
    # deterministic-fallback branch.
    class _DisabledLLM:
        is_enabled = False

        @property
        def label(self) -> str:
            return "disabled"

    synth.llm = _DisabledLLM()
    synth.last_viewed_sheets = []

    cluster = TopicCluster(
        topic_id="egress_capacity",
        label="Egress capacity & occupant load",
        clauses=[
            _clause(
                "IBC 1004.5 Occupant Load Factors",
                "Occupant load factor 100 sq ft per person for offices.",
                score=0.5,
            ),
            _clause(
                "IBC 1005.3 Egress Capacity",
                "Minimum egress capacity is 0.2 inch per occupant.",
                score=0.4,
            ),
        ],
    )

    issue = synth.synthesize_topic(
        cluster,
        pooled_design_evidence=[
            {
                "source_id": "f1",
                "title": "A-101.pdf",
                "snippet": "First Floor Plan",
                "metadata": {"page_number": 4},
            }
        ],
        discipline="fire-life-safety",
        index=1,
    )

    # Single ReviewIssue, recognisable as a topic-level finding
    assert issue is not None
    assert issue.issue_code == "CIQ-0001"
    assert "Egress capacity" in issue.title or "egress" in issue.title.lower()
    # Discipline carried through
    assert issue.discipline == "fire-life-safety"
    # Confidence in the expected band — has design evidence, has
    # multiple clauses → coverage bonus pushes us above the floor.
    assert 0.55 <= issue.confidence <= 0.92
    # Status not 'needs_more_info' since we provided design evidence
    assert issue.status == IssueStatus.open


# ---------------------------------------------------------------------------
# Single-clause cluster → delegates to per-clause path (legacy preserved)
# ---------------------------------------------------------------------------


def test_single_clause_cluster_delegates_to_per_clause_synth():
    """Clusters with one clause should produce the same output
    shape the legacy 1:1 path produced. This guards against
    accidentally introducing a regression for unmatched ('other')
    clauses that don't fit any curated topic."""

    synth = IssueSynthesizer.__new__(IssueSynthesizer)

    class _DisabledLLM:
        is_enabled = False

        @property
        def label(self) -> str:
            return "disabled"

    synth.llm = _DisabledLLM()
    synth.last_viewed_sheets = []

    only_clause = _clause(
        "Some bespoke administrative clause",
        "This requirement does not match any curated topic.",
        section_number="999.99",
    )
    cluster = TopicCluster(
        topic_id=OTHER_TOPIC_ID,
        label="Other compliance items",
        clauses=[only_clause],
    )

    issue = synth.synthesize_topic(
        cluster,
        pooled_design_evidence=[],
        discipline="architectural",
        index=7,
    )

    assert issue is not None
    assert issue.issue_code == "CIQ-0007"
    # No design evidence → status forced to needs_more_info
    assert issue.status == IssueStatus.needs_more_info
    assert issue.severity == IssueSeverity.advisory


# ---------------------------------------------------------------------------
# Empty cluster — defensive
# ---------------------------------------------------------------------------


def test_empty_cluster_returns_advisory_placeholder():
    """If the engine ever hands the synthesizer an empty cluster
    (shouldn't happen, but defensive coding), it returns a
    placeholder ReviewIssue rather than crashing."""

    synth = IssueSynthesizer.__new__(IssueSynthesizer)

    class _DisabledLLM:
        is_enabled = False

        @property
        def label(self) -> str:
            return "disabled"

    synth.llm = _DisabledLLM()
    synth.last_viewed_sheets = []

    cluster = TopicCluster(
        topic_id="egress_capacity",
        label="Egress capacity & occupant load",
        clauses=[],
    )

    issue = synth.synthesize_topic(
        cluster, pooled_design_evidence=[], discipline="fire-life-safety", index=99
    )

    assert issue is not None
    assert issue.severity == IssueSeverity.advisory
    assert issue.status == IssueStatus.needs_more_info
