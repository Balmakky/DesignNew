"""Aggressive PAR extraction from drawings — vision over title blocks
+ deterministic package-shape inference.

The narrative-based extractor in ``context_extractor.py`` works fine
when the package contains a code summary or fire engineering report
that explicitly declares occupancy / construction type / sprinklered
/ height. On drawings-only packages — extremely common at concept
stage — those narratives don't exist and PAR completeness lands at
5%, which is what cratered the test reviews.

This module fills the gap with two extra signal sources:

  1. **Package-shape inference** (deterministic, free) — counts files
     by classification + walks discipline tags to infer fields the
     package shape itself reveals. If FP-series sheets exist, the
     building is sprinklered. If electrical / mechanical disciplines
     are present, MEP scope is in play. If the inventory found N
     elevation-tagged sheets, the structure has roughly N stories.
     None of these are perfect; they're confidence-low priors that
     fill empty fields without overriding higher-confidence sources.

  2. **Vision over project-info panels** (Haiku, ~$0.003/call) —
     renders the first page of every file classified as
     ``cover_sheet``, ``code_summary``, ``life_safety_plan``, or
     ``sheet_index`` and runs a focused Haiku-vision prompt that
     extracts the project information panel into PAR fields. Cover
     sheets and code-summary sheets reliably carry "Building Use:
     Hotel / Construction Type: II-A / Sprinklered: NFPA 13 /
     Stories: 12" in a structured panel; vision reads it accurately.

The two passes return a ``PartialPar`` shape with per-field
confidence + source attribution. The caller (context_extractor)
merges these with the LLM-driven narrative extraction by
priority: narrative > vision > shape-inference. Each layer can
backfill what the prior layers missed without overwriting their
higher-confidence values.

Cost on a 50-file submission: ~3-8 vision calls (only the
fact-bearing classifications are processed) × $0.003 = ~$0.025.
Paid once per submission.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.models import Submission, SubmissionFile

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Result shape
# ---------------------------------------------------------------------------


@dataclass
class PartialPar:
    """A partial PAR — fields the extractor was able to fill, with
    confidence + source attribution per field. Caller merges this
    with the narrative extractor's output."""

    fields: dict[str, Any] = field(default_factory=dict)
    # Per-field provenance: confidence in [0, 1] + source label
    # (e.g. "vision_cover_sheet:3001-ATR-...", "shape:fp_sheets_count").
    field_evidence: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Files vision actually inspected — populated alongside fields so
    # the wizard can show "the AI looked at these N pages" badges.
    files_inspected: list[str] = field(default_factory=list)

    def set_field(
        self,
        name: str,
        value: Any,
        *,
        confidence: float,
        source: str,
    ) -> None:
        """Set a PAR field unless a higher-confidence value is already
        recorded. Earlier-recorded high-confidence values win."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return
        existing_conf = (self.field_evidence.get(name) or {}).get("confidence", 0.0)
        if name in self.fields and existing_conf >= confidence:
            return
        self.fields[name] = value
        self.field_evidence[name] = {
            "value": value,
            "confidence": round(float(confidence), 3),
            "source": source,
        }


# ---------------------------------------------------------------------------
# Layer 1 — package-shape inference (deterministic)
# ---------------------------------------------------------------------------

# How confident we are in shape-derived fields. Deliberately low so the
# vision + narrative passes can override.
_SHAPE_CONF = 0.45


def infer_par_from_package_shape(submission: Submission) -> PartialPar:
    """Walk the submission's classified files and infer what the package
    shape itself reveals. Cheap, deterministic, runs in milliseconds.

    Conservative — every signal lands at confidence ~0.45 so a vision
    or narrative pass with confidence ≥0.7 cleanly overrides."""
    par = PartialPar()
    files = list(submission.files or [])
    if not files:
        return par

    # Count files by document_role / discipline. Pre-computed once so
    # the rules below are clean.
    by_discipline: dict[str, int] = {}
    by_role: dict[str, int] = {}
    has_fp_sheets = False
    has_mep_sheets = False
    has_structural_sheets = False
    has_civil_sheets = False
    has_arch_sheets = False
    elevation_count = 0
    floor_plan_count = 0

    for f in files:
        disc = (f.discipline or "").strip().lower()
        role = (f.document_role or "").strip().lower()
        kind = (f.document_kind or "").strip().lower()
        if disc:
            by_discipline[disc] = by_discipline.get(disc, 0) + 1
        if role:
            by_role[role] = by_role.get(role, 0) + 1
        if disc == "fire-life-safety" and kind == "drawing":
            has_fp_sheets = True
        if disc in {"mechanical", "electrical", "plumbing"}:
            has_mep_sheets = True
        if disc == "structural":
            has_structural_sheets = True
        if disc == "civil":
            has_civil_sheets = True
        if disc == "architectural":
            has_arch_sheets = True
        if role == "elevation":
            elevation_count += 1
        if role == "floor_plan":
            floor_plan_count += 1

    # Sprinklered. The presence of fire-life-safety drawings is a
    # strong signal — designers don't issue FP sheets for buildings
    # that aren't sprinklered. Mark "yes" at moderate confidence.
    if has_fp_sheets:
        par.set_field(
            "sprinklered",
            "yes",
            confidence=_SHAPE_CONF,
            source="shape:fp_sheets_present",
        )

    # Inferred disciplines for review scope. This isn't a PAR field
    # per se but the planner reads it from the same suggestion blob.
    inferred_disciplines: list[str] = []
    if has_fp_sheets:
        inferred_disciplines.append("fire-life-safety")
    if has_mep_sheets:
        inferred_disciplines.extend(
            d for d in ("mechanical", "electrical", "plumbing")
            if d in by_discipline and d not in inferred_disciplines
        )
    if has_structural_sheets:
        inferred_disciplines.append("structural")
    if has_arch_sheets and "fire-life-safety" not in inferred_disciplines:
        # Architectural sheets imply life-safety scope is reviewable
        # even when explicit FP sheets weren't classified.
        inferred_disciplines.append("fire-life-safety")
    if has_civil_sheets:
        inferred_disciplines.append("civil")
    if inferred_disciplines:
        par.set_field(
            "suggested_disciplines",
            inferred_disciplines,
            confidence=_SHAPE_CONF,
            source="shape:discipline_classification",
        )

    # Stories estimate — elevation count is a reasonable proxy at
    # concept stage when no explicit declaration exists. Cap at 80
    # so a misclassified-as-elevation sheet doesn't produce nonsense.
    if 1 <= elevation_count <= 80:
        par.set_field(
            "stories",
            elevation_count,
            confidence=_SHAPE_CONF * 0.7,  # weaker — elevation count is a rough proxy
            source=f"shape:elevation_count={elevation_count}",
        )

    return par


# ---------------------------------------------------------------------------
# Layer 2 — vision over project-info panels
# ---------------------------------------------------------------------------

# Which classified roles we'll render through vision. These are the
# files whose first page reliably carries a project information panel.
_VISION_PAR_ROLES: frozenset[str] = frozenset({
    "cover_sheet",
    "code_summary",
    "life_safety_plan",
    "sheet_index",
})

# Hard cap so a submission with 30 cover-tagged files doesn't run 30
# vision calls. Most real packages have 1-3 of each role; we sample
# the first few when there are more.
_VISION_PAR_MAX_FILES = 6

_VISION_PAR_CONF = 0.78


_VISION_PAR_SYSTEM = """\
You are reading ONE rendered page from a construction-design package — usually a cover sheet, code-summary sheet, or life-safety plan. The page typically has a project information panel (often in the title block area) that lists the building's regulatory facts.

