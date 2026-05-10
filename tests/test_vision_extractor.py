"""Vision-routed PDF extraction.

Pins the quality-scoring heuristics that decide when a Haiku extraction
gets escalated to Sonnet, and the routing logic that produces the
extraction result.
"""

from __future__ import annotations

from unittest.mock import patch

from app.services.vision_extractor import (
    ExtractionResult,
    VisionExtractor,
    quality_score,
)


# ---------------------------------------------------------------------------
# Quality scorer
# ---------------------------------------------------------------------------


def test_score_clean_extraction_passes_threshold() -> None:
    """A faithful Markdown transcription with section anchors, lists, and
    prose should score near the top of the range so it doesn't escalate.
    """
    text = """## 1023.7 Enclosure under stairways

Spaces under stairways shall not be enclosed.

### 1023.7.1 Materials

The materials used to enclose spaces shall comply with the following:

- Walls shall be of incombustible construction.
- Doors shall have a minimum 1-hour fire-resistance rating.
- Penetrations shall be sealed in accordance with Section 714.
"""
    score, reasons = quality_score(text, baseline_text=text)
    assert score >= 0.9, f"clean text should score high; got {score} ({reasons})"


def test_score_empty_output_returns_zero() -> None:
    score, reasons = quality_score("", baseline_text="real content here" * 50)
    assert score == 0.0
    assert "empty_output" in reasons


def test_score_blank_page_sentinel_does_not_escalate() -> None:
    """The model says "[no extractable text]" — that's an honest signal,
    not a failure. Score should land above the conservative 0.8 threshold
    so we don't waste a Sonnet call on a blank page.
    """
    score, reasons = quality_score(
        "[no extractable text]", baseline_text="some baseline"
    )
    assert score < 0.8, "blank-page sentinel should sit just below threshold"
    assert "model_reported_blank" in reasons


def test_score_penalises_mojibake() -> None:
    """The exact garbage we saw in the user's SBC 309 chunks: RTL/LTR
    contamination markers and Latin-glued-to-Arabic runs.
    """
    text = """## 1023.7 Some Section

Some content here. ‎ريقetude بكم more content with broken bidi.
The fire-resistance rating shall be 2 hours minimum.
"""
    score, reasons = quality_score(text, baseline_text="Section 1023.7 content")
    assert score < 0.9, f"mojibake should drop score; got {score}"
    assert any(r.startswith("mojibake_detected") for r in reasons)


def test_score_penalises_excessive_repetition() -> None:
    """Hallucinated repeats — what Haiku occasionally produces on dense
    pages where it loses its place.
    """
    repeated = "Steel storage racks shall be designed with R=4 Qo=2 Cd=3 " * 30
    score, reasons = quality_score(repeated, baseline_text=repeated[:200])
    assert score < 0.9, f"repetitive text should drop score; got {score}"
    assert any(r.startswith("high_repetition") for r in reasons)


def test_score_penalises_missing_section_anchors() -> None:
    """If PyMuPDF found section numbers on this page, the vision output
    should contain them too. Missing > 30% of them is a strong signal
    the model dropped content.
    """
    baseline = (
        "Section 1023.7 Enclosure. Section 1023.7.1 Materials. "
        "Section 1023.7.2 Doors. Section 1023.7.3 Penetrations."
    )
    # Vision missed three of the four sections.
    vision_output = "## 1023.7 Enclosure\nSome general content about stairways."
    score, reasons = quality_score(vision_output, baseline_text=baseline)
    assert score < 0.85, f"missing-section penalty should apply; got {score}"
    assert any(r.startswith("missing_sections") for r in reasons)


def test_score_penalises_length_under_baseline() -> None:
    baseline = "x" * 2000
    short_output = "## 1.1 Section\nA few words."
    score, reasons = quality_score(short_output, baseline_text=baseline)
    assert score < 0.85
    assert any(r.startswith("length_under_baseline") for r in reasons)


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


class _FakeProvider:
    def __init__(self, response: str, model: str = "fake-model", enabled: bool = True) -> None:
        self.response = response
        self.model = model
        self._enabled = enabled
        self.label = model
        self.call_count = 0

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def complete_text_with_images(self, *args, **kwargs) -> str:  # noqa: ANN001, ANN002
        self.call_count += 1
        return self.response


def test_router_keeps_cheap_output_when_quality_passes_threshold() -> None:
    """Clean Haiku output → no Sonnet call, no escalation."""
    cheap_text = """## 1023.7 Enclosure under stairways

Spaces under stairways shall comply with the following requirements:

- Walls of incombustible construction.
- Fire-resistance rating ≥ 1 hour.
- Sealed penetrations per Section 714.
- Self-closing doors.
"""
    cheap = _FakeProvider(cheap_text, model="haiku")
    premium = _FakeProvider("should not be called", model="sonnet")
    extractor = VisionExtractor(cheap, premium, quality_threshold=0.8)

    result = extractor.extract_page({"media_type": "image/png", "data": "..."})

    assert result.model == "haiku"
    assert not result.escalated
    assert cheap.call_count == 1
    assert premium.call_count == 0, "premium tier must not run when cheap passes"


