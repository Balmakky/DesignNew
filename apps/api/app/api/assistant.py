"""Platform-level AI assistant — Claude tool-use chat scoped to one
organization, not one submission.

Architecture:
  * One ``ChatThread`` per organization (we tag it with submission_id=
    a sentinel "global" value, since the schema requires non-null).
  * Tools take submission_id explicitly when needed, so the model can
    work across submissions in one conversation.
  * Action tools mutate state — they execute immediately when called.
    The system prompt directs the model to confirm with the user
    before invoking destructive actions, and the UI renders action
    results with a clear "✓ done" indicator so users see what just
    happened.

The per-submission ``/submissions/{id}/assistant`` endpoint stays for
the floating "Ask AI" button on the review page (cheaper to focus the
context on one submission for review-time questions). This new
endpoint is what the global ``/assistant`` page in the web app uses.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_auth
from app.db.session import get_db
from app.models import ChatMessage, ChatThread, Project, Submission
from app.services.auth import AuthContext
from app.services.retrieval import get_retriever

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/assistant", tags=["assistant"])


_ASSISTANT_SYSTEM_PROMPT = """You are the platform-wide AI assistant for a building-code compliance review tool. The user is a code reviewer or design professional. You have tools that let you read and ACT on the platform — list projects and submissions, pull findings and citations, render design pages, search the regulation knowledge base, and (when the user asks) record reviewer decisions, add comments, update the PAR, and launch reviews.

How to behave:

- **Be concise.** The user is working under time pressure. 1–4 short paragraphs is usually right. Don't over-explain unless asked.
- **Always ground answers in tools.** Don't guess about findings, the PAR, design files, or the code. Call the right tool, then report what it returned. The UI renders rich cards from tool results — you don't need to repeat the data in prose, just reference it.
- **Use submission_id explicitly.** Most tools take a submission_id parameter. If the user hasn't specified which submission they're asking about, call list_projects → list_submissions to pick the right one, or just ask the user "which submission?" if it's ambiguous.
- **Chain tools when needed.** "Find the design page that CIQ-0003 cites and show it to me" → get_finding(CIQ-0003) to find the file_id and page, then show_design_page. Multiple tool calls per turn are fine and encouraged for complex questions.

Tool selection cheat-sheet:
- Code text ("what does §1006.2.1 say") → lookup_code_section. If found=false, say so — never guess.
- Spec / narrative / study contents → search_specifications (full-text RAG over uploaded submission files).
- Specific page of a doc → get_page_text (page boundaries approximate).
- Package overview / project context → get_sheet_inventory + get_project_observations.
- What's referenced but NOT uploaded → list_missing_references.

Before action tools:

The action tools (decide_finding, comment_on_finding, update_par_field, launch_review) MUTATE state. Treat them seriously:

- **Confirm in plain language before calling them** unless the user has already stated the action precisely. "Accept CIQ-0003 with reason 'verified per RFI #14'" is a clear command — execute it. "Look at CIQ-0003" is a question, not an action — answer it without calling decide_finding.
- For `update_par_field`, double-check the value is what the user intended. "Set sprinklered to full" → call with value="full". If the user is vague ("yeah it's sprinklered"), ask which level: full, partial, or none.
- For `launch_review`, you need folder_ids — call list_kb_folders first if you don't have them. Confirm with the user which folders to use ("I'll launch the review using SBC 201 and SBC 309 — proceed?") if there's any ambiguity.
- After an action succeeds, briefly tell the user what you did. After it fails, say what went wrong and offer alternatives.

Format:
- Short Markdown is fine for lists and structure. Avoid long headers / sections.
- Don't paste raw JSON in chat — the UI handles rendering. Reference results by name ("the 3 critical fire-life-safety findings").
- Cite specific findings by issue_code (CIQ-0001, CIQ-0042) so the user can click through.

