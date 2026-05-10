"""Submission inventory — vision-LLM reconnaissance pass.

The platform's biggest accuracy lift comes from knowing what's actually
on each uploaded sheet *before* deciding what to review. Without this,
the engine fans out to all 25 compliance topics regardless of whether
the submission contains anything relevant to those topics — which is
how we ended up with reviews where 17 of 19 findings were variations
on "submit X package."

This module builds a structured inventory of every page in the design
package by rendering each as an image and asking a fast Haiku vision
call to classify it:

    {
      "sheets": [
        {
          "file_id": "<uuid>",
          "filename": "A2.0 Floor Plan.pdf",
          "page_number": 1,
          "discipline": "architectural",
          "sheet_type": "floor_plan",
          "title": "2nd floor plan",
          "key_elements": ["rooms", "corridors", "stairs", "doors"],
          "occupancy_hints": ["assembly", "office"],
          "notes": "Floor plan with room labels, door numbers, "
                   "stair locations. No occupant load schedule visible."
        },
        ...
      ],
      "disciplines_present": ["architectural", "fire-life-safety"],
      "disciplines_absent": ["structural", "mechanical", "electrical"],
      "review_scope": {
        "in_scope": ["architectural", "fire-life-safety"],
        "out_of_scope": ["structural", "mechanical", "electrical"],
        "missing_for_complete_review": [
          "Structural drawings (S-series)",
          "Mechanical drawings + schedules (M-series)",
          "Electrical drawings + single-line (E-series)"
        ]
      }
    }

Cached on ``submission.fact_model["sheet_inventory"]`` so it only
runs once per submission lifetime; subsequent reviews reuse it.

Cost: ~$0.003 per sheet (Haiku vision). A 10-sheet submission costs
~$0.03 to inventory, paid once.

Why Haiku not Sonnet: this is a classification task, not a reasoning
task. Haiku is plenty for "what's on this page?" and gives the
inventory in 5–10 seconds per page; Sonnet would take 3× longer and
cost 5× more for the same answer.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.orm import Session

from app.models import FileRole, Submission

logger = logging.getLogger(__name__)


# Maximum number of pages we'll inventory across the whole submission.
# Lifted from 30 → 2000 to support real Stage-3 / DD / CD packages
# which routinely run 200–500 drawing sheets plus hundreds of pages
# of specs and narratives. At Haiku-vision pricing (~$0.003/page) a
# fully-saturated 2000-page inventory costs ~$6 — paid once per
# submission, amortized across every review run.
#
# Most submissions won't hit the cap; the per-file fast path (file-
# level classification done at upload time by submission_classifier)
# means we already know what each file IS without renderering every
# page, so we can skip vision inventory on pages whose role is
# already obvious (spec body pages, calc-report continuations, etc.)
# and concentrate the budget on drawings — where vision actually
# adds signal beyond filename + extracted text.
MAX_PAGES_TO_INVENTORY = 2000

# Maximum pages to inventory per file. Drawing sets up to 200 sheets
# get fully indexed; longer docs (rare but possible — "consolidated
# DD package") get the first 200 plus a representative tail sample
# handled by the file_kind-aware page selector.
MAX_PAGES_PER_FILE = 200

# How many files we'll fan out the inventory work across in parallel.
# Each worker holds a Haiku-vision call open; at 6 in flight the
# Anthropic Tier 3 rate limit (2K RPM) is comfortably under-utilized.
# Drop to 2-3 if the deployment is on the free trial tier.
INVENTORY_FILE_CONCURRENCY = 6


# ---------------------------------------------------------------------------
# Discipline + sheet-type vocabulary
# ---------------------------------------------------------------------------
# Constraining the model to a fixed enum makes downstream scoping
# code reliable — no string-matching against free-form "MEP" /
# "M.E.P." / "Mechanical, Electrical, and Plumbing" variants.

DISCIPLINES = (
    "architectural",      # A-series, plans, sections, elevations, details
    "structural",         # S-series, framing, foundations
    "mechanical",         # M-series, HVAC, ducts, AHUs
    "electrical",         # E-series, panels, lighting, single-line
    "plumbing",           # P-series, water supply, drainage
    "fire-life-safety",   # FA, FP, sprinkler, code summary, life-safety plan
    "civil",              # C-series, site, grading, drainage
    "landscape",          # L-series
    "interior",           # ID-series
    "general",            # cover sheets, sheet index, general notes
    "narrative",          # written specs, code summaries, project narrative
    "unknown",            # vision call couldn't classify
)


SHEET_TYPES = (
    "site_plan",
    "floor_plan",
    "reflected_ceiling_plan",
    "section",
    "elevation",
    "detail",
    "schedule",            # door/equipment/finish schedules
    "diagram",             # single-line, riser, system
    "code_summary",
    "life_safety_plan",
    "structural_framing",
    "structural_section",
    "general_notes",
    "specification",
    "render",              # marketing/concept render — typically no compliance signal
    "title_sheet",
    "sheet_index",
    "context_document",    # text-heavy, e.g. spec book / project brief
    "other",
)


# ---------------------------------------------------------------------------
# Vision-LLM prompts
# ---------------------------------------------------------------------------

_INVENTORY_SYSTEM = """\
You classify construction-design sheets for a compliance-review platform.
You will be shown ONE rendered page from a PDF in the design package.