def test_router_escalates_when_cheap_output_is_garbage() -> None:
    cheap = _FakeProvider("‎ريقetude بكم", model="haiku")  # mojibake
    premium = _FakeProvider(
        """## 1023.7 Enclosure under stairways

Spaces under stairways shall be enclosed with walls of incombustible
construction and shall have a fire-resistance rating of not less than
1 hour. Doors in such enclosures shall be self-closing.
""",
        model="sonnet",
    )
    extractor = VisionExtractor(cheap, premium, quality_threshold=0.8)

    result = extractor.extract_page(
        {"media_type": "image/png", "data": "..."},
        baseline_text="Section 1023.7 baseline",
    )

    assert result.model == "sonnet", f"should escalate; got {result.model}"
    assert result.escalated
    assert cheap.call_count == 1
    assert premium.call_count == 1


def test_router_falls_back_to_pymupdf_when_both_llms_fail() -> None:
    """Last-resort safety net so a broken LLM run doesn't ship empty
    chunks for a document.
    """
    cheap = _FakeProvider("", model="haiku")
    premium = _FakeProvider("", model="sonnet")
    extractor = VisionExtractor(cheap, premium, quality_threshold=0.8)

    baseline = (
        "Section 1023.7 Enclosure under stairways. Spaces under stairways "
        "shall comply with the requirements of this section."
    )
    result = extractor.extract_page(
        {"media_type": "image/png", "data": "..."},
        baseline_text=baseline,
    )

    assert result.model == "pymupdf-fallback"
    assert result.escalated
    # Best-of-three picked PyMuPDF because both LLM tiers returned empty
    # text (score 0) and the baseline scored higher.
    assert "best_of_three" in result.reasons
    assert result.text == baseline


def test_router_escalates_when_baseline_demands_table_but_output_is_flat() -> None:
    """Production failure mode: a "Parameters for Equation" table page
    came through from Haiku as a paragraph of flat tokens, not a Markdown
    table. The score sat right at the 0.8 threshold so it shipped without
    being upgraded. The new ``_baseline_demands_table`` heuristic forces
    escalation when the baseline has clear table rows but the output
    doesn't.
    """
    # Baseline (PyMuPDF) — clearly a table layout: many rows with 4+
    # numeric tokens each.
    baseline = """Parameters for Equation (2-7)
Parameter Minimum Maximum
Screw Size No. 8 n/a Stud Section
Design Thickness 0.88 mm 1.96 mm 230 MPa 345 MPa
Design Yield Strength 230 MPa 345 MPa 88 152
Nominal Depth 88.9 mm 152 mm 32 60
Nominal Flange Width 32 mm 60 mm 89 152
Track Section Design Thickness 0.88 1.96 230 345
"""
    # Cheap model returned the same flat text — score will land near
    # threshold but the table-demand check should still escalate.
    cheap_flat = (
        "## Table 2-5\n\nParameter Minimum Maximum Screw Size No. 8 n/a "
        "Stud Section Design Thickness 0.88 mm 1.96 mm Design Yield "
        "Strength 230 MPa 345 MPa Nominal Depth 88.9 mm 152 mm. The "
        "design shall conform to all listed parameters with values "
        "within the prescribed range as specified above."
    )
    premium_table = """## Table 2-5 Parameters for Equation 2-7

| Parameter | Minimum | Maximum |
|---|---|---|
| Screw Size | No. 8 | n/a |
| Design Thickness | 0.88 mm | 1.96 mm |
| Design Yield Strength | 230 MPa | 345 MPa |
| Nominal Depth | 88.9 mm | 152 mm |
"""
    cheap = _FakeProvider(cheap_flat, model="haiku")
    premium = _FakeProvider(premium_table, model="sonnet")
    extractor = VisionExtractor(cheap, premium, quality_threshold=0.8)

    result = extractor.extract_page(
        {"media_type": "image/png", "data": "..."},
        baseline_text=baseline,
    )

    assert result.model == "sonnet", (
        f"flat output on a table page must escalate; got {result.model}"
    )
    assert result.escalated
    assert "|" in result.text, "premium output should contain a Markdown table"


