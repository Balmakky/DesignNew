"""Per-file classification for submission documents — vision-first.

Tags every file uploaded to a submission with three structured
attributes the rest of the pipeline can route on:

    document_kind   — drawing | specification | narrative | calculation
                       | report | other
    discipline      — architectural | structural | civil | mechanical |
                       electrical | plumbing | fire-life-safety |
                       landscape | accessibility | general | unknown
    document_role   — cover_sheet | code_summary | floor_plan | section |
                       elevation | detail | schedule | spec_section |
                       calc_report | narrative | site_plan | sheet_index |
                       other

Plus a set of title-block fields harvested from drawings — sheet_number,
sheet_title, project_name, scale — surfaced into ``metadata_json`` so
the agent's ``find_sheets`` tool can query against them at review time.

Why vision-first. Filename conventions don't generalize. Every firm
codes their drawings differently (ISO 19650, AIA, custom firm
schemas), files get renamed in transit, typos sneak in, and any
filename-pattern catalog you build is one client away from breaking.
The ONE thing every drawing has in common is a title block — and
every spec, calc, and narrative announces what it is in its own first
page. So the platform now classifies by reading the actual document,
not by guessing from the filename.

Layered, in priority order:

    1. Vision call on page 1 (PRIMARY — always runs on PDFs when
       the LLM is enabled). Reads the title block, sees the document
       structure, returns ``document_kind``, ``discipline``,
       ``document_role``, ``sheet_number``, ``sheet_title``,
       ``project_name``, ``scale`` in one structured response.
    2. Extracted-text keyword rules (SUPPLEMENTARY). Fast and
       deterministic. CSI Division/Section markers ⇒ specification.
       'STRUCTURAL CALCULATIONS PACKAGE' ⇒ calculation.
       'CODE SUMMARY' ⇒ fire-life-safety narrative. These signals
       are unambiguous when they fire — used to confirm or refine
       the vision result, never override it.
    3. AIA letter-prefix (WEAK TIEBREAKER). Only fires when (1) and
       (2) leave the discipline as 'unknown' AND the filename matches
       the standard A-### / S-### / etc. pattern. This is the one
       filename signal that's truly portable across firms; everything
       else got removed in the May 2026 pivot to content-first.

Cost: Haiku-vision is ~$0.003 per page. One page per uploaded file
means a 100-doc submission costs ~$0.30 to classify — once,
amortised across every review run that submission ever has.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Vocabularies (kept in lock-step with the discipline taxonomy used by
# submission_inventory and the topic-driven retrieval planner).
# ---------------------------------------------------------------------------

DOCUMENT_KINDS = (
    "drawing",        # CAD-derived sheets with title blocks
    "specification",  # CSI Division/Section text
    "narrative",      # project description, code summary, design basis
    "calculation",    # structural / energy / plumbing calc reports
    "report",         # geotech, surveys, fire engineering reports
    "other",
)

DISCIPLINES = (
    "architectural",
    "structural",
    "civil",
    "mechanical",
    "electrical",
    "plumbing",
    "fire-life-safety",
    "landscape",
    "interior",
    "accessibility",
    "general",          # cover sheets, sheet index, general notes
    "narrative",        # text-only specs / narratives that span disciplines
    "unknown",
)

DOCUMENT_ROLES = (
    "cover_sheet",
    "sheet_index",
    "code_summary",
    "life_safety_plan",
    "floor_plan",
    "site_plan",
    "section",
    "elevation",
    "detail",
    "schedule",
    "spec_section",
    "calc_report",
    "narrative",
    "render",
    "other",
)


# ---------------------------------------------------------------------------
# AIA letter-prefix — the only filename rule we still trust, kept as a
# weak tiebreaker because it's a documented industry convention (not a
# firm-specific schema). When the leading "letter-dash-digits" pattern
# matches a file (A-101, S-201, M-301, FP-101), the letter reliably
# encodes the discipline.
# ---------------------------------------------------------------------------

_LEADING_DISCIPLINE_LETTER_RE = re.compile(
    r"(?:^|[\s/_-])"
    r"(?P<letter>a|s|c|m|e|p|fp|fa|l|id)"
    r"[-_.]"
    r"(?P<num>\d{1,4}[a-z]?(?:\.\d+)?)"
    r"(?:[\s_-]|\.pdf$|$)",
    re.IGNORECASE,
)

_LETTER_DISCIPLINE: dict[str, str] = {
    "a":  "architectural",
    "s":  "structural",
    "c":  "civil",
    "m":  "mechanical",
    "e":  "electrical",
    "p":  "plumbing",
    "fp": "fire-life-safety",
    "fa": "fire-life-safety",
    "l":  "landscape",
    "id": "interior",
}


# ---------------------------------------------------------------------------
# Text-content patterns. Fast, deterministic. When these fire, the
# document type is essentially settled — no firm makes a CSI-formatted
# spec and labels it as a drawing.
# ---------------------------------------------------------------------------

_SPEC_SIGNAL_RES = [
    re.compile(r"\bSECTION\s+\d{2}\s+\d{2}\s+\d{2}\b"),  # CSI MasterFormat
    re.compile(r"\bPART\s+(?:1|2|3)\s*[-—–]?\s*(?:GENERAL|PRODUCTS|EXECUTION)\b", re.IGNORECASE),
    re.compile(r"\bDIVISION\s+\d{1,2}\b", re.IGNORECASE),
]

_CALC_SIGNAL_RES = [
    re.compile(r"\bCALCULATIONS?\s+(?:PACKAGE|REPORT|SHEET)\b", re.IGNORECASE),
    re.compile(r"\bDESIGN\s+SUMMARY\b", re.IGNORECASE),
    re.compile(r"\bSTRUCTURAL\s+ANALYSIS\b", re.IGNORECASE),
]

_CODE_SUMMARY_SIGNAL_RES = [
    re.compile(r"\bCODE\s+SUMMARY\b", re.IGNORECASE),
    re.compile(r"\bCODE\s+ANALYSIS\b", re.IGNORECASE),
    re.compile(r"\bLIFE\s+SAFETY\s+(?:PLAN|NARRATIVE|SUMMARY)\b", re.IGNORECASE),
    re.compile(r"\bOCCUPANCY\s+CLASSIFICATION\b", re.IGNORECASE),
]

_NARRATIVE_SIGNAL_RES = [
    re.compile(r"\bDESIGN\s+BASIS\b", re.IGNORECASE),
    re.compile(r"\bPROJECT\s+(?:DESCRIPTION|NARRATIVE)\b", re.IGNORECASE),
    re.compile(r"\bDESIGN\s+NARRATIVE\b", re.IGNORECASE),
]


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class FileClassification:
    """Tags + provenance for one classified submission file."""

    document_kind: str = "other"
    discipline: str = "unknown"
    document_role: str = "other"
    confidence: float = 0.0
    signals: list[str] = field(default_factory=list)
    # Title-block fields harvested from drawings. Empty strings on
    # non-drawing docs (or when vision couldn't find them).
    sheet_number: str = ""
    sheet_title: str = ""
    project_name: str = ""
    scale: str = ""
    # Original raw response from the vision call. Stashed for debug
    # + future migrations.
    vision_raw: dict[str, Any] | None = None

    def to_metadata(self) -> dict[str, Any]:
        return {
            "document_kind": self.document_kind,
            "discipline": self.discipline,
            "document_role": self.document_role,
            "confidence": round(self.confidence, 3),
            "signals": list(self.signals),
            "sheet_number": self.sheet_number,
            "sheet_title": self.sheet_title,
            "project_name": self.project_name,
            "scale": self.scale,
            "vision_raw": self.vision_raw,
        }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def classify_submission_file(
    *,
    filename: str,
    extracted_text: str | None,
    storage_path: Any | None = None,
    enable_vision_fallback: bool = True,
) -> FileClassification:
    """Classify one submission file, vision-first.

    Args:
        filename: original upload filename (basename). Used only as a
            very weak tiebreaker (AIA letter-prefix) when the content
            signals leave the discipline ambiguous.
        extracted_text: the document's extracted text — first ~3000
            chars are scanned for CSI / calc / code-summary / narrative
            keywords. Pass None / empty when extraction hasn't run.
        storage_path: pathlib.Path to the file on disk. The vision
            call renders page 1 from here. When omitted, the vision
            layer is silently skipped.
        enable_vision_fallback: when False (tests, batch
            re-classification of non-PDF assets, cost-sensitive
            deployments), skip the vision call entirely. Kept as
            ``enable_vision_fallback`` for backward compatibility with
            the previous API; despite the name it now controls the
            PRIMARY classifier path.

    Returns a ``FileClassification`` with all three tags populated.
    Never raises.
    """

    cls = FileClassification()

    # Layer 1 — text-content rules. Cheap, runs first.
    if extracted_text:
        _apply_text_signals(extracted_text, cls)

    # Layer 2 — vision (PRIMARY). Always runs on PDFs when enabled.
    # The vision result either confirms what text already said (bumping
    # confidence) or fills in the fields text couldn't reach (especially
    # discipline + sheet metadata for drawings, which have no text-based
    # signal because their content is graphic).
    if enable_vision_fallback and storage_path is not None:
        try:
            _apply_vision_signal(filename, storage_path, cls)
        except Exception:
            logger.exception(
                "Vision classification failed for %s; keeping text-layer tags",
                filename,
            )

    # Layer 3 — AIA letter-prefix tiebreaker. Only fires when content
    # signals left the discipline as 'unknown'.
    _apply_aia_letter_prefix(filename, cls)

    # Validate vocabularies (defensive — a stray model output could
    # have slipped through).
    if cls.document_kind not in DOCUMENT_KINDS:
        cls.document_kind = "other"
    if cls.discipline not in DISCIPLINES:
        cls.discipline = "unknown"
    if cls.document_role not in DOCUMENT_ROLES:
        cls.document_role = "other"

    return cls


# ---------------------------------------------------------------------------
# Layer 1 — text content
# ---------------------------------------------------------------------------


def _apply_text_signals(text: str, cls: FileClassification) -> None:
    """Keyword-scan a sample of the document's extracted text."""
    sample = text[:3000]

    if any(r.search(sample) for r in _SPEC_SIGNAL_RES):
        _merge_tags(
            cls,
            {"document_kind": "specification", "document_role": "spec_section"},
            source="text_spec_signal",
            weight=0.45,
        )
    if any(r.search(sample) for r in _CALC_SIGNAL_RES):
        _merge_tags(
            cls,
            {"document_kind": "calculation", "document_role": "calc_report"},
            source="text_calc_signal",
            weight=0.4,
        )
    if any(r.search(sample) for r in _CODE_SUMMARY_SIGNAL_RES):
        _merge_tags(
            cls,
            {
                "document_kind": "narrative",
                "discipline": "fire-life-safety",
                "document_role": "code_summary",
            },
            source="text_code_summary_signal",
            weight=0.5,
        )
    if any(r.search(sample) for r in _NARRATIVE_SIGNAL_RES):
        _merge_tags(
            cls,
            {"document_kind": "narrative", "document_role": "narrative"},
            source="text_narrative_signal",
            weight=0.35,
        )


