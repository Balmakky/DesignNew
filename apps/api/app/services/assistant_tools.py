"""Tools the platform-level AI assistant can call.

The assistant is not bound to a single submission. Tools take an
explicit ``submission_id`` argument when they need one, so the LLM can
work across submissions in one conversation. Cross-platform tools
(list_projects, list_submissions, search_kb) work without any
submission context.

Action tools (decide_finding, comment_on_finding, update_par_field,
launch_review) actually mutate state. The system prompt instructs the
model to confirm with the user in plain language before invoking
them, but the tools themselves execute immediately when called — the
"confirmation" is the user's permission expressed in natural language
in the prior turn.

Each tool result carries a ``ui_kind`` so the frontend renders the
right rich-content card inline.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    ApplicabilityRecord,
    FindingComment,
    FindingDecision,
    FindingDecisionKind,
    KbFolder,
    ProcessingStatus,
    ProcessingTask,
    Project,
    ReviewIssue,
    ReviewRun,
    Submission,
    SubmissionFile,
    SubmissionStatus,
)
from app.services.retrieval import HybridRetriever, RetrievalQuery

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tool schema — what Claude sees
# ---------------------------------------------------------------------------

ASSISTANT_TOOL_SCHEMAS: list[dict[str, Any]] = [
    # ──────────────────────────────────────────────────────────────────────
    # CROSS-PLATFORM READS
    # ──────────────────────────────────────────────────────────────────────
    {
        "name": "list_projects",
        "description": (
            "List the user's projects in the platform. Use to orient yourself when "
            "the user mentions a project by name, or as the first call to find a "
            "submission to focus on. Returns up to 50 most recently updated projects."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_submissions",
        "description": (
            "List submissions across the platform. Optionally filter to one project. "
            "Each submission represents a design package under review. Use this when "
            "the user asks 'what submissions do I have' or to find a specific one to "
            "act on. Returns up to 30."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Optional project id filter.",
                },
                "status": {
                    "type": "string",
                    "enum": [
                        "received", "preprocessing", "questions_ready", "in_review",
                        "revisions_requested", "approved", "closed",
                    ],
                    "description": "Optional submission status filter.",
                },
            },
        },
    },
    {
        "name": "list_kb_folders",
        "description": (
            "List the knowledge-base folders (code packs) available for retrieval. "
            "Use this to find the right folder ids before launching a review or "
            "scoping a search."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },

    # ──────────────────────────────────────────────────────────────────────
    # SUBMISSION-SCOPED READS
    # ──────────────────────────────────────────────────────────────────────
    {
        "name": "list_findings",
        "description": (
            "List findings on a submission with optional filters. Returns up to 25 "
            "results ordered by severity. Pass severity (critical/high/medium/low/"
            "advisory), discipline, or decision (open/accepted/dismissed/needs_more_info)."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {
                "submission_id": {"type": "string"},
                "severity": {
                    "type": "string",
                    "enum": ["critical", "high", "medium", "low", "advisory"],
                },
                "discipline": {"type": "string"},
                "decision": {
                    "type": "string",
                    "enum": [
                        "open", "accepted", "dismissed", "needs_more_info", "reopened",
                    ],
                },
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "get_finding",
        "description": (
            "Full detail of a finding on a submission by its issue_code (e.g. "
            "CIQ-0003). Returns requirement, gap, recommendation, applicability "
            "snapshot, and all evidence."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "issue_code"],
            "properties": {
                "submission_id": {"type": "string"},
                "issue_code": {"type": "string"},
            },
        },
    },
    {
        "name": "findings_summary",
        "description": (
            "Aggregate counts of findings on a submission grouped by severity, "
            "discipline, and decision. Frontend renders this as a chart."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {"submission_id": {"type": "string"}},
        },
    },
    {
        "name": "find_findings_by_section",
        "description": (
            "Find all findings on a submission whose evidence cites a specific "
            "regulation section number (e.g. '1023.7' or '15.5.3.1'). Use when "
            "the user asks 'what findings cite §X' or wants to cross-reference."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "section_number"],
            "properties": {
                "submission_id": {"type": "string"},
                "section_number": {"type": "string"},
            },
        },
    },
    {
        "name": "find_findings_for_design_page",
        "description": (
            "Find all findings on a submission whose evidence references a specific "
            "page of an uploaded design file. Reverse lookup: given a design page, "
            "what does the AI flag about it?"
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "file_id", "page_number"],
            "properties": {
                "submission_id": {"type": "string"},
                "file_id": {"type": "string"},
                "page_number": {"type": "integer", "minimum": 1},
            },
        },
    },
    {
        "name": "get_par_summary",
        "description": (
            "Project Applicability Record for a submission — occupancy, construction "
            "type, sprinkler, dimensions, hazmat, plus conditional facts."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {"submission_id": {"type": "string"}},
        },
    },
    {
        "name": "list_design_files",
        "description": (
            "Design and context files uploaded to a submission. Returns id, "
            "filename, role (design/context), and page count for each."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {"submission_id": {"type": "string"}},
        },
    },
    {
        "name": "show_design_page",
        "description": (
            "Render a specific page of an uploaded design file inline in chat. Pass "
            "submission_id, file_id (from list_design_files), and 1-indexed page_number."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "file_id", "page_number"],
            "properties": {
                "submission_id": {"type": "string"},
                "file_id": {"type": "string"},
                "page_number": {"type": "integer", "minimum": 1},
            },
        },
    },
    {
        "name": "search_kb",
        "description": (
            "Search the regulation knowledge base for passages relevant to a query. "
            "Optionally restrict to specific KB folders; otherwise searches across "
            "all the org's folders. Returns up to 10 hits with section + page + snippet."
        ),
        "input_schema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "folder_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional KB folder id filter.",
                },
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "list_review_runs",
        "description": (
            "Review-run history for a submission. Each run is one execution of the "
            "AI compliance pipeline. Returns status, started/completed timestamps, "
            "finding counts, and any error message."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {"submission_id": {"type": "string"}},
        },
    },

    # ──────────────────────────────────────────────────────────────────────
    # ACTION TOOLS (write side — confirm with the user before invoking)
    # ──────────────────────────────────────────────────────────────────────
    {
        "name": "decide_finding",
        "description": (
            "**ACTION** — record a reviewer decision on a finding. Use only AFTER "
            "the user has explicitly told you which finding to act on and what "
            "decision to make. The decision is logged with the timestamp and the "
            "optional reason; the finding's status changes accordingly."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "issue_code", "decision"],
            "properties": {
                "submission_id": {"type": "string"},
                "issue_code": {"type": "string"},
                "decision": {
                    "type": "string",
                    "enum": ["accepted", "dismissed", "needs_more_info", "reopened"],
                },
                "reason": {
                    "type": "string",
                    "description": "Optional reason for the audit trail.",
                },
            },
        },
    },
    {
        "name": "comment_on_finding",
        "description": (
            "**ACTION** — add a comment to a finding. Comments are visible in the "
            "reviewer workspace and persist as audit history. Use this to capture "
            "context the user shares ('per RFI #14 the door swing was changed')."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "issue_code", "comment"],
            "properties": {
                "submission_id": {"type": "string"},
                "issue_code": {"type": "string"},
                "comment": {"type": "string"},
            },
        },
    },
    {
        "name": "update_par_field",
        "description": (
            "**ACTION** — update one field of the Project Applicability Record. "
            "Use when the user says e.g. 'set the building height to 80 ft' or "
            "'mark this as fully sprinklered'. Confirm the exact value with the "
            "user first if there's any ambiguity."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "field", "value"],
            "properties": {
                "submission_id": {"type": "string"},
                "field": {
                    "type": "string",
                    "description": (
                        "PAR field id. Core fields: occupancy, construction_type, "
                        "sprinklered, height_ft, stories, area_sqft, "
                        "fire_separation_ft, hazardous_materials, "
                        "mixed_occupancy_method, notes."
                    ),
                },
                "value": {
                    "description": "New value. Type matches the field (string, number, or boolean).",
                },
            },
        },
    },
    {
        "name": "launch_review",
        "description": (
            "**ACTION** — kick off an AI compliance review on a submission. Uses "
            "the specified KB folders as the regulation scope. Returns the review "
            "run id; the run executes in the background and the user can watch "
            "progress on the review page."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "folder_ids"],
            "properties": {
                "submission_id": {"type": "string"},
                "folder_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "KB folder ids to use as the regulation scope.",
                },
            },
        },
    },
    # ──────────────────────────────────────────────────────────────────────
    # PHASE-1 BLIND-SPOT TOOLS — full-text RAG over uploaded specs, project
    # observations, verbatim KB clause lookup, page text, sheet inventory,
    # missing-reference detection. These let the agent answer questions
    # about the actual submission contents, not just the registered
    # findings list.
    # ──────────────────────────────────────────────────────────────────────
    {
        "name": "search_specifications",
        "description": (
            "Search the FULL TEXT of every uploaded submission file (specs, "
            "narratives, calc reports, drawings) for a query. Returns the "
            "top hits with file title, role, sheet number, and a snippet "
            "of where the query matched. Use this when the user asks about "
            "what's in the uploaded documents — e.g. 'what does the "
            "security spec say about UPS sizing?', 'find the catwalk "
            "removal study', 'which spec mentions §1006'."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "query"],
            "properties": {
                "submission_id": {"type": "string"},
                "query": {
                    "type": "string",
                    "description": (
                        "Natural-language query. Hybrid lexical + vector "
                        "retrieval — concept terms work, exact phrases "
                        "also work."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Max hits to return (default 5).",
                    "default": 5,
                },
                "role_filter": {
                    "type": "string",
                    "description": (
                        "Optional: restrict to files whose role matches. "
                        "One of 'design', 'context', 'regulation'. Omit to "
                        "search every file."
                    ),
                },
            },
        },
    },
    {
        "name": "get_project_observations",
        "description": (
            "Return the structured project-understanding map produced by "
            "the document-level reading pass. Includes project_facts (e.g. "
            "stories, occupancy, structural concept), notable_design_"
            "choices, cross_references to other docs, and identified_risks. "
            "Use this when the user asks 'what does the package say about "
            "X', 'summarize the project', 'what's notable about this "
            "design'. Returns empty {} when no review has run yet."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {
                "submission_id": {"type": "string"},
            },
        },
    },
    {
        "name": "lookup_code_section",
        "description": (
            "Fetch the verbatim text of a specific code section from the "
            "Knowledge Hub (e.g. SBC 801 §1006.2.1). Use when the user "
            "asks 'what does §X.Y say', 'show me the actual clause for "
            "egress capacity'. Returns the clause text, source document, "
            "page, and section title. Returns ``found: false`` when the "
            "section isn't in the loaded KB — DO NOT make up the text."
        ),
        "input_schema": {
            "type": "object",
            "required": ["code", "section"],
            "properties": {
                "code": {
                    "type": "string",
                    "description": (
                        "Code body name as it would appear in a doc title "
                        "— e.g. 'SBC 801', 'SBC 201', 'NFPA 13'."
                    ),
                },
                "section": {
                    "type": "string",
                    "description": (
                        "Section number — e.g. '1006.2.1' or '§1006.2.1'. "
                        "Leading § / 'Section' is stripped automatically."
                    ),
                },
            },
        },
    },
    {
        "name": "get_page_text",
        "description": (
            "Return the extracted text of a specific page in an uploaded "
            "submission file. Useful when the user asks 'what's on page N "
            "of the structural study'. Page boundaries are approximate "
            "(no per-page table) — for precise full-text search use "
            "search_specifications."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id", "file_id", "page"],
            "properties": {
                "submission_id": {"type": "string"},
                "file_id": {"type": "string"},
                "page": {
                    "type": "integer",
                    "description": "1-indexed page number.",
                },
            },
        },
    },
    {
        "name": "get_sheet_inventory",
        "description": (
            "Return the per-page sheet inventory for a submission — the "
            "vision-classified discipline, role (cover sheet, life-safety "
            "plan, fire strategy, narrative, etc.) and a one-line summary "
            "for every page in the design package. Use when the user asks "
            "'what's in this package', 'is there a fire strategy', "
            "'which page is the egress plan'."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {
                "submission_id": {"type": "string"},
                "discipline_filter": {
                    "type": "string",
                    "description": (
                        "Optional: 'fire-life-safety', 'structural', "
                        "'mechanical', etc. Returns only pages matching."
                    ),
                },
            },
        },
    },
    {
        "name": "list_missing_references",
        "description": (
            "List documents the package REFERENCES (via cross_references "
            "captured by project_observer) but doesn't actually contain. "
            "E.g. 'Fire Strategy Part Plan 110131 is referenced in the "
            "structural study but not uploaded'. Use when the user asks "
            "'what's missing', 'which referenced docs aren't here'."
        ),
        "input_schema": {
            "type": "object",
            "required": ["submission_id"],
            "properties": {
                "submission_id": {"type": "string"},
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Executor — bound to one organization, dispatches to per-tool functions
# ---------------------------------------------------------------------------


def make_tool_executor(
    db: Session,
    organization_id: str,
    user_id: str,
    retriever: HybridRetriever,
):
    """Bind (db, organization_id, user_id, retriever) into a callable Claude
    can invoke. Org/user are baked into the closure so the LLM can never
    pass an alternate org_id and read or mutate someone else's data —
    every tool implementation pulls the scope from this closure, not
    from tool inputs.
    """

    def execute(name: str, args: dict[str, Any]) -> dict[str, Any]:
        # Cross-platform reads
        if name == "list_projects":
            return _list_projects(db, organization_id)
        if name == "list_submissions":
            return _list_submissions(db, organization_id, args)
        if name == "list_kb_folders":
            return _list_kb_folders(db, organization_id)
        if name == "search_kb":
            return _search_kb(db, organization_id, retriever, args)
        # Submission-scoped reads
        if name == "list_findings":
            return _list_findings(db, organization_id, args)
        if name == "get_finding":
            return _get_finding(db, organization_id, args)
        if name == "findings_summary":
            return _findings_summary(db, organization_id, args)
        if name == "find_findings_by_section":
            return _find_findings_by_section(db, organization_id, args)
        if name == "find_findings_for_design_page":
            return _find_findings_for_design_page(db, organization_id, args)
        if name == "get_par_summary":
            return _par_summary(db, organization_id, args)
        if name == "list_design_files":
            return _list_design_files(db, organization_id, args)
        if name == "show_design_page":
            return _show_design_page(db, organization_id, args)
        if name == "list_review_runs":
            return _list_review_runs(db, organization_id, args)
        # Phase-1 blind-spot tools — full-text RAG, observations, KB
        # section lookup, page text, sheet inventory, missing references.
        if name == "search_specifications":
            return _search_specifications(
                db, organization_id, retriever, args
            )
        if name == "get_project_observations":
            return _get_project_observations(db, organization_id, args)
        if name == "lookup_code_section":
            return _lookup_code_section(db, organization_id, args)
        if name == "get_page_text":
            return _get_page_text(db, organization_id, args)
        if name == "get_sheet_inventory":
            return _get_sheet_inventory(db, organization_id, args)
        if name == "list_missing_references":
            return _list_missing_references(db, organization_id, args)
        # Actions
        if name == "decide_finding":
            return _decide_finding(db, organization_id, user_id, args)
        if name == "comment_on_finding":
            return _comment_on_finding(db, organization_id, user_id, args)
        if name == "update_par_field":
            return _update_par_field(db, organization_id, args)
        if name == "launch_review":
            return _launch_review(db, organization_id, user_id, args)
        return {"error": f"unknown tool: {name}"}

    return execute


# ---------------------------------------------------------------------------
# Cross-platform read implementations
# ---------------------------------------------------------------------------


def _list_projects(db: Session, organization_id: str) -> dict[str, Any]:
    rows = list(
        db.scalars(
            select(Project)
            .where(Project.organization_id == organization_id)
            .where(Project.is_archived.is_(False))
            .order_by(Project.updated_at.desc())
            .limit(50)
        )
    )
    return {
        "ui_kind": "project_list",
        "count": len(rows),
        "projects": [
            {
                "id": p.id,
                "name": p.name,
                "project_number": p.project_number,
                "phase": getattr(p.phase, "value", str(p.phase)),
                "owner_name": p.owner_name,
                "address": p.address,
            }
            for p in rows
        ],
    }


def _list_submissions(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = args.get("project_id")
    status = args.get("status")
    stmt = (
        select(Submission)
        .join(Project, Submission.project_id == Project.id)
        .where(Project.organization_id == organization_id)
        .order_by(Submission.created_at.desc())
        .limit(30)
    )
    if project_id:
        stmt = stmt.where(Submission.project_id == project_id)
    if status:
        stmt = stmt.where(Submission.status == status)
    rows = list(db.scalars(stmt))
    return {
        "ui_kind": "submission_list",
        "count": len(rows),
        "submissions": [
            {
                "id": s.id,
                "label": s.label,
                "project_id": s.project_id,
                "project_name": s.project.name if s.project else None,
                "status": getattr(s.status, "value", str(s.status)),
                "received_at": s.received_at.isoformat() if s.received_at else None,
            }
            for s in rows
        ],
    }


def _list_kb_folders(db: Session, organization_id: str) -> dict[str, Any]:
    rows = list(
        db.scalars(
            select(KbFolder)
            .where(KbFolder.organization_id == organization_id)
            .where(KbFolder.parent_folder_id.is_(None))
            .order_by(KbFolder.name.asc())
        )
    )
    return {
        "ui_kind": "kb_folder_list",
        "count": len(rows),
        "folders": [
            {
                "id": f.id,
                "name": f.name,
                "code_family": f.code_family,
                "version": f.version,
                "description": f.description,
            }
            for f in rows
        ],
    }


def _search_kb(
    db: Session,
    organization_id: str,
    retriever: HybridRetriever,
    args: dict[str, Any],
) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"error": "query is required"}
    limit = max(1, min(10, int(args.get("limit") or 5)))
    folder_ids = args.get("folder_ids") or None
    if folder_ids:
        # Validate folders belong to the org
        owned = set(
            db.scalars(
                select(KbFolder.id)
                .where(KbFolder.organization_id == organization_id)
                .where(KbFolder.id.in_(folder_ids))
            )
        )
        folder_ids = [fid for fid in folder_ids if fid in owned]
        if not folder_ids:
            return {"error": "none of the supplied folder_ids are owned by this org"}

    hits = retriever.search_kb(
        db,
        RetrievalQuery(query=query, folder_ids=folder_ids, limit=limit),
    )
    return {
        "ui_kind": "kb_results",
        "query": query,
        "count": len(hits),
        "results": [
            {
                "source_type": h.source_type,
                "source_id": h.source_id,
                "title": h.title,
                "score": round(float(h.score or 0), 3),
                "snippet": (h.snippet or "")[:600],
                "section_number": (h.metadata or {}).get("section_number"),
                "page_number": (h.metadata or {}).get("page_number"),
                "folder_name": (h.metadata or {}).get("folder_name"),
                "document_id": (h.metadata or {}).get("document_id"),
            }
            for h in hits
        ],
    }


# ---------------------------------------------------------------------------
# Submission-scoped helpers
# ---------------------------------------------------------------------------


def _scoped_submission(
    db: Session, organization_id: str, submission_id: str
) -> Submission | None:
    """Return the submission only if it belongs to the org. Otherwise
    None — tools collapse to a clean error message instead of leaking
    the existence of cross-org records.
    """
    sub = db.get(Submission, submission_id)
    if sub is None:
        return None
    project = sub.project or db.get(Project, sub.project_id)
    if project is None or project.organization_id != organization_id:
        return None
    return sub


def _list_findings(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    severity = args.get("severity")
    discipline = args.get("discipline")
    decision = args.get("decision")
    limit = max(1, min(25, int(args.get("limit") or 10)))

    stmt = select(ReviewIssue).where(ReviewIssue.submission_id == sub.id)
    if severity:
        stmt = stmt.where(ReviewIssue.severity == severity)
    if discipline:
        stmt = stmt.where(ReviewIssue.discipline == discipline)
    if decision:
        stmt = stmt.where(ReviewIssue.decision == decision)

    rows = list(db.scalars(stmt))
    severity_order = {
        "critical": 0, "high": 1, "medium": 2, "low": 3, "advisory": 4,
    }
    rows.sort(
        key=lambda r: (
            severity_order.get(getattr(r.severity, "value", str(r.severity)), 5),
            -float(r.confidence or 0),
        )
    )
    rows = rows[:limit]
    return {
        "ui_kind": "finding_list",
        "submission_id": sub.id,
        "submission_label": sub.label,
        "count": len(rows),
        "filters": {"severity": severity, "discipline": discipline, "decision": decision},
        "findings": [_finding_brief(r) for r in rows],
    }


def _get_finding(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    issue_code = str(args.get("issue_code") or "").strip()
    if not issue_code:
        return {"error": "issue_code is required"}
    issue = db.scalar(
        select(ReviewIssue)
        .where(ReviewIssue.submission_id == sub.id)
        .where(ReviewIssue.issue_code == issue_code)
        .options(selectinload(ReviewIssue.evidence))
    )
    if issue is None:
        return {"error": f"finding {issue_code!r} not found on submission {sub.label}"}
    evidence = [
        {
            "id": e.id,
            "type": e.evidence_type,
            "source_id": e.source_id,
            "source_title": e.source_title,
            "section_number": e.section_number,
            "page_number": e.page_number,
            "snippet": (e.snippet or "")[:1200],
        }
        for e in (issue.evidence or [])
    ]
    return {
        "ui_kind": "finding_detail",
        "submission_id": sub.id,
        "issue": {
            **_finding_brief(issue),
            "applies_because": issue.applies_because,
            "requirement_summary": issue.requirement_summary,
            "gap_analysis": issue.gap_analysis,
            "recommendation": issue.recommendation,
            "reasoning_summary": issue.reasoning_summary,
            "applicability_snapshot": issue.applicability_snapshot or {},
            "verifier_passed": issue.verifier_passed,
            "clause_quote": issue.clause_quote,
            "evidence": evidence,
        },
    }


def _findings_summary(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    rows = list(
        db.scalars(select(ReviewIssue).where(ReviewIssue.submission_id == sub.id))
    )
    return {
        "ui_kind": "findings_chart",
        "submission_id": sub.id,
        "submission_label": sub.label,
        "total": len(rows),
        "by_severity": dict(Counter(getattr(r.severity, "value", str(r.severity)) for r in rows)),
        "by_discipline": dict(Counter(r.discipline for r in rows)),
        "by_decision": dict(Counter(r.decision for r in rows)),
    }


def _find_findings_by_section(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    section = str(args.get("section_number") or "").strip()
    if not section:
        return {"error": "section_number is required"}
    issues = list(
        db.scalars(
            select(ReviewIssue)
            .where(ReviewIssue.submission_id == sub.id)
            .options(selectinload(ReviewIssue.evidence))
        )
    )
    matched = [
        i for i in issues
        if any(
            (e.section_number or "").strip() == section
            for e in (i.evidence or [])
        )
    ]
    return {
        "ui_kind": "finding_list",
        "submission_id": sub.id,
        "section_number": section,
        "count": len(matched),
        "findings": [_finding_brief(i) for i in matched[:25]],
    }


def _find_findings_for_design_page(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    file_id = str(args.get("file_id") or "")
    page = int(args.get("page_number") or 0)
    issues = list(
        db.scalars(
            select(ReviewIssue)
            .where(ReviewIssue.submission_id == sub.id)
            .options(selectinload(ReviewIssue.evidence))
        )
    )
    matched = [
        i for i in issues
        if any(
            e.evidence_type == "design"
            and e.source_id == file_id
            and (e.page_number or 0) == page
            for e in (i.evidence or [])
        )
    ]
    return {
        "ui_kind": "finding_list",
        "submission_id": sub.id,
        "file_id": file_id,
        "page_number": page,
        "count": len(matched),
        "findings": [_finding_brief(i) for i in matched[:25]],
    }


def _par_summary(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    par = db.scalar(
        select(ApplicabilityRecord).where(
            ApplicabilityRecord.submission_id == sub.id
        )
    )
    if par is None:
        return {"ui_kind": "par_summary", "submission_id": sub.id, "exists": False}
    return {
        "ui_kind": "par_summary",
        "submission_id": sub.id,
        "submission_label": sub.label,
        "exists": True,
        "occupancy": par.occupancy,
        "mixed_occupancy_method": getattr(
            par.mixed_occupancy_method, "value", str(par.mixed_occupancy_method)
        ),
        "construction_type": par.construction_type,
        "sprinklered": getattr(par.sprinklered, "value", str(par.sprinklered)),
        "height_ft": par.height_ft,
        "stories": par.stories,
        "area_sqft": par.area_sqft,
        "fire_separation_ft": par.fire_separation_ft,
        "hazardous_materials": par.hazardous_materials,
        "additional_facts": par.additional_facts or {},
        "completeness_score": par.completeness_score,
        "status": getattr(par.status, "value", str(par.status)),
        "notes": par.notes,
    }


def _list_design_files(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    files = list(
        db.scalars(
            select(SubmissionFile).where(SubmissionFile.submission_id == sub.id)
        )
    )
    return {
        "ui_kind": "design_files",
        "submission_id": sub.id,
        "count": len(files),
        "files": [
            {
                "id": f.id,
                "filename": f.filename,
                "role": getattr(f.role, "value", str(f.role)),
                "content_type": f.content_type,
                "size_bytes": f.size_bytes,
                "page_count": f.page_count or 1,
            }
            for f in files
        ],
    }


def _show_design_page(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    file_id = str(args.get("file_id") or "").strip()
    page = max(1, int(args.get("page_number") or 1))
    f = db.get(SubmissionFile, file_id)
    if f is None or f.submission_id != sub.id:
        return {"error": "file not found on this submission"}
    return {
        "ui_kind": "design_page",
        "submission_id": sub.id,
        "file_id": f.id,
        "filename": f.filename,
        "page_number": page,
        "image_path": f"/api/submissions/{sub.id}/files/{f.id}/pages/{page}",
        "raw_path": f"/api/submissions/{sub.id}/files/{f.id}/content",
    }


def _list_review_runs(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    runs = list(
        db.scalars(
            select(ReviewRun)
            .where(ReviewRun.submission_id == sub.id)
            .order_by(ReviewRun.created_at.desc())
        )
    )
    return {
        "ui_kind": "review_run_list",
        "submission_id": sub.id,
        "count": len(runs),
        "runs": [
            {
                "id": r.id,
                "status": getattr(r.status, "value", str(r.status)),
                "stage": r.stage,
                "progress": r.progress,
                "issue_count": len(r.issues or []),
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                "error_message": r.error_message,
                "summary": r.summary,
            }
            for r in runs
        ],
    }


# ---------------------------------------------------------------------------
# ACTION TOOLS — these mutate state. Only invoked when the user has
# expressed intent in plain language ("accept CIQ-0003", "set the height
# to 80 ft"). The system prompt directs Claude to confirm ambiguous
# actions in conversation BEFORE calling these tools.
# ---------------------------------------------------------------------------


def _decide_finding(
    db: Session, organization_id: str, user_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    issue_code = str(args.get("issue_code") or "").strip()
    decision = str(args.get("decision") or "").strip()
    reason = (args.get("reason") or "").strip() or None

    if decision not in {"accepted", "dismissed", "needs_more_info", "reopened"}:
        return {"error": f"invalid decision {decision!r}"}

    issue = db.scalar(
        select(ReviewIssue)
        .where(ReviewIssue.submission_id == sub.id)
        .where(ReviewIssue.issue_code == issue_code)
    )
    if issue is None:
        return {"error": f"finding {issue_code!r} not found"}

    decision_kind = FindingDecisionKind(decision)
    record = FindingDecision(
        issue_id=issue.id,
        decision=decision_kind,
        reason=reason,
        actor_user_id=user_id,
    )
    db.add(record)
    issue.decision = decision_kind
    issue.decision_reason = reason
    issue.decision_by_id = user_id
    issue.decision_at = datetime.now(timezone.utc)
    db.commit()
    return {
        "ui_kind": "action_result",
        "action": "decide_finding",
        "ok": True,
        "summary": f"{issue_code} → {decision}" + (f" ({reason})" if reason else ""),
        "issue_code": issue_code,
        "decision": decision,
        "reason": reason,
    }


def _comment_on_finding(
    db: Session, organization_id: str, user_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    issue_code = str(args.get("issue_code") or "").strip()
    comment_text = str(args.get("comment") or "").strip()
    if not comment_text:
        return {"error": "comment text is required"}
    issue = db.scalar(
        select(ReviewIssue)
        .where(ReviewIssue.submission_id == sub.id)
        .where(ReviewIssue.issue_code == issue_code)
    )
    if issue is None:
        return {"error": f"finding {issue_code!r} not found"}
    record = FindingComment(
        issue_id=issue.id,
        author_user_id=user_id,
        body=comment_text[:3000],
    )
    db.add(record)
    db.commit()
    return {
        "ui_kind": "action_result",
        "action": "comment_on_finding",
        "ok": True,
        "summary": f"Comment added to {issue_code}",
        "issue_code": issue_code,
        "comment": comment_text,
    }


_PAR_NUMERIC_FIELDS = {"height_ft", "stories", "area_sqft", "fire_separation_ft"}
_PAR_BOOL_FIELDS = {"hazardous_materials"}
_PAR_STRING_FIELDS = {
    "occupancy",
    "construction_type",
    "sprinklered",
    "mixed_occupancy_method",
    "notes",
}


def _update_par_field(
    db: Session, organization_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    field = str(args.get("field") or "").strip()
    value = args.get("value")

    par = db.scalar(
        select(ApplicabilityRecord).where(
            ApplicabilityRecord.submission_id == sub.id
        )
    )
    if par is None:
        return {"error": "no PAR exists yet for this submission — open the PAR tab to create one"}

    # Type-coerce based on field kind
    try:
        if field in _PAR_NUMERIC_FIELDS:
            coerced: Any = None if value in ("", None) else float(value)
        elif field in _PAR_BOOL_FIELDS:
            coerced = bool(value)
        elif field in _PAR_STRING_FIELDS:
            coerced = str(value or "").strip() or None
        else:
            return {"error": f"unsupported PAR field {field!r}"}
    except (TypeError, ValueError) as exc:
        return {"error": f"value {value!r} is invalid for {field}: {exc}"}

    setattr(par, field, coerced)
    db.commit()
    db.refresh(par)
    return {
        "ui_kind": "action_result",
        "action": "update_par_field",
        "ok": True,
        "summary": f"PAR.{field} set to {coerced!r}",
        "field": field,
        "value": coerced,
    }


def _launch_review(
    db: Session, organization_id: str, user_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    sub = _scoped_submission(db, organization_id, str(args.get("submission_id") or ""))
    if sub is None:
        return {"error": "submission not found in this org"}
    folder_ids = args.get("folder_ids") or []
    if not isinstance(folder_ids, list) or not folder_ids:
        return {"error": "folder_ids is required and must be a non-empty list"}

    # Validate folders belong to org
    owned = set(
        db.scalars(
            select(KbFolder.id)
            .where(KbFolder.organization_id == organization_id)
            .where(KbFolder.id.in_(folder_ids))
        )
    )
    folder_ids = [fid for fid in folder_ids if fid in owned]
    if not folder_ids:
        return {"error": "none of the supplied folder_ids are owned by this org"}

    # Don't double-launch if a run is already in flight
    existing = db.scalar(
        select(ReviewRun)
        .where(ReviewRun.submission_id == sub.id)
        .where(ReviewRun.status.in_([ProcessingStatus.queued, ProcessingStatus.running]))
    )
    if existing is not None:
        return {
            "error": (
                f"a review is already in progress on this submission "
                f"(run_id={existing.id}, status={existing.status.value})"
            )
        }

    # Require at least one design file uploaded
    file_count = (
        db.scalar(
            select(SubmissionFile)
            .where(SubmissionFile.submission_id == sub.id)
            .limit(1)
        )
    )
    if file_count is None:
        return {"error": "upload at least one design file before launching a review"}

    run = ReviewRun(
        submission_id=sub.id,
        selected_kb_folder_ids=folder_ids,
        reviewer_id=user_id,
        status=ProcessingStatus.queued,
        stage="queued",
        progress=0,
    )
    db.add(run)
    db.flush()
    sub.status = SubmissionStatus.in_review
    db.add(
        ProcessingTask(
            organization_id=organization_id,
            task_type="review_execution",
            status=ProcessingStatus.queued,
            target_type="review_run",
            target_id=run.id,
            payload={"submission_id": sub.id},
        )
    )
    db.commit()
    db.refresh(run)
    return {
        "ui_kind": "action_result",
        "action": "launch_review",
        "ok": True,
        "summary": f"Review queued on {sub.label} (run {run.id[:8]}…)",
        "run_id": run.id,
        "submission_id": sub.id,
        "folder_ids": folder_ids,
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _finding_brief(r: ReviewIssue) -> dict[str, Any]:
    return {
        "id": r.id,
        "issue_code": r.issue_code,
        "title": r.title,
        "severity": getattr(r.severity, "value", str(r.severity)),
        "discipline": r.discipline,
        "confidence": round(float(r.confidence or 0), 2),
        "decision": r.decision,
        "verifier_passed": r.verifier_passed,
        "submission_id": r.submission_id,
    }


# ---------------------------------------------------------------------------
# Phase-1 blind-spot tool implementations
# ---------------------------------------------------------------------------


def _search_specifications(
    db: Session,
    organization_id: str,
    retriever: HybridRetriever,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Hybrid lexical + vector search over uploaded submission files.

    Wraps ``HybridRetriever.search_submission_evidence``. An optional
    ``role_filter`` post-filters results — handy when the user asks
    specifically about specs ('context' role) vs design drawings.
    """
    sub = _scoped_submission(
        db, organization_id, str(args.get("submission_id") or "")
    )
    if sub is None:
        return {"error": "submission not found in this org"}

    query = str(args.get("query") or "").strip()
    if not query:
        return {"error": "query is required"}

    limit = max(1, min(int(args.get("limit") or 5), 20))
    role_filter = (args.get("role_filter") or "").strip().lower() or None

    hits = retriever.search_submission_evidence(
        db, sub, query, limit=limit * 2 if role_filter else limit
    )
    file_index = {f.id: f for f in sub.files}

    results: list[dict[str, Any]] = []
    for h in hits:
        f = file_index.get(h.source_id)
        if f is None:
            continue
        if role_filter and getattr(f.role, "value", str(f.role)) != role_filter:
            continue
        results.append({
            "file_id": f.id,
            "filename": f.filename,
            "role": getattr(f.role, "value", str(f.role)),
            "document_role": f.document_role,
            "document_kind": f.document_kind,
            "discipline": f.discipline,
            "sheet_id": f.sheet_id,
            "page_count": f.page_count,
            "score": round(float(h.score or 0), 3),
            "snippet": h.snippet,
        })
        if len(results) >= limit:
            break

    return {
        "ui_kind": "spec_search_results",
        "submission_id": sub.id,
        "query": query,
        "role_filter": role_filter,
        "result_count": len(results),
        "results": results,
        "summary": (
            f"Found {len(results)} hits for {query!r} across "
            f"{len(sub.files)} uploaded file(s)."
            if results
            else f"No matches for {query!r} in the uploaded submission files."
        ),
    }


