"""Vision-routed PDF page extractor.

Why this exists
===============

Code documents (SBC, IBC, ASCE, ASHRAE, …) carry critical compliance
information inside multi-column layouts, dense tables, mathematical
equations, and — for SBC specifically — bilingual Arabic/English content.

Text-layer extractors (pypdf, pymupdf, even pymupdf+find_tables) read what
is encoded in the PDF in the order the PDF stores it. That works for
born-digital, single-column English documents. For code books it
silently fails in a hundred subtle ways: equations flatten, table rows
fragment into individual cells, Arabic text contaminates English prose,
multi-column reading order serializes wrong, page footers concatenate
into prose ("Designp.1").

A vision-language model sees the page as a human reviewer does — it
understands columns, tables, equations, Arabic — and can transcribe it
to clean Markdown. The cost is real (~$0.003 per page on Haiku, ~$0.02
on Sonnet), so we don't run premium on every page.

Routing strategy (conservative — threshold 0.8)
==============================================

For each page:

  1. Render the page as a high-DPI PNG.
  2. Call the cheap model (Haiku 4.5 vision) with a strict
     "transcribe this page to Markdown" prompt.
  3. Score the output with deterministic heuristics — mojibake ratio,
     length sanity, n-gram repetition, structural-element presence,
     section-number coverage compared to a baseline PyMuPDF read.
  4. If score >= threshold (default 0.8), keep the Haiku output.
  5. Else, escalate to the premium model (Sonnet 4.5 vision). Score
     it. If score >= threshold, use Sonnet output.
  6. If both LLMs produce low-quality output, fall back to the
     deterministic PyMuPDF text for that page so the document still
     ingests rather than producing empty chunks.

Per-page routing decisions are recorded in the version metadata under
``extractor_log`` so the KB UI can show a breakdown like:
  18 pages on Haiku, 3 pages on Sonnet (escalated), 0 pages PyMuPDF.

What quality detection catches
==============================

High-confidence detections:
  * Mojibake / encoding garbage — runs of �, broken UTF-8, RTL/LTR
    contamination markers leaking from broken layouts.
  * Empty or near-empty output on dense pages.
  * Pathological repetition (Haiku occasionally hallucinates loops).
  * Length mismatch — output way shorter or way longer than the
    PyMuPDF baseline.
  * Missing section anchors — if PyMuPDF found a section number on
    this page, the output should contain it too.

What it can NOT catch reliably (be honest):
  * Subtle hallucinations — Haiku transcribing "0.84 mm" as "0.94 mm".
    Output looks structurally fine; only ground truth or human review
    can catch it.
  * Dropped EXCEPTION blocks where the rule itself transcribed cleanly.

So this routing makes the obvious-failure cases self-healing, and leaves
the subtle-hallucination case to the citation-grounding verifier
downstream and human spot-checks via the citation modal.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings
from app.services.llm import AnthropicProvider, GeminiProvider, LLMProvider

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

VISION_EXTRACTION_SYSTEM = (
    "You are a precise document transcriber for building-code PDFs. "
    "Your job is to produce a faithful Markdown rendering of the page image. "
    "Never invent content; if the page is blank or unreadable, say so explicitly."
)

VISION_EXTRACTION_USER = """Transcribe the attached page from a building-code PDF into clean Markdown.

Rules — follow exactly:

1. Preserve every section number you see, exactly as written
   (e.g. "1023.7", "31-1.1", "2.5.3.4.1", "Section 503"). These are critical
   anchors for retrieval and citation.

2. Format tables as Markdown tables with header rows. Preserve every row
   and every cell value. Do not summarize. Empty cells stay empty.
   Code-table shorthand like "NL" (Not Limited) and "NP" (Not Permitted)
   must be preserved verbatim.

