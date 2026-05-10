"""Tests for ``app.services.vision_par_extractor``.

The PAR enrichment service has two layers we need to pin:

  * ``infer_par_from_package_shape`` — deterministic package-shape
    inference. FP-series sheets → sprinklered. Discipline tags →
    suggested_disciplines. Elevation count → stories estimate.
    These are confidence-low priors that a vision/narrative pass
    should override.

  * ``extract_par_from_vision`` — Haiku-vision over project-info
    panels on cover_sheet / code_summary / life_safety_plan /
    sheet_index files. Mocked here so the tests run without an LLM.

  * ``enrich_par`` — combined entry point that returns a merged
    PartialPar with vision overriding shape on overlap.

  * ``PartialPar.set_field`` — confidence-aware merge: higher-
    confidence values win, equal-confidence values keep the first.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.services.vision_par_extractor import (
    PartialPar,
    enrich_par,
    extract_par_from_vision,
    infer_par_from_package_shape,
)


# ---------------------------------------------------------------------------
# PartialPar.set_field
# ---------------------------------------------------------------------------


def test_set_field_records_value_and_evidence():
    p = PartialPar()
    p.set_field("occupancy", "A-2", confidence=0.78, source="vision_cover")
    assert p.fields["occupancy"] == "A-2"
    assert p.field_evidence["occupancy"]["confidence"] == 0.78
    assert "vision_cover" in p.field_evidence["occupancy"]["source"]


def test_set_field_higher_confidence_overrides_lower():
    p = PartialPar()
    p.set_field("occupancy", "B", confidence=0.45, source="shape")
    p.set_field("occupancy", "A-2", confidence=0.78, source="vision_cover")
    assert p.fields["occupancy"] == "A-2"


def test_set_field_lower_confidence_does_not_override():
    p = PartialPar()
    p.set_field("occupancy", "A-2", confidence=0.78, source="vision_cover")
    p.set_field("occupancy", "B", confidence=0.45, source="shape")
    assert p.fields["occupancy"] == "A-2"


def test_set_field_empty_value_is_ignored():
    p = PartialPar()
    p.set_field("occupancy", "", confidence=0.9, source="x")
    p.set_field("construction_type", None, confidence=0.9, source="x")
    p.set_field("project_name", "  ", confidence=0.9, source="x")
    assert p.fields == {}


# ---------------------------------------------------------------------------
# Layer 1 — package-shape inference
# ---------------------------------------------------------------------------


def _fake_file(
    *,
    discipline: str | None = None,
    document_kind: str | None = None,
    document_role: str | None = None,
):
    return SimpleNamespace(
        discipline=discipline,
        document_kind=document_kind,
        document_role=document_role,
        filename="anonymous.pdf",
    )


def test_shape_inference_marks_sprinklered_when_fp_sheets_present():
    submission = SimpleNamespace(
        id="sub-1",
        files=[
            _fake_file(discipline="fire-life-safety", document_kind="drawing"),
            _fake_file(discipline="architectural", document_kind="drawing"),
        ],
    )
    par = infer_par_from_package_shape(submission)
    assert par.fields.get("sprinklered") == "yes"
    assert "shape:fp_sheets_present" in par.field_evidence["sprinklered"]["source"]


def test_shape_inference_does_not_mark_sprinklered_without_fp_sheets():
    submission = SimpleNamespace(
        id="sub-2",
        files=[
            _fake_file(discipline="architectural", document_kind="drawing"),
            _fake_file(discipline="structural", document_kind="drawing"),
        ],
    )
    par = infer_par_from_package_shape(submission)
    # No assertion either way — sprinklered should be unset, not "no".
    # The narrative/vision pass decides if narrative explicitly states it.
    assert "sprinklered" not in par.fields


def test_shape_inference_aggregates_disciplines():
    submission = SimpleNamespace(
        id="sub-3",
        files=[
            _fake_file(discipline="architectural", document_kind="drawing"),
            _fake_file(discipline="structural", document_kind="drawing"),
            _fake_file(discipline="mechanical", document_kind="drawing"),
            _fake_file(discipline="electrical", document_kind="drawing"),
            _fake_file(discipline="fire-life-safety", document_kind="drawing"),
        ],
    )
    par = infer_par_from_package_shape(submission)
    disciplines = par.fields.get("suggested_disciplines") or []
    assert "fire-life-safety" in disciplines
    assert "structural" in disciplines
    assert "mechanical" in disciplines
    assert "electrical" in disciplines


def test_shape_inference_estimates_stories_from_elevation_count():
    submission = SimpleNamespace(
        id="sub-4",
        files=[
            _fake_file(
                discipline="architectural",
                document_kind="drawing",
                document_role="elevation",
            )
            for _ in range(8)
        ],
    )
    par = infer_par_from_package_shape(submission)
    assert par.fields.get("stories") == 8


def test_shape_inference_caps_implausible_story_counts():
    """80+ elevation-tagged files is almost certainly a misclassification.
    Don't let it produce nonsense PAR values."""
    submission = SimpleNamespace(
        id="sub-5",
        files=[
            _fake_file(
                discipline="architectural",
                document_kind="drawing",
                document_role="elevation",
            )
            for _ in range(120)
        ],
    )
    par = infer_par_from_package_shape(submission)
    assert "stories" not in par.fields


