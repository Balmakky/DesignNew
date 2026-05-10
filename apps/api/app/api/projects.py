"""V2 Project + Jurisdiction + CodeEdition API (Track T1).

Additive — the existing /api/sessions endpoints are unaffected. The UI
will migrate onto these routes over T2–T4. See docs/product-v2-prd.md
§7 for the IA and §10 for the data model.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import current_auth, require_owner
from app.db.session import get_db
from app.models import (
    ApplicabilityRecord,
    CodeEdition,
    Jurisdiction,
    Project,
    ProjectMember,
)
from app.schemas import (
    ApplicabilityRecordRead,
    ApplicabilityRecordUpsert,
    CodeEditionCreate,
    CodeEditionRead,
    JurisdictionCreate,
    JurisdictionRead,
    ProjectCreate,
    ProjectRead,
    ProjectUpdate,
)
from app.services.applicability import par_completeness
from app.services.auth import AuthContext


router = APIRouter(prefix="/projects", tags=["projects"])

jurisdictions_router = APIRouter(prefix="/jurisdictions", tags=["jurisdictions"])
code_editions_router = APIRouter(prefix="/code-editions", tags=["code-editions"])


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def _project_or_404(db: Session, project_id: str, org_id: str) -> Project:
    project = db.scalar(
        select(Project)
        .where(Project.id == project_id, Project.organization_id == org_id)
        .options(selectinload(Project.members))
    )
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.get("", response_model=list[ProjectRead])
def list_projects(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
    include_archived: bool = False,
):
    stmt = (
        select(Project)
        .where(Project.organization_id == auth.organization.id)
        .options(selectinload(Project.members))
        .order_by(Project.updated_at.desc())
    )
    if not include_archived:
        stmt = stmt.where(Project.is_archived.is_(False))
    return db.scalars(stmt).all()


@router.post("", response_model=ProjectRead)
def create_project(
    payload: ProjectCreate,
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    if payload.jurisdiction_id:
        _assert_org_scoped(db, Jurisdiction, payload.jurisdiction_id, auth.organization.id)
    if payload.code_edition_id:
        _assert_org_scoped(db, CodeEdition, payload.code_edition_id, auth.organization.id)

    project = Project(
        organization_id=auth.organization.id,
        created_by_id=auth.user.id,
        name=payload.name,
        project_number=payload.project_number,
        address=payload.address,
        jurisdiction_id=payload.jurisdiction_id,
        code_edition_id=payload.code_edition_id,
        phase=payload.phase,
        owner_name=payload.owner_name,
        design_team=payload.design_team,
        description=payload.description,
    )
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=auth.user.id, role="owner"))
    db.commit()
    db.refresh(project)
    return _project_or_404(db, project.id, auth.organization.id)


@router.get("/{project_id}", response_model=ProjectRead)
def get_project(
    project_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return _project_or_404(db, project_id, auth.organization.id)


@router.delete("/{project_id}", status_code=204)
def delete_project(
    project_id: str,
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Delete a project and everything inside it.

    Cascades through submissions, files (including storage blobs),
    findings, applicability records, chat threads, processing tasks,
    and project members. Best-effort on storage cleanup — DB removal
    is the source of truth.

    This is destructive. The frontend confirms with a clear count
    before calling.
    """
    from app.api.submissions import _force_delete_submission_internal

    project = _project_or_404(db, project_id, auth.organization.id)
    submissions = list(project.submissions)
    for sub in submissions:
        _force_delete_submission_internal(db, sub)
    db.delete(project)
    db.commit()
    return None


