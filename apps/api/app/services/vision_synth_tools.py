"""Tools the synthesis LLM can call to inspect the actual design package.

The review engine wraps each finding-synthesis call in an agentic
tool-use loop. The model reads the regulation snippet + text-evidence
and decides per-requirement whether visual verification is needed.
For "is this Group B?" the model can answer from the code-summary
text alone. For "is the corridor at least 1100 mm wide?" the model
calls ``view_design_sheet`` to render the cited sheet and writes a
finding grounded in what's actually drawn.

This file owns:
  * ``VIEW_DESIGN_SHEET_TOOL_SCHEMA`` — the JSON-schema we hand to
    Anthropic so Claude knows how to call the tool.
  * ``ViewDesignSheetExecutor`` — the per-finding executor that
    renders a page on demand, enforces the per-finding page budget,
    records every viewed sheet for evidence persistence, and returns
    the image as a multi-modal tool_result content array.

Why a class executor (not a free function): the per-finding budget,
the viewed-sheets log, and the file-id whitelist are all ephemeral
state that lives for one synthesis call. Wrapping them in an instance
keeps the public surface tiny — ``__call__(name, input)`` — while
giving the synthesis loop a clean object to ask for results
afterwards.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.models import Submission, SubmissionFile
from app.services.document_service import DocumentService, get_document_service
from app.services.storage import get_storage

logger = logging.getLogger(__name__)


VIEW_DESIGN_SHEET_TOOL_SCHEMA: dict[str, Any] = {
    "name": "view_design_sheet",
    "description": (
        "Render a specific page of one of the submitted design files as "
        "an image so you can VISUALLY verify what is drawn. Use this "
        "whenever the requirement involves something shown on the "
        "drawings (clearances, distances, paths, dimensions, layouts, "
        "fire-resistance assemblies, accessible routes, etc.) rather "
        "than something stated in text (occupancy classification, "
        "sprinkler scope, code summary). Skip the tool when the "
        "regulation is purely classificational and the text evidence "
        "already answers the question — vision calls are budget-bounded.\n\n"
        "Pick the right sheet using the candidate_files block in the "
        "user message — each file lists its file_id and (when "
        "available) its sheet index. You can address a sheet by its "
        "sheet_number (e.g. 'A-101') OR by raw 1-indexed page_number. "
        "Sheet numbers are preferred when the index is present — they "
        "let you target an architectural floor plan, a fire-protection "
        "sheet, or a life-safety plan directly without guessing pages."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "file_id": {
                "type": "string",
                "description": (
                    "id of the submission file to view. Must be one of "
                    "the file_ids listed in the candidate_files block."
                ),
            },
            "sheet_number": {
                "type": "string",
                "description": (
                    "Sheet number from the index (e.g. 'A-101', "
                    "'FP-100', 'LS-101'). Preferred when the file has "
                    "a sheet_index. Either this OR page_number must be "
                    "provided."
                ),
            },
            "page_number": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "1-indexed page number to render. Use when no "
                    "sheet index is available or the sheet you want "
                    "isn't in the index."
                ),
            },
            "reason": {
                "type": "string",
                "description": (
                    "1 short sentence: WHY you need to see this sheet. "
                    "Becomes part of the audit trail the reviewer sees."
                ),
            },
        },
        "required": ["file_id", "reason"],
    },
}


@dataclass
class ViewedSheet:
    """One audit record for a single tool call.

    Persisted as evidence on the finding so the reviewer can see
    *exactly* which sheets the AI inspected before flagging an issue.
    """

    file_id: str
    filename: str
    page_number: int
    reason: str
    rendered: bool


@dataclass
class ViewDesignSheetExecutor:
    """Per-finding executor for the ``view_design_sheet`` tool.

    Wired into ``llm.complete_with_tools`` via the (name, input) →
    result protocol. Returns the rendered page as an image content
    block so Claude can actually see the drawing.
    """

    submission: Submission
    files_by_id: dict[str, SubmissionFile] = field(default_factory=dict)
    docs: DocumentService = field(default_factory=get_document_service)
    storage: Any = field(default_factory=get_storage)
    # Hard cap so a runaway model can't burn the per-review vision budget
    # on a single finding.
    max_pages: int = 4
    pages_used: int = 0
    viewed: list[ViewedSheet] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Build the file index once. We only consider design and context
        # files — regulation files don't belong in the design package
        # whitelist (and the submission shouldn't have any anyway).
        if not self.files_by_id:
            for f in self.submission.files:
                self.files_by_id[f.id] = f

    # ------------------------------------------------------------------
    # The (name, input) → result protocol the tool-use loop calls into.
    # ------------------------------------------------------------------
    def __call__(self, name: str, tool_input: dict[str, Any]) -> Any:
        if name != "view_design_sheet":
            return f"Unknown tool: {name}"
        return self._handle_view(tool_input)

    # ------------------------------------------------------------------
    # Implementation
    # ------------------------------------------------------------------
    def _handle_view(self, tool_input: dict[str, Any]) -> Any:
        from app.services.sheet_index_extractor import find_sheet

        file_id = str(tool_input.get("file_id") or "").strip()
        reason = str(tool_input.get("reason") or "").strip()

        # Resolve target page: sheet_number (preferred) → page_number
        # fallback. If sheet_number is given but the file has no
        # index (or the number isn't in it) we fall through to
        # page_number; if that's also missing, default to 1.
        sheet_number = str(tool_input.get("sheet_number") or "").strip()
        try:
            page_number = int(tool_input.get("page_number") or 0)
        except (TypeError, ValueError):
            page_number = 0
        resolved_via = "page_number"
        sub_file_for_lookup = self.files_by_id.get(file_id)
        if sheet_number and sub_file_for_lookup is not None:
            sheet_index = (sub_file_for_lookup.metadata_json or {}).get(
                "sheet_index"
            ) or []
            record = find_sheet(sheet_index, sheet_number)
            if record and record.get("page_in_pdf"):
                page_number = int(record["page_in_pdf"])
                resolved_via = f"sheet_number={sheet_number}"
        if page_number < 1:
            page_number = 1
        # Carry the resolution mode into the audit log so the reviewer
        # can see whether the AI navigated by sheet number or by raw
        # page index.
        reason_for_audit = (
            f"[{resolved_via}] {reason}" if resolved_via.startswith("sheet") else reason
        )

        if self.pages_used >= self.max_pages:
            self.viewed.append(
                ViewedSheet(
                    file_id=file_id,
                    filename=self.files_by_id.get(file_id, _placeholder_file()).filename,
                    page_number=page_number,
                    reason=reason_for_audit,
                    rendered=False,
                )
            )
            return (
                "Per-finding page budget exhausted "
                f"({self.max_pages} pages already viewed for this finding). "
                "Write the finding using the evidence already provided."
            )

        sub_file = self.files_by_id.get(file_id)
        if sub_file is None:
            return (
                f"file_id {file_id!r} is not in this submission's design "
                f"package. Pick from the candidate_files list."
            )

        if "pdf" not in (sub_file.content_type or "").lower():
            return (
                f"{sub_file.filename} is not a PDF — vision rendering is "
                "only supported for PDF design files. Use the text "
                "evidence provided in the user prompt instead."
            )

        if sub_file.page_count and page_number > sub_file.page_count:
            return (
                f"{sub_file.filename} only has {sub_file.page_count} "
                f"page(s); page {page_number} doesn't exist. Pick a "
                "valid page or use the text evidence."
            )

        try:
            path = self.storage.open_path(sub_file.storage_key)
        except Exception:
            logger.exception(
                "Could not resolve storage path for %s", sub_file.filename
            )
            return f"Couldn't open {sub_file.filename} from storage."

        if not isinstance(path, Path) or not path.exists():
            return f"{sub_file.filename} is not available for rendering right now."

        rendered = self.docs.render_pdf_pages_as_images(
            path,
            max_pages=1,
            start_page=max(0, page_number - 1),
        )
        if not rendered:
            return (
                f"Failed to render page {page_number} of "
                f"{sub_file.filename}. The page may be empty or the PDF "
                "may be malformed. Use the text evidence."
            )

        img = rendered[0]
        self.pages_used += 1
        self.viewed.append(
            ViewedSheet(
                file_id=file_id,
                filename=sub_file.filename,
                page_number=page_number,
                reason=reason_for_audit,
                rendered=True,
            )
        )

        # Multi-modal tool_result: a short text header (so the model
        # knows what it's looking at) followed by the image content
        # block. The wrapper in ``llm.complete_with_tools`` recognises
        # the ``_tool_content`` reserved key and threads this list
        # through to Anthropic verbatim.
        text_header = (
            f"Page {page_number} of {sub_file.filename} (sheet rendered "
            f"at standard resolution). Look for the drawn evidence "
            f"relevant to the requirement before writing the finding."
        )
        return {
            "_tool_content": [
                {"type": "text", "text": text_header},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": img["media_type"],
                        "data": img["data"],
                    },
                },
            ],
            "_log_summary": (
                f"viewed {sub_file.filename} p.{page_number} — {reason[:120]}"
            ),
        }


def _placeholder_file() -> Any:
    """Tiny helper to keep ViewedSheet construction non-crashy when an
    invalid file_id slips through. The audit record just has the id
    the model passed, which is still useful for debugging."""

    class _F:
        filename = "(unknown file)"

    return _F()


def render_candidate_files_block(submission: Submission) -> str:
    """Render the candidate_files block we hand to the model so it knows
    which files (and how many pages) are available to view, plus the
    structured sheet index for any file that has one.

    With the index present, the model picks sheets by name ("A-101
    First Floor Plan") instead of guessing pages — that's the whole
    point of the sheet_index extraction step. We cap the per-file
    listing at 60 sheets so the prompt stays bounded on huge sets;
    sheets beyond the cap are still reachable via raw page_number.
    """
    lines: list[str] = []
    for f in submission.files:
        role = getattr(f.role, "value", str(f.role))
        page_info = (
            f"{f.page_count} page(s)"
            if f.page_count is not None
            else "page count unknown"
        )
        ctype = (f.content_type or "").split("/")[-1] or "unknown"
        lines.append(
            f"  - file_id={f.id} | {f.filename} | role={role} | "
            f"{page_info} | type={ctype}"
        )
        sheet_index = (f.metadata_json or {}).get("sheet_index") or []
        if isinstance(sheet_index, list) and sheet_index:
            lines.append(
                f"      sheet_index ({len(sheet_index)} sheet"
                f"{'s' if len(sheet_index) != 1 else ''}):"
            )
            for record in sheet_index[:60]:
                sn = record.get("sheet_number") or ""
                title = record.get("title") or ""
                discipline = record.get("discipline") or ""
                page = record.get("page_in_pdf")
                page_part = f" (page {page})" if page else ""
                line = f"        · {sn}{page_part} — {title}"
                if discipline and discipline != "other":
                    line += f"  [{discipline}]"
                lines.append(line)
            if len(sheet_index) > 60:
                lines.append(
                    f"        … {len(sheet_index) - 60} more sheets not "
                    "shown (use raw page_number to reach them)"
                )
    if not lines:
        return "  (no design files available)"
    return "\n".join(lines)
