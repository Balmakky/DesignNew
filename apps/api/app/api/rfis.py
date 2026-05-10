"""RFI (Request for Information) endpoints.

Surface area:

  POST   /submissions/{id}/rfis/generate   — promote findings to RFIs
  GET    /submissions/{id}/rfis            — RFIs for one submission
  GET    /submissions/{id}/rfis.csv        — Procore-importable CSV
  GET    /projects/{id}/rfis               — durable project register
  GET    /rfis/{id}                        — single RFI
  PATCH  /rfis/{id}                        — edit + lifecycle changes
  GET    /rfis/{id}/pdf                    — single RFI PDF deliverable
  DELETE /rfis/{id}                        — remove an RFI (only allowed
                                             on draft / withdrawn rows;
                                             issued+ rows are part of
                                             the project record)

Authorization is org-scoped via project → organization. Lifecycle
state machine is enforced in ``_apply_status_change`` so the timestamps
stay consistent (issued_at, responded_at, closed_at).
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_auth
from app.db.session import get_db
from app.models import (
    Project,
    Rfi,
    RfiStatus,
    Submission,
)
from app.schemas import (
    RfiGenerateRequest,
    RfiGenerateResponse,
    RfiRead,
    RfiUpdate,
)
from app.services.auth import AuthContext
from app.services.rfi_generator import (
    display_rfi_number,
    generate_rfis_for_issues,
)


# Two routers so we can mount this file behind two different prefixes
# (/submissions/... and /projects/... and /rfis/...) — pattern matches
# the way submissions.py exposes findings_router alongside its main
# router.

router = APIRouter(tags=["rfis"])


# --------------------------------------------------------------------------
# Org-scoping helpers — same pattern as submissions.py.
# --------------------------------------------------------------------------


def _project_or_404(db: Session, project_id: str, org_id: str) -> Project:
    project = db.scalar(
        select(Project).where(
            Project.id == project_id, Project.organization_id == org_id
        )
    )
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _submission_or_404(
    db: Session, submission_id: str, auth: AuthContext
) -> Submission:
    """Org + user-private RBAC check. Mirrors submissions.py._submission_or_404
    so the same ownership rules apply to the RFI surface."""
    sub = db.scalar(
        select(Submission)
        .join(Project, Submission.project_id == Project.id)
        .where(
            Submission.id == submission_id,
            Project.organization_id == auth.organization.id,
        )
    )
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found")
    if sub.created_by_id != auth.user.id and not auth.is_owner:
        raise HTTPException(status_code=404, detail="Submission not found")
    return sub


def _rfi_or_404(db: Session, rfi_id: str, org_id: str) -> Rfi:
    rfi = db.scalar(
        select(Rfi)
        .join(Project, Rfi.project_id == Project.id)
        .where(Rfi.id == rfi_id, Project.organization_id == org_id)
    )
    if rfi is None:
        raise HTTPException(status_code=404, detail="RFI not found")
    return rfi


def _serialise(rfi: Rfi) -> RfiRead:
    """Read-model with the display number baked in — saves the
    frontend from doing format-padding on every render."""
    return RfiRead.model_validate(
        {
            **{
                k: getattr(rfi, k)
                for k in RfiRead.model_fields
                if k != "display_number"
            },
            "display_number": display_rfi_number(rfi),
        }
    )


# --------------------------------------------------------------------------
# Generate (submissions/{id}/rfis/generate)
# --------------------------------------------------------------------------


@router.post(
    "/submissions/{submission_id}/rfis/generate",
    response_model=RfiGenerateResponse,
)
def generate_rfis(
    submission_id: str,
    payload: RfiGenerateRequest,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Promote a list of finding ids into RFIs.

    Returns ``rfis`` (the freshly created rows), plus ``requested`` /
    ``created`` / ``skipped`` counts so the UI can show "Created 5 of
    7 — 2 already promoted" style feedback.
    """
    sub = _submission_or_404(db, submission_id, auth)
    requested = len(payload.issue_ids or [])

    new_rfis = generate_rfis_for_issues(
        db,
        sub,
        payload.issue_ids or [],
        created_by_user_id=auth.user.id,
    )
    db.commit()
    for rfi in new_rfis:
        db.refresh(rfi)

    return RfiGenerateResponse(
        rfis=[_serialise(r) for r in new_rfis],
        requested=requested,
        created=len(new_rfis),
        skipped=requested - len(new_rfis),
    )


# --------------------------------------------------------------------------
# List (submissions/{id}/rfis, projects/{id}/rfis)
# --------------------------------------------------------------------------