# ---------------------------------------------------------------------------
# Layer 2 — vision (PRIMARY)
# ---------------------------------------------------------------------------

_VISION_SYSTEM = """\
You are classifying ONE rendered page from a construction-design
document. You will typically see the first page of a PDF — usually a
drawing's title block, a spec book's cover, a calc report's first
page, or a narrative's title page.

Return STRICT JSON with this exact schema:
{
  "document_kind": "<drawing | specification | narrative | calculation | report | other>",
  "discipline":    "<architectural | structural | civil | mechanical | electrical | plumbing | fire-life-safety | landscape | interior | accessibility | general | narrative | unknown>",
  "document_role": "<cover_sheet | sheet_index | code_summary | life_safety_plan | floor_plan | site_plan | section | elevation | detail | schedule | spec_section | calc_report | narrative | render | other>",
  "sheet_number":  "<sheet number from the drawing's title block (e.g. 'A-101', 'S-201', 'FP-301'), or '' if not visible>",
  "sheet_title":   "<sheet title from the drawing's title block (e.g. 'FLOOR PLAN — LEVEL 2'), or ''>",
  "project_name":  "<project name visible on the page, or ''>",
  "scale":         "<drawing scale (e.g. '1:50', 'NTS', '1/8\\\"=1'-0\\\"'), or ''>",
  "notes":         "<one short sentence describing what's actually on the page>"
}

How to recognize each kind:

- **drawing**: has a structured title block (usually corner panel)
  with sheet number, sheet title, project name, scale, date, north
  arrow, drawing key. The body is graphic (plans, sections, details).
  Extract the title-block fields literally — do not guess.

- **specification**: text-heavy. Often says 'SPECIFICATIONS' or
  'PROJECT MANUAL' on the cover; or a body page reads
  'SECTION 09 21 16 — GYPSUM BOARD ASSEMBLIES' / 'PART 1 —
  GENERAL' / 'DIVISION X'. role = spec_section.

- **narrative**: written prose document — code summary, design
  basis, fire engineering report, project description. Body is
  paragraphs, not drawings. role = narrative or code_summary or
  life_safety_plan based on the heading.

- **calculation**: structural / energy / plumbing calculations.
  Page 1 typically says 'CALCULATIONS PACKAGE', 'STRUCTURAL
  CALCULATIONS', 'DESIGN BASIS', etc. role = calc_report.

- **report**: geotech reports, surveys, fire-engineering reports
  with structured sections + figures. role = narrative.

Discipline guidance:

- For drawings, infer discipline from sheet_number prefix when
  visible: A=architectural, S=structural, M=mechanical,
  E=electrical, P=plumbing, FP/FA=fire-life-safety, C=civil,
  L=landscape, ID=interior. CONFIRM against what's drawn — a sheet
  labelled S-201 should look like a structural framing plan; if it
  doesn't, fall back to what you see.

- A site plan / cover sheet without a discipline letter:
  discipline=general.

- A spec or narrative without a clear discipline (e.g. general
  conditions / cover): discipline=narrative or general.

- A code summary / life safety plan: discipline=fire-life-safety
  regardless of where it lives in the drawing set.

- If you genuinely cannot tell: discipline=unknown. Better to be
  honest than to guess.

Be conservative. If the title block is blurry / unreadable, return
'unknown' for discipline rather than guessing from rough shape.

Return JSON ONLY — no markdown fences, no commentary outside the
JSON object.
"""


