"""Extract a structured sheet index from a design PDF.

A design package's drawing index is one of the highest-leverage
artifacts for an AI compliance reviewer. With it, the synthesis loop
knows what's on every sheet ("A-101 First Floor Plan", "FP-100
Sprinkler Plan", "LS-101 Life Safety Plan") and can pick the right
page to render BEFORE wasting a vision call. Without it, the model
has to render guess after guess.

This module produces that structured index from the document's
already-extracted text. We deliberately avoid running vision again —
the upload pipeline already paid that cost (Docling + OCR fallback)
and the resulting text is good enough on the vast majority of
modern design sets that have a textual title block. If the doc is
purely image-only and we can't find sheet numbers, we return an
empty list and the synthesis loop falls back to filename-only
guidance.

Output schema: ``list[SheetRecord]``, each with sheet_number, title,
discipline, page_in_pdf (1-indexed). Persisted on
``SubmissionFile.metadata_json["sheet_index"]``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, asdict
from typing import Any

from app.services.document_service import ExtractedDocument

logger = logging.getLogger(__name__)


# AIA-style discipline prefixes. Anything we don't recognise falls
# through to "other" — better than mis-classifying a sheet whose
# prefix we haven't seen.
_DISCIPLINE_BY_PREFIX: dict[str, str] = {
    "G": "general",
    "GI": "general",
    "GN": "general",
    "C": "civil",
    "L": "landscape",
    "A": "architectural",
    "AD": "architectural-demolition",
    "AS": "architectural-site",
    "I": "interiors",
    "ID": "interior-design",
    "EQ": "equipment",
    "F": "fire-protection",
    "FP": "fire-protection",
    "FA": "fire-alarm",
    "S": "structural",
    "M": "mechanical",
    "P": "plumbing",
    "E": "electrical",
    "T": "telecommunications",
    "TC": "telecommunications",
    "Q": "process-equipment",
    "X": "other",
    "LS": "life-safety",
    "CS": "code-summary",
}


# Sheet-number patterns (one or two-letter discipline prefix + dash +
# digits, optionally with a sub-suffix like ".1" or "-A"). We're
# deliberately conservative — `1-1` matches too many things, while
# `A-101` is unambiguous in a design set.
_SHEET_NUMBER_RE = re.compile(
    r"\b([A-Z]{1,2})\s*[-–]\s*(\d{2,4}(?:\.\d{1,2})?(?:[A-Z](?:\.\d)?)?)\b"
)

# Index-sheet rows tend to look like one of:
#   A-101  FIRST FLOOR PLAN
#   A-101 ........ FIRST FLOOR PLAN
#   "A-101","FIRST FLOOR PLAN"
# We accept any whitespace/dot/dash/comma/pipe filler between number
# and title and require the title to have at least one letter so we
# don't grab page numbers or drawing scales as titles.
_INDEX_LINE_RE = re.compile(
    r"^\s*"
    r"([A-Z]{1,2}\s*[-–]\s*\d{2,4}(?:\.\d{1,2})?(?:[A-Z](?:\.\d)?)?)"
    r"\s*[\s.\-–|,:]+\s*"
    r"([A-Z][A-Z0-9 &/\-,'()\".]{3,80}?)"
    r"\s*$",
    re.MULTILINE,
)

# A page that's the index sheet usually advertises itself.
_INDEX_HEADERS = (
    "drawing index",
    "drawing list",
    "sheet index",
    "sheet list",
    "list of drawings",
    "index of drawings",
    "drawings index",
)


@dataclass(frozen=True)
class SheetRecord:
    """One row in the sheet index. Persisted as JSON on the
    SubmissionFile so the synthesis loop can use it without a DB
    round-trip per finding."""

    sheet_number: str
    title: str
    discipline: str
    page_in_pdf: int  # 1-indexed
    source: str  # "title_block" | "index_sheet"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def extract_sheet_index(doc: ExtractedDocument) -> list[dict[str, Any]]:
    """Return the structured sheet index for a design PDF.

    Deterministic, text-only — no vision call. Runs in milliseconds
    even on large sets. Returns an empty list if no sheet numbers
    were found (image-only PDF, malformed extract, etc.); the
    caller should treat that as "no index available" and fall back
    to filename-based guidance.
    """
    if doc.page_count == 0 or not doc.pages:
        return []

    by_sheet_number: dict[str, SheetRecord] = {}

    # Pass 1 — title blocks. Walk every page, find the most likely
    # sheet number on it (typically a single dominant token).
    # Index sheets are skipped here: they list every drawing once,
    # which would falsely bind any sheet to the index page (we'd
    # report FP-100 as living on the same page as the drawing index
    # rather than on its real title-block page).
    for page in doc.pages:
        text = page.text or ""
        if not text.strip():
            continue
        if _is_likely_index_sheet(text):
            continue
        sheet = _detect_title_block_sheet(text)
        if sheet is None:
            continue
        sheet_number, title = sheet
        record = SheetRecord(
            sheet_number=sheet_number,
            title=title,
            discipline=_discipline_for(sheet_number),
            page_in_pdf=page.page_number,
            source="title_block",
        )
        # First sighting wins — title blocks are stable per sheet,
        # later sheets shouldn't accidentally re-bind this number.
        by_sheet_number.setdefault(sheet_number, record)

    # Pass 2 — index sheets. The drawing-index page typically lists
    # every sheet with its full title. Index titles are usually
    # higher quality than title-block titles (cleaner OCR, full
    # words rather than truncated header bands), so when we find an
    # index sheet we OVERWRITE the title-block title for any sheet
    # we already saw. Page-in-pdf stays the same — that's the page
    # the actual sheet lives on, not the index page.
    for page in doc.pages:
        text = page.text or ""
        if not _is_likely_index_sheet(text):
            continue
        for match in _INDEX_LINE_RE.finditer(text):
            raw_number, raw_title = match.group(1), match.group(2)
            sheet_number = _normalise_sheet_number(raw_number)
            if not sheet_number:
                continue
            title = _clean_title(raw_title)
            if not title:
                continue
            existing = by_sheet_number.get(sheet_number)
            if existing is None:
                # Sheet listed in the index but we haven't seen its
                # title block — keep it anyway, the model can still
                # find the page with the page-search heuristic.
                by_sheet_number[sheet_number] = SheetRecord(
                    sheet_number=sheet_number,
                    title=title,
                    discipline=_discipline_for(sheet_number),
                    page_in_pdf=0,  # unknown
                    source="index_sheet",
                )
            else:
                # Upgrade the title; keep the page we already found.
                by_sheet_number[sheet_number] = SheetRecord(
                    sheet_number=sheet_number,
                    title=title,
                    discipline=existing.discipline,
                    page_in_pdf=existing.page_in_pdf,
                    source="index_sheet",
                )

    # Sort by sheet number so the index reads naturally — and so the
    # synthesis prompt always presents sheets in a deterministic
    # order (helps prompt-cache hits if we ever enable that).
    ordered = sorted(by_sheet_number.values(), key=_sort_key)
    return [r.to_dict() for r in ordered]


# ---------------------------------------------------------------------------
# Title-block detection
# ---------------------------------------------------------------------------


def _detect_title_block_sheet(text: str) -> tuple[str, str] | None:
    """Pick the most likely sheet number on a page, plus a guess at
    its title.

    Heuristic: the sheet number that appears most often on the page
    is almost always the title block (every drawing references its
    own number). Ties broken by length-of-prefix (so ``FP-101`` beats
    ``A-101`` if both appear three times — discipline prefixes are
    rare-by-design). The title is the first non-trivial uppercase
    line near the most common sheet number, or empty if none.
    """
    matches = _SHEET_NUMBER_RE.findall(text)
    if not matches:
        return None

    # Tally occurrences. Normalise to "PREFIX-NUMBER" canonical form.
    counts: dict[str, int] = {}
    for prefix, number in matches:
        canon = f"{prefix.upper()}-{number}"
        counts[canon] = counts.get(canon, 0) + 1

    # Pick the most-frequent. Tie-break by 2-letter prefixes (FP, LS,
    # CS — more specific) over single-letter (A, S, M, etc.).
    best = max(
        counts.items(),
        key=lambda kv: (kv[1], len(kv[0].split("-")[0])),
    )
    sheet_number, best_count = best

    # Dominance check — the winning sheet number must appear at least
    # twice AND make up more than half the references on this page.
    # This rejects pages that mention many sheet numbers equally
    # (drawing index, table of contents, code summary cross-refs)
    # without binding any one of them as the title block.
    total = sum(counts.values())
    if best_count < 2 or best_count * 2 <= total:
        return None

    # Heuristic title: look for the first line in the page that
    # contains a meaningful uppercase phrase (≥ 2 words, ≥ 6 chars
    # total, not just numbers). Title blocks are usually right
    # underneath the sheet number. We keep this conservative — when
    # in doubt, return an empty title rather than mislabel.
    title = _find_title_near_sheet(text, sheet_number)
    return sheet_number, title


def _find_title_near_sheet(text: str, sheet_number: str) -> str:
    """Best-effort title detection. Returns empty string when nothing
    confident matches."""
    # Look at the 200 chars after the first occurrence of the sheet
    # number. Title blocks are typically immediately adjacent.
    idx = text.upper().find(sheet_number)
    if idx < 0:
        return ""
    window = text[idx + len(sheet_number) : idx + len(sheet_number) + 220]
    for raw_line in window.splitlines():
        candidate = _clean_title(raw_line)
        if not candidate:
            continue
        if len(candidate) < 6:
            continue
        if not re.search(r"[A-Za-z]", candidate):
            continue
        return candidate
    return ""


# ---------------------------------------------------------------------------
# Index-sheet detection + line parsing
# ---------------------------------------------------------------------------


def _is_likely_index_sheet(text: str) -> bool:
    if not text:
        return False
    head = text[:1500].lower()
    if not any(h in head for h in _INDEX_HEADERS):
        return False
    # Sanity check: an index page should list multiple sheet numbers.
    # A regular sheet that mentions "drawing index" in a note doesn't
    # qualify — too few number references.
    matches = _SHEET_NUMBER_RE.findall(text)
    return len(matches) >= 5


# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------


def _normalise_sheet_number(raw: str) -> str:
    """Canonicalise a sheet number into ``PREFIX-NUMBER`` form."""
    match = _SHEET_NUMBER_RE.search(raw)
    if not match:
        return ""
    prefix, number = match.group(1), match.group(2)
    return f"{prefix.upper()}-{number}"


def _clean_title(raw: str) -> str:
    """Strip filler / leading dots / quotes / surrounding noise from
    an index-sheet title token."""
    if not raw:
        return ""
    # Strip CSV-quoting and leading/trailing punctuation.
    s = raw.strip()
    s = s.strip("\"'")
    s = re.sub(r"^[\s.\-–|,:]+", "", s)
    s = re.sub(r"[\s.\-–|,:]+$", "", s)
    s = re.sub(r"\s+", " ", s)
    # Drop trailing scale / sheet-size noise that sometimes leaks in.
    s = re.sub(
        r"\s+(SCALE\s*[:=].*|\d+\s*OF\s*\d+|REV\.?\s*\d+|ISSUE.*)$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    return s.strip()


def _discipline_for(sheet_number: str) -> str:
    prefix = sheet_number.split("-", 1)[0].upper()
    # Try the longer prefix first (LS, FP, CS) before the single-letter
    # fallback. The dict has both forms.
    return _DISCIPLINE_BY_PREFIX.get(prefix) or _DISCIPLINE_BY_PREFIX.get(
        prefix[:1]
    ) or "other"


def _sort_key(r: SheetRecord) -> tuple[Any, ...]:
    """Stable sort key — discipline order then numeric sheet number."""
    prefix, _, number_part = r.sheet_number.partition("-")
    try:
        # Strip any letter / sub-decimal suffix to land on an integer.
        primary_num = int(re.match(r"\d+", number_part).group(0))  # type: ignore[union-attr]
    except Exception:
        primary_num = 9999
    discipline_order = (
        "general",
        "code-summary",
        "civil",
        "landscape",
        "life-safety",
        "architectural",
        "interiors",
        "structural",
        "fire-protection",
        "fire-alarm",
        "mechanical",
        "plumbing",
        "electrical",
        "telecommunications",
        "process-equipment",
        "equipment",
        "other",
    )
    try:
        d_idx = discipline_order.index(r.discipline)
    except ValueError:
        d_idx = len(discipline_order)
    return (d_idx, prefix, primary_num, r.sheet_number)


# ---------------------------------------------------------------------------
# Lookup helper used by the synthesis tool layer
# ---------------------------------------------------------------------------


def find_sheet(
    sheet_index: list[dict[str, Any]],
    sheet_number: str,
) -> dict[str, Any] | None:
    """Look up a sheet record by sheet number, case-insensitive.

    Used by ``vision_synth_tools.ViewDesignSheetExecutor`` so the
    synthesis model can pass either a page_number OR a sheet_number
    when it wants to view a sheet — sheet numbers are how reviewers
    actually think (and how the AHJ writes its comments).
    """
    target = sheet_number.upper().replace(" ", "")
    for record in sheet_index or []:
        existing = str(record.get("sheet_number") or "").upper().replace(" ", "")
        if existing == target:
            return record
    return None