@router.get(
    "/submissions/{submission_id}/rfis",
    response_model=list[RfiRead],
)
def list_submission_rfis(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    rows = db.scalars(
        select(Rfi)
        .where(Rfi.submission_id == sub.id)
        .order_by(Rfi.rfi_number.asc())
    ).all()
    return [_serialise(r) for r in rows]


@router.get(
    "/projects/{project_id}/rfis",
    response_model=list[RfiRead],
)
def list_project_rfis(
    project_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Project-level register — every RFI ever issued on this project
    across all submissions. This is the durable view; the submission-
    level list is just the slice raised from one review."""
    _project_or_404(db, project_id, auth.organization.id)
    rows = db.scalars(
        select(Rfi)
        .where(Rfi.project_id == project_id)
        .order_by(Rfi.rfi_number.asc())
    ).all()
    return [_serialise(r) for r in rows]


# --------------------------------------------------------------------------
# Single RFI (rfis/{id})
# --------------------------------------------------------------------------


@router.get("/rfis/{rfi_id}", response_model=RfiRead)
def get_rfi(
    rfi_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return _serialise(_rfi_or_404(db, rfi_id, auth.organization.id))


# Lifecycle transitions allowed by the state machine. Anything not in
# this map is rejected with a 400 — keeps the timestamps honest.
_ALLOWED_TRANSITIONS: dict[RfiStatus, set[RfiStatus]] = {
    RfiStatus.draft: {RfiStatus.issued, RfiStatus.withdrawn},
    RfiStatus.issued: {
        RfiStatus.responded,
        RfiStatus.withdrawn,
        RfiStatus.closed,
    },
    RfiStatus.responded: {RfiStatus.closed, RfiStatus.issued},
    RfiStatus.closed: {RfiStatus.issued},  # reopen
    RfiStatus.withdrawn: set(),
}


def _apply_status_change(rfi: Rfi, new_status: RfiStatus) -> None:
    """Move an RFI through the lifecycle and stamp the relevant
    transition timestamp. Idempotent on no-op transitions; raises
    400 on illegal ones."""
    if new_status == rfi.status:
        return
    allowed = _ALLOWED_TRANSITIONS.get(rfi.status, set())
    if new_status not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot transition RFI from {rfi.status.value} to {new_status.value}",
        )
    now = datetime.utcnow()
    if new_status == RfiStatus.issued:
        rfi.issued_at = rfi.issued_at or now
    elif new_status == RfiStatus.responded:
        rfi.responded_at = rfi.responded_at or now
    elif new_status == RfiStatus.closed:
        rfi.closed_at = rfi.closed_at or now
    rfi.status = new_status


@router.patch("/rfis/{rfi_id}", response_model=RfiRead)
def update_rfi(
    rfi_id: str,
    payload: RfiUpdate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Edit RFI content (only allowed pre-issue) or move lifecycle.

    Subject / question / suggested_response / drawing / clause edits
    are blocked once the RFI has been issued — that's the contract
    with the design team. Lifecycle changes are governed by
    ``_ALLOWED_TRANSITIONS``.
    """
    rfi = _rfi_or_404(db, rfi_id, auth.organization.id)

    # Content edits — only allowed while the RFI is still a draft.
    content_dirty = any(
        v is not None
        for v in [
            payload.subject,
            payload.question,
            payload.suggested_response,
            payload.clause_reference,
            payload.drawing_reference,
        ]
    )
    if content_dirty and rfi.status != RfiStatus.draft:
        raise HTTPException(
            status_code=400,
            detail="RFI content can only be edited while the RFI is still a draft.",
        )
    if payload.subject is not None:
        rfi.subject = payload.subject.strip()[:500]
    if payload.question is not None:
        rfi.question = payload.question
    if payload.suggested_response is not None:
        rfi.suggested_response = payload.suggested_response or None
    if payload.clause_reference is not None:
        rfi.clause_reference = payload.clause_reference or None
    if payload.drawing_reference is not None:
        rfi.drawing_reference = payload.drawing_reference or None

    # Response capture — pasting in the design team's reply implicitly
    # moves the RFI to ``responded`` if it isn't already there.
    if payload.response_text is not None:
        rfi.response_text = payload.response_text or None
        if (
            payload.response_text
            and rfi.status == RfiStatus.issued
            and payload.status is None
        ):
            _apply_status_change(rfi, RfiStatus.responded)

    if payload.status is not None:
        _apply_status_change(rfi, payload.status)

    db.commit()
    db.refresh(rfi)
    return _serialise(rfi)


@router.delete("/rfis/{rfi_id}", status_code=204)
def delete_rfi(
    rfi_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Hard-delete a draft or withdrawn RFI. Issued+ RFIs can't be
    deleted — they're part of the project record. Use status =
    withdrawn instead."""
    rfi = _rfi_or_404(db, rfi_id, auth.organization.id)
    if rfi.status not in {RfiStatus.draft, RfiStatus.withdrawn}:
        raise HTTPException(
            status_code=400,
            detail="Issued RFIs cannot be deleted. Withdraw the RFI first.",
        )
    db.delete(rfi)
    db.commit()
    return Response(status_code=204)


# --------------------------------------------------------------------------
# CSV export — Procore-importable column layout. The PDF deliverable
# is rendered on the frontend via a print stylesheet + window.print(),
# matching the existing report-export pattern, so there's no server
# PDF library dependency.
# --------------------------------------------------------------------------


@router.get("/submissions/{submission_id}/rfis.csv")
def export_submission_rfis_csv(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    rows = db.scalars(
        select(Rfi)
        .where(Rfi.submission_id == sub.id)
        .order_by(Rfi.rfi_number.asc())
    ).all()
    from app.services.rfi_export import render_rfis_csv

    csv_text = render_rfis_csv(rows)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": (
                f'attachment; filename="rfis-{sub.label}.csv"'
            )
        },
    )


@router.get("/projects/{project_id}/rfis.csv")
def export_project_rfis_csv(
    project_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Whole-project register as CSV — every RFI ever issued, in
    rfi_number order. Useful when the firm imports its full RFI log
    into Procore at the end of a phase."""
    project = _project_or_404(db, project_id, auth.organization.id)
    rows = db.scalars(
        select(Rfi)
        .where(Rfi.project_id == project.id)
        .order_by(Rfi.rfi_number.asc())
    ).all()
    from app.services.rfi_export import render_rfis_csv

    csv_text = render_rfis_csv(rows)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": (
                f'attachment; filename="rfis-{project.name}.csv"'
            )
        },
    )
