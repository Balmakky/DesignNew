import logging
import os
import re
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# Anthropic vision API rejects any image > 5 MB after base64 encoding.
# Base64 inflates ~4/3, so the underlying PNG must stay under ~3.75 MB.
# We use a 4.5 MB safety margin on the encoded payload so retries don't
# clip the limit.
_ANTHROPIC_IMAGE_BYTE_BUDGET = 4_500_000


def _render_page_within_budget(
    page: Any,
    initial_zoom: float = 1.6,
    min_zoom: float = 0.5,
) -> tuple[bytes, float]:
    """Render a PyMuPDF page and adaptively downscale until the encoded
    PNG fits Anthropic's 5 MB image cap.

    Architectural drawings rendered at 1.6x easily blow past 10 MB.
    We start at the requested zoom, encode, check the size, and step
    down by 0.85x at a time until we fit or reach a floor (0.5x).

    Returns ``(png_bytes, final_zoom)`` so callers can log what they
    actually shipped. Logs at WARNING when a page had to be downscaled
    so the operator sees the trade-off rather than the silent 400.
    """
    import fitz

    zoom = float(initial_zoom)
    while True:
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        png = pix.tobytes("png")
        # Base64-encoded length is what Anthropic measures. ceil(n/3)*4
        # gives the encoded size without doing an actual encode.
        encoded_len = ((len(png) + 2) // 3) * 4
        if encoded_len <= _ANTHROPIC_IMAGE_BYTE_BUDGET or zoom <= min_zoom:
            if zoom < initial_zoom - 1e-6:
                logger.warning(
                    "Downscaled page render zoom %.2f→%.2f to fit "
                    "Anthropic 5MB cap (raw=%d bytes, encoded=%d bytes)",
                    initial_zoom, zoom, len(png), encoded_len,
                )
            return png, zoom
        zoom = max(min_zoom, zoom * 0.85)


def _docling_disabled() -> bool:
    """Kill-switch for Docling-based PDF extraction.

    Set ``DISABLE_DOCLING=1`` (or true/yes/on) in the worker/api env
    when the Docling layout-model load is crashing the process at the
    C level (``Inconsistency detected by ld.so: dl-tls.c``). That
    crash bypasses Python's try/except so the existing fallback chain
    (Docling → vision → PyMuPDF) can't catch it; the only safe move
    is to never import Docling on this host.

    With this flag set, the document service falls through directly
    to PyMuPDF for all PDFs. PyMuPDF still gives us page-addressable
    text, sheet numbers, and basic structure — enough for review-time
    classification and retrieval — just without Docling's
    table/heading preservation. Acceptable trade-off when the
    alternative is "no parsing at all."
    """
    val = os.environ.get("DISABLE_DOCLING", "").strip().lower()
    return val in {"1", "true", "yes", "on"}


def _looks_too_thin_for_a_pdf(doc: "ExtractedDocument") -> bool:
    """Heuristic for "Docling came back nearly empty — probably a
    scanned PDF with no text layer."

    Threshold: <40 readable characters per page on average across the
    whole document. A real technical PDF has at least a sheet number,
    title, and some callouts (~hundreds of chars). Scanned PDFs come
    out as headers + footers + page numbers, which is why we use the
    average rather than a per-page check.
    """
    if doc.page_count == 0:
        return True
    # Strip whitespace before counting so a doc that's just newlines
    # doesn't pass the threshold by accident.
    total_chars = sum(len(p.text.strip()) for p in doc.pages)
    return (total_chars / doc.page_count) < 40


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int
    text: str


@dataclass(frozen=True)
class ExtractedDocument:
    page_count: int
    pages: list[ExtractedPage]
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def full_text(self) -> str:
        return "\n\n".join(page.text for page in self.pages if page.text)


class DocumentService:
    """Vendor-neutral document boundary. Appryse can implement this contract later."""

    def extract(self, path: Path, content_type: str) -> ExtractedDocument:
        suffix = path.suffix.lower()
        if "pdf" in content_type or suffix == ".pdf":
            return self._extract_pdf_with_routing(path)
        if content_type.startswith("image/") or suffix in {".png", ".jpg", ".jpeg", ".webp"}:
            return ExtractedDocument(
                page_count=1,
                pages=[ExtractedPage(page_number=1, text=f"Image sheet: {path.name}")],
                metadata={"extractor": "image-placeholder"},
            )
        return self._extract_text(path)

    def _extract_pdf_with_routing(self, path: Path) -> ExtractedDocument:
        """Top-level PDF extraction entry point.

        Routing tiers, in order of preference:
          1. Vision (Haiku→Sonnet) for short PDFs that fit the page
             budget. Highest quality, table-aware, but per-page LLM
             cost makes it impractical for huge docs.
          2. Docling for long PDFs. Structure-aware open-source parser
             that preserves tables and headings as Markdown — the
             ASHRAE handbook test case stops looking like CSV-jumble.
          3. PyMuPDF + ``find_tables()`` as the deterministic last
             resort if Docling isn't available or errors out.

        The page budget for vision (``vision_extractor_max_pages``) is
        the routing pivot. Docling handles 1000-page handbooks in 1–3
        minutes locally (no LLM calls).
        """
        from app.core.config import settings as _settings

        if not _settings.vision_extractor_enabled:
            return self._extract_pdf_long_form(path)

        # Quick page-count probe so we don't render a 1000-page PDF
        # to PNGs only to bail out at the vision-cap check inside.
        page_count = self._quick_page_count(path)
        if page_count is not None and page_count > _settings.vision_extractor_max_pages:
            logger.info(
                "PDF %s has %d pages > vision cap %d; routing to Docling",
                path.name, page_count, _settings.vision_extractor_max_pages,
            )
            return self._extract_pdf_long_form(path)

        try:
            return self._extract_pdf_with_vision(path, _settings.vision_extractor_max_pages)
        except Exception:
            logger.exception(
                "Vision extraction failed; falling back to Docling for %s",
                path.name,
            )
            return self._extract_pdf_long_form(path)

    def _quick_page_count(self, path: Path) -> int | None:
        """Cheap page-count probe — opens with PyMuPDF, reads the count, closes.
        Returns None if the file can't be opened (caller falls back to
        the safe path that handles open-failure already)."""
        try:
            import fitz
            doc = fitz.open(path)
            try:
                return doc.page_count
            finally:
                doc.close()
        except Exception:
            return None

    def _extract_pdf_long_form(self, path: Path) -> ExtractedDocument:
        """Long-form PDF path — Docling first, PyMuPDF as the safety net.

        Docling preserves structure (tables, headings, equations as
        LaTeX) which keeps technical handbooks readable downstream.
        PyMuPDF kicks in if Docling isn't installed or chokes on a
        specific PDF, so the pipeline never hard-fails on a doc that
        can be parsed at all.

        Override: set ``DISABLE_DOCLING=1`` in the environment to skip
        Docling entirely. We use this as a kill-switch when the
        glibc/onnxruntime threading bug crashes the worker process
        (``Inconsistency detected by ld.so: dl-tls.c``) because the
        crash bypasses Python exception handling — so the normal
        try/except fallback can't catch it; the process just dies.
        """
        if _docling_disabled():
            return self._extract_pdf(path)
        try:
            return self._extract_pdf_with_docling(path)
        except ImportError:
            logger.info("Docling not installed; using PyMuPDF for %s", path.name)
            return self._extract_pdf(path)
        except Exception:
            logger.exception(
                "Docling failed on %s; falling back to PyMuPDF",
                path.name,
            )
            return self._extract_pdf(path)

    def _extract_pdf_with_docling(self, path: Path) -> ExtractedDocument:
        """Run Docling and split its Markdown output back into per-page rows.

        Docling produces a single structured document; we split on its
        page-break markers (or its native page metadata when available)
        so the rest of the pipeline — chunking, citations, page-image
        rendering — stays page-addressable.

        Tables come out as Markdown tables, headings stay as ``##``,
        and lists are preserved. The chunker downstream will keep these
        boundaries intact, which is exactly what was lost on the ASHRAE
        ingestion that triggered this path.
        """
        from docling.document_converter import DocumentConverter

        converter = DocumentConverter()
        result = converter.convert(str(path))
        doc = result.document

        # Prefer the Docling page-iterator if exposed; otherwise emit
        # the whole markdown in a single-page placeholder. (Recent
        # Docling versions expose ``doc.pages`` as a dict keyed by
        # page number.)
        pages: list[ExtractedPage] = []
        try:
            page_map = getattr(doc, "pages", None)
            if isinstance(page_map, dict) and page_map:
                for page_no in sorted(page_map.keys()):
                    md = doc.export_to_markdown(page_no=page_no)
                    pages.append(
                        ExtractedPage(page_number=int(page_no), text=md.strip())
                    )
            else:
                # Single-blob fallback — markdown for the whole doc.
                pages.append(
                    ExtractedPage(page_number=1, text=doc.export_to_markdown().strip())
                )
        except Exception:
            logger.exception("Docling page iteration failed; using full-doc markdown")
            pages.append(
                ExtractedPage(page_number=1, text=doc.export_to_markdown().strip())
            )

        return ExtractedDocument(
            page_count=len(pages),
            pages=pages,
            metadata={
                "extractor": "docling",
                "docling_version": getattr(
                    __import__("docling"), "__version__", "unknown"
                ),
            },
        )

    def extract_text_fast(self, path: Path, content_type: str) -> ExtractedDocument:
        """Best-effort PDF extraction for submission files — Docling
        primary, claude vision fallback if Docling output looks thin
        (likely scanned), PyMuPDF safety net if everything errors.

        Why this cascade:
          1. **Docling** preserves structure (tables, headings,
             equations) as Markdown — much better retrieval signal
             than flattened text. Handles 95% of modern technical
             PDFs with digital text layers in seconds-to-minutes.
          2. **Vision** is the answer for scanned-image-only PDFs
             where Docling has nothing to extract. Slower per page,
             but only invoked on the rare "Docling came back nearly
             empty" case so it doesn't gate every upload.
          3. **PyMuPDF** runs only if both above raise. Always
             returns something so the upload never hard-fails.

        Output shape is identical regardless of which path won, so
        downstream chunking / embedding / retrieval doesn't care.
        """
        suffix = path.suffix.lower()
        if (content_type or "").startswith("image/") or suffix in {
            ".png", ".jpg", ".jpeg", ".webp",
        }:
            return ExtractedDocument(
                page_count=1,
                pages=[ExtractedPage(page_number=1, text=f"Image sheet: {path.name}")],
                metadata={"extractor": "image-placeholder"},
            )

        if not ("pdf" in (content_type or "") or suffix == ".pdf"):
            # Plain text / markdown / other — nothing fancy needed.
            return self._extract_text(path)

        # ----- PDF cascade: Docling → vision (if too thin) → PyMuPDF -----
        # When DISABLE_DOCLING=1 is set, skip Docling entirely. Used as a
        # kill-switch for the glibc/onnxruntime ld.so dl-tls.c crash that
        # bypasses Python exception handling on Apple Silicon Docker.
        if _docling_disabled():
            return self._extract_pdf(path)
        try:
            doc = self._extract_pdf_with_docling(path)
        except ImportError:
            logger.info("Docling not installed; using PyMuPDF for %s", path.name)
            return self._extract_pdf(path)
        except Exception:
            logger.exception(
                "Docling errored on %s; trying vision next",
                path.name,
            )
            doc = None

        if doc is not None and not _looks_too_thin_for_a_pdf(doc):
            return doc

        # Docling succeeded but output is suspiciously thin — likely
        # a scanned/image-only PDF with no recoverable text layer.
        # Escalate to vision routing for the actual content.
        try:
            from app.core.config import settings as _settings
            if _settings.vision_extractor_enabled:
                logger.info(
                    "Docling output thin for %s; escalating to vision",
                    path.name,
                )
                return self._extract_pdf_with_vision(
                    path, _settings.vision_extractor_max_pages
                )
        except Exception:
            logger.exception(
                "Vision fallback failed for %s; using PyMuPDF",
                path.name,
            )

        # Last-resort PyMuPDF — always returns something readable.
        # If Docling did produce a doc that was just thin, prefer that
        # over PyMuPDF so we don't lose Docling's structure entirely.
        return doc if doc is not None else self._extract_pdf(path)

    def viewer_descriptor(self, storage_key: str, content_type: str) -> dict[str, str]:
        return {"adapter": "local", "storage_key": storage_key, "content_type": content_type}

    def render_pdf_pages_as_images(
        self,
        path: Path,
        max_pages: int = 4,
        start_page: int = 0,
    ) -> list[dict[str, str]]:
        try:
            import fitz

            doc = fitz.open(path)
            images: list[dict[str, str]] = []
            for index in range(start_page, min(start_page + max_pages, doc.page_count)):
                page = doc.load_page(index)
                # Architectural sheets rendered at 1.4× easily exceed
                # Anthropic's 5 MB image cap. Adaptive downscale keeps
                # the payload under the limit instead of failing silently.
                png_bytes, _ = _render_page_within_budget(page, initial_zoom=1.4)
                images.append(
                    {
                        "page_number": str(index + 1),
                        "media_type": "image/png",
                        "data": base64.b64encode(png_bytes).decode("ascii"),
                    }
                )
            return images
        except Exception:
            return []

    def _extract_pdf_with_vision(self, path: Path, max_pages: int) -> ExtractedDocument:
        """Vision-routed PDF extraction with auto-escalation.

        For each page:
          1. Render as PNG.
          2. Run a quick PyMuPDF read for that page to use as the
             quality-scoring baseline + last-resort fallback.
          3. Send to the vision extractor, which calls Haiku first and
             escalates to Sonnet when quality is below the configured
             threshold (conservative default 0.8). Falls back to the
             PyMuPDF baseline if both LLM tiers produce low-quality
             output, so no page ever produces empty chunks.

        Per-page routing decisions land in ``metadata["extractor_log"]``
        for the KB UI to surface.
        """
        from app.services.vision_extractor import build_vision_extractor

        try:
            import fitz
        except Exception:
            logger.warning("PyMuPDF unavailable; vision extractor cannot render pages")
            return self._extract_pdf(path)

        extractor = build_vision_extractor()
        if not extractor.is_enabled:
            logger.info("Vision extractor disabled (no API key); using PyMuPDF path")
            return self._extract_pdf(path)

        try:
            doc = fitz.open(path)
        except Exception:
            logger.exception("Failed to open PDF for vision extraction: %s", path.name)
            return self._extract_pdf(path)

        if doc.page_count > max_pages:
            logger.info(
                "PDF %s has %d pages > vision cap %d; using Docling path",
                path.name, doc.page_count, max_pages,
            )
            return self._extract_pdf_long_form(path)

        # Quick baseline read so we have per-page text for scoring +
        # PyMuPDF fallback. This is fast — no LLM cost.
        baseline_doc = self._extract_pdf_with_pymupdf(path)
        baseline_pages = {p.page_number: p.text for p in baseline_doc.pages}

        # Render every page upfront on the main thread (fitz isn't safely
        # shareable across threads). Pages where rendering fails get an
        # immediate placeholder result so the parallel block below only
        # has well-formed inputs to deal with.
        from app.core.config import settings as _settings
        page_inputs: list[tuple[int, dict[str, str] | None, str]] = []
        for index in range(doc.page_count):
            page_number = index + 1
            baseline_text = baseline_pages.get(page_number, "")
            try:
                page = doc.load_page(index)
                # Adaptive downscale to fit Anthropic's 5 MB image cap.
                # Architectural sheets at 1.6× routinely exceed 10 MB,
                # which used to fail the request silently.
                png_bytes, _ = _render_page_within_budget(
                    page, initial_zoom=1.6
                )
                image = {
                    "media_type": "image/png",
                    "data": base64.b64encode(png_bytes).decode("ascii"),
                }
                page_inputs.append((page_number, image, baseline_text))
            except Exception:
                logger.exception(
                    "Failed to render page %d for vision; using baseline",
                    page_number,
                )
                page_inputs.append((page_number, None, baseline_text))

        # Parallelize the per-page vision calls. Each call is HTTP-bound
        # (Anthropic vision endpoint) so a thread pool gives near-linear
        # speedup until rate limits kick in. Default to 4 in-flight calls
        # per document — reasonable starting point that respects
        # Anthropic's per-minute request budget for Haiku without
        # serializing.
        page_workers = max(1, _settings.vision_extractor_page_concurrency)
        page_results: dict[int, dict[str, Any]] = {}

        def _process_page(
            page_number: int,
            image: dict[str, str] | None,
            baseline_text: str,
        ) -> tuple[int, dict[str, Any]]:
            if image is None:
                return page_number, {
                    "text": baseline_text,
                    "model": "pymupdf-fallback",
                    "score": 0.0,
                    "escalated": True,
                    "reasons": ["render_failed"],
                }
            result = extractor.extract_page(image, baseline_text=baseline_text)
            return page_number, {
                "text": result.text,
                "model": result.model,
                "score": result.score,
                "escalated": result.escalated,
                "reasons": result.reasons,
            }

        with ThreadPoolExecutor(max_workers=page_workers) as pool:
            futures = [
                pool.submit(_process_page, pn, img, base)
                for pn, img, base in page_inputs
            ]
            for fut in as_completed(futures):
                pn, payload = fut.result()
                page_results[pn] = payload

        # Reassemble in page order so chunks downstream stay coherent.
        pages: list[ExtractedPage] = []
        extractor_log: list[dict[str, Any]] = []
        model_counts: dict[str, int] = {}
        escalation_count = 0
        fallback_count = 0
        for index in range(doc.page_count):
            page_number = index + 1
            payload = page_results[page_number]
            pages.append(
                ExtractedPage(page_number=page_number, text=payload["text"])
            )
            extractor_log.append({
                "page": page_number,
                "model": payload["model"],
                "score": round(payload["score"], 3),
                "escalated": payload["escalated"],
                "reasons": payload["reasons"],
            })
            model_counts[payload["model"]] = (
                model_counts.get(payload["model"], 0) + 1
            )
            if payload["escalated"]:
                escalation_count += 1
                if "fell_back_to_pymupdf" in payload["reasons"]:
                    fallback_count += 1

        return ExtractedDocument(
            page_count=len(pages),
            pages=pages,
            metadata={
                "extractor": "vision-routed",
                "extractor_log": extractor_log,
                "extractor_model_counts": model_counts,
                "extractor_escalation_count": escalation_count,
                "extractor_fallback_count": fallback_count,
            },
        )

    def _extract_pdf(self, path: Path) -> ExtractedDocument:
        """Extract a PDF preserving table structure.

        Code documents (IBC Table 504.3, ASCE 7 Table 15.5.3, IECC
        envelope tables, etc.) carry critical compliance values inside
        rows and columns. Plain ``page.extract_text()`` flattens those
        into a stream like "Steel storage racks 15.5.3.1 4 2 3% NL NL"
        — readable for nobody, BM25-noisy, and hostile to LLM synthesis.

        We prefer PyMuPDF + ``find_tables()`` so each detected table is
        rendered as Markdown (with column headers preserved) and the
        prose around it is left intact. Pypdf is the fallback for cases
        where PyMuPDF can't open the file.
        """

        pymupdf_doc = self._extract_pdf_with_pymupdf(path)
        if pymupdf_doc.full_text.strip():
            return pymupdf_doc

        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            pages = [
                ExtractedPage(page_number=index + 1, text=(page.extract_text() or ""))
                for index, page in enumerate(reader.pages)
            ]
            return ExtractedDocument(
                page_count=len(pages),
                pages=pages,
                metadata={"extractor": "pypdf"},
            )
        except Exception as exc:
            return ExtractedDocument(
                page_count=1,
                pages=[ExtractedPage(page_number=1, text=f"PDF text unavailable for {path.name}: {exc}")],
                metadata={"extractor": "fallback", "warning": str(exc)},
            )

    def _extract_pdf_with_pymupdf(self, path: Path) -> ExtractedDocument:
        try:
            import fitz

            doc = fitz.open(path)
            pages = [
                ExtractedPage(
                    page_number=index + 1,
                    text=self._page_text_with_tables(doc.load_page(index)),
                )
                for index in range(doc.page_count)
            ]
            return ExtractedDocument(
                page_count=len(pages),
                pages=pages,
                metadata={"extractor": "pymupdf+tables"},
            )
        except Exception as exc:
            return ExtractedDocument(
                page_count=1,
                pages=[],
                metadata={"extractor": "pymupdf-fallback", "warning": str(exc)},
            )

    def _page_text_with_tables(self, page) -> str:
        """Extract page text with detected tables rendered as Markdown.

        For each table PyMuPDF finds we substitute the table's region in
        the page text with a Markdown rendition. This keeps the column
        headers + row alignment that downstream chunkers, retrievers,
        and the LLM synthesizer all need to make sense of "NL", "S",
        "Sec.", and the rest of the code-table shorthand.
        """

        text = page.get_text("text") or ""
        try:
            finder = page.find_tables()
            tables = list(finder.tables)
        except Exception:
            return text
        if not tables:
            return text

        rendered: list[str] = []
        for table in tables:
            try:
                md = self._table_to_markdown(table)
            except Exception:
                continue
            if not md:
                continue

            # Try to swap the original table text out of the prose so the
            # markdown version isn't redundant. ``page.get_text`` over the
            # table's bbox gives us the same flattened text that's already
            # somewhere in ``text``.
            original = ""
            try:
                original = page.get_text("text", clip=table.bbox) or ""
            except Exception:
                pass
            stripped = original.strip()
            if stripped and stripped in text:
                text = text.replace(stripped, md, 1)
            else:
                rendered.append(md)

        if rendered:
            text = text.rstrip() + "\n\n" + "\n\n".join(rendered)
        return text

    def _table_to_markdown(self, table) -> str:
        """Render a PyMuPDF table as a Markdown table (header + rows).

        We don't trust the library's ``to_markdown`` — it sometimes emits
        empty header rows or breaks on merged cells. Building it manually
        from ``extract()`` keeps the output predictable and lets us guard
        empty rows.
        """

        try:
            rows = table.extract() or []
        except Exception:
            return ""

        cleaned_rows: list[list[str]] = []
        for row in rows:
            cells = [
                (str(cell) if cell is not None else "").strip().replace("\n", " ")
                for cell in row
            ]
            if any(cell for cell in cells):
                cleaned_rows.append(cells)

        if not cleaned_rows:
            return ""

        # First non-empty row becomes the header.
        header = cleaned_rows[0]
        width = max(len(row) for row in cleaned_rows)
        # Pad header out to the widest row so the alignment line matches.
        if len(header) < width:
            header = header + [""] * (width - len(header))

        lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(["---"] * width) + " |",
        ]
        for row in cleaned_rows[1:]:
            padded = row + [""] * (width - len(row)) if len(row) < width else row[:width]
            lines.append("| " + " | ".join(padded) + " |")
        return "\n".join(lines)

    def _extract_text(self, path: Path) -> ExtractedDocument:
        raw = path.read_bytes()
        text = raw.decode("utf-8", errors="ignore")
        text = re.sub(r"\s+", " ", text).strip()
        return ExtractedDocument(
            page_count=1,
            pages=[ExtractedPage(page_number=1, text=text[:200_000])],
            metadata={"extractor": "plain-text"},
        )


def get_document_service() -> DocumentService:
    return DocumentService()
