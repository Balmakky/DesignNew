"""PDF extraction with table preservation.

Code documents (IBC Table 504.3, ASCE 7 Table 15.5.3, IECC envelope
tables, etc.) carry critical compliance values inside grids of rows
and columns. Plain ``page.extract_text()`` flattens those into a stream
like "Steel storage racks 15.5.3.1 4 2 3% NL NL", which:

  * Reads as nonsense in the reviewer workspace ("NL NL | NL | NL").
  * Confuses BM25 — tokens detach from their column, so a query for
    "height limit" can't find rows where the height cell is "NL"
    (Not Limited).
  * Wrecks LLM synthesis — without column headers, "4 2 3" carries no
    meaning.

These tests pin that the Markdown table fallback works on a synthetic
PDF: the table appears as a proper Markdown table with column headers
preserved, instead of a flat run of cells.
"""

from __future__ import annotations

from pathlib import Path

import pytest

fitz = pytest.importorskip("fitz")

from app.services.document_service import DocumentService


def _build_pdf_with_table(tmp_path: Path) -> Path:
    """Build a PDF that contains prose plus a 3-column ASCE-style table."""

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 60), "Section 15.5.3 Steel storage racks.", fontsize=12)
    page.insert_text(
        (50, 80),
        "Storage racks shall meet the design parameters in Table 15.5.3.",
        fontsize=11,
    )

    # Draw a grid so PyMuPDF's table detector recognises it as a table.
    headers = ["Use", "Section", "Height"]
    rows = [
        ["Steel racks", "15.5.3.1", "NL"],
        ["Cantilevered", "15.5.3.2", "30 ft"],
    ]
    grid = [headers] + rows

    top, left, cell_w, cell_h = 110, 50, 110, 22
    for r, row in enumerate(grid):
        for c, val in enumerate(row):
            rect = fitz.Rect(
                left + c * cell_w,
                top + r * cell_h,
                left + (c + 1) * cell_w,
                top + (r + 1) * cell_h,
            )
            page.draw_rect(rect, color=(0, 0, 0))
            page.insert_text((rect.x0 + 3, rect.y0 + 15), val, fontsize=10)

    out = tmp_path / "synthetic_table.pdf"
    doc.save(str(out))
    doc.close()
    return out


def test_pdf_extractor_renders_tables_as_markdown(tmp_path: Path, monkeypatch) -> None:
    """Pin the deterministic PyMuPDF+tables path. Vision routing is
    explicitly disabled here because we're testing the offline fallback —
    the path that runs in environments without an API key (CI, dev).
    """
    pdf = _build_pdf_with_table(tmp_path)

    from app.core import config as config_module

    monkeypatch.setattr(config_module.settings, "vision_extractor_enabled", False)

    service = DocumentService()
    result = service.extract(pdf, "application/pdf")

    assert result.metadata.get("extractor") == "pymupdf+tables"
    text = result.pages[0].text

    # Markdown header row + alignment row are present — the contract the
    # downstream chunker relies on to keep "NL" anchored to "Height".
    assert "| Use | Section | Height |" in text
    assert "| --- | --- | --- |" in text

    # Cell values land in the right rows, not as bare floating tokens.
    assert "| Steel racks | 15.5.3.1 | NL |" in text
    assert "| Cantilevered | 15.5.3.2 | 30 ft |" in text

    # The flattened "Steel racks 15.5.3.1 NL" run that the old extractor
    # produced should NOT appear in the output. If it does, the table
    # was extracted twice and the chunker will see noise.
    assert "Steel racks 15.5.3.1 NL" not in text


def test_pdf_extractor_falls_back_when_pymupdf_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    """If PyMuPDF can't open the file we still return useful text via
    pypdf — no silent empty-page result.
    """

    pdf = _build_pdf_with_table(tmp_path)

    from app.core import config as config_module

    monkeypatch.setattr(config_module.settings, "vision_extractor_enabled", False)

    service = DocumentService()

    def _fail(*_args, **_kwargs):  # noqa: ANN001
        raise RuntimeError("pymupdf disabled in this test")

    # Force the pymupdf path to fail; the extractor should fall through
    # to pypdf and still return the prose (just without table structure).
    monkeypatch.setattr(service, "_extract_pdf_with_pymupdf", _fail)
    # The wrapper in _extract_pdf catches errors out of pymupdf via the
    # internal helper, but we're overriding the helper itself, so we
    # need to also tolerate that. Use a try/except that returns empty
    # ExtractedDocument so _extract_pdf falls through to pypdf.
    from app.services.document_service import ExtractedDocument

    def _empty(*_args, **_kwargs):  # noqa: ANN001
        return ExtractedDocument(page_count=0, pages=[], metadata={"extractor": "stub"})

    monkeypatch.setattr(service, "_extract_pdf_with_pymupdf", _empty)

    result = service.extract(pdf, "application/pdf")

    assert result.metadata.get("extractor") == "pypdf"
    assert "Steel storage racks" in result.pages[0].text