def _apply_vision_signal(
    filename: str, storage_path: Any, cls: FileClassification
) -> None:
    """One-shot Haiku vision classifier on page 1. Primary signal."""
    from app.services.document_service import get_document_service
    from app.services.llm import get_classifier_llm_provider

    llm = get_classifier_llm_provider()
    if not getattr(llm, "is_enabled", False):
        return
    docs = get_document_service()
    images = docs.render_pdf_pages_as_images(storage_path, max_pages=1, start_page=0)
    if not images:
        return

    try:
        raw = llm.complete_json_with_images(
            system=_VISION_SYSTEM,
            user=(
                f"Classify this page. Filename (for context only — "
                f"trust the page content over the filename): {filename}"
            ),
            images=[images[0]],
            temperature=0.0,
        )
    except Exception:
        logger.exception("Vision classify call failed for %s", filename)
        return

    if not isinstance(raw, dict):
        return
    cls.vision_raw = raw

    # Apply the three core tags. Vision is the primary classifier so
    # it's allowed to overwrite text-layer guesses, but only when
    # vision returned a non-default value AND the text layer hadn't
    # already pinned a high-confidence result. Practically: text +
    # vision agree → high confidence; text says X and vision says Y
    # → vision usually wins because it saw the actual page.
    for key in ("document_kind", "discipline", "document_role"):
        v = raw.get(key)
        if not isinstance(v, str) or not v.strip():
            continue
        v = v.strip().lower()
        if v in ("other", "unknown", ""):
            continue
        current = getattr(cls, key, None)
        # Vision overwrites unset / default fields outright.
        if current in ("other", "unknown", "", None):
            setattr(cls, key, v)
        elif current != v:
            # Conflict with the text-content layer. Vision wins on
            # discipline (it actually saw the title block) and on
            # document_role (it saw the sheet structure). On
            # document_kind we keep the text-layer answer because
            # the spec/calc text patterns (CSI sections, PART 1 -
            # GENERAL, etc.) are essentially never wrong.
            if key in ("discipline", "document_role"):
                setattr(cls, key, v)

    # Title-block fields — store whatever vision saw, even if it
    # contradicts the document_kind we settled on. Useful debugging
    # signal + the agent's find_sheets tool can query against
    # sheet_number.
    cls.sheet_number = _short(raw.get("sheet_number"), 40)
    cls.sheet_title = _short(raw.get("sheet_title"), 200)
    cls.project_name = _short(raw.get("project_name"), 200)
    cls.scale = _short(raw.get("scale"), 40)

    # Vision is the highest-trust layer — bump confidence accordingly.
    cls.signals.append("vision_classify")
    cls.confidence = max(cls.confidence, 0.85)


