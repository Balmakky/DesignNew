"""Audit a review run's lookup_code_section telemetry + tool_lookup
evidence rows.

Use this to verify whether the agent is actually calling
lookup_code_section, whether the calls are returning found vs.
section_not_found, and which findings are grounded against KB lookups.

Usage from inside the api container::

    docker compose exec api python -m app.scripts.audit_review_trace
    docker compose exec api python -m app.scripts.audit_review_trace --review-id <uuid>
    docker compose exec api python -m app.scripts.audit_review_trace --latest 1
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import IssueEvidence, ReviewIssue, ReviewRun


def _print_review(db, run: ReviewRun) -> None:
    print("=" * 78)
    print(f"Review: {run.id}")
    print(f"Submission: {run.submission_id}")
    print(f"Status: {run.status} · stage: {run.stage}")
    print(f"Issued: {run.created_at}")
    print()

    trace = run.trace or {}
    vision = trace.get("vision") or {}
    print("--- vision + lookup telemetry (from trace) ---")
    interesting = [
        "vision_synthesis_enabled",
        "findings_total",
        "findings_with_vision",
        "pages_rendered_total",
        "review_budget_initial",
        "review_budget_remaining",
        "section_lookups_total",
        "section_lookups_found",
        "section_lookups_missing",
        "findings_with_lookups",
    ]
    for key in interesting:
        if key in vision:
            print(f"  {key:32s} = {vision[key]}")
    if not any(k in vision for k in interesting):
        print(
            "  (no vision/lookup telemetry on this run; "
            "either pre-tool-rollout or the review failed)"
        )
    print()

    issues = list(
        db.scalars(
            select(ReviewIssue)
            .where(ReviewIssue.review_run_id == run.id)
            .order_by(ReviewIssue.issue_code)
        )
    )

    print(f"--- per-finding lookup audit ({len(issues)} findings) ---")
    for issue in issues:
        lookups = list(
            db.scalars(
                select(IssueEvidence)
                .where(IssueEvidence.issue_id == issue.id)
                .where(IssueEvidence.evidence_type == "tool_lookup")
            )
        )
        viewed = list(
            db.scalars(
                select(IssueEvidence)
                .where(IssueEvidence.issue_id == issue.id)
                .where(IssueEvidence.evidence_type == "design_visual")
            )
        )
        print(
            f"  {issue.issue_code} · {issue.severity.value:8s} · "
            f"{issue.confidence:.2f} · "
            f"lookups={len(lookups)} (found={sum(1 for l in lookups if 'fetched verbatim' in (l.snippet or ''))}, "
            f"missing={sum(1 for l in lookups if 'is not present' in (l.snippet or ''))}) · "
            f"viewed_pages={len(viewed)}"
        )
        for lk in lookups:
            section = lk.section_number or "(none)"
            outcome = (
                "FOUND"
                if "fetched verbatim" in (lk.snippet or "")
                else "MISSING"
            )
            print(f"      {outcome:7s} §{section} ← {lk.source_title}")
        if not lookups:
            print("      (no lookup_code_section calls on this finding)")
        print(f"      title: {issue.title[:90]!r}")
    print()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Audit lookup_code_section telemetry on review runs."
    )
    parser.add_argument(
        "--review-id",
        help="Audit a specific review_run by UUID.",
    )
    parser.add_argument(
        "--latest",
        type=int,
        default=1,
        help="Audit the N most recent review runs (default 1).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON instead of human-readable output.",
    )
    args = parser.parse_args(argv)

    with SessionLocal() as db:
        if args.review_id:
            run = db.get(ReviewRun, args.review_id)
            if run is None:
                print(f"No review_run with id {args.review_id!r}", file=sys.stderr)
                return 1
            runs = [run]
        else:
            runs = list(
                db.scalars(
                    select(ReviewRun)
                    .order_by(ReviewRun.created_at.desc())
                    .limit(args.latest)
                )
            )
            if not runs:
                print("No review runs found.", file=sys.stderr)
                return 1

        if args.json:
            payload = []
            for run in runs:
                trace = run.trace or {}
                payload.append({
                    "review_id": run.id,
                    "submission_id": run.submission_id,
                    "status": str(run.status),
                    "vision": trace.get("vision") or {},
                })
            print(json.dumps(payload, indent=2, default=str))
        else:
            for run in runs:
                _print_review(db, run)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
