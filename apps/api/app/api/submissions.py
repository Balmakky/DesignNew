"""Submission + PAR + Finding triage + review API.

After migration 0006, a Submission is the sole owner of its review
payload — files, preprocessing facts, KB scope, review runs,
annotations, chat threads, and findings all hang off it. This router
is the single entry point the V2 UI calls; the legacy /sessions/*
surface has been removed.
"""

from __future__ import annotations

import logging
from datetime import datetime

from typing import Any

logger = logging.getLogger(__name__)


def _strip_postgres_nuls(value: Any) -> Any:
    """Postgres TEXT and JSON columns reject NUL (0x00) bytes in
    string values; psycopg surfaces this as ``DataError: text fields
    cannot contain NUL bytes``. PyMuPDF (and Docling, less commonly)
    occasionally emit NUL bytes in extracted text when an embedded
    font glyph table or a binary content stream wasn't fully decoded
    — common on real-world architectural drawings that ship with
    custom font subsets.

    This helper aggressively strips NULs from any string it sees and
    recurses into dicts and lists so a metadata payload with embedded
    NULs can't crash the insert. Non-string scalars (numbers, bools,
    None) pass through untouched.
    """
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {k: _strip_postgres_nuls(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_postgres_nuls(v) for v in value]
    return value

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import current_auth
from app.db.session import get_db
from app.models import (
    Annotation,
    ApplicabilityRecord,
    ChatMessage,
    ChatThread,
    FileRole,
    FindingComment,
    FindingDecision,
    FindingDecisionKind,
    IssueChallenge,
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
from app.schemas import (
    AnnotationCreate,
    AnnotationRead,
    ApplicabilityRecordRead,
    ApplicabilityRecordUpsert,
    ChatRequest,
    ChatResponse,
    FindingCommentCreate,
    FindingCommentRead,
    FindingDecisionCreate,
    FindingDecisionRead,
    FindingRead,
    PreprocessRead,
    ReviewLaunch,
    ReviewRunRead,
    SubmissionCreate,
    SubmissionFileRead,
    SubmissionRead,
    SubmissionUpdate,
)
from app.services.applicability import next_submission_label, par_completeness
from app.services.auth import AuthContext
from app.services.chat import GroundedChatService
from app.services.document_service import get_document_service
from app.services.export import ExportService
from app.services.retrieval import get_retriever
from app.services.review_engine import SubmissionPreprocessor
from app.services.storage import get_storage


router = APIRouter(prefix="/submissions", tags=["submissions"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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
    """Resolve a submission with full RBAC enforcement.

    Two layers:
      1. Org scoping — submission's project must belong to the caller's
         organization. (Cross-org reads are 404 to leak less metadata.)
      2. User scoping — sessions are user-private. The creator can
         always access; Owners can access for oversight. Everyone else
         in the org gets a 404 — we deliberately hide the existence of
         other members' sessions rather than returning a 403.

    Every endpoint that loads a submission by id should call this.
    """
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


def _issue_or_404(db: Session, issue_id: str, org_id: str) -> ReviewIssue:
    """A ReviewIssue is org-scoped via Submission → Project."""
    issue = db.get(ReviewIssue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail="Finding not found")

    if issue.submission_id is not None:
        sub = db.get(Submission, issue.submission_id)
        if sub is not None:
            proj = db.get(Project, sub.project_id)
            if proj is not None and proj.organization_id == org_id:
                return issue

    # Fall back via review_run → submission (issues created before
    # submission_id was propagated on the ReviewIssue row).
    run = db.get(ReviewRun, issue.review_run_id)
    if run is not None:
        sub = db.get(Submission, run.submission_id)
        if sub is not None:
            proj = db.get(Project, sub.project_id)
            if proj is not None and proj.organization_id == org_id:
                return issue

    raise HTTPException(status_code=404, detail="Finding not found")


# ---------------------------------------------------------------------------
# Submissions
# ---------------------------------------------------------------------------


@router.get("", response_model=list[SubmissionRead])
def list_submissions(
    project_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
    include_others: bool = False,
):
    """List submissions in a project — user-private by default.

    Members see only their own sessions. Owners see only their own
    sessions too unless they pass ?include_others=true (the oversight
    toggle wired into the project detail page in #170). Members
    passing include_others is ignored — they can never see other
    members' sessions.
    """
    _project_or_404(db, project_id, auth.organization.id)
    stmt = (
        select(Submission)
        .where(Submission.project_id == project_id)
        .order_by(Submission.received_at.desc())
    )
    if not (include_others and auth.is_owner):
        stmt = stmt.where(Submission.created_by_id == auth.user.id)
    return db.scalars(stmt).all()


@router.post("", response_model=SubmissionRead)
def create_submission(
    payload: SubmissionCreate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    _project_or_404(db, payload.project_id, auth.organization.id)

    label = payload.label
    if not label:
        existing_labels = db.scalars(
            select(Submission.label).where(Submission.project_id == payload.project_id)
        ).all()
        label = next_submission_label(existing_labels)
    else:
        clash = db.scalar(
            select(Submission).where(
                Submission.project_id == payload.project_id,
                Submission.label == label,
            )
        )
        if clash is not None:
            raise HTTPException(status_code=409, detail=f"Submission '{label}' exists")

    sub = Submission(
        project_id=payload.project_id,
        label=label,
        description=payload.description,
        assigned_reviewer_id=payload.assigned_reviewer_id,
        # Sessions are user-private — stamp the creator on every new
        # submission so the RBAC layer can enforce read scoping.
        created_by_id=auth.user.id,
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    return sub


@router.get("/{submission_id}", response_model=SubmissionRead)
def get_submission(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return _submission_or_404(db, submission_id, auth)


@router.post("/{submission_id}/extract-context")
def extract_submission_context(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Vision-extract project facts from the uploaded design files.

    Powers the wizard's "AI extraction" step — runs Claude vision over
    the first few pages of each design PDF and returns suggestions for
    the PAR fields (occupancy, construction, sprinklered, dimensions,
    hazmat) plus a suggested KB folder list. The user reviews and
    confirms in the next wizard step before launching.
    """
    from app.services.context_extractor import extract_submission_context as _extract

    sub = _submission_or_404(db, submission_id, auth)
    return _extract(db, sub)


@router.delete("/{submission_id}", status_code=204)
def delete_submission(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Delete a submission and everything attached to it.

    The cascade rules in ORM cover review_runs and files but not
    findings, applicability records, chat threads, or processing
    tasks — those need explicit cleanup. Storage blobs for files are
    deleted best-effort (DB removal is the source of truth).
    """
    sub = _submission_or_404(db, submission_id, auth)
    _force_delete_submission_internal(db, sub)
    db.commit()
    return None


def _force_delete_submission_internal(db: Session, sub: Submission) -> None:
    """Wipe a submission and every row that hangs off it.

    Used by both the explicit submission DELETE endpoint and by the
    project DELETE endpoint (which loops over submissions). Order is
    important — we delete leaf rows first so foreign keys stay valid
    until the last step.
    """
    from app.services.storage import get_storage
    from sqlalchemy import delete as sa_delete

    submission_id = sub.id

    # Collect storage keys for files before we drop the rows so we can
    # purge blobs after the DB commit.
    file_storage_keys: list[str] = []
    for f in list(sub.files):
        if f.storage_key:
            file_storage_keys.append(f.storage_key)

    # Issue evidence cascades from issues, but issues themselves don't
    # cascade from submission_id — they only cascade from review_run.
    # Drop them explicitly so we can support deleting a submission
    # even when its findings predated the cascade rule.
    issue_ids = list(
        db.scalars(select(ReviewIssue.id).where(ReviewIssue.submission_id == submission_id))
    )
    if issue_ids:
        # Comments + decisions hang off the issue
        db.execute(sa_delete(FindingComment).where(FindingComment.issue_id.in_(issue_ids)))
        db.execute(sa_delete(FindingDecision).where(FindingDecision.issue_id.in_(issue_ids)))
    # Annotations
    db.execute(sa_delete(Annotation).where(Annotation.submission_id == submission_id))
    # Applicability records
    db.execute(
        sa_delete(ApplicabilityRecord).where(
            ApplicabilityRecord.submission_id == submission_id
        )
    )
    # Chat threads (and their messages cascade)
    threads = list(
        db.scalars(select(ChatThread).where(ChatThread.submission_id == submission_id))
    )
    for t in threads:
        db.delete(t)
    # Processing tasks targeting review runs / docs of this submission
    run_ids = list(
        db.scalars(select(ReviewRun.id).where(ReviewRun.submission_id == submission_id))
    )
    file_ids = [f.id for f in sub.files]
    target_ids = run_ids + file_ids + [submission_id]
    if target_ids:
        db.execute(
            sa_delete(ProcessingTask).where(ProcessingTask.target_id.in_(target_ids))
        )
    # Issues themselves (after their dependents are gone)
    if issue_ids:
        db.execute(sa_delete(ReviewIssue).where(ReviewIssue.id.in_(issue_ids)))
    # The submission itself — cascades through review_runs and files
    db.delete(sub)
    db.flush()

    # Storage cleanup (best-effort; an unreachable blob doesn't block
    # the deletion since the DB is already updated).
    storage = get_storage()
    for key in file_storage_keys:
        try:
            storage.delete(key)
        except Exception:
            pass


@router.patch("/{submission_id}", response_model=SubmissionRead)
def update_submission(
    submission_id: str,
    payload: SubmissionUpdate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    for field in ("label", "description", "assigned_reviewer_id", "status"):
        value = getattr(payload, field)
        if value is not None:
            setattr(sub, field, value)
    db.commit()
    db.refresh(sub)
    return sub


# ---------------------------------------------------------------------------
# Submission PAR
# ---------------------------------------------------------------------------


@router.get("/{submission_id}/par", response_model=ApplicabilityRecordRead)
def get_submission_par(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    par = db.scalar(
        select(ApplicabilityRecord).where(ApplicabilityRecord.submission_id == sub.id)
    )
    if par is None:
        raise HTTPException(status_code=404, detail="No PAR yet for this submission")
    return par


@router.put("/{submission_id}/par", response_model=ApplicabilityRecordRead)
def upsert_submission_par(
    submission_id: str,
    payload: ApplicabilityRecordUpsert,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    par = db.scalar(
        select(ApplicabilityRecord).where(ApplicabilityRecord.submission_id == sub.id)
    )
    if par is None:
        par = ApplicabilityRecord(project_id=sub.project_id, submission_id=sub.id)
        db.add(par)

    for field in (
        "occupancy",
        "mixed_occupancy_method",
        "construction_type",
        "sprinklered",
        "height_ft",
        "stories",
        "area_sqft",
        "fire_separation_ft",
        "hazardous_materials",
        "additional_facts",
        "notes",
        "status",
    ):
        value = getattr(payload, field)
        if value is not None:
            setattr(par, field, value)

    db.flush()
    par.completeness_score = par_completeness(par)
    db.commit()
    db.refresh(par)
    return par


@router.post("/{submission_id}/par/copy-from-project", response_model=ApplicabilityRecordRead)
def copy_par_from_project(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Seed this submission's PAR from the project-level draft PAR."""
    sub = _submission_or_404(db, submission_id, auth)
    project_par = db.scalar(
        select(ApplicabilityRecord).where(
            ApplicabilityRecord.project_id == sub.project_id,
            ApplicabilityRecord.submission_id.is_(None),
        )
    )
    if project_par is None:
        raise HTTPException(status_code=404, detail="No project-level PAR to copy from")

    par = db.scalar(
        select(ApplicabilityRecord).where(ApplicabilityRecord.submission_id == sub.id)
    )
    if par is None:
        par = ApplicabilityRecord(project_id=sub.project_id, submission_id=sub.id)
        db.add(par)

    for field in (
        "occupancy",
        "mixed_occupancy_method",
        "construction_type",
        "sprinklered",
        "height_ft",
        "stories",
        "area_sqft",
        "fire_separation_ft",
        "hazardous_materials",
        "additional_facts",
        "notes",
    ):
        setattr(par, field, getattr(project_par, field))

    db.flush()
    par.completeness_score = par_completeness(par)
    db.commit()
    db.refresh(par)
    return par


# ---------------------------------------------------------------------------
# Submission files
# ---------------------------------------------------------------------------


@router.get("/{submission_id}/files", response_model=list[SubmissionFileRead])
def list_submission_files(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    return db.scalars(
        select(SubmissionFile)
        .where(SubmissionFile.submission_id == sub.id)
        .order_by(SubmissionFile.created_at.desc())
    ).all()


@router.delete("/{submission_id}/files/{file_id}", status_code=204)
def delete_submission_file(
    submission_id: str,
    file_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Remove a file from a submission and clean up its storage blob.

    Idempotent: 204 if the file existed and was deleted, 404 if it
    didn't (or didn't belong to this submission's org). Useful for
    when a user uploads the wrong PDF — without this they had to
    delete the whole submission to get rid of one file.
    """
    sub = _submission_or_404(db, submission_id, auth)
    sf = db.get(SubmissionFile, file_id)
    if sf is None or sf.submission_id != sub.id:
        raise HTTPException(status_code=404, detail="File not found")

    # Delete the storage blob first (best-effort — if it fails we
    # still drop the DB row so the user isn't stuck with a phantom
    # file they can't remove).
    storage = get_storage()
    try:
        storage.delete(sf.storage_key)
    except Exception:
        # Log but don't block the deletion — orphan blobs are
        # cleanable via storage GC; orphan DB rows confuse users.
        import logging
        logging.getLogger("constructiq.submissions").warning(
            "Failed to delete blob %s during file delete", sf.storage_key,
        )

    # Drop any extraction tasks pointing at this file too — they're
    # noise once the file is gone.
    db.execute(
        sa_delete(ProcessingTask).where(
            ProcessingTask.target_id == sf.id,
            ProcessingTask.target_type == "submission_file",
        )
    )
    db.delete(sf)
    db.commit()
    return Response(status_code=204)


@router.post("/{submission_id}/files", response_model=SubmissionFileRead)
def upload_submission_file(
    submission_id: str,
    role: FileRole,
    upload: UploadFile = File(...),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Upload a drawing, narrative, or context doc to this submission.

    Extraction runs synchronously using the FAST path (PyMuPDF text +
    table preservation, no vision LLM). Typical 100-page PDF: 1–3s.
    500-page merged context doc: ~10s. That's an acceptable upload
    time and means the user can launch a review the instant the upload
    completes — no "waiting for AI" loop, no priority-lane gymnastics.

    Vision routing stays reserved for KB regulation ingestion where
    accurate clause extraction depends on it. Submission files don't
    need that level of accuracy because the wizard's separate
    extract-context step (page-image vision over the cover sheets)
    already provides the strong signal for PAR fields.
    """

    sub = _submission_or_404(db, submission_id, auth)

    storage = get_storage()
    key, size = storage.save_upload(
        upload,
        f"orgs/{auth.organization.id}/submissions/{sub.id}/{role.value}",
    )
    docs = get_document_service()

    # ── THIN UPLOAD PATH ───────────────────────────────────────────────
    # Why: PyMuPDF segfaulted on at least one PDF in the 2026-05-01
    # client package, taking down the entire uvicorn process and
    # killing 17 concurrent uploads with it. C-level crashes can't be
    # caught with try/except. The fix is to never run native PDF
    # parsing or LLM calls in the request-handling process — we just
    # store the file, persist a row with a "pending" extraction
    # status, and queue a ProcessingTask for the worker. If the
    # worker hits a crash-prone PDF its container restarts in
    # isolation and other uploads are unaffected.
    #
    # Classification + sheet-index extraction also move to the worker
    # because they consume the extracted_text we no longer have here.

    fname_lower = (upload.filename or "").lower()
    ctype_lower = (upload.content_type or "").lower()
    is_cad_native = (
        fname_lower.endswith((".dwg", ".dxf"))
        or "dwg" in ctype_lower
        or "dxf" in ctype_lower
        or "autocad" in ctype_lower
    )

    if is_cad_native:
        # CAD files have no text + no renderable page; mark them
        # not-analyzable upfront and skip the worker queue. They're
        # still stored + listed for the user.
        logger.info(
            "CAD-native upload (%s) — marking not_analyzable, no extract task",
            upload.filename,
        )
        document_kind_value = "drawing"
        discipline_value = "unknown"
        document_role_value = "other"
        metadata = {
            "extractor": "skipped_cad_native",
            "extraction_status": "skipped",
            "viewer": docs.viewer_descriptor(key, upload.content_type or ""),
            "not_analyzable": True,
            "not_analyzable_reason": (
                "CAD-native (DWG/DXF) — please also upload PDF "
                "exports of these drawings for AI review."
            ),
            "cad_native": True,
        }
    else:
        # Pending — the worker will fill extracted_text +
        # classification + sheet_index and flip
        # extraction_status to "completed".
        document_kind_value = None
        discipline_value = None
        document_role_value = None
        metadata = {
            "extraction_status": "pending",
            "viewer": docs.viewer_descriptor(key, upload.content_type or ""),
        }

    submission_file = SubmissionFile(
        submission_id=sub.id,
        role=role,
        filename=_strip_postgres_nuls(upload.filename or "upload.bin"),
        content_type=upload.content_type or "application/octet-stream",
        storage_key=key,
        size_bytes=size,
        page_count=None,  # worker fills in after PyMuPDF parse
        extracted_text=None,
        document_kind=document_kind_value,
        discipline=discipline_value,
        document_role=document_role_value,
        metadata_json=_strip_postgres_nuls(metadata),
    )
    db.add(submission_file)
    db.flush()

    # Queue the extract+classify task for the worker — except on
    # CAD-native files which have nothing to extract.
    task_status = (
        ProcessingStatus.completed if is_cad_native else ProcessingStatus.queued
    )
    task_progress = 100 if is_cad_native else 0
    db.add(
        ProcessingTask(
            organization_id=auth.organization.id,
            task_type="submission_file_extract",
            status=task_status,
            target_type="submission_file",
            target_id=submission_file.id,
            progress=task_progress,
            payload={
                "filename": submission_file.filename,
                "role": role.value,
                "submission_id": sub.id,
            },
        )
    )
    db.commit()
    db.refresh(submission_file)
    return submission_file


@router.get("/{submission_id}/files/{file_id}/content")
def get_submission_file_content(
    submission_id: str,
    file_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    submission_file = db.get(SubmissionFile, file_id)
    if submission_file is None or submission_file.submission_id != sub.id:
        raise HTTPException(status_code=404, detail="Submission file not found")
    path = get_storage().open_path(submission_file.storage_key)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Stored file not found")
    return FileResponse(
        path,
        media_type=submission_file.content_type,
        filename=submission_file.filename,
        headers={
            "Content-Disposition": f'inline; filename="{submission_file.filename}"'
        },
    )


@router.get("/{submission_id}/files/{file_id}/pages/{page_number}")
def get_submission_file_page_image(
    submission_id: str,
    file_id: str,
    page_number: int,
    scale: float = Query(1.6, ge=0.5, le=3.0),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Render one page of a submission file as a PNG.

    Powers the polished design viewer in the reviewer workspace —
    instead of embedding the raw PDF in an iframe (which surfaces the
    browser's utilitarian PDF chrome), we render each cited page as
    an image and frame it ourselves with the platform's design tokens.
    Page numbers are 1-indexed to match how reviewers reference them
    in citations and how PyMuPDF's URL-fragment deep-link works.

    Non-PDF files (txt, image uploads) return 415 — the design viewer
    falls back to an "Open in new tab" link for those types.
    """
    sub = _submission_or_404(db, submission_id, auth)
    submission_file = db.get(SubmissionFile, file_id)
    if submission_file is None or submission_file.submission_id != sub.id:
        raise HTTPException(status_code=404, detail="Submission file not found")
    if "pdf" not in (submission_file.content_type or "").lower():
        raise HTTPException(
            status_code=415,
            detail="Page rendering only supports PDF files.",
        )
    if page_number < 1:
        raise HTTPException(status_code=400, detail="Page numbers are 1-indexed.")

    path = get_storage().open_path(submission_file.storage_key)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Stored file not found")

    try:
        import fitz
    except Exception:
        raise HTTPException(
            status_code=500, detail="PDF rendering unavailable on this server."
        )

    try:
        doc = fitz.open(str(path))
        if page_number > doc.page_count:
            raise HTTPException(
                status_code=404,
                detail=f"Page {page_number} out of range (1-{doc.page_count}).",
            )
        page = doc.load_page(page_number - 1)
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        png_bytes = pix.tobytes("png")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to render page {page_number}: {exc}",
        )

    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            # The page rendering for a given (file, page, scale) is
            # deterministic — let the browser cache it aggressively so
            # the reviewer doesn't re-fetch when bouncing between
            # findings that cite the same page.
            "Cache-Control": "private, max-age=3600",
            "Content-Disposition": f'inline; filename="{submission_file.filename}-p{page_number}.png"',
        },
    )


@router.get("/{submission_id}/files/{file_id}/page-count")
def get_submission_file_page_count(
    submission_id: str,
    file_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Return the page count of a submission PDF.

    The design viewer uses this to enable/disable the prev/next page
    buttons — without it the UI would have to guess at the upper bound
    or render-and-fail to discover the document end.
    """
    sub = _submission_or_404(db, submission_id, auth)
    submission_file = db.get(SubmissionFile, file_id)
    if submission_file is None or submission_file.submission_id != sub.id:
        raise HTTPException(status_code=404, detail="Submission file not found")

    page_count = 1
    if "pdf" in (submission_file.content_type or "").lower():
        try:
            import fitz

            path = get_storage().open_path(submission_file.storage_key)
            if path.exists():
                doc = fitz.open(str(path))
                page_count = doc.page_count
        except Exception:
            page_count = 1
    return {"page_count": page_count, "content_type": submission_file.content_type}


# ---------------------------------------------------------------------------
# Submission preprocessing
# ---------------------------------------------------------------------------


@router.post("/{submission_id}/preprocess", response_model=PreprocessRead)
def preprocess_submission(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Classify the uploaded design package into disciplines/fact model.

    With the PAR structured form replacing the legacy free-text Q&A,
    this endpoint no longer returns clarification questions — it just
    surfaces what the classifier inferred so the UI can pre-fill PAR
    hints.
    """
    sub = _submission_or_404(db, submission_id, auth)
    classification = SubmissionPreprocessor().run(db, sub)
    sub = _submission_or_404(db, submission_id, auth)
    return PreprocessRead(submission=sub, classification=classification)


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------


@router.get("/{submission_id}/reviews", response_model=list[ReviewRunRead])
def list_submission_reviews(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    return db.scalars(
        select(ReviewRun)
        .where(ReviewRun.submission_id == sub.id)
        .options(selectinload(ReviewRun.issues))
        .order_by(ReviewRun.created_at.desc())
    ).all()


@router.get("/{submission_id}/reviews/{run_id}", response_model=ReviewRunRead)
def get_submission_review(
    submission_id: str,
    run_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    run = db.get(ReviewRun, run_id)
    if run is None or run.submission_id != sub.id:
        raise HTTPException(status_code=404, detail="Review run not found")
    return run


@router.post(
    "/{submission_id}/reviews",
    response_model=ReviewRunRead,
    status_code=202,
)
def launch_submission_review(
    submission_id: str,
    payload: ReviewLaunch,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Enqueue a review run.

    The review itself (classification → applicability → retrieval → synthesis
    → grounding verification) is executed asynchronously by the worker; a
    30-60s LLM chain inside the HTTP request would freeze the browser. This
    endpoint validates the request, creates the ``ReviewRun`` in ``queued``
    state, enqueues a ``ProcessingTask`` for the worker, and returns
    immediately (202). The UI then polls ``GET /submissions/{id}/reviews``
    to watch ``stage`` / ``progress`` tick up until ``status == completed``.
    """

    sub = _submission_or_404(db, submission_id, auth)

    if not payload.selected_kb_folder_ids:
        raise HTTPException(
            status_code=400,
            detail="Select at least one KB folder before launching a review",
        )
    owned_count = (
        db.query(KbFolder)
        .filter(
            KbFolder.organization_id == auth.organization.id,
            KbFolder.id.in_(payload.selected_kb_folder_ids),
        )
        .count()
    )
    if owned_count != len(set(payload.selected_kb_folder_ids)):
        raise HTTPException(
            status_code=400, detail="One or more selected KB folders are unavailable"
        )

    file_exists = db.scalar(
        select(SubmissionFile).where(SubmissionFile.submission_id == sub.id).limit(1)
    )
    if file_exists is None:
        raise HTTPException(
            status_code=400,
            detail="Upload at least one design or context document before launching a review.",
        )

    # Block launching a second run while one is already in flight. Without
    # this guard, an impatient double-click would stack workers against the
    # same submission and surface duplicated findings.
    in_flight = db.scalar(
        select(ReviewRun).where(
            ReviewRun.submission_id == sub.id,
            ReviewRun.status.in_(
                [ProcessingStatus.queued, ProcessingStatus.running]
            ),
        )
    )
    if in_flight is not None:
        raise HTTPException(
            status_code=409,
            detail="A review is already in progress for this submission.",
        )

    # (Extraction now happens synchronously at upload time using the
    # PyMuPDF fast path — see upload_submission_file. There's no
    # "still being analyzed" state for the review launch to gate on,
    # so the previous in-flight-extraction guard is gone.)

    run = ReviewRun(
        submission_id=sub.id,
        selected_kb_folder_ids=payload.selected_kb_folder_ids,
        reviewer_id=auth.user.id,
        status=ProcessingStatus.queued,
        stage="queued",
        progress=0,
    )
    db.add(run)
    db.flush()

    # Flip submission.status straight to in_review so the UI stops showing
    # "Received" the instant the reviewer clicks launch. The worker will
    # move it to ``reviewed`` once the run finishes.
    sub.status = SubmissionStatus.in_review

    db.add(
        ProcessingTask(
            organization_id=auth.organization.id,
            task_type="review_execution",
            status=ProcessingStatus.queued,
            target_type="review_run",
            target_id=run.id,
            progress=0,
            # priority=10 puts this ahead of background KB ingestion
            # (priority=0). Reviews are an explicit foreground action;
            # the user is staring at the progress page and shouldn't
            # wait behind a queued bulk ingest.
            priority=10,
            payload={"submission_id": sub.id},
        )
    )
    db.commit()
    db.refresh(run)
    return run


@router.post("/{submission_id}/reviews/{run_id}/exports/{kind}")
def export_submission_review(
    submission_id: str,
    run_id: str,
    kind: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    run = db.get(ReviewRun, run_id)
    if run is None or run.submission_id != sub.id:
        raise HTTPException(status_code=404, detail="Review run not found")
    service = ExportService(get_storage())
    if kind == "json":
        path = service.export_json(db, run)
    elif kind in {"md", "markdown", "report"}:
        path = service.export_markdown(db, run)
    else:
        raise HTTPException(status_code=400, detail="Export kind must be json or markdown")
    return {"path": str(path), "kind": kind}


# ---------------------------------------------------------------------------
# Chat + annotations
# ---------------------------------------------------------------------------


@router.post("/{submission_id}/chat", response_model=ChatResponse)
def chat(
    submission_id: str,
    payload: ChatRequest,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    thread = GroundedChatService(get_retriever()).chat(db, sub, payload.message)
    return ChatResponse(thread_id=thread.id, messages=thread.messages)


# ---------------------------------------------------------------------------
# Reviewer AI assistant — Claude tool-use chat
# ---------------------------------------------------------------------------


_ASSISTANT_SYSTEM_PROMPT = """You are the in-app review assistant for a building-code compliance platform. The user is a code reviewer or design professional working on ONE specific submission. You have tools that let you read findings, citations, the PAR, design files, the regulation Knowledge Hub, the FULL TEXT of every uploaded document, and the project-understanding map produced during review. Use them.

Behaviour:
- Be concise. The user is reviewing under time pressure — get to the point in 1–4 short paragraphs unless a long answer is genuinely needed.
- ALWAYS ground your answers in tool results. Don't speculate. Pick the right tool below and report what it returned.
- Call multiple tools in parallel when the question needs more than one piece of context.
- Cite specific findings by issue_code (e.g. "CIQ-0003") so the user can click through.
- If the user asks something the tools can't answer (e.g. "what's the weather"), say so plainly.

Tool selection cheat-sheet:
- Question about a finding → get_finding / list_findings / findings_summary.
- Question about the code text ("what does §1006.2.1 actually say") → lookup_code_section. NEVER guess clause text — if lookup_code_section returns found=false, say so.
- Question about what's in the regulation library generally → search_kb.
- Question about what's in the SPECS / NARRATIVES / STUDIES uploaded ("what does the security spec say about UPS sizing", "find the catwalk study") → search_specifications. This searches the FULL TEXT of every uploaded submission file.
- Question about a specific page of a doc ("what's on page 6 of the SDY study") → get_page_text (note: page boundaries are approximate).
- Question about what's IN the package overall ("what sheets are here", "is there a fire strategy", "summarise the project") → get_sheet_inventory + get_project_observations. Project observations carry project_facts (height, occupancy, structural concept), notable design choices, and identified risks captured during the document-level reading pass.
- Question about WHAT'S MISSING from the package ("which referenced docs aren't here") → list_missing_references.
- Question about a design drawing → list_design_files + show_design_page (renders the page image inline).
- Question about applicability / "why does X apply" → get_par_summary.

Actions (mutate state — confirm in plain language before invoking unless the user gave a clear command):
- decide_finding (accept/dismiss/needs_more_info), comment_on_finding, update_par_field, launch_review.

Format:
- Use Markdown lists / short headings sparingly when they aid scanning.
- Don't show raw JSON in the chat — the tool results render as cards in the UI automatically. Reference them by name in your prose ("I pulled the 8 open findings — three are Medium fire-life-safety…").
- Don't apologise for needing tools. Just call them."""


@router.post("/{submission_id}/assistant")
def assistant_message(
    submission_id: str,
    payload: ChatRequest,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Tool-using Claude chat. One round-trip = one user turn → one
    assistant turn (which may invoke multiple tools internally).

    Returns the assistant's text plus the structured tool_calls so the
    UI can render rich content (finding cards, page images, charts)
    inline. Messages are persisted to the submission's chat thread.
    """

    from app.services.assistant_tools import (
        ASSISTANT_TOOL_SCHEMAS,
        make_tool_executor,
    )
    from app.services.llm import get_llm_provider

    sub = _submission_or_404(db, submission_id, auth)

    # Multi-thread chat: the request can carry a thread_id to append
    # to an existing conversation, or omit it to start a new one.
    # New threads get a placeholder title that's auto-replaced with a
    # 50-char prefix of the first user message after this turn.
    thread: ChatThread | None = None
    is_new_thread = False
    if payload.thread_id:
        thread = db.scalar(
            select(ChatThread)
            .where(ChatThread.id == payload.thread_id)
            .where(ChatThread.submission_id == sub.id)
        )
        if thread is None:
            raise HTTPException(404, f"Thread {payload.thread_id!r} not found")
    else:
        thread = ChatThread(submission_id=sub.id, title="New conversation")
        db.add(thread)
        db.commit()
        db.refresh(thread)
        is_new_thread = True

    user_message = ChatMessage(
        thread_id=thread.id,
        role="user",
        content=payload.message,
        citations=[],
    )
    db.add(user_message)
    db.commit()
    db.refresh(user_message)

    # Reconstruct the conversation history that Claude needs from the
    # persisted thread. Tool results are recreated by re-running the
    # tool — we don't replay them, we trust the model to call again if
    # it needs them. This keeps the prompt small and avoids stale data.
    history: list[dict[str, Any]] = []
    persisted = list(thread.messages)
    persisted.sort(key=lambda m: m.created_at)
    for m in persisted:
        if m.role == "user":
            history.append({"role": "user", "content": m.content})
        elif m.role == "assistant":
            # Strip prior tool blocks — keep only the final assistant
            # text. The model gets a clean conversation that reads as a
            # series of Q&A turns.
            history.append({"role": "assistant", "content": m.content})

    # Inject a system-level context note at the top of the
    # conversation so Claude knows which submission this chat is
    # scoped to. Without this it sees the global view (every project,
    # every submission) and asks the user to disambiguate every time
    # they say "this review" / "this submission". The note carries the
    # submission_id, label, and project name so tool calls default to
    # the right scope without the user repeating themselves.
    project = sub.project or db.get(Project, sub.project_id)
    project_name = (project.name if project else "Unknown project")
    # Pre-compute a few quick stats so the model has them in-context
    # without having to spend a tool call on basic intros.
    finding_count = db.scalar(
        select(func.count(ReviewIssue.id)).where(
            ReviewIssue.submission_id == sub.id,
        )
    ) or 0
    file_count = db.scalar(
        select(func.count(SubmissionFile.id)).where(
            SubmissionFile.submission_id == sub.id,
        )
    ) or 0
    context_lines = [
        "(Conversation context — the user is currently inside the review "
        f"workspace for submission_id={sub.id}.",
        f"Submission label: {sub.label!r}.",
        f"Project: {project_name!r}.",
        f"Submission status: {sub.status.value if hasattr(sub.status, 'value') else sub.status}.",
        f"Files attached: {file_count}.  Findings on the latest run: {finding_count}.",
        "",
        "When the user says 'this review', 'this submission', 'this "
        "session', 'these findings', or anything implicit, they ALWAYS "
        f"mean submission_id={sub.id}. Use this submission_id as the "
        "default for every tool that takes a submission_id argument "
        "unless the user explicitly names another submission. Don't ask "
        "for clarification on which submission — you already know.)",
    ]
    history.insert(0, {"role": "user", "content": "\n".join(context_lines)})

    llm = get_llm_provider()
    # Bake the org + user into the closure so the LLM can never read
    # or mutate another tenant's data via tool inputs.
    executor = make_tool_executor(
        db, auth.organization.id, auth.user.id, get_retriever()
    )
    result = llm.complete_with_tools(
        system=_ASSISTANT_SYSTEM_PROMPT,
        messages=history,
        tools=ASSISTANT_TOOL_SCHEMAS,
        tool_executor=executor,
        # No explicit temperature — claude-opus-4-7 rejects the param
        # and other models manage their own stochasticity well enough.
        max_iterations=8,
        max_tokens=2048,
    )

    asst_msg = ChatMessage(
        thread_id=thread.id,
        role="assistant",
        content=result["final_text"]
        or "(The assistant returned an empty response. Try rephrasing.)",
        # The citations column carries the structured tool-call results
        # so the UI can render them as rich cards on next load.
        citations=result["tool_calls"],
    )
    db.add(asst_msg)

    # Auto-title new threads from the user's first message. Trim to
    # ~60 chars and strip newlines — gives the sidebar a useful label
    # without making the user name every conversation manually.
    if is_new_thread:
        first = payload.message.strip().replace("\n", " ")
        title = first[:60] + ("…" if len(first) > 60 else "")
        thread.title = title or "New conversation"

    db.commit()
    db.refresh(asst_msg)

    return {
        "thread_id": thread.id,
        "user_message_id": user_message.id,
        "assistant_message_id": asst_msg.id,
        "text": result["final_text"],
        "tool_calls": result["tool_calls"],
        "iterations": result["iterations"],
        "thread_title": thread.title,
    }


@router.get("/{submission_id}/assistant/history")
def assistant_history(
    submission_id: str,
    thread_id: str | None = None,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Persisted conversation for one thread. Without ``?thread_id=``,
    returns the most-recently-active thread for the submission (so the
    chat panel opens on the user's last conversation by default).
    """
    sub = _submission_or_404(db, submission_id, auth)
    if thread_id:
        thread = db.scalar(
            select(ChatThread)
            .where(ChatThread.id == thread_id)
            .where(ChatThread.submission_id == sub.id)
        )
    else:
        thread = db.scalar(
            select(ChatThread)
            .where(ChatThread.submission_id == sub.id)
            .order_by(ChatThread.updated_at.desc())
            .limit(1)
        )
    if thread is None:
        return {"thread_id": None, "title": None, "messages": []}
    msgs = sorted(thread.messages, key=lambda m: m.created_at)
    return {
        "thread_id": thread.id,
        "title": thread.title,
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


@router.get("/{submission_id}/assistant/threads")
def assistant_threads(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """List all chat threads for this submission, newest first.
    Used by the chat sidebar to render the conversation history list.
    """
    sub = _submission_or_404(db, submission_id, auth)
    threads = list(
        db.scalars(
            select(ChatThread)
            .where(ChatThread.submission_id == sub.id)
            .order_by(ChatThread.updated_at.desc())
        )
    )
    return {
        "threads": [
            {
                "id": t.id,
                "title": t.title or "Untitled conversation",
                "message_count": len(t.messages),
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "updated_at": t.updated_at.isoformat() if t.updated_at else None,
            }
            for t in threads
        ],
    }


@router.delete("/{submission_id}/assistant/threads/{thread_id}", status_code=204)
def assistant_delete_thread(
    submission_id: str,
    thread_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Delete a single chat thread (and its messages). Lets the user
    prune individual conversations from the sidebar without nuking
    the whole history."""
    sub = _submission_or_404(db, submission_id, auth)
    thread = db.scalar(
        select(ChatThread)
        .where(ChatThread.id == thread_id)
        .where(ChatThread.submission_id == sub.id)
    )
    if thread is not None:
        db.delete(thread)
        db.commit()
    return None


@router.delete("/{submission_id}/assistant/history", status_code=204)
def clear_assistant_history(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Wipe the assistant conversation for this submission. Lets the
    reviewer start over without state leaking from older questions.
    """
    sub = _submission_or_404(db, submission_id, auth)
    threads = list(
        db.scalars(select(ChatThread).where(ChatThread.submission_id == sub.id))
    )
    for t in threads:
        db.delete(t)
    db.commit()
    return None


# ---------------------------------------------------------------------------
# Per-finding inline AI — answer one question scoped to a specific finding
# ---------------------------------------------------------------------------


class FindingAskRequest(BaseModel):
    question: str


@router.post("/{submission_id}/findings/{issue_code}/ask")
def ask_about_finding(
    submission_id: str,
    issue_code: str,
    payload: FindingAskRequest,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """One-shot, finding-scoped AI question. The agent gets the finding
    pre-injected as context and the full assistant tool set, so it can
    pull additional data (lookup_code_section, search_specifications,
    show_design_page) on top of the finding's own content.

    Unlike the main assistant chat, this endpoint does NOT persist the
    conversation server-side — the frontend stores per-finding Q&A in
    localStorage. Each request is independent and starts fresh.
    """
    from app.services.assistant_tools import (
        ASSISTANT_TOOL_SCHEMAS,
        make_tool_executor,
    )
    from app.services.llm import get_llm_provider

    sub = _submission_or_404(db, submission_id, auth)

    issue = db.scalar(
        select(ReviewIssue)
        .where(ReviewIssue.submission_id == sub.id)
        .where(ReviewIssue.issue_code == issue_code)
    )
    if issue is None:
        raise HTTPException(404, f"Finding {issue_code!r} not found")

    question = (payload.question or "").strip()
    if not question:
        raise HTTPException(400, "question is required")

    # Pre-inject the finding so the agent doesn't need a tool call to
    # see it. Keeps latency low for the common "explain this finding"
    # / "is this really a problem" / "draft a response" questions.
    finding_brief = (
        f"You are answering a single question about a specific compliance "
        f"finding. The reviewer is asking from the finding's detail "
        f"panel — they already see the title and severity, so don't "
        f"restate them. Use the tools when extra context (verbatim code "
        f"text, design page, related findings) would strengthen the "
        f"answer.\n\n"
        f"=== ACTIVE FINDING ===\n"
        f"Code: {issue.issue_code}\n"
        f"Title: {issue.title}\n"
        f"Severity: {getattr(issue.severity, 'value', str(issue.severity))}\n"
        f"Discipline: {issue.discipline}\n"
        f"Confidence: {round(float(issue.confidence or 0) * 100)}%\n"
        f"Status: {issue.decision}\n\n"
        f"Why it applies:\n{issue.applies_because}\n\n"
        f"Requirement:\n{issue.requirement_summary}\n\n"
        f"Gap analysis:\n{issue.gap_analysis}\n\n"
        f"Recommendation:\n{issue.recommendation}\n\n"
        f"=== USER QUESTION ===\n{question}"
    )

    history = [{"role": "user", "content": finding_brief}]
    llm = get_llm_provider()
    executor = make_tool_executor(
        db, auth.organization.id, auth.user.id, get_retriever()
    )
    result = llm.complete_with_tools(
        system=_ASSISTANT_SYSTEM_PROMPT,
        messages=history,
        tools=ASSISTANT_TOOL_SCHEMAS,
        tool_executor=executor,
        max_iterations=6,
        max_tokens=1500,
    )
    return {
        "issue_code": issue_code,
        "question": question,
        "answer": result["final_text"]
        or "(The assistant returned an empty response. Try rephrasing.)",
        "tool_calls": result["tool_calls"],
        "iterations": result["iterations"],
    }


@router.get("/{submission_id}/annotations", response_model=list[AnnotationRead])
def list_submission_annotations(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    return db.query(Annotation).filter(Annotation.submission_id == sub.id).all()


@router.post("/{submission_id}/annotations", response_model=AnnotationRead)
def create_submission_annotation(
    submission_id: str,
    payload: AnnotationCreate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    sub = _submission_or_404(db, submission_id, auth)
    annotation = Annotation(submission_id=sub.id, **payload.model_dump())
    db.add(annotation)
    db.commit()
    db.refresh(annotation)
    return annotation


# ---------------------------------------------------------------------------
# Submission findings (Track T4 — reviewer workspace)
# ---------------------------------------------------------------------------


@router.get("/{submission_id}/findings", response_model=list[FindingRead])
def list_submission_findings(
    submission_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Return the findings for this submission's most recent review run."""

    sub = _submission_or_404(db, submission_id, auth)

    issues = db.scalars(
        select(ReviewIssue)
        .where(ReviewIssue.submission_id == sub.id)
        .order_by(ReviewIssue.created_at.asc())
    ).all()

    if not issues:
        latest_run = db.scalar(
            select(ReviewRun)
            .where(ReviewRun.submission_id == sub.id)
            .order_by(ReviewRun.created_at.desc())
        )
        if latest_run is not None:
            issues = db.scalars(
                select(ReviewIssue)
                .where(ReviewIssue.review_run_id == latest_run.id)
                .order_by(ReviewIssue.created_at.asc())
            ).all()

    return issues


# ---------------------------------------------------------------------------
# Finding triage (decision audit trail + comments)
# ---------------------------------------------------------------------------


findings_router = APIRouter(prefix="/findings", tags=["findings"])


@findings_router.post("/{issue_id}/decisions", response_model=FindingDecisionRead)
def record_decision(
    issue_id: str,
    payload: FindingDecisionCreate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    issue = _issue_or_404(db, issue_id, auth.organization.id)

    decision = FindingDecision(
        issue_id=issue.id,
        decision=FindingDecisionKind(payload.decision),
        reason=payload.reason,
        actor_user_id=auth.user.id,
    )
    db.add(decision)

    issue.decision = payload.decision
    issue.decision_reason = payload.reason
    issue.decision_by_id = auth.user.id
    issue.decision_at = datetime.utcnow()

    db.commit()
    db.refresh(decision)
    return decision


@findings_router.get("/{issue_id}/decisions", response_model=list[FindingDecisionRead])
def list_decisions(
    issue_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    _issue_or_404(db, issue_id, auth.organization.id)
    return db.scalars(
        select(FindingDecision)
        .where(FindingDecision.issue_id == issue_id)
        .order_by(FindingDecision.created_at.asc())
    ).all()


@findings_router.post("/{issue_id}/comments", response_model=FindingCommentRead)
def add_comment(
    issue_id: str,
    payload: FindingCommentCreate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    _issue_or_404(db, issue_id, auth.organization.id)

    if payload.parent_comment_id:
        parent = db.get(FindingComment, payload.parent_comment_id)
        if parent is None or parent.issue_id != issue_id:
            raise HTTPException(status_code=400, detail="Invalid parent comment")

    comment = FindingComment(
        issue_id=issue_id,
        author_user_id=auth.user.id,
        body=payload.body,
        parent_comment_id=payload.parent_comment_id,
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return comment


@findings_router.get("/{issue_id}/comments", response_model=list[FindingCommentRead])
def list_comments(
    issue_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    _issue_or_404(db, issue_id, auth.organization.id)
    return db.scalars(
        select(FindingComment)
        .where(FindingComment.issue_id == issue_id)
        .order_by(FindingComment.created_at.asc())
    ).all()


# ---------------------------------------------------------------------------
# Reviewer talkback — challenge a finding, AI responds inline
# ---------------------------------------------------------------------------


@findings_router.get("/{issue_id}/challenge")
def list_challenge_thread(
    issue_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Return the full reviewer ↔ AI talkback thread for one finding.

    The thread is ordered oldest → newest so the UI can render it
    chronologically without sorting client-side. Empty list when
    the reviewer hasn't challenged this finding yet.
    """
    _issue_or_404(db, issue_id, auth.organization.id)
    rows = db.scalars(
        select(IssueChallenge)
        .where(IssueChallenge.issue_id == issue_id)
        .order_by(IssueChallenge.created_at.asc())
    ).all()
    return [
        {
            "id": row.id,
            "issue_id": row.issue_id,
            "role": row.role,
            "content": row.content,
            "ai_action": row.ai_action,
            "metadata": row.metadata_json or {},
            "created_at": row.created_at,
        }
        for row in rows
    ]


@findings_router.post("/{issue_id}/challenge")
def post_challenge(
    issue_id: str,
    body: dict[str, Any],
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Reviewer pushes back on a finding; AI responds.

    Persists two rows: the reviewer's challenge AND the AI's
    response (concede / counter / clarify), each as one
    IssueChallenge thread item. Returns the full updated thread
    so the UI can re-render after a single round-trip.

    If the AI's action is 'concede', the finding is also demoted
    in place (status → needs_more_info, severity → advisory,
    confidence capped) so it can't be accidentally accepted while
    the concession sits there. The reviewer still has to dismiss
    explicitly — the demotion just makes that the obvious next
    step in the UI.
    """
    from app.services.finding_challenger import (
        FindingChallenger,
        apply_concede_to_issue,
    )

    issue = _issue_or_404(db, issue_id, auth.organization.id)
    message = str(body.get("message") or "").strip()
    if not message:
        raise HTTPException(
            status_code=400, detail="message is required"
        )
    if len(message) > 4000:
        raise HTTPException(
            status_code=400,
            detail="message is too long (4000-character limit)",
        )

    # Persist the reviewer turn first so it's in the DB even if
    # the LLM call fails — the conversation is auditable either way.
    reviewer_row = IssueChallenge(
        issue_id=issue.id,
        role="reviewer",
        content=message,
        ai_action=None,
        actor_user_id=auth.user.id if getattr(auth, "user", None) else None,
        metadata_json={},
    )
    db.add(reviewer_row)
    db.flush()

    prior_thread = list(
        db.scalars(
            select(IssueChallenge)
            .where(IssueChallenge.issue_id == issue.id)
            .where(IssueChallenge.id != reviewer_row.id)
            .order_by(IssueChallenge.created_at.asc())
        )
    )

    challenger = FindingChallenger()
    response = challenger.respond(
        db=db,
        issue=issue,
        prior_thread=prior_thread,
        new_message=message,
    )

    ai_row = IssueChallenge(
        issue_id=issue.id,
        role="assistant",
        content=response.content,
        ai_action=response.action,
        actor_user_id=None,
        metadata_json={"citations": response.citations},
    )
    db.add(ai_row)

    # Side-effect: AI conceded → demote the finding in place.
    if response.action == "concede":
        apply_concede_to_issue(issue, response.content)

    db.commit()

    rows = db.scalars(
        select(IssueChallenge)
        .where(IssueChallenge.issue_id == issue.id)
        .order_by(IssueChallenge.created_at.asc())
    ).all()
    return {
        "thread": [
            {
                "id": row.id,
                "issue_id": row.issue_id,
                "role": row.role,
                "content": row.content,
                "ai_action": row.ai_action,
                "metadata": row.metadata_json or {},
                "created_at": row.created_at,
            }
            for row in rows
        ],
        "issue": {
            "id": issue.id,
            "status": issue.status.value,
            "severity": issue.severity.value,
            "confidence": issue.confidence,
        },
    }