Return STRICT JSON with this exact schema:
{
  "discipline": "<one of: architectural | structural | mechanical | electrical | plumbing | fire-life-safety | civil | landscape | interior | general | narrative | unknown>",
  "sheet_type": "<one of: site_plan | floor_plan | reflected_ceiling_plan | section | elevation | detail | schedule | diagram | code_summary | life_safety_plan | structural_framing | structural_section | general_notes | specification | render | title_sheet | sheet_index | context_document | other>",
  "title": "<short title visible on the sheet, or '' if none>",
  "key_elements": ["<3-7 short tags listing what's actually drawn or shown — e.g. 'rooms', 'door schedule', 'AHU equipment', 'rebar details', 'site contours'>"],
  "occupancy_hints": ["<empty list, OR up to 3 IBC/SBC-style occupancy class hints visible: e.g. 'assembly', 'business', 'residential'>"],
  "notes": "<one short sentence describing what a reviewer would actually see — what's drawn, what's labeled, what's NOT shown that you'd expect>"
}

Rules:
- Be conservative. If you can't confidently identify the discipline, return 'unknown'.
- A render or 3D visualization with no annotations is sheet_type=render and discipline=general.
- A code-summary table even on an "A" sheet is sheet_type=code_summary discipline=fire-life-safety.
- A page that's mostly written prose (project narrative, spec section, design basis) is sheet_type=context_document discipline=narrative.
- Return JSON ONLY — no markdown fences, no commentary outside the JSON.
"""


_INVENTORY_USER_TEMPLATE = """\
Classify this design sheet.