def test_shape_inference_returns_empty_for_empty_submission():
    submission = SimpleNamespace(id="sub-6", files=[])
    par = infer_par_from_package_shape(submission)
    assert par.fields == {}


# ---------------------------------------------------------------------------
# Layer 2 — vision PAR extraction (mocked)
# ---------------------------------------------------------------------------


def _vision_response(**fields):
    return {
        "occupancy": fields.get("occupancy", "R-1"),
        "secondary_occupancies": fields.get("secondary_occupancies", []),
        "construction_type": fields.get("construction_type", "II-A"),
        "sprinklered": fields.get("sprinklered", "yes"),
        "sprinkler_standard": fields.get("sprinkler_standard", "NFPA 13"),
        "stories": fields.get("stories", 12),
        "height_m": fields.get("height_m", 45.0),
        "height_ft": fields.get("height_ft", None),
        "area_sqft": fields.get("area_sqft", None),
        "area_sqm": fields.get("area_sqm", 8500.0),
        "fire_separation_distance_ft": fields.get("fire_separation_distance_ft", None),
        "high_rise": fields.get("high_rise", "yes"),
        "atrium": fields.get("atrium", "no"),
        "project_name": fields.get("project_name", "Murraba Tower"),
        "notes": fields.get("notes", "Project info panel on cover sheet."),
    }


def test_vision_par_extraction_parses_response_into_fields():
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_llm.complete_json_with_images.return_value = _vision_response()
    fake_docs = MagicMock()
    fake_docs.render_pdf_pages_as_images.return_value = [
        {"page_number": 1, "media_type": "image/png", "data": "fake"}
    ]
    fake_storage = MagicMock()
    fake_storage.open_path.return_value = SimpleNamespace(exists=lambda: True)

    submission = SimpleNamespace(
        id="sub-vision",
        files=[
            SimpleNamespace(
                id="f1",
                filename="A-001 Cover Sheet.pdf",
                content_type="application/pdf",
                document_role="cover_sheet",
                storage_key="sub/f1.pdf",
            )
        ],
    )

    with (
        patch(
            "app.services.llm.get_classifier_llm_provider", return_value=fake_llm
        ),
        patch(
            "app.services.document_service.get_document_service",
            return_value=fake_docs,
        ),
        patch(
            "app.services.storage.get_storage", return_value=fake_storage
        ),
    ):
        par = extract_par_from_vision(MagicMock(), submission)

    assert par.fields["occupancy"] == "R-1"
    assert par.fields["construction_type"] == "II-A"
    assert par.fields["sprinklered"] == "yes"
    assert par.fields["stories"] == 12
    assert par.fields["high_rise"] == "yes"
    assert par.fields["project_name"] == "Murraba Tower"
    assert "A-001 Cover Sheet.pdf" in par.files_inspected