Extract those facts into STRICT JSON with this exact schema:

{
  "occupancy":            "<primary occupancy classification, e.g. 'A-2', 'B', 'R-1', 'I-2', or '' if not visible>",
  "secondary_occupancies": ["<additional occupancy classes if mixed-use, e.g. ['B', 'S-2']; [] if single-occupancy or not visible>"],
  "construction_type":    "<construction type, e.g. 'I-A', 'II-A', 'V-B', or '' if not visible>",
  "sprinklered":          "<'yes' | 'no' | 'partial' | '' if not visible>",
  "sprinkler_standard":   "<sprinkler standard, e.g. 'NFPA 13', 'NFPA 13R', or '' if not visible>",
  "stories":              <integer stories or null if not visible>,
  "height_m":             <building height in metres or null if not visible>,
  "height_ft":            <building height in feet or null if not visible>,
  "area_sqft":            <total floor area in square feet or null if not visible>,
  "area_sqm":             <total floor area in square metres or null if not visible>,
  "fire_separation_distance_ft": <numeric or null if not visible>,
  "high_rise":            "<'yes' | 'no' | '' if not visible>",
  "atrium":               "<'yes' | 'no' | '' if not visible>",
  "project_name":         "<project name shown on the page, or ''>",
  "notes":                "<one short sentence noting which panel/area you read this from, or any caveats>"
}