3. Preserve mathematical equations as readable text. Use ` = ` for the
   equality and keep variable definitions (e.g. "where: V = base shear,
   h = height").

4. Preserve any Arabic text exactly as written. Do not transliterate or
   translate. Use proper Unicode Arabic characters.

5. Skip running headers (chapter banners that repeat on every page) and
   page numbers / page footers. These are visual noise.

6. Maintain natural reading order: top to bottom, columns left-to-right
   for English, right-to-left for Arabic. Do not interleave columns.

7. Mark structural elements with Markdown:
   - Section headings as `## 1023.7 Title here`
   - Sub-section headings as `### 1023.7.1 Title`
   - Lists as bullet or numbered lists
   - EXCEPTION blocks as `> EXCEPTION: ...` blockquotes

8. Return ONLY the transcribed Markdown. No preamble, no commentary,
   no "Here is the transcription:" header.

If the page contains no readable content (blank page, divider, full-page
figure with no text), return exactly: `[no extractable text]`."""


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

# Markers that strongly indicate a broken extraction.
_MOJIBAKE_RE = re.compile(
    r"[�]"  # replacement character
    r"|[‎‏]"  # explicit RTL/LTR markers leaking through
    r"|[A-Za-z][؀-ۿ]"  # Latin letter immediately joined to Arabic — broken layout
    r"|[؀-ۿ][A-Za-z]"  # Arabic immediately joined to Latin letter
)

# Real building-code section anchor: 1+ leading digits, at least one separator
# followed by digits. Matches "1023.7", "31-1.1", "2.5.3.4.1".
_SECTION_NUMBER_RE = re.compile(r"\b\d+(?:[-.]\d+){1,5}\b")

# A natural-language sentence has at least one verb and a few words. We use
# this as a coarse signal that the page contains prose at all.
_PROSE_HINT_RE = re.compile(
    r"\b(?:shall|must|may|is|are|the|of|in|to|that|for|with|where|when|each)\b",
    re.IGNORECASE,
)

# Markdown structural elements we expect to see on a typical code page.
_MARKDOWN_HEADER_RE = re.compile(r"^#{1,6}\s+\S", re.MULTILINE)
_MARKDOWN_TABLE_RE = re.compile(r"^\s*\|.+\|\s*$", re.MULTILINE)
_MARKDOWN_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\S", re.MULTILINE)


@dataclass
class ExtractionResult:
    text: str
    model: str
    score: float
    escalated: bool = False
    reasons: list[str] = field(default_factory=list)


def _baseline_demands_table(baseline_text: str, output_text: str) -> bool:
    """Return True when the baseline strongly indicates this page is a
    table page but the vision output contains no Markdown table.

    Three signals trigger a table demand:

      1. **Caption + numeric rows.** PyMuPDF baseline contains a
         "Table (N-M)" caption AND at least 3 lines with 2+ numeric
         tokens — clear table layout the vision output must preserve.

      2. **Sustained numeric rows.** 4+ consecutive lines each with
         2+ numeric tokens. This catches parameter / strength /
         coefficient tables that don't always carry an explicit
         caption.

      3. **High-density numeric rows.** 3+ consecutive lines each
         with 4+ numeric tokens. The original strict signature, kept
         as a separate trigger because some baselines have very dense
         rows but only briefly.

    If any signal fires AND the vision output contains no ``|``-table,
    Haiku probably flattened the table back into prose — escalate to
    Sonnet, which handles dense tables much better.

    Found in production on SBC 309 page 6 — a "Parameters for Equation
    (2-7)" table that came through as a single paragraph of cell values
    because Haiku gave up halfway through the markdown formatting.
    """
    if not baseline_text:
        return False
    # If output already has a Markdown table, we're fine.
    if _MARKDOWN_TABLE_RE.search(output_text or ""):
        return False

    lines = [ln for ln in baseline_text.splitlines() if ln.strip()]
    if not lines:
        return False
    numeric_token_re = re.compile(r"\b\d+(?:\.\d+)?\b")

    # Signal 1 — explicit table caption + numeric rows.
    has_table_caption = any(
        re.search(r"\bTable\s*\(?\s*[\d.\-]+", ln, re.IGNORECASE) for ln in lines
    )
    if has_table_caption:
        rows_with_numbers = sum(1 for ln in lines if len(numeric_token_re.findall(ln)) >= 2)
        if rows_with_numbers >= 3:
            return True

    # Signal 2 — sustained 2-numeric rows.
    consecutive_2plus = 0
    max_2plus_run = 0
    for line in lines:
        if len(numeric_token_re.findall(line)) >= 2:
            consecutive_2plus += 1
            max_2plus_run = max(max_2plus_run, consecutive_2plus)
        else:
            consecutive_2plus = 0
    if max_2plus_run >= 4:
        return True

    # Signal 3 — high-density numeric rows.
    consecutive_4plus = 0
    max_4plus_run = 0
    for line in lines:
        if len(numeric_token_re.findall(line)) >= 4:
            consecutive_4plus += 1
            max_4plus_run = max(max_4plus_run, consecutive_4plus)
        else:
            consecutive_4plus = 0
    if max_4plus_run >= 3:
        return True

    return False


def quality_score(
    text: str,
    baseline_text: str = "",
) -> tuple[float, list[str]]:
    """Heuristic 0–1 quality score for a vision-extracted page.

    Returns ``(score, reasons)`` where ``reasons`` lists any deductions —
    useful for the routing log so the user can see *why* a page got
    escalated to Sonnet (e.g. "mojibake_detected", "missing_sections").

    Score breakdown (start at 1.0, deduct):
      - Empty / near-empty output                       → reset to 0.0
      - Mojibake characters                             → up to -0.5
      - Excessive n-gram repetition                     → -0.3
      - Length way under or way over the PyMuPDF read   → up to -0.4
      - Missing section anchors PyMuPDF found           → up to -0.3
      - No structural markers (header/table/list)       → -0.2
      - Lacks any prose-indicator words                 → -0.2

    Scores are deliberately conservative — false positives that send a
    page to Sonnet cost a few cents; false negatives that ship a broken
    page to retrieval poison every review against that document.
    """
    reasons: list[str] = []
    if not text or not text.strip():
        return 0.0, ["empty_output"]

    # Treat the model's "no content" sentinel as a clean low-score result —
    # it's the LLM signaling honestly that the page has nothing useful, so
    # don't escalate, just accept and let the chunker drop it.
    if text.strip() == "[no extractable text]":
        return 0.7, ["model_reported_blank"]

    cleaned = text.strip()
    score = 1.0

    # Mojibake detection — replacement chars, broken bidi runs.
    # Code text never contains explicit RTL/LTR markers or Latin glued
    # to Arabic in clean extractions. Penalize aggressively: even one
    # match drops below the 0.8 threshold so the page escalates to
    # Sonnet, which handles bilingual layout much better.
    mojibake_count = len(_MOJIBAKE_RE.findall(cleaned))
    if mojibake_count > 0:
        penalty = min(0.5, 0.25 + (mojibake_count - 1) * 0.05)
        score -= penalty
        reasons.append(f"mojibake_detected:{mojibake_count}")

    # Length sanity vs the baseline pymupdf read. We don't have page-area
    # info, so the baseline is our proxy for "expected content density".
    baseline = (baseline_text or "").strip()
    if len(baseline) >= 200:
        ratio = len(cleaned) / len(baseline)
        if ratio < 0.4:
            score -= 0.4
            reasons.append(f"length_under_baseline:{ratio:.2f}")
        elif ratio > 4.0:
            # >4× baseline length is suspicious — likely hallucinated repeats.
            score -= 0.3
            reasons.append(f"length_over_baseline:{ratio:.2f}")

    # Excessive n-gram repetition (5-grams). Real prose has very few
    # repeats; hallucinated loops have many.
    words = cleaned.split()
    if len(words) >= 50:
        ngrams = [tuple(words[i : i + 5]) for i in range(len(words) - 4)]
        if ngrams:
            unique_ratio = len(set(ngrams)) / len(ngrams)
            if unique_ratio < 0.55:
                score -= 0.3
                reasons.append(f"high_repetition:{unique_ratio:.2f}")

    # Section-anchor coverage. If the baseline pymupdf read found a section
    # number, the vision output should contain it too. Missing > 30% of
    # baseline sections is a strong signal the model dropped content.
    if baseline:
        baseline_sections = set(_SECTION_NUMBER_RE.findall(baseline))
        # Strip page-numbery one-or-two-digit only matches — those are
        # noise from PyMuPDF's mojibake on figures, not real anchors.
        baseline_sections = {s for s in baseline_sections if "." in s or "-" in s}
        if baseline_sections:
            output_sections = set(_SECTION_NUMBER_RE.findall(cleaned))
            missing = baseline_sections - output_sections
            miss_ratio = len(missing) / len(baseline_sections)
            if miss_ratio > 0.3:
                score -= min(0.3, miss_ratio * 0.4)
                reasons.append(f"missing_sections:{len(missing)}/{len(baseline_sections)}")

    # Structural-marker presence — real code pages have headings, tables,
    # or lists. A page with none is suspicious unless the model said it was
    # blank (handled above). The penalty scales with chunk size: a long
    # chunk without ANY structural markers is almost certainly a flattened
    # table or wall-of-text dump, which is exactly the failure mode we
    # need to catch (e.g. SBC 309 page 6).
    has_header = bool(_MARKDOWN_HEADER_RE.search(cleaned))
    has_table = bool(_MARKDOWN_TABLE_RE.search(cleaned))
    has_list = bool(_MARKDOWN_LIST_RE.search(cleaned))
    if not (has_header or has_table or has_list):
        if len(cleaned) >= 800:
            score -= 0.35
            reasons.append("no_structural_markers_in_long_text")
        elif len(cleaned) >= 300:
            score -= 0.2
            reasons.append("no_structural_markers")

    # Prose-hint presence — at least a few common code-text words should
    # appear in any non-trivial page.
    if len(cleaned) >= 200 and not _PROSE_HINT_RE.search(cleaned):
        score -= 0.2
        reasons.append("no_prose_hints")

    return max(0.0, min(1.0, score)), reasons


# ---------------------------------------------------------------------------
# Extractor
# ---------------------------------------------------------------------------


class VisionExtractor:
    """Two-tier vision extractor with auto-escalation to a premium model.

    The same Anthropic API key is reused for both tiers — only the model
    string differs. Provider classes are instantiated lazily so the cost
    is zero in deployments where vision extraction is disabled or no key
    is configured.
    """

    def __init__(
        self,
        cheap_provider: LLMProvider,
        premium_provider: LLMProvider,
        quality_threshold: float | None = None,
    ) -> None:
        self.cheap = cheap_provider
        self.premium = premium_provider
        self.quality_threshold = (
            quality_threshold
            if quality_threshold is not None
            else settings.vision_extractor_quality_threshold
        )

    @property
    def is_enabled(self) -> bool:
        return self.cheap.is_enabled or self.premium.is_enabled

    def extract_page(
        self,
        image: dict[str, str],
        baseline_text: str = "",
    ) -> ExtractionResult:
        """Extract a single page with automatic quality routing.

        Args:
          image: A dict with ``media_type`` and base64 ``data`` keys, in
            the shape Anthropic's vision API expects. Built by
            ``DocumentService.render_pdf_pages_as_images``.
          baseline_text: The PyMuPDF text for this page, used for scoring
            and as the last-resort fallback when both LLMs fail. Pass
            empty string when no baseline is available.

        Returns:
          ExtractionResult with the chosen text, the model that produced
          it, the quality score, and a flag indicating whether
          escalation occurred.
        """
        # First pass — cheap model.
        cheap_text = self._call_vlm(self.cheap, image)
        cheap_score, cheap_reasons = quality_score(cheap_text, baseline_text)
        # Strict greater-than: a score of *exactly* the threshold is
        # borderline and should escalate. Found in production: a flat-text
        # table page scored 0.80 (no other penalties) and shipped without
        # being upgraded to Markdown tables.
        if cheap_score > self.quality_threshold and not _baseline_demands_table(
            baseline_text, cheap_text
        ):
            return ExtractionResult(
                text=cheap_text,
                model=self._model_label(self.cheap),
                score=cheap_score,
                escalated=False,
                reasons=cheap_reasons,
            )

        # Escalate — premium model.
        premium_text = ""
        premium_score = 0.0
        premium_reasons: list[str] = []
        if self.premium.is_enabled:
            premium_text = self._call_vlm(self.premium, image)
            premium_score, premium_reasons = quality_score(premium_text, baseline_text)
            if premium_score >= self.quality_threshold:
                return ExtractionResult(
                    text=premium_text,
                    model=self._model_label(self.premium),
                    score=premium_score,
                    escalated=True,
                    reasons=cheap_reasons + ["escalated"] + premium_reasons,
                )

        # Both LLM tiers below threshold (or premium disabled) — score the
        # PyMuPDF baseline too, then pick the best of all three.
        # Without this, a page where both LLMs produced imperfect-but-clean
        # output gets superseded by mojibake-laden PyMuPDF text. Found in
        # production on SBC 309 page 6, where PyMuPDF returned bilingual
        # mojibake (`بكمSBC 309-08-4`) while the LLMs at least produced
        # readable English.
        baseline_score, baseline_reasons = quality_score(baseline_text, "")

        candidates = [
            (cheap_score, cheap_text, self._model_label(self.cheap), cheap_reasons, False),
            (premium_score, premium_text, self._model_label(self.premium), premium_reasons, True),
            (baseline_score, baseline_text, "pymupdf-fallback", baseline_reasons, True),
        ]
        # Drop empty-text candidates so we never return a blank page.
        candidates = [c for c in candidates if c[1] and c[1].strip()]

        if not candidates:
            # Truly nothing usable — return whatever cheap produced even if
            # empty so the chunker downstream sees a deterministic shape.
            return ExtractionResult(
                text=cheap_text,
                model=self._model_label(self.cheap),
                score=cheap_score,
                escalated=False,
                reasons=cheap_reasons + ["all_outputs_empty"],
            )

        # Pick the highest-scoring candidate. Ties go to the LLM tiers
        # (which appear earlier in the candidates list) since their output
        # is structured Markdown rather than flat OCR text.
        candidates.sort(key=lambda c: c[0], reverse=True)
        best_score, best_text, best_model, best_reasons, was_escalated = candidates[0]
        return ExtractionResult(
            text=best_text,
            model=best_model,
            score=best_score,
            escalated=was_escalated or best_model != self._model_label(self.cheap),
            reasons=cheap_reasons
            + (premium_reasons or [])
            + ["best_of_three"]
            + best_reasons,
        )

    def _call_vlm(self, provider: LLMProvider, image: dict[str, str]) -> str:
        try:
            return provider.complete_text_with_images(
                system=VISION_EXTRACTION_SYSTEM,
                user=VISION_EXTRACTION_USER,
                images=[image],
                temperature=0.0,
                max_tokens=4096,
            )
        except Exception:
            logger.exception("Vision call failed for provider %s", self._model_label(provider))
            return ""

    def _model_label(self, provider: LLMProvider) -> str:
        # AnthropicProvider exposes ``.model`` on the instance.
        return getattr(provider, "model", provider.label)


def build_vision_extractor() -> VisionExtractor:
    """Factory — produces an extractor wired to the configured vision
    cheap + premium models.

    Routing rule: a model id starting with ``gemini-`` instantiates a
    GeminiProvider; anything else instantiates AnthropicProvider. This
    lets the env override either side back to Anthropic ad hoc without
    code changes (e.g. ``VISION_EXTRACTOR_MODEL_CHEAP=claude-haiku-4-5-20251001``).

    Returns no-op providers when no API key is configured for the
    chosen vendor, so callers can still instantiate the extractor and
    check ``is_enabled``.
    """
    cheap = _build_vision_provider(settings.vision_extractor_model_cheap)
    premium = _build_vision_provider(settings.vision_extractor_model_premium)
    return VisionExtractor(cheap, premium)


def _build_vision_provider(model: str) -> LLMProvider:
    """Pick the right provider for a vision model id."""
    if model.startswith("gemini-"):
        return GeminiProvider(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
            model=model,
        )
    # Default — Anthropic vision (Haiku, Sonnet, Opus). Kept as the
    # fallback so an operator can flip a model id back to Claude
    # without code changes if Gemini quality regresses on a corpus.
    return AnthropicProvider(
        api_key=settings.anthropic_api_key,
        base_url=settings.anthropic_base_url,
        model=model,
    )