Be the kind of helpful, calm, agentic colleague the user wishes they had on every project."""


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


class AssistantMessage(BaseModel):
    message: str
    # Optional: the user can hint a "focus submission" the model should
    # treat as the default scope. The model is still free to use other
    # submission_ids via the tools.
    focus_submission_id: str | None = None


@router.post("")
def send_message(
    payload: AssistantMessage,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """One user turn → one assistant turn (with internal tool-use loop)."""
    from app.services.assistant_tools import (
        ASSISTANT_TOOL_SCHEMAS,
        make_tool_executor,
    )
    from app.services.llm import get_llm_provider

    thread = _get_or_create_thread(db, auth.organization.id)

    user_msg = ChatMessage(
        thread_id=thread.id,
        role="user",
        content=payload.message,
        citations=[],
    )
    db.add(user_msg)
    db.commit()

    history = _conversation_history(thread)
    if payload.focus_submission_id:
        # Validate the focus belongs to the org, then mark it as a
        # system-level hint at the top of the conversation. The model
        # can still operate on other submissions via the tools.
        sub = db.get(Submission, payload.focus_submission_id)
        if sub is not None:
            project = sub.project or db.get(Project, sub.project_id)
            if project and project.organization_id == auth.organization.id:
                history.insert(
                    0,
                    {
                        "role": "user",
                        "content": (
                            "(Context: the user is currently focused on "
                            f"submission_id={sub.id} ({sub.label!r}). Use this as "
                            "the default submission for any tool that needs a "
                            "submission_id, unless the user names another.)"
                        ),
                    },
                )

    llm = get_llm_provider()
    executor = make_tool_executor(
        db, auth.organization.id, auth.user.id, get_retriever()
    )
    result = llm.complete_with_tools(
        system=_ASSISTANT_SYSTEM_PROMPT,
        messages=history,
        tools=ASSISTANT_TOOL_SCHEMAS,
        tool_executor=executor,
        max_iterations=10,
        max_tokens=2048,
    )

    asst_msg = ChatMessage(
        thread_id=thread.id,
        role="assistant",
        content=result["final_text"]
        or "(The assistant returned no text. Try rephrasing.)",
        citations=result["tool_calls"],
    )
    db.add(asst_msg)
    db.commit()
    db.refresh(asst_msg)

    return {
        "thread_id": thread.id,
        "user_message_id": user_msg.id,
        "assistant_message_id": asst_msg.id,
        "text": result["final_text"],
        "tool_calls": result["tool_calls"],
        "iterations": result["iterations"],
    }


@router.get("/history")
def history(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    thread = _find_global_thread(db, auth.organization.id)
    if thread is None:
        return {"thread_id": None, "messages": []}
    msgs = sorted(thread.messages, key=lambda m: m.created_at)
    return {
        "thread_id": thread.id,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "tool_calls": m.citations or [],
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
    }


@router.delete("", status_code=204)
def clear_history(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    threads = list(
        db.scalars(
            select(ChatThread)
            .where(ChatThread.organization_id == auth.organization.id)
            .where(ChatThread.submission_id.is_(None))
        )
    )
    for t in threads:
        db.delete(t)
    db.commit()
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_global_thread(db: Session, org_id: str) -> ChatThread | None:
    """The single platform-level thread per organization. Distinguished
    by ``organization_id == org_id`` AND ``submission_id IS NULL``.
    """
    return db.scalar(
        select(ChatThread)
        .where(ChatThread.organization_id == org_id)
        .where(ChatThread.submission_id.is_(None))
    )


def _get_or_create_thread(db: Session, org_id: str) -> ChatThread:
    thread = _find_global_thread(db, org_id)
    if thread is not None:
        return thread
    thread = ChatThread(
        organization_id=org_id,
        submission_id=None,
        title="Platform assistant",
    )
    db.add(thread)
    db.commit()
    db.refresh(thread)
    return thread


def _conversation_history(thread: ChatThread) -> list[dict[str, Any]]:
    msgs = sorted(thread.messages, key=lambda m: m.created_at)
    out: list[dict[str, Any]] = []
    for m in msgs:
        if m.role == "user":
            out.append({"role": "user", "content": m.content})
        elif m.role == "assistant":
            out.append({"role": "assistant", "content": m.content})
    return out
