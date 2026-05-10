"""Reviewer-vs-AI talkback service.

When a reviewer pushes back on a finding ("this doesn't apply
because §1020.1 Exception 2 is met for small offices"), we don't
just dismiss the finding — we have the AI respond with structured
reasoning. The conversation persists as a thread so:

  1. The reviewer can see the AI's defense (or concession) inline
     under the finding rather than overriding it without dialogue.
  2. The AI's response can be backed up by citations.
  3. Org-level rollups can mine the threads later for patterns —
     "we keep dismissing this clause for small Group B offices,
     should we add an org-level exception rule?"

This module is the LLM half. The endpoint half lives in
`api/findings.py` (added separately).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.models import (
    IssueChallenge,
    IssueEvidence,
    IssueSeverity,
    IssueStatus,
    ReviewIssue,
)
from app.services.llm import LLMProvider, get_llm_provider

logger = logging.getLogger(__name__)


# Allowed AI actions returned by the challenger. Anything outside
# this set is normalised back to "clarify" — failing closed beats
# silently dropping the response.
_VALID_ACTIONS = ("concede", "counter", "clarify")


@dataclass(frozen=True)
class ChallengeResponse:
    """One AI response in a challenge thread."""

    action: str  # "concede" | "counter" | "clarify"
    content: str
    citations: list[dict[str, Any]]


class FindingChallenger:
    """LLM-backed challenge responder.

    Stateless except for the LLM provider — every call rebuilds the
    full thread context from the DB so the model sees the entire
    back-and-forth, not just the latest message. That's what makes
    multi-turn challenges (reviewer pushes back on the AI's
    counter-argument) work cleanly.
    """

    def __init__(self, llm: LLMProvider | None = None) -> None:
        self.llm = llm or get_llm_provider()

    def respond(
        self,
        db: Session,
        issue: ReviewIssue,
        prior_thread: list[IssueChallenge],
        new_message: str,
    ) -> ChallengeResponse:
        """Generate the AI's response to a reviewer's challenge.

        Always returns a response — even on LLM failure we return
        a "clarify" with a friendly fallback message so the UI can
        render something rather than dangling on an error.
        """
        if not new_message.strip():
            return ChallengeResponse(
                action="clarify",
                content="(Reviewer left the challenge message empty.)",
                citations=[],
            )
        if not self.llm.is_enabled:
            return ChallengeResponse(
                action="clarify",
                content=(
                    "The AI provider isn't configured, so I can't respond "
                    "to challenges right now. Please dismiss the finding "
                    "manually if you believe it doesn't apply."
                ),
                citations=[],
            )

        evidence = self._evidence_for_issue(db, issue)
        regulation_block = "\n\n".join(
            f"[reg-{i + 1}] {ev.source_title} "
            f"(§{ev.section_number}, p.{ev.page_number}):\n{ev.snippet}"
            for i, ev in enumerate(evidence["regulation"])
        ) or "(no regulation citations on file)"
        design_block = "\n\n".join(
            f"[design-{i + 1}] {ev.source_title}"
            + (f" p.{ev.page_number}" if ev.page_number else "")
            + f":\n{ev.snippet or '(no snippet)'}"
            for i, ev in enumerate(evidence["design"])
        ) or "(no design evidence on file)"
        thread_block = (
            "\n".join(
                f"[{msg.role}]: {msg.content}"
                for msg in prior_thread
            )
            or "(this is the first message in the thread)"
        )

        system = (
            "You are the AI compliance reviewer responding to a CHALLENGE on "
            "one of your findings. The reviewer just pushed back. Your job "
            "is to respond honestly and structured — NOT to defend the "
            "finding at all costs.\n\n"
            "Pick one of three actions:\n\n"
            "  - 'concede' — the reviewer is right. State plainly that the "
            "    finding should be dismissed and explain WHY (e.g. 'You're "
            "    correct, §1020.1 Exception 2 applies for small offices'). "
            "    Use this when the reviewer points out a missed exception, "
            "    wrong code edition, or factual error in the original "
            "    finding. Don't be stingy with concessions — preserving "
            "    reviewer trust matters more than defending past output.\n\n"
            "  - 'counter' — the finding stands. Defend it with a specific "
            "    citation back to the regulation snippets or design evidence "
            "    provided. Don't paraphrase or invent — quote the relevant "
            "    text. If you can't ground your counter in the supplied "
            "    evidence, prefer 'clarify' over 'counter'.\n\n"
            "  - 'clarify' — you need more information from the reviewer to "
            "    respond properly (e.g. 'which exception are you referring "
            "    to?', 'can you point me to the sheet that shows compliance?'). "
            "    Ask one specific question.\n\n"
            "RULES:\n"
            "  1. Use ONLY the regulation snippets and design evidence "
            "     provided. Never cite a clause that isn't in the supplied "
            "     evidence block.\n"
            "  2. Keep content under 6 sentences. Reviewers want a precise "
            "     answer, not an essay.\n"
            "  3. Return strict JSON only. No commentary outside the JSON."
        )

        user = (
            f"FINDING UNDER CHALLENGE:\n"
            f"  Title: {issue.title}\n"
            f"  Discipline: {issue.discipline}\n"
            f"  Severity: {issue.severity.value}\n"
            f"  Applies because: {issue.applies_because}\n"
            f"  Requirement summary: {issue.requirement_summary}\n"
            f"  Gap analysis: {issue.gap_analysis}\n"
            f"  Recommendation: {issue.recommendation}\n\n"
            f"REGULATION SNIPPETS CITED ON THIS FINDING:\n{regulation_block}\n\n"
            f"DESIGN/CONTEXT EVIDENCE ON THIS FINDING:\n{design_block}\n\n"
            f"PRIOR THREAD (oldest first):\n{thread_block}\n\n"
            f"REVIEWER'S NEW CHALLENGE:\n{new_message.strip()}\n\n"
            "Return JSON exactly:\n"
            "{\n"
            '  "action": "concede" | "counter" | "clarify",\n'
            '  "content": "<≤6 sentences, conversational, citation-grounded>",\n'
            '  "citations": [\n'
            '    {"ref": "reg-1", "quote": "<exact phrase from the regulation snippet>"}\n'
            "  ]\n"
            "}"
        )

        try:
            payload = self.llm.complete_json(
                system=system, user=user, temperature=0.1
            )
        except Exception:
            logger.exception(
                "Challenger LLM call failed for issue %s", issue.issue_code
            )
            return ChallengeResponse(
                action="clarify",
                content=(
                    "I ran into an error generating a response. Please try "
                    "again, or dismiss the finding manually if you're "
                    "confident it doesn't apply."
                ),
                citations=[],
            )

        action = str(payload.get("action") or "").strip().lower()
        if action not in _VALID_ACTIONS:
            action = "clarify"
        content = str(payload.get("content") or "").strip()[:4000]
        citations_raw = payload.get("citations") or []
        citations: list[dict[str, Any]] = []
        if isinstance(citations_raw, list):
            for entry in citations_raw[:6]:
                if not isinstance(entry, dict):
                    continue
                ref = str(entry.get("ref") or "").strip()
                quote = str(entry.get("quote") or "").strip()
                if not ref or not quote:
                    continue
                citations.append({"ref": ref[:50], "quote": quote[:1000]})

        if not content:
            content = (
                "I couldn't produce a response with grounded citations. "
                "Could you rephrase the challenge or provide a specific "
                "code reference?"
            )
            action = "clarify"

        return ChallengeResponse(action=action, content=content, citations=citations)

    @staticmethod
    def _evidence_for_issue(
        db: Session, issue: ReviewIssue
    ) -> dict[str, list[IssueEvidence]]:
        """Group the finding's evidence rows by type so the prompt
        can present them with [reg-N] / [design-N] tags the AI can
        cite back to in its `citations` array."""
        from sqlalchemy import select

        rows = list(
            db.scalars(
                select(IssueEvidence).where(IssueEvidence.issue_id == issue.id)
            )
        )
        regulation = [r for r in rows if r.evidence_type == "regulation"]
        design = [
            r
            for r in rows
            if r.evidence_type in ("design", "design_visual")
        ]
        return {"regulation": regulation, "design": design}


# ---------------------------------------------------------------------------
# Side-effect: applying a 'concede' verdict to the finding
# ---------------------------------------------------------------------------


def apply_concede_to_issue(issue: ReviewIssue, ai_content: str) -> None:
    """When the AI concedes a challenge, we don't auto-dismiss
    immediately — that's an action the reviewer should confirm. But
    we DO demote the finding so it can't accidentally be accepted
    while the concede is sitting there:

      - status → needs_more_info (reviewer must explicitly resolve)
      - confidence capped at 0.4
      - reasoning_summary updated with the concession trail.

    The UI surfaces a 'Dismiss based on AI's concession' button so
    the reviewer's final action is one click.
    """
    issue.status = IssueStatus.needs_more_info
    issue.severity = IssueSeverity.advisory
    issue.confidence = min(issue.confidence, 0.4)
    issue.reasoning_summary = (
        (issue.reasoning_summary or "").rstrip()
        + " Reviewer challenged this finding; the AI conceded after review: "
        + ai_content[:500]
    )[:2500]