def _get_project_observations(
    db: Session,
    organization_id: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Surface the structured project-understanding map captured by
    project_observer during the classification phase of a review."""
    sub = _scoped_submission(
        db, organization_id, str(args.get("submission_id") or "")
    )
    if sub is None:
        return {"error": "submission not found in this org"}

    fm = sub.fact_model or {}
    obs = fm.get("project_observations")
    if not isinstance(obs, dict) or not obs.get("per_doc"):
        return {
            "ui_kind": "project_observations",
            "submission_id": sub.id,
            "available": False,
            "summary": (
                "No project observations on this submission yet. They're "
                "produced during the classification phase of a review — "
                "launch a review to populate them."
            ),
        }

    per_doc = obs.get("per_doc") or []
    return {
        "ui_kind": "project_observations",
        "submission_id": sub.id,
        "available": True,
        "model": obs.get("model"),
        "doc_count": len(per_doc),
        "project_summary": obs.get("project_summary") or "",
        "project_facts": obs.get("project_facts") or {},
        "notable_design_choices": _flatten_obs_items(
            per_doc, "notable_design_choices", limit=8,
        ),
        "cross_references": (obs.get("cross_references") or [])[:12],
        "identified_risks": _flatten_obs_items(
            per_doc, "identified_risks", limit=8,
        ),
        "summary": (
            f"{len(per_doc)} document(s) read end-to-end. "
            f"{len(obs.get('project_facts') or {})} project facts captured, "
            f"{len(obs.get('cross_references') or [])} cross-references."
        ),
    }


def _flatten_obs_items(
    per_doc: list[dict[str, Any]],
    key: str,
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """Pull the named list (notable_design_choices / identified_risks)
    out of every per-doc entry, attach the source filename, and cap at
    ``limit``."""
    out: list[dict[str, Any]] = []
    for d in per_doc:
        for item in (d.get(key) or [])[:6]:
            if not isinstance(item, dict):
                continue
            desc = str(item.get("description") or "").strip()
            if not desc:
                continue
            out.append({
                "description": desc,
                "compliance_topics": item.get("compliance_topics") or [],
                "page": item.get("page"),
                "source_filename": d.get("filename") or "",
            })
            if len(out) >= limit:
                return out
    return out


def _lookup_code_section(
    db: Session,
    organization_id: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Verbatim KB clause fetch. Wraps the synthesis-time
    LookupCodeSectionExecutor so the assistant can do the same lookup
    the synthesis agent does — but without the audit-log side effect."""
    code = str(args.get("code") or "").strip()
    section = str(args.get("section") or "").strip()
    if not code or not section:
        return {"error": "Both 'code' and 'section' are required."}

    # Restrict the KB folders to those the org owns. Without this an
    # attacker could ask for a section in another tenant's KB folder.
    folder_ids = [
        row[0]
        for row in db.execute(
            select(KbFolder.id).where(KbFolder.organization_id == organization_id)
        )
    ]

    try:
        from app.services.synthesis_tools import LookupCodeSectionExecutor

        executor = LookupCodeSectionExecutor(db=db, folder_ids=folder_ids)
        result = executor(
            "lookup_code_section",
            {"code": code, "section": section},
        )
    except Exception as exc:
        logger.exception("lookup_code_section failed")
        return {"error": f"Lookup failed: {exc}"}

    if not isinstance(result, dict):
        return {"error": "Unexpected lookup result shape", "raw": str(result)}

    return {
        "ui_kind": "code_section_lookup",
        "code": code,
        "section": section,
        **result,
    }


def _get_page_text(
    db: Session,
    organization_id: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Slice the file's full extracted_text by approximate per-page
    char ranges. We don't store per-page text in a separate table, so
    page boundaries are an estimate (full_text length / page_count
    chars per page) with overlap to absorb the imprecision. The agent
    is told this is approximate so it doesn't quote it as exact."""
    sub = _scoped_submission(
        db, organization_id, str(args.get("submission_id") or "")
    )
    if sub is None:
        return {"error": "submission not found in this org"}

    file_id = str(args.get("file_id") or "").strip()
    page = args.get("page")
    if not file_id or not isinstance(page, int):
        return {"error": "Both 'file_id' (string) and 'page' (integer) are required."}

    target = next((f for f in sub.files if f.id == file_id), None)
    if target is None:
        return {"error": f"file_id {file_id!r} not found on this submission"}

    text = (target.extracted_text or "").strip()
    if not text:
        return {
            "ui_kind": "page_text",
            "submission_id": sub.id,
            "file_id": target.id,
            "filename": target.filename,
            "page": page,
            "page_text": "",
            "approximate": True,
            "summary": (
                f"No extracted text on file {target.filename!r}. It may "
                "be a drawing-only PDF without OCR, or extraction failed."
            ),
        }

    n_pages = max(1, int(target.page_count or 1))
    if page < 1 or page > n_pages:
        return {
            "error": (
                f"page {page} out of range — {target.filename!r} has "
                f"{n_pages} page(s)."
            ),
        }

    chars_per_page = max(1, len(text) // n_pages)
    # 20% overlap on each side so a sentence near the boundary doesn't
    # get cut in half.
    overlap = chars_per_page // 5
    start = max(0, (page - 1) * chars_per_page - overlap)
    end = min(len(text), page * chars_per_page + overlap)
    sample = text[start:end].strip()
    # Cap response at 4000 chars so the LLM doesn't burn context on
    # one tool call.
    if len(sample) > 4000:
        sample = sample[:4000] + "\n\n[...truncated...]"

    return {
        "ui_kind": "page_text",
        "submission_id": sub.id,
        "file_id": target.id,
        "filename": target.filename,
        "page": page,
        "total_pages": n_pages,
        "approximate": True,
        "page_text": sample,
        "summary": (
            f"Approximate text from page {page} of {n_pages} in "
            f"{target.filename!r}. Page boundaries are estimates "
            "(no per-page table) — content may run a few sentences "
            "into adjacent pages."
        ),
    }


def _get_sheet_inventory(
    db: Session,
    organization_id: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Surface the per-page sheet-inventory map produced during
    classification. Optionally filter by discipline."""
    sub = _scoped_submission(
        db, organization_id, str(args.get("submission_id") or "")
    )
    if sub is None:
        return {"error": "submission not found in this org"}

    fm = sub.fact_model or {}
    inventory = fm.get("sheet_inventory")
    if not isinstance(inventory, dict) or not inventory.get("pages"):
        return {
            "ui_kind": "sheet_inventory",
            "submission_id": sub.id,
            "available": False,
            "summary": (
                "No sheet inventory yet — it's built during the "
                "classification phase of a review. Launch a review to "
                "populate it."
            ),
        }

    pages = inventory.get("pages") or []
    discipline_filter = (args.get("discipline_filter") or "").strip().lower() or None
    if discipline_filter:
        pages = [
            p for p in pages
            if str(p.get("discipline") or "").lower() == discipline_filter
        ]

    return {
        "ui_kind": "sheet_inventory",
        "submission_id": sub.id,
        "available": True,
        "page_count": inventory.get("page_count", len(pages)),
        "disciplines_present": inventory.get("disciplines_present") or [],
        "discipline_filter": discipline_filter,
        "pages": pages[:80],  # cap on response size
        "summary": (
            f"{len(pages)} page(s)"
            + (f" matching discipline={discipline_filter}" if discipline_filter else "")
            + f". Disciplines present: {', '.join(inventory.get('disciplines_present') or []) or 'unknown'}."
        ),
    }


def _list_missing_references(
    db: Session,
    organization_id: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Compute which cross-references in project_observations don't
    correspond to any uploaded file. Used to surface 'this study
    references Fire Strategy 110131 but it's not in the package'."""
    sub = _scoped_submission(
        db, organization_id, str(args.get("submission_id") or "")
    )
    if sub is None:
        return {"error": "submission not found in this org"}

    fm = sub.fact_model or {}
    obs = fm.get("project_observations") or {}
    refs = obs.get("cross_references") or []
    if not refs:
        return {
            "ui_kind": "missing_references",
            "submission_id": sub.id,
            "available": False,
            "summary": (
                "No cross-references captured on this submission. They're "
                "extracted during the classification phase of a review — "
                "launch a review to populate them."
            ),
        }

    # Normalise every uploaded filename + sheet code into a search corpus
    # so we can match a reference like "Fire Strategy Plan 110131"
    # against a file whose name contains "110131".
    haystack_tokens: set[str] = set()
    for f in sub.files:
        for tok in (f.filename or "").lower().split():
            haystack_tokens.add(tok.strip("(),.:;"))
        for tok in (f.filename or "").lower().split("-"):
            haystack_tokens.add(tok.strip("(),.:;"))
        if f.sheet_id:
            haystack_tokens.add(f.sheet_id.lower())
    haystack_blob = " ".join(
        (f.filename or "").lower() for f in sub.files
    )

    missing: list[dict[str, Any]] = []
    present: list[dict[str, Any]] = []
    for r in refs:
        if not isinstance(r, dict):
            continue
        ref_target = str(
            r.get("filename")
            or r.get("title")
            or r.get("document")
            or r.get("description")
            or ""
        ).strip()
        if not ref_target:
            continue
        # Pull all 4+ digit tokens out of the reference (sheet codes
        # like 110131, 600010, 000001) — those are the strongest match
        # signal. Fall back to substring on the whole haystack.
        digit_tokens = [
            t for t in ref_target.replace("-", " ").split()
            if any(c.isdigit() for c in t) and len(t) >= 4
        ]
        ref_lower = ref_target.lower()
        is_present = False
        for dt in digit_tokens:
            if dt.lower() in haystack_blob:
                is_present = True
                break
        if not is_present:
            # Fallback: any 8+-char meaningful word from the reference
            # appearing in the haystack means it's likely uploaded.
            for tok in ref_lower.split():
                if len(tok) >= 8 and tok in haystack_blob:
                    is_present = True
                    break

        target = {
            "reference": ref_target,
            "from_filename": r.get("source_filename") or r.get("from_filename"),
        }
        (present if is_present else missing).append(target)

    return {
        "ui_kind": "missing_references",
        "submission_id": sub.id,
        "available": True,
        "missing_count": len(missing),
        "present_count": len(present),
        "missing": missing[:20],
        "summary": (
            f"{len(missing)} referenced document(s) appear to be missing "
            f"from the package; {len(present)} are present."
        ),
    }
