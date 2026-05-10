"""Group retrieved code clauses into compliance topics for synthesis.

A real plan reviewer doesn't think clause-by-clause. They reason
topic-by-topic: "let me check the egress story" pulls in occupant
load AND egress widths AND exit count AND travel distance AND dead
ends, then writes ONE comment about whether the egress works as a
system. Clause-by-clause synthesis (which is what the review engine
used to do) produces five separate findings about the same corridor
that don't see each other — noisy, redundant, and unlike how an
actual review reads.

This module is the routing layer that fixes that. After retrieval +
applicability filtering, every surviving clause gets routed to its
"compliance topic" via keyword scoring against a curated taxonomy.
The synthesis stage then iterates topics rather than clauses and
writes one finding per topic, citing every clause in the cluster.

Design notes:

* The taxonomy is **lexical, not learned**. Each topic carries a
  list of seed phrases; a clause's score against a topic is the sum
  of phrase hits in its title + snippet. Lexical scoring is
  deterministic, fast, and easy for a reviewer to audit ("why did
  this clause go to 'sprinklers'? — because the snippet says
  'NFPA 13' five times"). When we have ground-truth-tagged clauses
  later we can swap in an embedding-based router.

* Topics are **discipline-aware**. A clause whose retrieval picked
  up the "ventilation" discipline can land in mechanical-side topics
  but not (say) accessibility-side ones. This prevents weird
  cross-routing where a fire-rated wall clause ends up in an
  accessibility topic because they both happen to mention "door".

* Clauses with no clear topic land in **"other"**. The synthesis
  loop still produces one finding per "other" clause (legacy 1:1
  behaviour) so we never lose a clause. As we tune the taxonomy
  this bucket shrinks.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Topic taxonomy
# ---------------------------------------------------------------------------
# Seed phrases are lowercased, whole-phrase matched against the
# clause's title + snippet. Match is plain substring on whole-word
# boundaries — case-insensitive but otherwise literal. Over-tuned
# regexes here have historically caused more pain than they prevent.


@dataclass(frozen=True)
class Topic:
    id: str
    label: str
    seeds: tuple[str, ...]
    disciplines: tuple[str, ...]


TOPICS: tuple[Topic, ...] = (
    # ── Occupancy & code-applicability layer ──────────────────────
    Topic(
        id="occupancy_classification",
        label="Occupancy classification & mixed use",
        seeds=(
            "occupancy classification",
            "occupancy group",
            "mixed occupancy",
            "non-separated occupancies",
            "separated occupancies",
            "incidental use",
            "accessory occupancy",
        ),
        disciplines=("fire-life-safety", "architectural", "structural"),
    ),
    Topic(
        id="construction_type_allowable",
        label="Construction type, allowable area & height",
        seeds=(
            "construction type",
            "type i",
            "type ii",
            "type iii",
            "type iv",
            "type v",
            "allowable area",
            "allowable height",
            "table 506",
            "story limit",
            "height limit",
            "frontage increase",
        ),
        disciplines=("fire-life-safety", "structural", "architectural"),
    ),
    # ── Egress system ────────────────────────────────────────────
    Topic(
        id="egress_capacity",
        label="Egress capacity & occupant load",
        seeds=(
            "occupant load",
            "occupant load factor",
            "egress capacity",
            "egress width",
            "minimum width",
            "stairway width",
            "egress width per occupant",
            "capacity factor",
        ),
        disciplines=("fire-life-safety", "architectural", "accessibility"),
    ),
    Topic(
        id="egress_paths",
        label="Egress paths, travel distance & dead ends",
        seeds=(
            "travel distance",
            "exit access travel",
            "common path of egress",
            "common path",
            "dead end",
            "intervening room",
            "exit access",
        ),
        disciplines=("fire-life-safety", "architectural"),
    ),
    Topic(
        id="exits_count_arrangement",
        label="Number & arrangement of exits",
        seeds=(
            "number of exits",
            "minimum number of exits",
            "exit separation",
            "remoteness",
            "diagonal of the area",
            "exit doorways required",
            "two exits",
            "three exits",
        ),
        disciplines=("fire-life-safety", "architectural"),
    ),
    Topic(
        id="doors_and_hardware",
        label="Egress doors & door hardware",
        seeds=(
            "door swing",
            "panic hardware",
            "fire exit hardware",
            "self-closing",
            "self closing",
            "latching",
            "egress door",
            "door operation",
            "opening force",
            "thumbturn",
        ),
        disciplines=("fire-life-safety", "accessibility", "architectural"),
    ),
    Topic(
        id="stairs_and_ramps",
        label="Stairs, ramps & exit components",
        seeds=(
            "stair",
            "stairway",
            "stairwell",
            "ramp slope",
            "running slope",
            "tread",
            "riser",
            "handrail",
            "guard",
            "landing",
            "winder",
            "spiral stair",
        ),
        disciplines=("fire-life-safety", "accessibility", "architectural"),
    ),
    # ── Fire-resistance + protection ─────────────────────────────
    Topic(
        id="fire_resistance_assemblies",
        label="Fire-resistance-rated assemblies",
        seeds=(
            "fire rating",
            "fire-resistance rating",
            "fire resistance rating",
            "rated assembly",
            "rated wall",
            "rated floor",
            "occupancy separation",
            "fire barrier",
            "fire partition",
            "fire wall",
            "horizontal assembly",
        ),
        disciplines=("fire-life-safety", "structural", "architectural"),
    ),
    Topic(
        id="opening_protectives",
        label="Opening protectives in rated assemblies",
        seeds=(
            "opening protective",
            "fire damper",
            "smoke damper",
            "fire window",
            "rated glazing",
            "wired glass",
            "fire door rating",
            "rated door assembly",
        ),
        disciplines=("fire-life-safety", "mechanical", "architectural"),
    ),
    Topic(
        id="sprinklers",
        label="Sprinkler protection",
        seeds=(
            "sprinkler",
            "nfpa 13",
            "nfpa 13r",
            "automatic sprinkler",
            "sprinklered",
            "sprinkler density",
            "fire pump",
            "standpipe",
            "ordinary hazard",
            "extra hazard",
        ),
        disciplines=("fire-life-safety",),
    ),
    Topic(
        id="alarms_and_detection",
        label="Fire alarm & smoke detection",
        seeds=(
            "fire alarm",
            "smoke detector",
            "heat detector",
            "manual pull station",
            "notification appliance",
            "audible visible",
            "occupant notification",
            "fire alarm control unit",
        ),
        disciplines=("fire-life-safety", "electrical"),
    ),
    Topic(
        id="smoke_control",
        label="Smoke control, smokeproof enclosures & atria",
        seeds=(
            "smoke control",
            "smoke compartment",
            "smokeproof enclosure",
            "atrium",
            "smoke management",
            "pressurization",
            "smoke vent",
            "draft curtain",
        ),
        disciplines=("fire-life-safety", "mechanical"),
    ),
    Topic(
        id="high_rise_systems",
        label="High-rise life-safety systems",
        seeds=(
            "high-rise",
            "high rise",
            "fire command center",
            "emergency power for life safety",
            "elevator recall",
            "firefighter elevator",
            "firefighter service",
            "occupant evacuation elevator",
        ),
        disciplines=("fire-life-safety", "electrical"),
    ),
    Topic(
        id="hazmat_control_areas",
        label="Hazardous materials & control areas",
        seeds=(
            "control area",
            "maximum allowable quantity",
            "maq",
            "hazmat",
            "hazardous material",
            "group h",
            "exempt amount",
            "spill control",
            "secondary containment",
        ),
        disciplines=("fire-life-safety", "mechanical"),
    ),
    Topic(
        id="interior_finish_flame_spread",
        label="Interior finish — flame spread & smoke development",
        seeds=(
            "interior finish",
            "flame spread",
            "smoke developed",
            "class a",
            "class b",
            "class c",
            "wall finish",
            "ceiling finish",
        ),
        disciplines=("fire-life-safety", "architectural"),
    ),
    # ── Structural ───────────────────────────────────────────────
    Topic(
        id="structural_loads",
        label="Structural design loads & combinations",
        seeds=(
            "load combination",
            "design load",
            "live load",
            "dead load",
            "wind load",
            "snow load",
            "seismic load",
            "load factor",
            "asd",
            "lrfd",
            "service load",
        ),
        disciplines=("structural",),
    ),
    Topic(
        id="seismic_design",
        label="Seismic design",
        seeds=(
            "seismic design category",
            "seismic detailing",
            "earthquake",
            "ground motion",
            "lateral system",
            "drift",
            "base shear",
            "diaphragm",
            "shear wall",
            "moment frame",
        ),
        disciplines=("structural",),
    ),
    # ── Mechanical / plumbing ────────────────────────────────────
    Topic(
        id="ventilation",
        label="Ventilation & outdoor air",
        seeds=(
            "ventilation rate",
            "outdoor air",
            "air change",
            "ashrae 62",
            "supply air",
            "exhaust air",
            "make-up air",
            "natural ventilation",
        ),
        disciplines=("mechanical",),
    ),
    Topic(
        id="hvac_systems",
        label="HVAC equipment & ducts",
        seeds=(
            "hvac",
            "air handler",
            "ductwork",
            "duct construction",
            "thermal envelope",
            "boiler",
            "chiller",
            "cooling tower",
            "heat pump",
        ),
        disciplines=("mechanical",),
    ),
    Topic(
        id="commercial_kitchens",
        label="Commercial kitchen hoods & exhaust",
        seeds=(
            "commercial kitchen",
            "type i hood",
            "type ii hood",
            "grease duct",
            "ansul",
            "kitchen exhaust",
            "kitchen suppression",
        ),
        disciplines=("mechanical", "fire-life-safety"),
    ),
    # ── Electrical / lighting ────────────────────────────────────
    Topic(
        id="emergency_power",
        label="Emergency & standby power",
        seeds=(
            "emergency power",
            "standby power",
            "generator",
            "transfer switch",
            "battery backup",
            "ups",
            "uninterruptible power",
            "level 1 essential",
        ),
        disciplines=("electrical", "fire-life-safety"),
    ),
    Topic(
        id="lighting_and_signs",
        label="Egress lighting & exit signs",
        seeds=(
            "egress lighting",
            "exit sign",
            "exit signage",
            "emergency illumination",
            "illumination level",
            "foot-candle",
            "foot candle",
            "lux",
            "lighting power density",
        ),
        disciplines=("electrical", "fire-life-safety"),
    ),
    Topic(
        id="electrical_distribution",
        label="Electrical distribution, panels & circuits",
        seeds=(
            "panelboard",
            "feeder",
            "branch circuit",
            "ocpd",
            "overcurrent protective device",
            "ground fault",
            "gfci",
            "afci",
            "service entrance",
        ),
        disciplines=("electrical",),
    ),
    # ── Accessibility ────────────────────────────────────────────
    Topic(
        id="accessible_routes",
        label="Accessible routes & path-of-travel",
        seeds=(
            "accessible route",
            "accessible path",
            "passing space",
            "running slope",
            "cross slope",
            "maneuvering clearance",
            "wheelchair turning space",
        ),
        disciplines=("accessibility",),
    ),
    Topic(
        id="accessible_doors",
        label="Accessible doors & maneuvering clearances",
        seeds=(
            "door clearance",
            "maneuvering clearance at door",
            "pull side",
            "push side",
            "door opening force",
            "accessible door",
            "smooth lower",
        ),
        disciplines=("accessibility",),
    ),
    Topic(
        id="accessible_fixtures",
        label="Accessible toilet rooms & fixtures",
        seeds=(
            "accessible toilet",
            "lavatory",
            "grab bar",
            "water closet",
            "drinking fountain",
            "urinal",
            "accessible shower",
            "transfer side",
        ),
        disciplines=("accessibility",),
    ),
    Topic(
        id="accessible_parking_signage",
        label="Accessible parking & signage",
        seeds=(
            "accessible parking",
            "van accessible",
            "international symbol of accessibility",
            "isa symbol",
            "tactile sign",
            "directional sign",
            "raised characters",
            "braille",
        ),
        disciplines=("accessibility",),
    ),
)


# Sentinel id for clauses that don't match any topic — they still
# produce one finding each so nothing gets lost.
OTHER_TOPIC_ID = "other"


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


@dataclass
class TopicCluster:
    """One topic plus the list of retrieval results that landed in it."""

    topic_id: str
    label: str
    clauses: list[dict[str, Any]] = field(default_factory=list)


#: Cap on how many unmatched ("other") clauses become their own
#: finding. Each one costs a synthesis call (and a self-critique call,
#: and possibly vision-tool calls), so unbounded would detonate cost on
#: any review where the topic taxonomy is out-of-language for the KB.
#: 12 is enough for a comprehensive review without runaway spend.
MAX_OTHER_FINDINGS_PER_REVIEW = 12


def cluster_clauses(
    clauses: Sequence[dict[str, Any]],
    review_disciplines: Iterable[str] = (),
) -> list[TopicCluster]:
    """Group retrieval results into topic clusters.

    Each clause is routed to the highest-scoring topic. Ties broken
    by topic order (egress-related first, structural/mechanical
    later) which matches the priority a real reviewer would give.

    Clauses that match NO topic each get their own single-clause
    cluster (under ``OTHER_TOPIC_ID`` with a clause-specific label) so
    they each produce a separate finding, rather than being folded
    into one mega-finding. We hit this path constantly on non-English
    KBs (Russian SP/TSN, Arabic SBC) where the topic taxonomy's
    English seed phrases don't lexically match the clause text.

    Bounded by ``MAX_OTHER_FINDINGS_PER_REVIEW`` so a wide retrieval
    that misses the taxonomy can't generate dozens of synthesis calls.
    Clauses are kept in retrieval-score order — the best-ranked
    unmatched clauses get their findings; the long tail is dropped.

    ``review_disciplines`` is the list the planner produced for this
    review — used to disqualify topics outside scope so a clause that
    mentions both "occupancy" and "ramp slope" doesn't drift into
    accessibility on a fire-only review.
    """
    review_set = set(review_disciplines or ())
    by_topic: dict[str, TopicCluster] = {}
    unmatched: list[dict[str, Any]] = []

    for clause in clauses:
        text = _clause_text(clause)
        scored = _score_topics(text, review_set)
        if scored:
            best = scored[0]
            cluster = by_topic.get(best.id)
            if cluster is None:
                cluster = TopicCluster(topic_id=best.id, label=best.label)
                by_topic[best.id] = cluster
            cluster.clauses.append(clause)
        else:
            unmatched.append(clause)

    # Stable ordering: topics in the declared TOPICS order first,
    # then the per-clause "other" findings. Reviewers see
    # fire-life-safety topics before mechanical, mechanical before
    # accessibility, etc.
    ordered: list[TopicCluster] = []
    for t in TOPICS:
        if t.id in by_topic:
            ordered.append(by_topic[t.id])

    # Per-clause cluster for each unmatched clause, capped + sorted by
    # retrieval score so the highest-scoring ones become findings.
    if unmatched:
        unmatched_sorted = sorted(
            unmatched,
            key=lambda c: float(c.get("score") or 0.0),
            reverse=True,
        )[:MAX_OTHER_FINDINGS_PER_REVIEW]
        for clause in unmatched_sorted:
            ordered.append(
                TopicCluster(
                    topic_id=OTHER_TOPIC_ID,
                    label=_label_for_unmatched_clause(clause),
                    clauses=[clause],
                )
            )

    return ordered


def _label_for_unmatched_clause(clause: dict[str, Any]) -> str:
    """Build a meaningful label for a single unmatched clause so the
    finding card shows something specific (e.g. "SP 54 §7.2.1 — Stair
    landing geometry") instead of the bland generic "Other compliance
    items" label that came from the old folded "other" cluster.

    Falls back gracefully when the metadata is sparse — we always
    return something non-empty.
    """
    metadata = clause.get("metadata") or {}
    section = ""
    section_title = ""
    if isinstance(metadata, dict):
        section = str(metadata.get("section_number") or "").strip()
        section_title = str(metadata.get("section_title") or "").strip()
    title = str(clause.get("title") or "").strip()

    parts: list[str] = []
    if section:
        parts.append(f"§{section}" if not section.startswith("§") else section)
    if section_title:
        parts.append(section_title)
    elif title:
        parts.append(title)

    label = " — ".join(p for p in parts if p)
    return label[:200] if label else "Compliance item"


def _clause_text(clause: dict[str, Any]) -> str:
    parts = [
        str(clause.get("title") or ""),
        str(clause.get("snippet") or ""),
    ]
    metadata = clause.get("metadata") or {}
    if isinstance(metadata, dict):
        section = metadata.get("section_number") or ""
        section_title = metadata.get("section_title") or ""
        if section:
            parts.append(str(section))
        if section_title:
            parts.append(str(section_title))
    return " ".join(parts).lower()


_WORD_BOUNDARY_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _seed_pattern(seed: str) -> re.Pattern[str]:
    """Word-boundary regex for a seed phrase. Cached because every
    review re-uses the same patterns and recompiling is wasteful.

    The last word of the seed is allowed an optional ``s`` suffix so
    "accessible route" matches "accessible routes", "exit doorway"
    matches "exit doorways", etc. — without making "stair" match
    "stairwell" (still a hard word boundary). This is the simplest
    form of stemming that handles English plurals correctly without
    pulling in a real morphological library.
    """
    cached = _WORD_BOUNDARY_RE_CACHE.get(seed)
    if cached is not None:
        return cached
    parts = [p for p in seed.split() if p]
    if not parts:
        # Empty seed → never matches. (Defensive: shouldn't happen.)
        pattern = re.compile(r"(?!.)")
        _WORD_BOUNDARY_RE_CACHE[seed] = pattern
        return pattern
    body_parts = [re.escape(p) for p in parts[:-1]]
    last = re.escape(parts[-1]) + r"s?"
    # Words inside a seed phrase can be separated by whitespace OR a
    # hyphen in the actual text — so "dead end" matches both "dead
    # end" AND "dead-end". This is essential for compound terms that
    # codes use both styles for ("dead-end corridor", "common-path",
    # "high-rise").
    sep = r"[\s\-]+"
    if body_parts:
        body = sep.join(body_parts) + sep + last
    else:
        body = last
    # `\b` doesn't work cleanly around hyphens, so we anchor on
    # non-word characters.
    pattern = re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE)
    _WORD_BOUNDARY_RE_CACHE[seed] = pattern
    return pattern


def _score_topics(text: str, review_disciplines: set[str]) -> list[Topic]:
    """Return topics that scored ≥ 1, sorted descending by score.

    Each seed counts at most once per clause — a snippet that says
    "stairway" three times shouldn't out-vote a snippet that says
    "stairway" once and "egress capacity" once. Topic relevance is
    about *breadth* of seed coverage, not raw frequency.
    """
    if not text:
        return []
    scored: list[tuple[int, int, Topic]] = []
    for index, topic in enumerate(TOPICS):
        # If the review was scoped to specific disciplines, require
        # the topic to overlap with at least one of them. Empty
        # review_disciplines means "no scoping" — every topic eligible.
        if (
            review_disciplines
            and not (set(topic.disciplines) & review_disciplines)
        ):
            continue
        score = sum(
            1 for seed in topic.seeds if _seed_pattern(seed).search(text)
        )
        if score > 0:
            scored.append((score, -index, topic))  # negate index for stable sort
    if not scored:
        return []
    scored.sort(key=lambda triple: (triple[0], triple[1]), reverse=True)
    return [t for _s, _i, t in scored]


# ---------------------------------------------------------------------------
# Render the cluster as a synthesis prompt input
# ---------------------------------------------------------------------------


def render_cluster_for_prompt(cluster: TopicCluster) -> str:
    """Render the topic + every clause in it as a single human-readable
    block for the synthesis prompt. Each clause is numbered so the
    AI's prose can reference [1], [2], etc., and the engine can map
    those back to evidence rows."""
    if cluster.topic_id == OTHER_TOPIC_ID:
        header = "Topic: (uncategorised compliance item)"
    else:
        header = f"Topic: {cluster.label}"
    lines = [header]
    for idx, clause in enumerate(cluster.clauses, start=1):
        title = str(clause.get("title") or "(untitled)")
        snippet = str(clause.get("snippet") or "").strip()
        metadata = clause.get("metadata") or {}
        section = metadata.get("section_number") or ""
        page = metadata.get("page_number")
        suffix_bits = []
        if section:
            suffix_bits.append(f"§{section}")
        if page:
            suffix_bits.append(f"p.{page}")
        suffix = f" ({', '.join(suffix_bits)})" if suffix_bits else ""
        lines.append(f"  [{idx}] {title}{suffix}")
        if snippet:
            # Cap each clause snippet at 1500 chars so a topic with 5
            # huge clauses doesn't blow the synthesis prompt.
            shown = snippet[:1500]
            if len(snippet) > 1500:
                shown += " […]"
            lines.append(f"      {shown}")
    return "\n".join(lines)
