"""RFI generator — turns Documentation Gap findings into formal RFIs.

The reviewer accepts a set of Documentation Gap findings and asks the
platform to "promote them to RFIs". This service does that:

  1. Filters the requested issue ids to (a) Documentation Gap mode
     only — verifications aren't questions, they don't become RFIs —
     and (b) findings that don't already have an RFI on this project
     (idempotent re-run safety).
  2. For each eligible finding, runs a single Sonnet pass to rewrite
     the declarative finding-prose into formal RFI question-prose
     plus a suggested-response stub the design team can either
     confirm or replace.
  3. Assigns a project-scoped sequential ``rfi_number`` per row,
     stable for the life of the project — RFI-001 today must remain
     RFI-001 next month even after a re-run.
  4. Persists each row as ``status = draft``. The reviewer drives the
     issued → responded → closed transitions from the UI; the
     generator never touches lifecycle state.

The RFI prose voice is deliberately polite + specific. Findings sound
declarative ("the drawings do not specify…"); RFIs sound interrogative
and reference clauses by name ("please confirm the fire-rating of the
corridor walls on A-201 per SBC 801 §710.5.1, or revise the drawings
to indicate same"). That tone shift matters — design teams take RFI
wording seriously and a finding rewritten verbatim reads as
accusatory.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Rfi,
    RfiStatus,
    ReviewIssue,
    ReviewRun,
    Submission,
)
from app.services.llm import get_synthesis_llm_provider

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# LLM rewrite prompt
# --------------------------------------------------------------------------
#
# The system prompt is tight on tone + structure because RFIs are a
# formal artefact. Output schema is small — subject + question +
# suggested_response — so a JSON parse failure is rare; the user
# template just packs the source finding's fields verbatim.

_SYSTEM_PROMPT = """You are a senior code reviewer drafting a Request for Information (RFI) to a design team.

You'll be given the source finding from an automated code review — the clause that applies, why it applies, the evidence the review couldn't find or couldn't verify, and a recommendation for how to close the gap.

Rewrite the finding as a polite, specific, professional RFI question to the design team. The RFI should:

1. Open with a short, declarative subject line — what the question is about.
2. State what's missing or unclear, citing the specific drawing / spec / clause.
3. Ask a clear, specific question (the design team should know exactly what to provide).
4. Offer a suggested response option that would close the RFI — one or two sentences the design team could either confirm verbatim or replace with their own answer.

Tone:
  - Polite, not accusatory. RFIs are routine — never write as if the design team did something wrong.
  - Specific, not vague. "Please confirm the fire-resistance rating of the corridor walls on A-201 per SBC 801 §710.5.1" — not "please clarify fire-rating".
  - Reference actual sheets / sections / clauses by name. The reviewer will be reading this on a printed RFI page.
  - Use design-industry English. "Provide", "confirm", "indicate on the drawings", "advise", "per".

Output JSON only — no preamble, no markdown:

{
  "subject": "<short subject, ≤ 12 words, sentence case, no ending punctuation>",
  "question": "<the full RFI body — 1 to 3 short paragraphs of polite formal English>",
  "suggested_response": "<one sentence the design team could confirm verbatim or replace>"
}"""


_USER_TEMPLATE = """Discipline: {discipline}
Clause: {clause_reference}
Drawing reference: {drawing_reference}

Why the clause applies:
{applies_because}

Requirement summary:
{requirement_summary}