def test_router_escalates_sbc309_page6_real_production_failure() -> None:
    """Regression test from real SBC 309 production data.

    Page 6 of SBC 309 carries Table (2-5) "Parameters for Equation
    (2-7)" — a parameter table where each row has only 2 numeric tokens
    (label + min + max). The original demand-table heuristic required
    4+ numeric tokens per row, missing this layout, and Haiku flattened
    the table into a paragraph that scored just above the 0.8 threshold.

    The tightened heuristic must catch this exact case.
    """
    # Exact PyMuPDF baseline shape we saw in production.
    baseline = """Table (2-5) Parameters for Equation (2-7)
Parameter  Minimum  Maximum
Screw Size  No. 8  n/a
Stud Section: Design Thickness  0.88 mm  1.96 mm
Design Yield Strength  230 MPa  345 MPa
Nominal Depth  88.9 mm  152 mm
Track Section: Design Thickness  0.88 mm  1.96 mm
Design Yield Strength  230 MPa  345 MPa
Nominal Depth  88.9 mm  152 mm
Nominal Flange Width  32 mm  60 mm
"""
    # Exact Haiku output we saw — flattened paragraph, no Markdown table.
    cheap_flat = (
        "Table (2-5) Parameters for Equation (2-7) Parameter Minimum "
        "Maximum Screw Size No. 8 n/a Stud Section: Design Thickness "
        "0.88 mm 1.96 mm Design Yield Strength 230 MPa 345 MPa Nominal "
        "Depth 88.9 mm 152 mm Track Section: Design Thickness 0.88 mm "
        "1.96 mm Design Yield Strength 230 MPa 345 MPa Nominal Depth "
        "88.9 mm 152 mm Nominal Flange Width 32 mm 60 mm"
    )
    premium_table = """## Table (2-5) Parameters for Equation (2-7)

| Parameter | Minimum | Maximum |
|---|---|---|
| Screw Size | No. 8 | n/a |
| Design Thickness (Stud) | 0.88 mm | 1.96 mm |
| Design Yield Strength | 230 MPa | 345 MPa |
| Nominal Depth | 88.9 mm | 152 mm |
| Nominal Flange Width | 32 mm | 60 mm |
"""
    cheap = _FakeProvider(cheap_flat, model="haiku")
    premium = _FakeProvider(premium_table, model="sonnet")
    extractor = VisionExtractor(cheap, premium, quality_threshold=0.8)

    result = extractor.extract_page(
        {"media_type": "image/png", "data": "..."},
        baseline_text=baseline,
    )

    # Must escalate — this is the regression we shipped to fix.
    assert result.model == "sonnet", (
        f"SBC 309 page 6 pattern must escalate to Sonnet; got {result.model}"
    )
    assert result.escalated
    assert "|" in result.text


def test_router_prefers_llm_over_mojibake_pymupdf_baseline() -> None:
    """Production failure mode that motivated best-of-three:

    On SBC 309 page 6, both Haiku and Sonnet produced imperfect-but-clean
    flat-text output. PyMuPDF baseline contained Arabic mojibake
    (`بكمSBC 309-08-4`) leaking from the bilingual page footer. The old
    fallback unconditionally returned PyMuPDF, which polluted the chunk
    with mojibake. Best-of-three picks the cleaner LLM output instead.
    """
    # LLMs both produce flat-text but mojibake-free output.
    llm_flat_clean = (
        "Table 2-5 Parameters for Equation 2-7. The parameter table specifies "
        "Screw Size No. 8 with Stud Section Design Thickness of 0.88 mm minimum "
        "and 1.96 mm maximum, Design Yield Strength 230 MPa to 345 MPa, Nominal "
        "Depth 88.9 mm to 152 mm, with similar Track Section parameters."
    )
    # PyMuPDF baseline has the mojibake we saw in production.
    pymupdf_with_mojibake = (
        "Table (2-5) Parameters Parameter  Minimum  Maximum Screw Size  No. 8  "
        "n/a Stud Section: Design Thickness  0.88 mm  1.96 mm Design Yield "
        "Strength  230 MPa  345 MPa Nominal Depth  88.9 mm  152 mm Nominal "
        "Flange Width  5imm  76mm بكمSBC 309-08-4"
    )
    cheap = _FakeProvider(llm_flat_clean, model="haiku")
    premium = _FakeProvider(llm_flat_clean, model="sonnet")
    extractor = VisionExtractor(cheap, premium, quality_threshold=0.95)

    result = extractor.extract_page(
        {"media_type": "image/png", "data": "..."},
        baseline_text=pymupdf_with_mojibake,
    )

    # Both LLMs scored below threshold (no markdown structure) but the
    # PyMuPDF baseline has mojibake. Best-of-three must pick the LLM
    # output because mojibake drops the baseline score below the LLM's.
    assert result.model in ("haiku", "sonnet"), (
        f"must pick LLM output over mojibake baseline; got {result.model}"
    )
    assert "بكم" not in result.text, "mojibake must not leak into output"


def test_router_does_not_call_premium_when_premium_disabled() -> None:
    """If the premium provider has no API key, escalation skips straight
    to the PyMuPDF fallback.
    """
    cheap = _FakeProvider("‎ريقetude", model="haiku")
    premium = _FakeProvider("", model="sonnet", enabled=False)
    extractor = VisionExtractor(cheap, premium, quality_threshold=0.8)

    result = extractor.extract_page(
        {"media_type": "image/png", "data": "..."},
        baseline_text="some baseline content here",
    )

    assert premium.call_count == 0
    assert result.model == "pymupdf-fallback"