def test_vision_par_extraction_skips_non_par_roles():
    """Files classified as floor_plan / detail / etc. should NOT
    trigger vision PAR calls — they don't carry project-info panels."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    fake_docs = MagicMock()
    fake_storage = MagicMock()

    submission = SimpleNamespace(
        id="sub-no-par",
        files=[
            SimpleNamespace(
                id=f"f{i}",
                filename=f"sheet-{i}.pdf",
                content_type="application/pdf",
                document_role=role,
                storage_key=f"sub/f{i}.pdf",
            )
            for i, role in enumerate(["floor_plan", "section", "detail", "schedule"])
        ],
    )

    with (
        patch(
            "app.services.llm.get_classifier_llm_provider", return_value=fake_llm
        ),
        patch(
            "app.services.document_service.get_document_service",
            return_value=fake_docs,
        ),
        patch(
            "app.services.storage.get_storage", return_value=fake_storage
        ),
    ):
        par = extract_par_from_vision(MagicMock(), submission)

    fake_llm.complete_json_with_images.assert_not_called()
    assert par.fields == {}


def test_vision_par_extraction_silently_skips_when_llm_disabled():
    fake_llm = MagicMock()
    fake_llm.is_enabled = False
    submission = SimpleNamespace(
        id="sub-disabled",
        files=[
            SimpleNamespace(
                id="f1",
                filename="cover.pdf",
                content_type="application/pdf",
                document_role="cover_sheet",
                storage_key="sub/f1.pdf",
            )
        ],
    )
    with patch(
        "app.services.llm.get_classifier_llm_provider", return_value=fake_llm
    ):
        par = extract_par_from_vision(MagicMock(), submission)
    fake_llm.complete_json_with_images.assert_not_called()
    assert par.fields == {}


# ---------------------------------------------------------------------------
# enrich_par — combined entry point
# ---------------------------------------------------------------------------


def test_enrich_par_combines_shape_and_vision_with_vision_winning():
    """Vision sets occupancy=R-1 at confidence 0.78; shape inference
    can only set sprinklered (from FP sheets) at confidence 0.45.
    The merged PartialPar should have both fields with vision winning
    on any overlap."""
    fake_llm = MagicMock()
    fake_llm.is_enabled = True
    # Vision sets occupancy + construction_type (which shape can't
    # infer) and ALSO sprinklered (which shape inferred from FP sheets).
    # Vision should win on the sprinklered overlap.
    fake_llm.complete_json_with_images.return_value = _vision_response(
        occupancy="A-2",
        construction_type="I-A",
        sprinklered="yes",
    )
    fake_docs = MagicMock()
    fake_docs.render_pdf_pages_as_images.return_value = [
        {"page_number": 1, "media_type": "image/png", "data": "fake"}
    ]
    fake_storage = MagicMock()
    fake_storage.open_path.return_value = SimpleNamespace(exists=lambda: True)

    submission = SimpleNamespace(
        id="sub-merge",
        files=[
            SimpleNamespace(
                id="f-cover",
                filename="A-001 Cover.pdf",
                content_type="application/pdf",
                document_role="cover_sheet",
                discipline="general",
                document_kind="drawing",
                storage_key="sub/cover.pdf",
            ),
            SimpleNamespace(
                id="f-fp",
                filename="FP-101 Sprinklers.pdf",
                content_type="application/pdf",
                document_role="floor_plan",
                discipline="fire-life-safety",
                document_kind="drawing",
                storage_key="sub/fp.pdf",
            ),
        ],
    )

    with (
        patch(
            "app.services.llm.get_classifier_llm_provider", return_value=fake_llm
        ),
        patch(
            "app.services.document_service.get_document_service",
            return_value=fake_docs,
        ),
        patch(
            "app.services.storage.get_storage", return_value=fake_storage
        ),
    ):
        par = enrich_par(MagicMock(), submission)

    assert par.fields["occupancy"] == "A-2"
    assert par.fields["construction_type"] == "I-A"
    assert par.fields["sprinklered"] == "yes"
    # Vision attribution should be on sprinklered (higher confidence
    # than shape's 0.45).
    assert par.field_evidence["sprinklered"]["confidence"] >= 0.7
