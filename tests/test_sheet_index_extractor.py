"""Unit tests for the sheet-index extractor.

The extractor is deterministic and runs at upload time, so it gets
the same input every time and can be exercised without LLM access.
These tests guard the parsing rules against regression — especially
the dominance check that prevents the drawing-index page from being
mis-bound as a sheet's title block.
"""

from __future__ import annotations

from app.services.document_service import ExtractedDocument, ExtractedPage
from app.services.sheet_index_extractor import (
    extract_sheet_index,
    find_sheet,
)


def _doc(pages: list[tuple[int, str]]) -> ExtractedDocument:
    return ExtractedDocument(
        page_count=len(pages),
        pages=[ExtractedPage(page_number=p, text=t) for p, t in pages],
    )


# ---------------------------------------------------------------------------
# Discipline mapping
# ---------------------------------------------------------------------------


def test_discipline_mapping_covers_aia_prefixes():
    doc = _doc([
        (1, "G-001 GENERAL COVER\nG-001"),
        (2, "A-101 FIRST FLOOR PLAN\nA-101"),
        (3, "S-101 STRUCTURAL FOUNDATION\nS-101"),
        (4, "M-101 HVAC PLAN\nM-101"),
        (5, "E-101 LIGHTING PLAN\nE-101"),
        (6, "FP-100 FIRE PROTECTION PLAN\nFP-100"),
        (7, "LS-101 LIFE SAFETY PLAN\nLS-101"),
        (8, "P-101 PLUMBING PLAN\nP-101"),
    ])
    result = extract_sheet_index(doc)
    by_num = {r["sheet_number"]: r["discipline"] for r in result}
    assert by_num["G-001"] == "general"
    assert by_num["A-101"] == "architectural"
    assert by_num["S-101"] == "structural"
    assert by_num["M-101"] == "mechanical"
    assert by_num["E-101"] == "electrical"
    assert by_num["FP-100"] == "fire-protection"
    assert by_num["LS-101"] == "life-safety"
    assert by_num["P-101"] == "plumbing"


# ---------------------------------------------------------------------------
# The page-binding bug we caught in development
# ---------------------------------------------------------------------------


def test_index_sheet_does_not_bind_other_sheets_to_its_page():
    """The drawing-index page mentions every sheet once. Without the
    dominance check, the extractor would (incorrectly) report each
    sheet as living on the index page rather than on its real
    title-block page. This test fires if that regresses."""
    doc = _doc([
        (1, "G-001 COVER SHEET\nProject: Riyadh Tower\nG-001"),
        (2, """DRAWING INDEX
G-001 ......... COVER SHEET
G-002 ......... CODE SUMMARY
A-101 ......... FIRST FLOOR PLAN
S-101 ......... STRUCTURAL FOUNDATION PLAN
FP-100 ........ FIRE PROTECTION PLAN
"""),
        (3, "G-002 CODE SUMMARY TABLE\nG-002"),
        (4, "A-101 FIRST FLOOR PLAN\nA-101"),
        (5, "S-101 STRUCTURAL FOUNDATION PLAN\nS-101"),
        (6, "FP-100 FIRE PROTECTION PLAN\nFP-100"),
    ])
    result = extract_sheet_index(doc)
    by_num = {r["sheet_number"]: r["page_in_pdf"] for r in result}

    # Each sheet's page_in_pdf must be its real title-block page,
    # NOT the index page (page 2).
    assert by_num["G-001"] == 1
    assert by_num["G-002"] == 3
    assert by_num["A-101"] == 4
    assert by_num["S-101"] == 5
    assert by_num["FP-100"] == 6
    # And — sanity — no sheet got bound to the index page itself
    # except the index sheet's own G-* if the cover overlaps.
    assert all(p != 2 for p in by_num.values()), (
        "no sheet should be bound to the index page"
    )


# ---------------------------------------------------------------------------
# Index-only sheets (listed but not seen as title blocks)
# ---------------------------------------------------------------------------


def test_index_only_sheet_kept_with_unknown_page():
    """A sheet listed in the drawing index but never seen as a
    standalone title block (e.g. the page wasn't extracted, or it's
    in a sub-set) should still be in the result with page 0 — the
    synthesis loop can fall back to filename-based lookup."""
    doc = _doc([
        (1, """DRAWING INDEX
A-101 ......... FIRST FLOOR PLAN
A-102 ......... SECOND FLOOR PLAN
A-103 ......... ROOF PLAN
A-201 ......... NORTH ELEVATION
A-301 ......... SECTION A-A
"""),
        (2, "A-101 FIRST FLOOR PLAN\nA-101"),
    ])
    result = extract_sheet_index(doc)
    by_num = {r["sheet_number"]: r for r in result}
    # All five sheets should be present
    assert set(by_num.keys()) == {"A-101", "A-102", "A-103", "A-201", "A-301"}
    # Only A-101 has a real title-block page
    assert by_num["A-101"]["page_in_pdf"] == 2
    assert by_num["A-102"]["page_in_pdf"] == 0
    assert by_num["A-301"]["page_in_pdf"] == 0


# ---------------------------------------------------------------------------
# Empty / malformed inputs
# ---------------------------------------------------------------------------


def test_empty_document_returns_empty_list():
    doc = ExtractedDocument(page_count=0, pages=[])
    assert extract_sheet_index(doc) == []


def test_no_recognisable_sheet_numbers_returns_empty_list():
    doc = _doc([
        (1, "Project narrative — overview of the design intent"),
        (2, "Continuation of narrative. No sheet numbers here."),
    ])
    assert extract_sheet_index(doc) == []


# ---------------------------------------------------------------------------
# find_sheet helper
# ---------------------------------------------------------------------------


def test_find_sheet_is_case_insensitive():
    doc = _doc([
        (1, "FP-100 FIRE PROTECTION PLAN\nFP-100"),
    ])
    result = extract_sheet_index(doc)
    assert find_sheet(result, "fp-100") is not None
    assert find_sheet(result, "FP-100") is not None
    assert find_sheet(result, "Fp-100") is not None
    assert find_sheet(result, "FP - 100") is not None  # whitespace tolerant
    assert find_sheet(result, "A-999") is None
    assert find_sheet([], "FP-100") is None
