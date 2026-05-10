"""Tests for ``app.services.submission_classifier`` — vision-first.

The May 2026 pivot moved classification from filename-pattern catalogs
to vision-as-primary-signal. These tests pin the new behaviour:

  * Text-content rules (CSI section markers, calc keywords, code
    summary) still classify documents correctly without ever touching
    the LLM. Fast, deterministic, no network.
  * Vision call (mocked) populates the title-block fields and is the
    primary discipline signal for drawings.
  * AIA letter-prefix in the filename is a weak tiebreaker — only
    fires when content signals leave the discipline as 'unknown',
    and never overrides them.
  * Every classifier output stays inside the documented vocabularies.

Vision is mocked in these tests so they run without an API key. The
production path runs Haiku vision on page 1 of every PDF.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.services.submission_classifier import (
    DISCIPLINES,
    DOCUMENT_KINDS,
    DOCUMENT_ROLES,
    classify_submission_file,
)


def _classify(
    filename: str,
    text: str | None = None,
    *,
    enable_vision: bool = False,
):
    """Convenience wrapper — vision OFF by default in tests so the
    cheap-layer behaviour is testable without mocking. Tests that
    exercise the vision path turn it on explicitly + mock the LLM."""
    return classify_submission_file(
        filename=filename,
        extracted_text=text,
        storage_path=None,
        enable_vision_fallback=enable_vision,
    )


# ---------------------------------------------------------------------------
# Vocabulary integrity
# ---------------------------------------------------------------------------


def test_default_classification_uses_safe_placeholders():
    """A file with no signal at all should still come back with valid
    vocabulary values — never None, never an unknown string."""
    cls = _classify("scan-2024-11-17-image.tiff", text=None)
    assert cls.document_kind in DOCUMENT_KINDS
    assert cls.discipline in DISCIPLINES
    assert cls.document_role in DOCUMENT_ROLES


def test_to_metadata_serializes_cleanly():
    cls = _classify("A-101.pdf")
    meta = cls.to_metadata()
    expected_keys = {
        "document_kind",
        "discipline",
        "document_role",
        "confidence",
        "signals",
        "sheet_number",
        "sheet_title",
        "project_name",
        "scale",
        "vision_raw",
    }
    assert set(meta.keys()) == expected_keys
    assert isinstance(meta["signals"], list)
    assert 0.0 <= meta["confidence"] <= 1.0


def test_no_classification_field_escapes_its_vocabulary():
    """Even pathological filenames must produce in-vocabulary tags."""
    weird_names = [
        "",
        "   ",
        "ATTACHMENT",
        "FINAL_FINAL_v3 (Copy).pdf",
        "1234567890.pdf",
        "🏗️-tower-design.pdf",
        "spec calc narrative drawing all in one.pdf",
    ]
    for name in weird_names:
        cls = _classify(name)
        assert cls.document_kind in DOCUMENT_KINDS, name
        assert cls.discipline in DISCIPLINES, name
        assert cls.document_role in DOCUMENT_ROLES, name


def test_classifier_never_raises_on_corrupt_inputs():
    cls = classify_submission_file(
        filename="weird-😈.pdf",
        extracted_text=None,
        storage_path=None,
        enable_vision_fallback=False,
    )
    assert cls is not None
    assert cls.document_kind in DOCUMENT_KINDS


# ---------------------------------------------------------------------------
# Text-content rules — still the cheap fast path
# ---------------------------------------------------------------------------


def test_csi_section_text_promotes_to_specification():
    """CSI MasterFormat section markers identify a spec without any
    filename hint and without touching the LLM."""
    text = (
        "DIVISION 09 - FINISHES\n"
        "SECTION 09 21 16 - GYPSUM BOARD ASSEMBLIES\n"
        "PART 1 - GENERAL\n"
        "1.01 SUMMARY\n"
        "A. Section includes interior gypsum board assemblies.\n"
    )
    cls = _classify("attachment-3.pdf", text=text)
    assert cls.document_kind == "specification"
    assert cls.document_role == "spec_section"


def test_calculations_text_promotes_to_calculation():
    text = (
        "STRUCTURAL CALCULATIONS PACKAGE\n"
        "Project: Murraba Tower Complex\n"
        "Design Summary — Lateral System\n"
    )
    cls = _classify("doc-attachment.pdf", text=text)
    assert cls.document_kind == "calculation"
    assert cls.document_role == "calc_report"


def test_code_summary_text_promotes_to_fls_narrative():
    text = (
        "CODE SUMMARY\n"
        "OCCUPANCY CLASSIFICATION: Group A-2 (Assembly)\n"
        "CONSTRUCTION TYPE: Type IIA\n"
    )
    cls = _classify("untitled-doc.pdf", text=text)
    assert cls.document_kind == "narrative"
    assert cls.discipline == "fire-life-safety"
    assert cls.document_role == "code_summary"


def test_design_basis_text_promotes_to_narrative():
    text = (
        "PROJECT NARRATIVE\n"
        "Design Basis — Mechanical Systems\n"
        "This document describes the design approach for...\n"
    )
    cls = _classify("foo.pdf", text=text)
    assert cls.document_kind == "narrative"


# ---------------------------------------------------------------------------
# AIA letter-prefix tiebreaker — only when content layers gave up
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "filename,expected_discipline",
    [
        ("A-101.pdf",     "architectural"),
        ("S-201.pdf",     "structural"),
        ("M-301.pdf",     "mechanical"),
        ("E-401.pdf",     "electrical"),
        ("P-501.pdf",     "plumbing"),
        ("FP-101.pdf",    "fire-life-safety"),
        ("C-101.pdf",     "civil"),
        ("L-101.pdf",     "landscape"),
        ("ID-301.pdf",    "interior"),
    ],
)
def test_aia_letter_prefix_fills_unknown_discipline(filename, expected_discipline):
    """AIA-style filenames give us the discipline for free when the
    content rules couldn't reach a verdict (typical for raw drawings
    where text extraction yields almost nothing useful)."""
    cls = _classify(filename, text=None)
    assert cls.discipline == expected_discipline
    assert cls.document_kind == "drawing"


def test_aia_letter_prefix_does_not_override_text_content():
    """If the text says it's a CSI spec, the AIA prefix on the filename
    must NOT overwrite the discipline / kind. Content wins."""
    cls = _classify(
        "A-101_appendix_specs.pdf",
        text="SECTION 08 11 13 - HOLLOW METAL DOORS\nPART 1 - GENERAL",
    )
    assert cls.document_kind == "specification"
    # Discipline stayed what content said (no override from filename).


def test_arbitrary_firm_filename_falls_through_to_unknown_without_content():
    """Real client packages from arbitrary firms WILL have filenames
    we can't parse. Classifier must degrade gracefully to 'unknown'
    rather than guess incorrectly. Vision fills in later in production
    — we just don't want filename heuristics inventing answers."""
    weird_names = [
        "3001-ATR-1MMKBA-1S0-DDW-300001.pdf",
        "3001-ATR-1MMKBA-ZZZ-7EU-DDW-100003.pdf",
        "3001-ATR-1MWPOA-4DS-SPC-000001.pdf",
        "DRAWING_FINAL_v2.pdf",
    ]
    for name in weird_names:
        cls = _classify(name, text=None)
        # Discipline must be unknown when neither content nor an AIA
        # letter-prefix gave us one. We REFUSE to invent it from
        # arbitrary firm codes.
        assert cls.discipline == "unknown", (
            f"{name!r}: classifier guessed {cls.discipline!r} from filename "
            f"alone — that's the firm-code parsing we removed."
        )


