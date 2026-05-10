"""Tools the synthesis LLM can call to ground its findings in real
evidence — verbatim code text, structured schedule rows, deterministic
calculations.

The pattern: each tool is a deterministic Python function that the
model invokes via Anthropic's tool-use protocol. When a tool is
available, the model uses it because that's easier than fabricating —
which is exactly the property we want for compliance review. Hallucinated
section numbers don't survive when the model can call
``lookup_code_section("SBC 801", "1005.3.1")`` and either get the
verbatim clause or get ``section_not_found``.

This file owns:
  * Tool schemas (JSON-schema for Anthropic)
  * The executor implementations
  * ``MultiToolExecutor`` — wraps multiple tools so the synthesis
    loop can hand a single executor object to ``complete_with_tools``
    and have it route by tool name.

Pattern for adding a new tool:
  1. Define a ``*_TOOL_SCHEMA`` dict (name, description, input_schema)
  2. Implement the executor — a callable that returns the tool result
  3. Register both in ``MultiToolExecutor.__init__``
  4. The synthesis prompt should mention the tool's existence so the
     model knows to use it (Anthropic's tool-use docs explain why this
     matters even though tools are auto-discoverable).
"""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KbChunk, KbDocument, KbDocumentVersion, KbRequirement

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# lookup_code_section — fetches verbatim clause text from the KB
# ---------------------------------------------------------------------------


LOOKUP_CODE_SECTION_TOOL_SCHEMA: dict[str, Any] = {
    "name": "lookup_code_section",
    "description": (
        "Fetch the VERBATIM text of a specific code section from the "
        "Knowledge Hub by its section number. Use this whenever you "
        "want to cite a specific section (e.g. SBC 801 §1005.3.1) — "
        "calling this tool returns the actual clause text from the KB "
        "instead of you trying to recall it from memory. If the "
        "section doesn't exist in the supplied code body, the tool "
        "returns 'section_not_found' so you know not to cite it.\n\n"
        "ALWAYS prefer this tool over reciting section content from "
        "training data. The KB contains the EXACT edition the project "
        "is permitted under; your training data may not match.\n\n"
        "Examples:\n"
        '  lookup_code_section(code="SBC 801", section="1005.3.1")\n'
        '  lookup_code_section(code="SBC 201", section="508.4")\n'
        '  lookup_code_section(code="SBC 301", section="2.4.5")\n'
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": (
                    "Code body identifier as it appears in the source "
                    "document title — e.g. 'SBC 801', 'SBC 201', "
                    "'SBC 301', 'NFPA 13'. Partial matches are "
                    "accepted ('SBC 801' matches 'SBC 801 The Saudi "
                    "Fire Protection Code')."
                ),
            },
            "section": {
                "type": "string",
                "description": (
                    "Section number as it appears in the code "
                    "(e.g. '1005.3.1', '508.4', '2.4.5'). Don't "
                    "include the § symbol or 'Section' prefix."
                ),
            },
        },
        "required": ["code", "section"],
    },
}