Gap analysis (what's missing or unclear):
{gap_analysis}

Recommendation:
{recommendation}

Rewrite this as an RFI."""


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _next_rfi_number(db: Session, project_id: str) -> int:
    """Project-scoped sequential RFI number — durable across re-runs.

    Caller is responsible for db.flush() between successive calls
    inside the same batch so the running max sees rows pending in
    the session.
    """
    current_max = db.execute(
        select(func.max(Rfi.rfi_number)).where(Rfi.project_id == project_id)
    ).scalar()
    return (current_max or 0) + 1


def _format_clause_reference(issue: ReviewIssue) -> str | None:
    """Best-available clause reference for the RFI page.

    Prefers a section number from issue evidence (verified by the
    grounding pass). Returns None if nothing usable is attached.
    """
    for ev in issue.evidence:
        if ev.section_number:
            return ev.section_number
    return None


def _format_drawing_reference(issue: ReviewIssue) -> str | None:
    """Best-available drawing / spec reference for the RFI page.

    Picks the first submission_file evidence with a source title +
    optional page number — that's what reviewers actually cite when
    raising RFIs against design packages.
    """
    for ev in issue.evidence:
        if ev.evidence_type == "submission_file" and ev.source_title:
            if ev.page_number:
                return f"{ev.source_title} · p. {ev.page_number}"
            return ev.source_title
    return None


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------


def generate_rfis_for_issues(
    db: Session,
    submission: Submission,
    issue_ids: list[str],
    created_by_user_id: str | None = None,
) -> list[Rfi]:
    """Promote a list of finding ids into RFI rows.

    Skips:
      - findings whose verification_mode is not "documentation_gap"
        (verifications aren't questions),
      - findings that already have an RFI on this project (so the
        action is safe to retry),
      - findings outside this submission (defensive scoping).

    Returns the freshly created Rfi rows in creation order. Caller
    is responsible for db.commit().
    """
    if not issue_ids:
        return []

    llm = get_synthesis_llm_provider()
    if not llm.is_enabled:
        logger.warning(
            "RFI generation requested but LLM disabled — returning empty list"
        )
        return []

    # Scope the requested ids to this submission's findings.
    issues = list(
        db.scalars(
            select(ReviewIssue)
            .join(ReviewRun, ReviewIssue.review_run_id == ReviewRun.id)
            .where(
                ReviewIssue.id.in_(issue_ids),
                ReviewRun.submission_id == submission.id,
            )
        )
    )
    if not issues:
        return []

    # Idempotency — skip findings that already have an RFI on this
    # project (the SET NULL on issue_id means stale rows can't shadow
    # a fresh promotion, but a recent one will).
    already_promoted = set(
        db.scalars(
            select(Rfi.issue_id).where(
                Rfi.project_id == submission.project_id,
                Rfi.issue_id.in_([i.id for i in issues]),
            )
        )
    )

    eligible = [
        i
        for i in issues
        if i.verification_mode == "documentation_gap"
        and i.id not in already_promoted
    ]

    new_rfis: list[Rfi] = []
    for issue in eligible:
        try:
            rewritten = llm.complete_json(
                system=_SYSTEM_PROMPT,
                user=_USER_TEMPLATE.format(
                    discipline=issue.discipline or "general",
                    clause_reference=_format_clause_reference(issue)
                    or "(not specified)",
                    drawing_reference=_format_drawing_reference(issue)
                    or "(not specified)",
                    applies_because=issue.applies_because or "",
                    requirement_summary=issue.requirement_summary or "",
                    gap_analysis=issue.gap_analysis or "",
                    recommendation=issue.recommendation or "",
                ),
                temperature=0.2,
            )
        except Exception:
            logger.exception(
                "RFI rewrite LLM call failed for issue %s — skipping", issue.id
            )
            continue

        subject = (str(rewritten.get("subject") or "").strip())[:500]
        question = str(rewritten.get("question") or "").strip()
        suggested_response = (
            str(rewritten.get("suggested_response") or "").strip() or None
        )

        if not subject or not question:
            logger.warning(
                "RFI rewrite returned empty subject/question for issue %s — "
                "skipping rather than persisting an unusable RFI",
                issue.id,
            )
            continue

        rfi_number = _next_rfi_number(db, submission.project_id)

        severity_value: Any = issue.severity
        if hasattr(severity_value, "value"):
            severity_value = severity_value.value

        rfi = Rfi(
            project_id=submission.project_id,
            submission_id=submission.id,
            issue_id=issue.id,
            rfi_number=rfi_number,
            subject=subject,
            discipline=issue.discipline or "general",
            question=question,
            suggested_response=suggested_response,
            clause_reference=_format_clause_reference(issue),
            drawing_reference=_format_drawing_reference(issue),
            status=RfiStatus.draft,
            created_by_id=created_by_user_id,
            metadata_json={
                "source_issue_code": issue.issue_code,
                "source_severity": severity_value,
                "rewrite_model": llm.label,
            },
        )
        db.add(rfi)
        # Flush so the next call to _next_rfi_number sees this row in
        # the running max — otherwise a batch of N RFIs all get
        # rfi_number = current_max + 1 and the unique constraint blows
        # up on the second insert.
        db.flush()
        new_rfis.append(rfi)

    return new_rfis


def display_rfi_number(rfi: Rfi) -> str:
    """Format the rfi_number for UI display (zero-padded RFI-NNN)."""
    return f"RFI-{rfi.rfi_number:03d}"