# ---------------------------------------------------------------------------
# Vision-as-primary path (mocked LLM)
# ---------------------------------------------------------------------------


def _vision_response(**fields):
    """Build a fake structured vision response."""
    return {
        "document_kind": fields.get("document_kind", "drawing"),
        "discipline": fields.get("discipline", "structural"),
        "document_role": fields.get("document_role", "section"),
        "sheet_number": fields.get("sheet_number", "S-201"),
        "sheet_title": fields.get("sheet_title", "STRUCTURAL OVERALL SECTION"),
        "project_name": fields.get("project_name", "Murraba Tower"),
        "scale": fields.get("scale", "1:50"),
        "notes": fields.get("notes", "Tower section with gridlines."),
    }


def test_vision_classifier_populates_titleblock_fields():
    """When vision runs, sheet_number / sheet_title / project_name /
    scale should land on the FileClassification — these are what the
    agent's find_sheets tool will query against."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json_with_images.return_value = _vision_response(
        document_kind="drawing",
        discipline="structural",
        document_role="section",
        sheet_number="S-201",
        sheet_title="STRUCTURAL OVERALL SECTION",
        project_name="Murraba",
        scale="1:50",
    )

    fake_docs = MagicMock()
    fake_docs.render_pdf_pages_as_images.return_value = [
        {"page_number": 1, "media_type": "image/png", "data": "fake-base64"}
    ]

    with (
        patch("app.services.llm.get_classifier_llm_provider", return_value=fake_llm),
        patch(
            "app.services.document_service.get_document_service",
            return_value=fake_docs,
        ),
    ):
        cls = classify_submission_file(
            filename="3001-ATR-1MMKBA-ZZZ-1S0-DDW-300001.pdf",
            extracted_text=None,
            storage_path=SimpleNamespace(),  # truthy stand-in
            enable_vision_fallback=True,
        )

    # Vision determined everything since neither text nor AIA prefix
    # fired on this filename.
    assert cls.document_kind == "drawing"
    assert cls.discipline == "structural"
    assert cls.document_role == "section"
    assert cls.sheet_number == "S-201"
    assert cls.sheet_title == "STRUCTURAL OVERALL SECTION"
    assert cls.project_name == "Murraba"
    assert cls.scale == "1:50"
    assert "vision_classify" in cls.signals
    assert cls.confidence >= 0.85


def test_vision_overrides_unknown_discipline_from_text_layer():
    """Text rules don't always give discipline. Vision can fill that
    in (its main value-add)."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json_with_images.return_value = _vision_response(
        document_kind="specification",
        discipline="electrical",
        document_role="spec_section",
        sheet_number="",
        sheet_title="",
    )
    fake_docs = MagicMock()
    fake_docs.render_pdf_pages_as_images.return_value = [
        {"page_number": 1, "media_type": "image/png", "data": "fake"}
    ]

    with (
        patch("app.services.llm.get_classifier_llm_provider", return_value=fake_llm),
        patch(
            "app.services.document_service.get_document_service",
            return_value=fake_docs,
        ),
    ):
        cls = classify_submission_file(
            filename="appendix-09.pdf",
            # Text says it's a spec but doesn't reveal discipline.
            extracted_text="SECTION 26 05 19 - LOW-VOLTAGE ELECTRICAL POWER CONDUCTORS",
            storage_path=SimpleNamespace(),
            enable_vision_fallback=True,
        )

    # Text said spec; vision said discipline=electrical. Both should win.
    assert cls.document_kind == "specification"
    assert cls.discipline == "electrical"