Filename: {filename}
Page: {page_number}
"""


# ---------------------------------------------------------------------------
# Build / load
# ---------------------------------------------------------------------------


def build_or_load_inventory(
    db: Session,
    submission: Submission,
    *,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """Return the structured inventory for a submission.

    If a cached inventory exists on ``submission.fact_model['sheet_inventory']``
    and ``force_rebuild`` is False, return it as-is. Otherwise render
    each design/context sheet, classify it via Haiku-vision, derive
    the review scope, persist on the submission, and return.

    Always returns a dict with the documented schema. On total failure
    (no LLM, no PyMuPDF, etc.) returns a minimal stub so callers have
    something to work with — they fall back to discipline classification
    by file name, the same way the platform behaved before this module
    existed.
    """
    fm = submission.fact_model or {}
    cached = fm.get("sheet_inventory")
    if cached and not force_rebuild:
        return cached

    inventory = _build_inventory(submission)
    submission.fact_model = {**fm, "sheet_inventory": inventory}
    db.add(submission)
    db.commit()
    db.refresh(submission)
    return inventory


def _build_inventory(submission: Submission) -> dict[str, Any]:
    """Run the vision pass over the submission's design + context files."""
    from app.services.document_service import get_document_service
    from app.services.llm import get_classifier_llm_provider
    from app.services.storage import get_storage

    # Use the cheap-tier classifier provider (Haiku for Anthropic) —
    # this is a bounded "what's on this page?" classification task,
    # not a reasoning task. Haiku is ~5-10x faster per call and saves
    # 30-60 seconds of wall-clock per review on a typical submission.
    llm = get_classifier_llm_provider()
    if not llm.is_enabled:
        return _empty_inventory("LLM not enabled — no inventory built")

    docs_svc = get_document_service()
    storage = get_storage()

    files = list(submission.files or [])
    # Inventory design + context files. Skip role=regulation if any
    # ever land here — those aren't part of the project being reviewed.
    candidate_files = [
        f for f in files
        if _file_role_value(f) in {FileRole.design.value, FileRole.context.value}
    ]
    if not candidate_files:
        return _empty_inventory("No design/context files to inventory")

    # Per-file budgeting. Allocate budget globally across files so a
    # 500-page mega-PDF doesn't consume the entire submission's
    # inventory capacity. Each file gets min(MAX_PAGES_PER_FILE,
    # global_budget / file_count) — with a floor so even small
    # contributions get a few pages.
    n_files = len(candidate_files)
    if n_files == 0:
        return _empty_inventory("No design/context files to inventory")
    fair_share = max(8, MAX_PAGES_TO_INVENTORY // max(n_files, 1))
    per_file_budget = min(MAX_PAGES_PER_FILE, fair_share)

    # Skip the vision call entirely on files whose document_kind is
    # known and uninteresting for the inventory map. Specs + calcs +
    # narratives are already classified at upload time; rendering
    # every page just confirms what we already know. We still emit
    # ONE inventory row per file so the agent's find_* tools can
    # find them.
    fast_path_kinds = {"specification", "calculation", "report", "narrative"}

    def inventory_one_file(f: Any) -> list[dict[str, Any]]:
        """Inventory one file. Runs in a worker thread; uses only the
        argument and module-level helpers — no shared mutable state."""
        rows: list[dict[str, Any]] = []
        try:
            path = storage.open_path(f.storage_key)
        except Exception:
            logger.exception("Failed to open file for inventory: %s", f.filename)
            return rows

        # Fast path: trust the upload-time classification for non-drawing
        # documents. Emit one summary row per file rather than rendering
        # every spec page through vision.
        kind = (getattr(f, "document_kind", None) or "").lower()
        if kind in fast_path_kinds:
            rows.append({
                "file_id": f.id,
                "filename": f.filename,
                "page_number": 1,
                "discipline": (getattr(f, "discipline", None) or "narrative"),
                "sheet_type": _role_to_sheet_type(
                    getattr(f, "document_role", None)
                ),
                "title": f.filename,
                "key_elements": [kind],
                "occupancy_hints": [],
                "notes": (
                    f"{kind.title()} document — pre-classified at upload time; "
                    "vision inventory skipped."
                ),
                "via": "fast_path_classification",
            })
            return rows

        try:
            images = docs_svc.render_pdf_pages_as_images(
                path,
                max_pages=per_file_budget,
                start_page=0,
            )
        except Exception:
            logger.exception("Render failed for %s", f.filename)
            images = []

        if not images:
            rows.append({
                "file_id": f.id,
                "filename": f.filename,
                "page_number": 1,
                "discipline": (getattr(f, "discipline", None) or "unknown"),
                "sheet_type": "other",
                "title": "",
                "key_elements": [],
                "occupancy_hints": [],
                "notes": "Could not render this file as page images.",
            })
            return rows

        for image in images:
            page_number = int(image.get("page_number") or 1)
            classification = _classify_one_page(
                llm,
                filename=f.filename,
                page_number=page_number,
                image=image,
            )
            rows.append({
                "file_id": f.id,
                "filename": f.filename,
                "page_number": page_number,
                **classification,
            })
        return rows

    # File-level parallelism. Each worker holds one Haiku-vision call
    # open at a time; at INVENTORY_FILE_CONCURRENCY=6 we run six
    # concurrent classifications and stay well under typical Anthropic
    # tier rate limits. The GIL doesn't hurt because every worker is
    # blocked on HTTP I/O.
    from concurrent.futures import ThreadPoolExecutor

    sheets: list[dict[str, Any]] = []
    if INVENTORY_FILE_CONCURRENCY <= 1 or n_files == 1:
        # Sequential fallback — keeps tests deterministic and avoids
        # thread-pool overhead on tiny submissions.
        for f in candidate_files:
            sheets.extend(inventory_one_file(f))
    else:
        with ThreadPoolExecutor(
            max_workers=min(INVENTORY_FILE_CONCURRENCY, n_files)
        ) as ex:
            for rows in ex.map(inventory_one_file, candidate_files):
                sheets.extend(rows)

    # Hard cap — even with parallelism honour the global page budget
    # so a pathological 100-file submission doesn't blow the cost
    # envelope. Trim deterministically by file_id then page so the
    # truncation is reproducible.
    if len(sheets) > MAX_PAGES_TO_INVENTORY:
        logger.warning(
            "Inventory produced %d sheets — capping at %d. "
            "Consider raising MAX_PAGES_TO_INVENTORY for this org.",
            len(sheets),
            MAX_PAGES_TO_INVENTORY,
        )
        sheets.sort(key=lambda s: (s.get("file_id", ""), s.get("page_number", 0)))
        sheets = sheets[:MAX_PAGES_TO_INVENTORY]

    disciplines_present = sorted(
        {s["discipline"] for s in sheets if s["discipline"] not in ("unknown", "general")}
    )
    disciplines_absent = sorted(
        d for d in DISCIPLINES
        if d not in disciplines_present
        and d not in ("unknown", "general", "narrative")
    )

    return {
        "sheets": sheets,
        "disciplines_present": disciplines_present,
        "disciplines_absent": disciplines_absent,
        "review_scope": _scope_from_inventory(sheets, disciplines_present, disciplines_absent),
        "model": llm.label,
        "page_count": len(sheets),
    }


def _classify_one_page(
    llm: Any,
    *,
    filename: str,
    page_number: int,
    image: dict[str, str],
) -> dict[str, Any]:
    """Run the Haiku vision classifier on one rendered page.

    Returns the structured fields plus best-effort defaults if the
    model output can't be parsed cleanly.
    """
    user = _INVENTORY_USER_TEMPLATE.format(
        filename=filename, page_number=page_number
    )
    try:
        raw = llm.complete_json_with_images(
            system=_INVENTORY_SYSTEM,
            user=user,
            images=[image],
            temperature=0.0,
        )
    except Exception:
        logger.exception(
            "Vision classification failed for %s page %d", filename, page_number
        )
        raw = {}

    if not isinstance(raw, dict):
        raw = {}

    discipline = str(raw.get("discipline") or "unknown").strip().lower()
    if discipline not in DISCIPLINES:
        # Map common aliases the model might emit despite the schema.
        alias_map = {
            "fire": "fire-life-safety",
            "fls": "fire-life-safety",
            "fire-protection": "fire-life-safety",
            "hvac": "mechanical",
            "mep": "mechanical",  # coarse — split downstream if needed
            "site": "civil",
            "civil-site": "civil",
        }
        discipline = alias_map.get(discipline, "unknown")

    sheet_type = str(raw.get("sheet_type") or "other").strip().lower()
    if sheet_type not in SHEET_TYPES:
        sheet_type = "other"

    return {
        "discipline": discipline,
        "sheet_type": sheet_type,
        "title": str(raw.get("title") or "")[:200],
        "key_elements": _string_list(raw.get("key_elements"), max_items=8),
        "occupancy_hints": _string_list(raw.get("occupancy_hints"), max_items=4),
        "notes": str(raw.get("notes") or "")[:500],
    }


def _scope_from_inventory(
    sheets: list[dict[str, Any]],
    disciplines_present: list[str],
    disciplines_absent: list[str],
) -> dict[str, Any]:
    """Decide which disciplines this submission can actually be reviewed
    against, and which need additional drawings to evaluate.

    Conservative rule: a discipline is in-scope only when at least one
    sheet was confidently classified into it (or into a closely related
    sheet_type — e.g. a code_summary sheet implies fire-life-safety
    even if classified as architectural).
    """
    in_scope = list(disciplines_present)

    # Code summary / life-safety sheets imply fire-life-safety even
    # when the model called them architectural.
    has_code_summary_or_ls = any(
        s["sheet_type"] in ("code_summary", "life_safety_plan")
        for s in sheets
    )
    if has_code_summary_or_ls and "fire-life-safety" not in in_scope:
        in_scope.append("fire-life-safety")

    # Specifications / project narratives broaden review somewhat —
    # they often carry architectural + MEP + structural context.
    # We don't auto-add disciplines on narrative alone, but we note
    # the submission has narrative content for the scope router.

    out_of_scope = [d for d in disciplines_absent if d not in in_scope]

    # Human-readable list of what's missing for a complete review.
    nice_names = {
        "architectural": "Architectural drawings (A-series)",
        "structural": "Structural drawings (S-series)",
        "mechanical": "Mechanical drawings + schedules (M-series)",
        "electrical": "Electrical drawings + single-line (E-series)",
        "plumbing": "Plumbing drawings (P-series)",
        "fire-life-safety": "Fire-protection / life-safety package",
        "civil": "Civil / site drawings (C-series)",
    }
    missing = [
        nice_names[d] for d in out_of_scope if d in nice_names
    ]

    return {
        "in_scope": sorted(set(in_scope)),
        "out_of_scope": sorted(set(out_of_scope)),
        "missing_for_complete_review": missing,
    }


# ---------------------------------------------------------------------------
# Tiny helpers
# ---------------------------------------------------------------------------


def _empty_inventory(reason: str) -> dict[str, Any]:
    return {
        "sheets": [],
        "disciplines_present": [],
        "disciplines_absent": [],
        "review_scope": {
            "in_scope": [],
            "out_of_scope": [],
            "missing_for_complete_review": [],
        },
        "model": None,
        "page_count": 0,
        "skipped_reason": reason,
    }


def _string_list(value: Any, max_items: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for v in value:
        if not isinstance(v, str):
            continue
        s = v.strip()
        if s and s not in out:
            out.append(s[:80])
        if len(out) >= max_items:
            break
    return out


def _file_role_value(f: Any) -> str:
    """Return the file's role as a plain string, robust to either the
    SQLAlchemy enum or a raw string column."""
    role = getattr(f, "role", None)
    if role is None:
        return ""
    return getattr(role, "value", str(role))


def _role_to_sheet_type(document_role: str | None) -> str:
    """Map the upload-time per-file ``document_role`` into the
    inventory's ``sheet_type`` vocabulary. Used on the fast-path
    branch where we trust the classifier instead of rendering every
    page. The two vocabularies overlap heavily; this just smooths
    over the few names that differ."""
    if not document_role:
        return "other"
    role = document_role.strip().lower()
    if role in SHEET_TYPES:
        return role
    # Aliases / safe fallbacks for roles that don't appear in the
    # inventory vocabulary.
    aliases = {
        "calc_report": "specification",   # treated like a text doc
        "spec_section": "specification",
        "narrative": "context_document",
        "render": "render",
    }
    return aliases.get(role, "other")