Rules:
- Be conservative. If a field isn't clearly visible/legible on this page, return '' or null. Do not guess from the title or filename.
- Occupancy classification follows IBC/SBC letter-codes ('A-2' for assembly, 'B' for business, 'R-1' for hotel, 'I-2' for hospital, etc.). If the page says only 'Hotel' without a letter code, return 'R-1' (the standard mapping). If it says only 'Office', return 'B'. If unclear, return ''.
- Construction type uses 'I-A' / 'II-B' / etc. format with hyphen. If the page says 'Type 2A' or 'Type IIA', normalise to 'II-A'.
- Sprinklered: 'yes' if any fully-sprinklered language is present; 'partial' if only specific zones are noted; 'no' if explicitly stated unsprinklered; '' otherwise.
- Stories: integer count. Use the highest-numbered occupied floor visible.
- Height: convert if only one unit is given (1 m ≈ 3.281 ft). Set the unit you actually read, leave the other null.
- High-rise: 'yes' if explicitly declared OR if the height visibly exceeds 22m / 75ft AND occupancy isn't U/H.
- Project name: as it appears on the page; not the filename.

Return JSON ONLY — no markdown, no commentary outside the JSON.
"""


def extract_par_from_vision(
    db: Session,
    submission: Submission,
) -> PartialPar:
    """Run vision-based PAR extraction over project-info panels.

    Walks the submission's files filtered to PAR-relevant document
    roles, renders page 1 of each, runs Haiku-vision with a focused
    PAR-extraction prompt, and aggregates the results into a
    PartialPar. Returns an empty PartialPar when the LLM provider is
    disabled or no fact-bearing sheets exist.
    """
    from app.services.document_service import get_document_service
    from app.services.llm import get_classifier_llm_provider
    from app.services.storage import get_storage

    par = PartialPar()
    llm = get_classifier_llm_provider()
    if not getattr(llm, "is_enabled", False):
        return par

    storage = get_storage()
    docs = get_document_service()

    # Filter to fact-bearing classifications. These are the sheets that
    # reliably carry a project information panel; rendering any other
    # sheet would mostly waste the vision budget.
    candidates = [
        f for f in (submission.files or [])
        if (f.document_role or "").strip().lower() in _VISION_PAR_ROLES
        and "pdf" in (f.content_type or "").lower()
    ]
    # Soft cap. If a package has lots of cover sheets / code summaries,
    # process the first few — they're rarely additive after that.
    candidates = candidates[:_VISION_PAR_MAX_FILES]

    if not candidates:
        return par

    for f in candidates:
        try:
            path = storage.open_path(f.storage_key)
            if not path.exists():
                continue
        except Exception:
            logger.exception("Could not resolve %s for vision PAR", f.filename)
            continue

        try:
            images = docs.render_pdf_pages_as_images(
                path, max_pages=1, start_page=0
            )
        except Exception:
            logger.exception("Render failed for vision PAR on %s", f.filename)
            images = []
        if not images:
            continue

        try:
            raw = llm.complete_json_with_images(
                system=_VISION_PAR_SYSTEM,
                user=(
                    f"Extract the project information panel. Filename: "
                    f"{f.filename}. Document role: {f.document_role or 'unknown'}."
                ),
                images=[images[0]],
                temperature=0.0,
            )
        except Exception:
            logger.exception("Vision PAR call failed for %s", f.filename)
            continue
        if not isinstance(raw, dict):
            continue

        par.files_inspected.append(f.filename)
        source = f"vision_{f.document_role}:{f.filename[:60]}"
        _absorb_vision_response(par, raw, source=source)

    return par


def _absorb_vision_response(
    par: PartialPar,
    raw: dict[str, Any],
    *,
    source: str,
) -> None:
    """Pull individual PAR fields out of one vision response and merge
    into the running PartialPar."""

    def _set_str(name: str, value: Any) -> None:
        if not isinstance(value, str):
            return
        clean = value.strip()
        if not clean:
            return
        par.set_field(name, clean, confidence=_VISION_PAR_CONF, source=source)

    def _set_num(name: str, value: Any) -> None:
        if value is None or value == "":
            return
        try:
            n = float(value)
        except (TypeError, ValueError):
            return
        if n != n:  # NaN
            return
        par.set_field(name, n, confidence=_VISION_PAR_CONF, source=source)

    def _set_list(name: str, value: Any) -> None:
        if not isinstance(value, list):
            return
        items = [str(v).strip() for v in value if isinstance(v, str) and v.strip()]
        if not items:
            return
        par.set_field(name, items, confidence=_VISION_PAR_CONF, source=source)

    _set_str("occupancy", raw.get("occupancy"))
    _set_list("secondary_occupancies", raw.get("secondary_occupancies"))
    _set_str("construction_type", raw.get("construction_type"))
    _set_str("sprinklered", raw.get("sprinklered"))
    _set_str("sprinkler_standard", raw.get("sprinkler_standard"))
    _set_num("stories", raw.get("stories"))
    _set_num("height_m", raw.get("height_m"))
    _set_num("height_ft", raw.get("height_ft"))
    _set_num("area_sqft", raw.get("area_sqft"))
    _set_num("area_sqm", raw.get("area_sqm"))
    _set_num(
        "fire_separation_distance_ft",
        raw.get("fire_separation_distance_ft"),
    )
    _set_str("high_rise", raw.get("high_rise"))
    _set_str("atrium", raw.get("atrium"))
    _set_str("project_name", raw.get("project_name"))


# ---------------------------------------------------------------------------
# Public combined entry point
# ---------------------------------------------------------------------------


def enrich_par(db: Session, submission: Submission) -> PartialPar:
    """Combined PAR enrichment from package shape + vision over
    project-info panels. Returns a PartialPar whose ``fields`` is
    safe to merge into the wizard's suggestion blob.

    Layered: shape inference fills cheap priors first, vision then
    overrides with higher-confidence values where it can. The caller
    (context_extractor.extract_submission_context) is expected to
    further override these with narrative-text extraction when
    those signals are stronger still.
    """
    shape = infer_par_from_package_shape(submission)
    vision = extract_par_from_vision(db, submission)

    # Merge — vision wins on overlap because its confidence is
    # higher; PartialPar.set_field already enforces that.
    merged = PartialPar(
        fields=dict(shape.fields),
        field_evidence=dict(shape.field_evidence),
        files_inspected=list(shape.files_inspected),
    )
    for name, value in vision.fields.items():
        ev = vision.field_evidence.get(name) or {}
        merged.set_field(
            name,
            value,
            confidence=ev.get("confidence", _VISION_PAR_CONF),
            source=ev.get("source", "vision"),
        )
    merged.files_inspected.extend(vision.files_inspected)
    return merged