def test_vision_does_not_override_specification_kind_from_text():
    """When text has matched a CSI section pattern unambiguously, the
    document IS a spec. Vision returning 'drawing' for a page in that
    spec (e.g. an embedded diagram) should NOT flip the document_kind.
    """
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json_with_images.return_value = _vision_response(
        document_kind="drawing",
        discipline="architectural",
        document_role="detail",
    )
    fake_docs = MagicMock()
    fake_docs.render_pdf_pages_as_images.return_value = [
        {"page_number": 1, "media_type": "image/png", "data": "fake"}
    ]

    with (
        patch("app.services.llm.get_classifier_llm_provider", return_value=fake_llm),
        patch(
            "app.services.document_service.get_document_service",
            return_value=fake_docs,
        ),
    ):
        cls = classify_submission_file(
            filename="spec-09-21-16.pdf",
            extracted_text="SECTION 09 21 16 - GYPSUM BOARD\nPART 1 - GENERAL",
            storage_path=SimpleNamespace(),
            enable_vision_fallback=True,
        )

    assert cls.document_kind == "specification", (
        "Text-matched CSI spec must NOT be flipped to drawing by vision"
    )
    # Discipline/role can still come from vision.
    assert cls.discipline == "architectural"


def test_vision_failure_degrades_to_text_only():
    """If the vision call raises, classification must NOT crash —
    we degrade to the text-content tags + AIA prefix."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json_with_images.side_effect = RuntimeError("API down")

    fake_docs = MagicMock()
    fake_docs.render_pdf_pages_as_images.return_value = [
        {"page_number": 1, "media_type": "image/png", "data": "fake"}
    ]

    with (
        patch("app.services.llm.get_classifier_llm_provider", return_value=fake_llm),
        patch(
            "app.services.document_service.get_document_service",
            return_value=fake_docs,
        ),
    ):
        cls = classify_submission_file(
            filename="A-101.pdf",
            extracted_text=None,
            storage_path=SimpleNamespace(),
            enable_vision_fallback=True,
        )

    # Vision failed silently; AIA letter-prefix still gave us
    # discipline=architectural / kind=drawing.
    assert cls.discipline == "architectural"
    assert cls.document_kind == "drawing"
    assert cls.vision_raw is None  # vision never returned a response


def test_vision_skipped_when_llm_disabled():
    """Cost-sensitive deployments / offline tests can run without the
    classifier reaching an LLM at all."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = False  # LLM provider is the stub / disabled

    with patch(
        "app.services.llm.get_classifier_llm_provider", return_value=fake_llm
    ):
        cls = classify_submission_file(
            filename="A-101.pdf",
            extracted_text=None,
            storage_path=SimpleNamespace(),
            enable_vision_fallback=True,
        )

    fake_llm.complete_json_with_images.assert_not_called()
    # Still classified via the AIA prefix tiebreaker.
    assert cls.discipline == "architectural"