# ---------------------------------------------------------------------------
# Layer 3 — AIA letter-prefix tiebreaker
# ---------------------------------------------------------------------------


def _apply_aia_letter_prefix(filename: str, cls: FileClassification) -> None:
    """Final weak tiebreaker. Only nudges discipline when the content
    layers couldn't determine it — never overrides them."""
    if cls.discipline != "unknown" or not filename:
        return
    m = _LEADING_DISCIPLINE_LETTER_RE.search(filename.lower())
    if not m:
        return
    letter = m.group("letter").lower()
    discipline = _LETTER_DISCIPLINE.get(letter)
    if not discipline:
        return
    cls.discipline = discipline
    cls.signals.append(f"filename_aia_letter:{letter}")
    cls.confidence = max(cls.confidence, 0.4)
    # AIA-prefixed files are virtually always drawings.
    if cls.document_kind == "other":
        cls.document_kind = "drawing"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _merge_tags(
    cls: FileClassification,
    tags: dict[str, str],
    *,
    source: str,
    weight: float,
) -> None:
    """Apply a tag dict to the classification. Earlier signals win on
    ties (text fired before vision, AIA prefix only fills gaps)."""
    fired = False
    for key in ("document_kind", "discipline", "document_role"):
        if key not in tags:
            continue
        val = tags[key]
        current = getattr(cls, key, None)
        if current in ("other", "unknown", "", None):
            setattr(cls, key, val)
            fired = True
        elif current == val:
            fired = True
    if fired:
        cls.signals.append(source)
        cls.confidence = min(0.98, cls.confidence + weight)


def _short(value: Any, max_chars: int) -> str:
    """Coerce an arbitrary value into a clean short string."""
    if not isinstance(value, str):
        return ""
    s = value.strip()
    return s[:max_chars]