@dataclass
class LookupCodeSectionExecutor:
    """Executor for the ``lookup_code_section`` tool.

    Queries kb_chunks (and kb_requirements as fallback) for chunks
    whose source document matches the requested code body and whose
    metadata.section_number matches the requested section number.

    Thread safety: synthesis runs in a ThreadPoolExecutor (Phase B
    in ``ReviewEngine.run``). SQLAlchemy ``Session`` instances aren't
    thread-safe, so this executor takes a ``session_factory``
    (``SessionLocal``) and opens a fresh session per tool invocation.
    For tests / single-threaded callers, you can pass ``db=`` directly
    and skip the factory.
    """

    # Either pass a session factory (preferred for parallel synthesis)
    # OR pass a ready-made session (handy for tests).
    session_factory: Callable[[], Session] | None = None
    db: Session | None = None
    folder_ids: list[str] | None = None
    # Audit log of every lookup invoked for the current finding.
    # Populated as side effect of __call__ so the engine can persist
    # tool-call provenance alongside the finding.
    lookups: list[dict[str, Any]] = field(default_factory=list)

    @contextmanager
    def _session(self) -> Iterator[Session]:
        """Yield a Session — either the long-lived one passed at
        construction, or a fresh one from the factory that we close
        after the lookup."""
        if self.db is not None:
            yield self.db
            return
        if self.session_factory is None:
            raise RuntimeError(
                "LookupCodeSectionExecutor needs either `db` or "
                "`session_factory` to be supplied."
            )
        session = self.session_factory()
        try:
            yield session
        finally:
            session.close()

    def __call__(self, name: str, tool_input: dict[str, Any]) -> Any:
        if name != "lookup_code_section":
            return f"Unknown tool: {name}"
        return self._handle(tool_input)

    def _handle(self, tool_input: dict[str, Any]) -> Any:
        code = str(tool_input.get("code") or "").strip()
        section = str(tool_input.get("section") or "").strip()
        if not code or not section:
            return "Both 'code' and 'section' are required."

        # Normalize: strip any leading § / 'Section'
        section_clean = re.sub(r"^(?:§|section\s+)", "", section, flags=re.IGNORECASE).strip()

        with self._session() as db:
            result = self._lookup(db, code, section_clean)
        self.lookups.append({
            "code": code,
            "section": section_clean,
            "found": result.get("found", False),
            "source_title": result.get("source_title", ""),
            "page": result.get("page"),
        })
        return result

    def _lookup(self, db: Session, code: str, section: str) -> dict[str, Any]:
        """Return the verbatim clause text, or section_not_found marker."""
        # Strategy: find KbDocuments whose title matches `code` (case-
        # insensitive substring), then find chunks whose
        # metadata.section_number == section. Prefer requirements over
        # raw chunks because requirements are the cleaned-up extracted
        # form. Fall back to chunks if no requirement matches.

        # Step 1: find matching documents
        doc_q = select(KbDocument).where(
            KbDocument.title.ilike(f"%{code}%")
        )
        if self.folder_ids:
            doc_q = doc_q.where(KbDocument.folder_id.in_(self.folder_ids))
        documents = list(db.scalars(doc_q))

        if not documents:
            return {
                "found": False,
                "reason": (
                    f"No code body matching '{code}' is loaded in the "
                    "Knowledge Hub for this review's scope. Don't cite "
                    f"this section — reframe the finding without §{section}."
                ),
            }

        doc_ids = [d.id for d in documents]

        # Step 2: find the latest version per document
        version_q = select(KbDocumentVersion).where(
            KbDocumentVersion.document_id.in_(doc_ids)
        ).order_by(KbDocumentVersion.created_at.desc())
        versions = list(db.scalars(version_q))
        if not versions:
            return {
                "found": False,
                "reason": (
                    f"Code body '{code}' has no ingested versions yet."
                ),
            }
        # Use most recent version per document
        latest_per_doc: dict[str, KbDocumentVersion] = {}
        for v in versions:
            latest_per_doc.setdefault(v.document_id, v)
        version_ids = [v.id for v in latest_per_doc.values()]

        # Step 3: try kb_chunks with exact section match
        chunk = self._find_chunk_by_section(db, version_ids, section)
        if chunk is not None:
            doc = next(
                (d for d in documents if any(
                    v.document_id == d.id and v.id == chunk.document_version_id
                    for v in latest_per_doc.values()
                )),
                documents[0],
            )
            return {
                "found": True,
                "code": code,
                "section": section,
                "source_title": doc.title,
                "page": chunk.page_number,
                "section_number": chunk.section_number,
                "section_title": chunk.section_title,
                "text": (chunk.text or "")[:3000],
                "discipline_tags": (
                    (chunk.metadata_json or {}).get("discipline_tags") or []
                ),
            }

        # Step 4: try kb_requirements as fallback (sometimes section
        # numbers live there but not on chunks)
        req = self._find_requirement_by_section(db, version_ids, section)
        if req is not None:
            doc = next(
                (d for d in documents if any(
                    v.document_id == d.id and v.id == req.document_version_id
                    for v in latest_per_doc.values()
                )),
                documents[0],
            )
            return {
                "found": True,
                "code": code,
                "section": section,
                "source_title": doc.title,
                "section_number": (req.applicability or {}).get("section_number") or section,
                "section_title": req.summary,
                "text": (req.normative_text or "")[:3000],
                "via": "kb_requirement",
            }

        # Step 5: nothing matched. Suggest similar sections so the
        # model can self-correct.
        nearby = self._nearby_sections(db, version_ids, section, limit=5)
        return {
            "found": False,
            "reason": (
                f"Section §{section} is not in {code} as ingested in "
                "the Knowledge Hub. Don't cite this section."
            ),
            "nearby_sections": nearby,
        }

    def _find_chunk_by_section(
        self, db: Session, version_ids: list[str], section: str
    ) -> KbChunk | None:
        """Exact-match section_number lookup against kb_chunks."""
        if not version_ids:
            return None
        q = (
            select(KbChunk)
            .where(KbChunk.document_version_id.in_(version_ids))
            .where(KbChunk.section_number == section)
            .order_by(KbChunk.chunk_index.asc())
            .limit(1)
        )
        return db.scalar(q)

    def _find_requirement_by_section(
        self, db: Session, version_ids: list[str], section: str
    ) -> KbRequirement | None:
        """Look up a kb_requirement whose applicability blob carries
        the requested section number."""
        if not version_ids:
            return None
        # We don't have a direct section_number column on kb_requirements,
        # so do a JSON-path filter via SQLAlchemy. SQLite + Postgres
        # both support ->>; use a portable approach via raw filter.
        from sqlalchemy import cast, String
        try:
            q = (
                select(KbRequirement)
                .where(KbRequirement.document_version_id.in_(version_ids))
                .where(
                    cast(KbRequirement.applicability, String).contains(
                        f'"section_number": "{section}"'
                    )
                )
                .limit(1)
            )
            return db.scalar(q)
        except Exception:
            return None

    def _nearby_sections(
        self, db: Session, version_ids: list[str], section: str, limit: int = 5
    ) -> list[str]:
        """Find sections that share the same parent number — helpful
        for self-correction when the model cited a non-existent
        sub-section but the parent exists.

        E.g. if model cited §1005.3.1 but only §1005.3 exists, we
        return {'1005.3', '1005.3.2', '1005.4'} so the model can
        re-target.
        """
        if not version_ids:
            return []
        # Strip last segment to get parent prefix
        parts = section.split(".")
        if len(parts) <= 1:
            prefix = section
        else:
            prefix = ".".join(parts[:-1])

        q = (
            select(KbChunk.section_number)
            .where(KbChunk.document_version_id.in_(version_ids))
            .where(KbChunk.section_number.like(f"{prefix}%"))
            .where(KbChunk.section_number.is_not(None))
            .distinct()
            .limit(limit * 4)
        )
        sections = [s for s in self.db.scalars(q) if s and s != section]
        # Sort numerically when possible
        try:
            sections.sort(key=lambda s: tuple(int(p) for p in s.split(".") if p.isdigit()))
        except Exception:
            sections.sort()
        return sections[:limit]


# ---------------------------------------------------------------------------
# MultiToolExecutor — bundle several tool executors behind one __call__
# ---------------------------------------------------------------------------


@dataclass
class MultiToolExecutor:
    """Routes a tool-use call to the right sub-executor by name.

    Used by the synthesizer to hand ``complete_with_tools`` a single
    callable that knows how to handle every tool we've registered.
    """

    handlers: dict[str, Callable[[str, dict[str, Any]], Any]] = field(default_factory=dict)

    def register(
        self,
        name: str,
        handler: Callable[[str, dict[str, Any]], Any],
    ) -> None:
        """Register a sub-executor under one tool name. The sub-executor
        takes (name, input) like the protocol expects."""
        self.handlers[name] = handler

    def register_executor(self, executor: Any, *tool_names: str) -> None:
        """Convenience: register one executor for multiple tool names
        (the executor's __call__ already handles the routing)."""
        for name in tool_names:
            self.handlers[name] = executor

    def __call__(self, name: str, tool_input: dict[str, Any]) -> Any:
        handler = self.handlers.get(name)
        if handler is None:
            return f"Unknown tool: {name}"
        return handler(name, tool_input)