@router.patch("/{project_id}", response_model=ProjectRead)
def update_project(
    project_id: str,
    payload: ProjectUpdate,
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    project = _project_or_404(db, project_id, auth.organization.id)

    if payload.jurisdiction_id is not None:
        if payload.jurisdiction_id:
            _assert_org_scoped(db, Jurisdiction, payload.jurisdiction_id, auth.organization.id)
        project.jurisdiction_id = payload.jurisdiction_id
    if payload.code_edition_id is not None:
        if payload.code_edition_id:
            _assert_org_scoped(db, CodeEdition, payload.code_edition_id, auth.organization.id)
        project.code_edition_id = payload.code_edition_id

    for field in (
        "name",
        "project_number",
        "address",
        "phase",
        "owner_name",
        "design_team",
        "description",
        "is_archived",
    ):
        value = getattr(payload, field)
        if value is not None:
            setattr(project, field, value)

    db.commit()
    db.refresh(project)
    return _project_or_404(db, project.id, auth.organization.id)


# ---------------------------------------------------------------------------
# Project-level PAR (draft PAR that may be copied onto a submission)
# ---------------------------------------------------------------------------


def _par_for_project_submission(
    db: Session, project_id: str, submission_id: str | None = None
) -> ApplicabilityRecord | None:
    stmt = select(ApplicabilityRecord).where(ApplicabilityRecord.project_id == project_id)
    if submission_id is None:
        stmt = stmt.where(ApplicabilityRecord.submission_id.is_(None))
    else:
        stmt = stmt.where(ApplicabilityRecord.submission_id == submission_id)
    return db.scalar(stmt)


@router.get("/{project_id}/par", response_model=ApplicabilityRecordRead)
def get_project_par(
    project_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    _project_or_404(db, project_id, auth.organization.id)
    par = _par_for_project_submission(db, project_id, submission_id=None)
    if par is None:
        raise HTTPException(status_code=404, detail="No project-level PAR yet")
    return par


@router.put("/{project_id}/par", response_model=ApplicabilityRecordRead)
def upsert_project_par(
    project_id: str,
    payload: ApplicabilityRecordUpsert,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    _project_or_404(db, project_id, auth.organization.id)
    par = _par_for_project_submission(db, project_id, submission_id=None)
    if par is None:
        par = ApplicabilityRecord(project_id=project_id)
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


# ---------------------------------------------------------------------------
# Jurisdictions
# ---------------------------------------------------------------------------


@jurisdictions_router.get("", response_model=list[JurisdictionRead])
def list_jurisdictions(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return db.scalars(
        select(Jurisdiction)
        .where(Jurisdiction.organization_id == auth.organization.id)
        .order_by(Jurisdiction.code.asc())
    ).all()


@jurisdictions_router.post("", response_model=JurisdictionRead)
def create_jurisdiction(
    payload: JurisdictionCreate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    if payload.parent_id:
        _assert_org_scoped(db, Jurisdiction, payload.parent_id, auth.organization.id)

    existing = db.scalar(
        select(Jurisdiction).where(
            Jurisdiction.organization_id == auth.organization.id,
            Jurisdiction.code == payload.code,
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"Jurisdiction '{payload.code}' exists")

    jur = Jurisdiction(
        organization_id=auth.organization.id,
        parent_id=payload.parent_id,
        code=payload.code,
        name=payload.name,
        amendments_document_id=payload.amendments_document_id,
    )
    db.add(jur)
    db.commit()
    db.refresh(jur)
    return jur


# ---------------------------------------------------------------------------
# Code editions
# ---------------------------------------------------------------------------


@code_editions_router.get("", response_model=list[CodeEditionRead])
def list_code_editions(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return db.scalars(
        select(CodeEdition)
        .where(CodeEdition.organization_id == auth.organization.id)
        .order_by(CodeEdition.family.asc(), CodeEdition.year.desc())
    ).all()


@code_editions_router.post("", response_model=CodeEditionRead)
def create_code_edition(
    payload: CodeEditionCreate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    if payload.jurisdiction_id:
        _assert_org_scoped(db, Jurisdiction, payload.jurisdiction_id, auth.organization.id)

    ed = CodeEdition(
        organization_id=auth.organization.id,
        family=payload.family,
        year=payload.year,
        jurisdiction_id=payload.jurisdiction_id,
        label=payload.label,
    )
    db.add(ed)
    db.commit()
    db.refresh(ed)
    return ed


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _assert_org_scoped(db: Session, model, id_: str, org_id: str) -> None:
    row = db.get(model, id_)
    if row is None or row.organization_id != org_id:
        raise HTTPException(
            status_code=400,
            detail=f"{model.__name__} {id_} not found in organization",
        )
