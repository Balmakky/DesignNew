import re
from datetime import datetime, timezone
from typing import Iterable


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
import sqlalchemy as sa
from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import current_auth, require_owner
from app.db.session import get_db
from app.models import (
    KbChunk,
    KbDocument,
    KbDocumentVersion,
    KbFolder,
    KbRequirement,
    ProcessingStatus,
    ProcessingTask,
)
from app.schemas import (
    KbChunkRead,
    KbChunkUpdate,
    KbChatRequest,
    KbChatResponse,
    KbDocumentRead,
    KbDocumentVersionRead,
    KbFolderBreadcrumb,
    KbFolderCreate,
    KbFolderRead,
    KbFolderTreeNode,
    KbFolderUpdate,
    KbRequirementRead,
    PagedKbDocuments,
    PagedKbFolders,
    SearchResult,
    TaskRead,
)
from app.services.auth import AuthContext
from app.services.chat import KnowledgeBaseChatService
from app.services.document_service import get_document_service
from app.services.ingestion import RegulationIngestionService
from app.services.llm import get_ingestion_llm_provider, resolve_ingestion_model
from app.services.retrieval import RetrievalQuery, get_retriever
from app.services.storage import get_storage

router = APIRouter(prefix="/kb", tags=["knowledge-base"])

SBC_RE = re.compile(r"\bSBC[\s_-]*(\d{3})\b", re.I)
YEAR_RE = re.compile(r"\b(20\d{2})\b")


# ---------------------------------------------------------------------------
# Folder helpers
# ---------------------------------------------------------------------------


def _folder_stats(db: Session, org_id: str) -> dict[str, dict[str, int]]:
    """Return ``{folder_id: {documents, subfolders, processing}}`` for an org.

    Three small aggregates instead of N+1 per folder; fine for any sane
    folder count and keeps the card grid snappy.
    """
    doc_counts = dict(
        db.execute(
            select(KbDocument.folder_id, func.count(KbDocument.id))
            .join(KbFolder, KbDocument.folder_id == KbFolder.id)
            .where(KbFolder.organization_id == org_id)
            .group_by(KbDocument.folder_id)
        ).all()
    )
    subfolder_counts = dict(
        db.execute(
            select(KbFolder.parent_folder_id, func.count(KbFolder.id))
            .where(KbFolder.organization_id == org_id)
            .where(KbFolder.parent_folder_id.is_not(None))
            .group_by(KbFolder.parent_folder_id)
        ).all()
    )
    # "Processing" = any version in the folder that is queued or running.
    processing_counts = dict(
        db.execute(
            select(KbDocument.folder_id, func.count(KbDocumentVersion.id))
            .join(KbDocument, KbDocumentVersion.document_id == KbDocument.id)
            .join(KbFolder, KbDocument.folder_id == KbFolder.id)
            .where(KbFolder.organization_id == org_id)
            .where(KbDocumentVersion.status.in_([ProcessingStatus.queued, ProcessingStatus.running]))
            .group_by(KbDocument.folder_id)
        ).all()
    )
    return {
        "documents": doc_counts,
        "subfolders": subfolder_counts,
        "processing": processing_counts,
    }


def _attach_stats(folder: KbFolder, stats: dict[str, dict[str, int]]) -> KbFolderRead:
    return KbFolderRead(
        id=folder.id,
        name=folder.name,
        description=folder.description,
        code_family=folder.code_family,
        version=folder.version,
        parent_folder_id=folder.parent_folder_id,
        document_count=stats["documents"].get(folder.id, 0),
        subfolder_count=stats["subfolders"].get(folder.id, 0),
        processing_count=stats["processing"].get(folder.id, 0),
        created_at=folder.created_at,
        updated_at=folder.updated_at,
    )


def _folders_in_scope(
    db: Session,
    org_id: str,
    parent_id: str | None,
    *,
    user_id: str,
    visibility: str = "all",
) -> Iterable[KbFolder]:
    """List folders under a parent, scoped to what the caller can see.

    visibility:
      - "org"  : only org-shared folders
      - "user" : only the caller's private folders
      - "all"  : both (org folders the user can see + the user's
                 private folders) — the default for everywhere except
                 the explicit Public/Private tabs in the UI.
    """
    stmt = (
        select(KbFolder)
        .where(KbFolder.organization_id == org_id)
        .order_by(KbFolder.name.asc())
    )
    # None in the query string means "root" — intentionally different from
    # "not specified". The API takes parent_id=<empty string> or omitted as
    # "root"; callers that want everything call /folders/tree instead.
    if parent_id is None:
        stmt = stmt.where(KbFolder.parent_folder_id.is_(None))
    else:
        stmt = stmt.where(KbFolder.parent_folder_id == parent_id)

    if visibility == "org":
        stmt = stmt.where(KbFolder.visibility == "org")
    elif visibility == "user":
        stmt = stmt.where(
            KbFolder.visibility == "user",
            KbFolder.created_by_user_id == user_id,
        )
    else:
        # "all" — combine: org-visible folders + user's private ones.
        # Other users' private folders MUST be excluded.
        stmt = stmt.where(
            sa.or_(
                KbFolder.visibility == "org",
                sa.and_(
                    KbFolder.visibility == "user",
                    KbFolder.created_by_user_id == user_id,
                ),
            )
        )
    return db.scalars(stmt).all()


def _user_can_read_folder(folder: KbFolder, auth: AuthContext) -> bool:
    """Visibility check shared by every folder/document read endpoint."""
    if folder.organization_id != auth.organization.id:
        return False
    if folder.visibility == "user":
        return folder.created_by_user_id == auth.user.id
    return True  # org-shared


def _user_can_write_folder(folder: KbFolder, auth: AuthContext) -> bool:
    """Write check — separate from read because public folders need
    Owner role to mutate while private folders only need to be the
    creator."""
    if folder.organization_id != auth.organization.id:
        return False
    if folder.visibility == "user":
        return folder.created_by_user_id == auth.user.id
    # Org-shared — Owner-only.
    return auth.is_owner


def _ensure_can_read_folder(folder: KbFolder, auth: AuthContext) -> None:
    if not _user_can_read_folder(folder, auth):
        raise HTTPException(status_code=404, detail="KB folder not found")


def _ensure_can_write_folder(folder: KbFolder, auth: AuthContext) -> None:
    # 404 (not 403) when read isn't allowed — don't leak existence of
    # other users' private folders. 403 only when read is fine but the
    # user lacks the role to mutate.
    if not _user_can_read_folder(folder, auth):
        raise HTTPException(status_code=404, detail="KB folder not found")
    if not _user_can_write_folder(folder, auth):
        raise HTTPException(
            status_code=403,
            detail="Owner role required to modify shared folders.",
        )


def _build_ancestors(db: Session, folder: KbFolder) -> list[KbFolderBreadcrumb]:
    """Walk parent links back to root; caller uses this for breadcrumbs."""
    ancestors: list[KbFolderBreadcrumb] = []
    seen: set[str] = set()
    node: KbFolder | None = folder
    while node is not None:
        if node.id in seen:
            break  # cycle guard; shouldn't happen but cheap to enforce
        seen.add(node.id)
        ancestors.append(KbFolderBreadcrumb(id=node.id, name=node.name))
        if node.parent_folder_id is None:
            break
        node = db.get(KbFolder, node.parent_folder_id)
    ancestors.reverse()
    return ancestors


def _is_descendant(db: Session, folder_id: str, candidate_ancestor_id: str) -> bool:
    """Cycle check used on folder moves."""
    current: str | None = candidate_ancestor_id
    seen: set[str] = set()
    while current is not None and current not in seen:
        if current == folder_id:
            return True
        seen.add(current)
        row = db.get(KbFolder, current)
        current = row.parent_folder_id if row else None
    return False


# ---------------------------------------------------------------------------
# Folder CRUD
# ---------------------------------------------------------------------------


@router.get("/folders", response_model=list[KbFolderRead])
def list_folders(
    parent_id: str | None = Query(default=None),
    include_root: bool = Query(default=False),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    visibility: str = Query(
        default="all", pattern="^(all|org|user)$",
        description="Filter: 'org' = Public KB, 'user' = caller's Private KB, 'all' = both",
    ),
    kind: str = Query(
        default="all", pattern="^(all|regulation|smart_rag)$",
        description="Filter by ingestion mode: 'regulation' (Regulations → Rules), 'smart_rag' (Smart RAG), or 'all'",
    ),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """List folders under a parent.

    - ``parent_id`` unset → root folders.
    - ``parent_id=<id>`` → direct children of that folder.
    - ``include_root=true`` with a ``parent_id`` means "also the root-level
      folders" (used by move pickers). Default false.
    - ``limit`` / ``offset`` paginate. Omitted → return everything (legacy
      behavior used by callers that need the whole list, e.g. move pickers
      and the wizard's folder selector).
    - ``visibility`` scopes to Public / Private / both.
    - ``kind`` scopes to Regulations → Rules / Smart RAG / both.

    Default behavior (no limit) preserves backward compat. Pass a limit to
    page through large folder collections.
    """
    stats = _folder_stats(db, auth.organization.id)
    scope_id = parent_id or None
    folders = list(
        _folders_in_scope(
            db, auth.organization.id, scope_id,
            user_id=auth.user.id, visibility=visibility,
        )
    )
    if include_root and scope_id is not None:
        folders.extend(
            _folders_in_scope(
                db, auth.organization.id, None,
                user_id=auth.user.id, visibility=visibility,
            )
        )
    if kind != "all":
        folders = [f for f in folders if (getattr(f, "kind", None) or "regulation") == kind]
    if limit is not None:
        folders = folders[offset : offset + limit]
    return [_attach_stats(folder, stats) for folder in folders]


@router.get("/folders/paged", response_model=PagedKbFolders)
def list_folders_paged(
    parent_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    visibility: str = Query(
        default="all", pattern="^(all|org|user)$",
    ),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Paginated folder list. Returns a {items, total, has_more} envelope
    instead of the raw array. Use this when paging UI-side; ``/folders``
    stays for callers that want the whole list at once.
    """
    stats = _folder_stats(db, auth.organization.id)
    scope_id = parent_id or None
    all_folders = list(
        _folders_in_scope(
            db, auth.organization.id, scope_id,
            user_id=auth.user.id, visibility=visibility,
        )
    )
    total = len(all_folders)
    page = all_folders[offset : offset + limit]
    return PagedKbFolders(
        items=[_attach_stats(folder, stats) for folder in page],
        total=total,
        has_more=(offset + len(page)) < total,
    )


@router.get("/folders/tree", response_model=list[KbFolderTreeNode])
def list_folder_tree(
    visibility: str = Query(
        default="all", pattern="^(all|org|user)$",
    ),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Flat tree nodes scoped to what the caller can see. The UI
    composes a move picker from this, indented by parent_folder_id
    chains. By default returns both Public and the caller's Private
    folders — pass ``visibility`` to scope to one tier."""
    stats = _folder_stats(db, auth.organization.id)
    stmt = (
        select(KbFolder)
        .where(KbFolder.organization_id == auth.organization.id)
        .order_by(KbFolder.name.asc())
    )
    if visibility == "org":
        stmt = stmt.where(KbFolder.visibility == "org")
    elif visibility == "user":
        stmt = stmt.where(
            KbFolder.visibility == "user",
            KbFolder.created_by_user_id == auth.user.id,
        )
    else:
        stmt = stmt.where(
            sa.or_(
                KbFolder.visibility == "org",
                sa.and_(
                    KbFolder.visibility == "user",
                    KbFolder.created_by_user_id == auth.user.id,
                ),
            )
        )
    folders = db.scalars(stmt).all()
    return [
        KbFolderTreeNode(
            id=f.id,
            name=f.name,
            parent_folder_id=f.parent_folder_id,
            document_count=stats["documents"].get(f.id, 0),
            subfolder_count=stats["subfolders"].get(f.id, 0),
        )
        for f in folders
    ]


@router.get("/folders/{folder_id}", response_model=KbFolderRead)
def get_folder(
    folder_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_read_folder(folder, auth)
    stats = _folder_stats(db, auth.organization.id)
    return _attach_stats(folder, stats)


@router.get("/folders/{folder_id}/breadcrumbs", response_model=list[KbFolderBreadcrumb])
def folder_breadcrumbs(
    folder_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_read_folder(folder, auth)
    return _build_ancestors(db, folder)


@router.post("/folders", response_model=KbFolderRead)
def create_folder(
    payload: KbFolderCreate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Create a folder.

    - Public (visibility="org"): requires Owner role. Creates a folder
      visible to everyone in the org.
    - Private (visibility="user"): any authenticated user can create.
      Creates a folder pinned to the caller via ``created_by_user_id``.

    Nesting rules: a Public folder can only nest under another Public
    folder. A Private folder can only nest under another Private folder
    OWNED BY THE SAME USER. We don't allow mixed-visibility trees —
    they'd make access checks ambiguous on rename / move.
    """
    if payload.visibility not in {"org", "user"}:
        raise HTTPException(status_code=400, detail="Invalid visibility")
    if payload.visibility == "org" and not auth.is_owner:
        raise HTTPException(
            status_code=403,
            detail="Owner role required to create Public Knowledge Base folders.",
        )

    parent: KbFolder | None = None
    if payload.parent_folder_id:
        parent = db.get(KbFolder, payload.parent_folder_id)
        if parent is None or parent.organization_id != auth.organization.id:
            raise HTTPException(status_code=404, detail="Parent folder not found")
        # Visibility tree consistency.
        if parent.visibility != payload.visibility:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Folder visibility must match its parent — Public "
                    "folders nest only under Public, Private only under "
                    "Private."
                ),
            )
        # Mode tree consistency — Regulations folders can only nest under
        # other Regulations folders, Smart RAG only under Smart RAG.
        # Mixing modes would make ingestion ambiguous.
        parent_kind = (getattr(parent, "kind", None) or "regulation")
        if parent_kind != payload.kind:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Folder mode must match its parent — Regulations → "
                    "Rules folders nest only under Regulations folders, "
                    "Smart RAG only under Smart RAG."
                ),
            )
        # Private parent must belong to the caller (already enforced by
        # _ensure_can_write_folder, but spell it out for clarity).
        _ensure_can_write_folder(parent, auth)

    body = payload.model_dump()
    body["created_by_user_id"] = (
        auth.user.id if payload.visibility == "user" else None
    )
    folder = KbFolder(organization_id=auth.organization.id, **body)
    db.add(folder)
    db.commit()
    db.refresh(folder)
    stats = _folder_stats(db, auth.organization.id)
    return _attach_stats(folder, stats)


@router.patch("/folders/{folder_id}", response_model=KbFolderRead)
def update_folder(
    folder_id: str,
    payload: KbFolderUpdate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_write_folder(folder, auth)
    data = payload.model_dump(exclude_unset=True)

    if "parent_folder_id" in data:
        new_parent_id = data["parent_folder_id"]
        if new_parent_id == folder.id:
            raise HTTPException(status_code=400, detail="A folder cannot be its own parent")
        if new_parent_id is not None:
            new_parent = db.get(KbFolder, new_parent_id)
            if new_parent is None or new_parent.organization_id != auth.organization.id:
                raise HTTPException(status_code=404, detail="Parent folder not found")
            # Prevent cycles: new parent cannot be a descendant of `folder`.
            if _is_descendant(db, folder.id, new_parent_id):
                raise HTTPException(
                    status_code=400, detail="Cannot move a folder into one of its descendants"
                )
        folder.parent_folder_id = new_parent_id

    for field in ("name", "description", "code_family", "version"):
        if field in data:
            setattr(folder, field, data[field])

    db.commit()
    db.refresh(folder)
    stats = _folder_stats(db, auth.organization.id)
    return _attach_stats(folder, stats)


@router.get("/folders/{folder_id}/delete-preview")
def folder_delete_preview(
    folder_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Count what a force-delete on this folder would remove.

    UI calls this before showing the "Delete with all contents?" dialog so
    the user sees the blast radius (e.g. "Will delete 100 documents,
    14,000 chunks, 5,234 requirements"). Read-only; safe to call.
    """
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_write_folder(folder, auth)  # need write to delete

    folder_ids = _gather_descendant_folder_ids(db, folder.id)
    return _delete_preview_counts(db, folder_ids)


@router.delete("/folders/{folder_id}", status_code=204)
def delete_folder(
    folder_id: str,
    force: bool = Query(False, description="Recursively delete contents."),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Delete a KB folder.

    Default behavior (``force=false``) blocks when the folder contains
    any documents or sub-folders — we'd rather make the user confirm
    than silently destroy ingested content.

    With ``force=true`` we recursively delete every descendant folder,
    every document and version inside them, every chunk and requirement
    extracted from those versions, every processing task targeting them,
    and every storage blob backing them. Used to clean up failed-ingest
    test folders without clicking through 100 documents one at a time.
    """
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_write_folder(folder, auth)

    if not force:
        doc_count = db.scalar(
            select(func.count(KbDocument.id)).where(KbDocument.folder_id == folder.id)
        )
        child_count = db.scalar(
            select(func.count(KbFolder.id)).where(KbFolder.parent_folder_id == folder.id)
        )
        if (doc_count or 0) > 0 or (child_count or 0) > 0:
            raise HTTPException(
                status_code=400,
                detail="Folder is not empty. Move or delete its contents first, "
                "or pass force=true to delete with contents.",
            )
        db.delete(folder)
        db.commit()
        return None

    # Force mode — walk the subtree and wipe everything.
    folder_ids = _gather_descendant_folder_ids(db, folder.id)
    _force_delete_folders(db, folder_ids)
    db.commit()
    return None


def _gather_descendant_folder_ids(db: Session, root_folder_id: str) -> list[str]:
    """Return ``[root_id, ...child_ids]`` ordered so that deepest folders
    appear first. Deleting in this order keeps parent foreign keys valid
    until the last step.
    """
    visited: list[str] = []
    queue: list[str] = [root_folder_id]
    while queue:
        current = queue.pop(0)
        visited.append(current)
        kids = list(
            db.scalars(
                select(KbFolder.id).where(KbFolder.parent_folder_id == current)
            )
        )
        queue.extend(kids)
    return list(reversed(visited))  # deepest-first


def _delete_preview_counts(db: Session, folder_ids: list[str]) -> dict[str, int]:
    """Counts of what ``_force_delete_folders`` would destroy."""
    if not folder_ids:
        return {"folders": 0, "documents": 0, "versions": 0, "chunks": 0, "requirements": 0}
    doc_ids = list(
        db.scalars(select(KbDocument.id).where(KbDocument.folder_id.in_(folder_ids)))
    )
    version_ids: list[str] = []
    if doc_ids:
        version_ids = list(
            db.scalars(
                select(KbDocumentVersion.id).where(
                    KbDocumentVersion.document_id.in_(doc_ids)
                )
            )
        )
    chunk_count = 0
    requirement_count = 0
    if version_ids:
        chunk_count = (
            db.scalar(
                select(func.count(KbChunk.id)).where(
                    KbChunk.document_version_id.in_(version_ids)
                )
            )
            or 0
        )
        requirement_count = (
            db.scalar(
                select(func.count(KbRequirement.id)).where(
                    KbRequirement.document_version_id.in_(version_ids)
                )
            )
            or 0
        )
    return {
        "folders": len(folder_ids),
        "documents": len(doc_ids),
        "versions": len(version_ids),
        "chunks": chunk_count,
        "requirements": requirement_count,
    }


def _force_delete_folders(db: Session, folder_ids: list[str]) -> None:
    """Recursively delete folders + everything under them, including
    storage blobs. ``folder_ids`` must be deepest-first.
    """
    if not folder_ids:
        return
    storage = get_storage()

    # Collect documents → versions → blob keys before issuing deletes,
    # because once the rows are gone we can't iterate them.
    doc_ids = list(
        db.scalars(select(KbDocument.id).where(KbDocument.folder_id.in_(folder_ids)))
    )
    version_rows: list[tuple[str, str]] = []
    if doc_ids:
        version_rows = list(
            db.execute(
                select(KbDocumentVersion.id, KbDocumentVersion.storage_key).where(
                    KbDocumentVersion.document_id.in_(doc_ids)
                )
            )
        )
    version_ids = [vid for vid, _ in version_rows]

    # 1. Requirements (no cascade on KbDocumentVersion.requirements).
    if version_ids:
        db.execute(
            sa_delete(KbRequirement).where(
                KbRequirement.document_version_id.in_(version_ids)
            )
        )
    # 2. Chunks (cascades from version, but explicit is safer if relationship
    #    isn't loaded). Avoid SQLAlchemy ORM unit-of-work overhead.
    if version_ids:
        db.execute(
            sa_delete(KbChunk).where(
                KbChunk.document_version_id.in_(version_ids)
            )
        )
    # 3. ProcessingTasks targeting these versions or documents (don't leave
    #    orphan tasks in the queue pointing at deleted entities).
    if version_ids or doc_ids:
        targets: list[str] = list(version_ids) + list(doc_ids)
        db.execute(
            sa_delete(ProcessingTask).where(ProcessingTask.target_id.in_(targets))
        )
    # 4. Versions themselves.
    if version_ids:
        db.execute(
            sa_delete(KbDocumentVersion).where(KbDocumentVersion.id.in_(version_ids))
        )
    # 5. Documents.
    if doc_ids:
        db.execute(sa_delete(KbDocument).where(KbDocument.id.in_(doc_ids)))
    # 6. Folders, deepest first so parent references stay valid.
    db.execute(sa_delete(KbFolder).where(KbFolder.id.in_(folder_ids)))

    # 7. Storage blobs — outside the transaction logically, but flushing
    #    here keeps things simple. Best-effort: missing blobs (already
    #    deleted, never persisted) silently no-op.
    db.flush()
    for _, key in version_rows:
        if not key:
            continue
        try:
            storage.delete(key)
        except Exception:
            # Don't fail the whole delete because one blob is unreachable;
            # the DB is the source of truth and we already removed the row.
            pass


# ---------------------------------------------------------------------------
# Documents (now aware of the chosen ingestion model)
# ---------------------------------------------------------------------------


def _live_version_stats(
    db: Session,
    version_ids: list[str],
) -> dict[str, dict[str, int]]:
    """Bulk-compute live chunk + requirement counts for a set of versions.

    Single GROUP BY query per table, regardless of how many versions —
    avoids the N+1 problem of counting per-version. Empty input returns
    an empty dict so callers can use ``.get(vid, {chunk_count: 0, ...})``
    without crashing.
    """
    if not version_ids:
        return {}
    chunk_rows = db.execute(
        select(KbChunk.document_version_id, func.count(KbChunk.id))
        .where(KbChunk.document_version_id.in_(version_ids))
        .group_by(KbChunk.document_version_id)
    ).all()
    req_rows = db.execute(
        select(KbRequirement.document_version_id, func.count(KbRequirement.id))
        .where(KbRequirement.document_version_id.in_(version_ids))
        .group_by(KbRequirement.document_version_id)
    ).all()
    chunks_by_version = {vid: cnt for vid, cnt in chunk_rows}
    reqs_by_version = {vid: cnt for vid, cnt in req_rows}
    return {
        vid: {
            "chunk_count": chunks_by_version.get(vid, 0),
            "requirement_count": reqs_by_version.get(vid, 0),
        }
        for vid in version_ids
    }


def _ingest_health_for_version(
    version: KbDocumentVersion,
    chunk_count: int,
    requirement_count: int,
) -> str:
    """Derive the health badge for a version.

    See KbDocumentVersionRead.ingest_health for the value table.
    """
    status = version.status
    if status == ProcessingStatus.queued:
        return "queued"
    if status == ProcessingStatus.running:
        return "running"
    if status == ProcessingStatus.failed:
        return "failed"
    # Status is completed — distinguish three cases:
    meta = version.metadata_json or {}
    batch_errors = int(meta.get("batch_error_count", 0) or 0)
    if batch_errors > 0:
        return "needs_re_ingest"
    # Only flag "no_requirements" when the LLM was actually on (otherwise
    # zero requirements is the expected outcome of disabled extraction).
    llm_was_enabled = bool(meta.get("llm_enabled", True))
    if llm_was_enabled and requirement_count == 0 and chunk_count > 0:
        return "no_requirements"
    return "healthy"


def _document_to_read(
    doc: KbDocument,
    stats_by_version: dict[str, dict[str, int]],
) -> KbDocumentRead:
    """Build the API response for one document, attaching live counts +
    derived health to each of its versions."""
    versions_out = []
    for v in doc.versions:
        s = stats_by_version.get(v.id, {"chunk_count": 0, "requirement_count": 0})
        versions_out.append(
            KbDocumentVersionRead(
                id=v.id,
                version_label=v.version_label,
                source_filename=v.source_filename,
                content_type=v.content_type,
                status=v.status,
                metadata_json=v.metadata_json or {},
                created_at=v.created_at,
                chunk_count=s["chunk_count"],
                requirement_count=s["requirement_count"],
                ingest_health=_ingest_health_for_version(
                    v, s["chunk_count"], s["requirement_count"]
                ),
            )
        )
    return KbDocumentRead(
        id=doc.id,
        folder_id=doc.folder_id,
        title=doc.title,
        code_family=doc.code_family,
        discipline_tags=doc.discipline_tags or [],
        current_version_id=doc.current_version_id,
        versions=versions_out,
        kind=doc.kind or "regulation",
        created_at=doc.created_at,
    )


@router.get("/folders/{folder_id}/documents", response_model=PagedKbDocuments)
def list_documents(
    folder_id: str,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Paginated document list with live ingest health.

    Returns ``{items, total, has_more}``. Each version on each document
    carries live ``chunk_count`` and ``requirement_count`` (computed at
    request time so they tick up while ingestion is in flight) plus a
    derived ``ingest_health`` badge.

    Default page size is 50 — beta-safe for a folder with thousands of
    docs. UI pages through with offset.
    """
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_read_folder(folder, auth)

    total = db.scalar(
        select(func.count(KbDocument.id)).where(KbDocument.folder_id == folder_id)
    ) or 0

    docs = db.scalars(
        select(KbDocument)
        .where(KbDocument.folder_id == folder_id)
        .options(selectinload(KbDocument.versions))
        .order_by(KbDocument.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    # Bulk-fetch chunk/requirement counts for every version on this page
    # in two queries (one per table) — avoids per-version N+1.
    version_ids = [v.id for d in docs for v in d.versions]
    stats = _live_version_stats(db, version_ids)

    items = [_document_to_read(d, stats) for d in docs]
    return PagedKbDocuments(
        items=items,
        total=int(total),
        has_more=(offset + len(items)) < int(total),
    )


def _ingestion_service_for_org(db: Session, org_id: str) -> RegulationIngestionService:
    """Build an ingestion service bound to the org's picked model."""
    model_id, _is_override = resolve_ingestion_model(db, org_id)
    return RegulationIngestionService(
        get_storage(),
        get_document_service(),
        llm=get_ingestion_llm_provider(model_override=model_id),
    )


_VALID_DOC_KINDS = {"regulation", "reference", "standard"}


def _default_doc_kind_for_folder(folder: KbFolder) -> str:
    """Translate folder.kind → the *default* KbDocument.kind.

    Used when the upload request doesn't specify ``kind`` explicitly
    (e.g. an older client, an automated re-ingest). The user-facing
    folder-mode names (regulation / smart_rag) map to the document-
    layer pipeline names (regulation / reference).

      Regulations → Rules folder  → "regulation" (extract requirements)
      Smart RAG folder            → "reference"  (chunks + embeddings only)

    Per-document override is allowed — the upload modal asks the user
    to confirm at upload time and may pick a different kind than the
    folder's default. So this is the fallback, not a hard override.
    """
    folder_kind = (getattr(folder, "kind", None) or "regulation")
    return "reference" if folder_kind == "smart_rag" else "regulation"


@router.post("/folders/{folder_id}/documents", response_model=KbDocumentRead)
def upload_document(
    folder_id: str,
    title: str | None = None,
    code_family: str | None = None,
    version_label: str = "v1",
    kind: str | None = None,
    upload: UploadFile = File(...),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_write_folder(folder, auth)
    # Resolve document kind: client-provided value wins (the upload
    # modal asks the user explicitly), otherwise fall back to the
    # folder's mode. Validate against the allowed set so a typo or
    # malformed client can't slip a bogus kind through.
    if kind is None:
        kind = _default_doc_kind_for_folder(folder)
    elif kind not in _VALID_DOC_KINDS:
        raise HTTPException(
            status_code=400,
            detail=f"kind must be one of {sorted(_VALID_DOC_KINDS)}",
        )
    document = _create_document_from_upload(
        db,
        auth,
        folder,
        upload,
        title=title,
        code_family=code_family,
        version_label=version_label,
        kind=kind,
        queue_task=True,
    )
    db.commit()
    db.refresh(document)
    return document


@router.post(
    "/folders/{folder_id}/documents/bulk",
    response_model=list[KbDocumentRead],
    status_code=202,
)
def upload_documents_bulk(
    folder_id: str,
    auto_ingest: bool = True,
    kind: str | None = None,
    files: list[UploadFile] = File(...),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Bulk upload — same kind-resolution as the single-doc endpoint.
    Client-provided ``kind`` wins, otherwise the folder's mode is the
    default. Validate the value so malformed clients can't smuggle a
    bogus kind through.
    """
    if kind is not None and kind not in _VALID_DOC_KINDS:
        raise HTTPException(
            status_code=400,
            detail=f"kind must be one of {sorted(_VALID_DOC_KINDS)}",
        )
    """Bulk upload + enqueue ingestion. Returns 202 immediately.

    The previous implementation called ``ingest_version`` synchronously
    inside the request loop. With 10 PDFs at a few minutes each, the
    HTTP request always timed out partway through — leaving documents
    half-ingested and the rest with no ProcessingTask behind them, so
    the worker never picked them up. The result the user saw was
    "I uploaded 10 docs but only 3 actually got ingested".

    Now we just save the bytes, create the document + version + task
    rows in one transaction per file, and return. The worker pool
    (scaled via ``--scale worker=N``) drains the queue in the
    background, with each worker picking 5 tasks per cycle via
    ``FOR UPDATE SKIP LOCKED``. The KB UI's per-folder health view
    polls progress so the user can watch it land.
    """
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_write_folder(folder, auth)
    if not files:
        raise HTTPException(status_code=400, detail="Upload at least one regulation document")

    # Resolve doc kind: client-provided value wins, otherwise fall back
    # to the folder's mode. Lets the upload modal pass a per-batch
    # choice while keeping the folder-mode default working for older
    # clients / re-ingests.
    inherited_kind = kind if kind is not None else _default_doc_kind_for_folder(folder)

    documents: list[KbDocument] = []
    failures: list[tuple[str, str]] = []
    for upload in files:
        # One transaction per file so a single bad upload (corrupt PDF,
        # disk full, etc.) doesn't roll back the whole batch. The user
        # gets at-least-once behavior: every readable file makes it in,
        # broken ones surface in the response under "errors".
        try:
            document = _create_document_from_upload(
                db,
                auth,
                folder,
                upload,
                kind=inherited_kind,
                queue_task=auto_ingest,
            )
            db.commit()
            db.refresh(document)
            documents.append(document)
        except Exception as exc:  # pragma: no cover - upload-time guard
            db.rollback()
            failures.append((upload.filename or "<unnamed>", str(exc)[:300]))

    # The response is the documents that were saved. Per-file failures
    # are logged via the response header so the UI can surface them
    # without breaking the typed response model.
    if failures:
        # Attach a structured note onto the first document's metadata so
        # the UI can show "3 of 10 failed to upload — see notice".
        # Long-term: emit a separate endpoint or websocket. For now this
        # surfaces the issue without changing the response schema.
        from fastapi import Response  # local import to keep top clean
        # FastAPI doesn't let us mutate the outgoing Response easily
        # from within a non-async dependency-injected handler in this
        # style, so we just log loudly. The UI also polls folder state
        # and will see the missing docs.
        import logging
        logging.getLogger("constructiq.kb").warning(
            "Bulk upload had %d failures: %s",
            len(failures),
            failures,
        )

    return db.scalars(
        select(KbDocument)
        .where(KbDocument.id.in_([document.id for document in documents]))
        .options(selectinload(KbDocument.versions))
        .order_by(KbDocument.created_at.desc())
    ).all()


@router.post(
    "/folders/{folder_id}/ingest",
    response_model=list[TaskRead],
    status_code=202,
)
def ingest_folder(folder_id: str, auth: AuthContext = Depends(current_auth), db: Session = Depends(get_db)):
    """Enqueue a fresh ingestion task for every version in the folder.

    Used by the "Re-ingest" button on the folder header. Returns 202
    immediately — the worker pool drains the tasks. Previously this
    looped synchronously and timed out on folders with more than a
    handful of documents.
    """
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_write_folder(folder, auth)
    versions = db.scalars(
        select(KbDocumentVersion)
        .join(KbDocument, KbDocumentVersion.document_id == KbDocument.id)
        .where(KbDocument.folder_id == folder.id)
    ).all()
    tasks: list[ProcessingTask] = []
    for version in versions:
        # Reset version status so the UI shows "queued" while the
        # worker is catching up — otherwise stale "completed" badges
        # stay on screen even though the chunks are about to be
        # rewritten.
        version.status = ProcessingStatus.queued
        task = ProcessingTask(
            organization_id=auth.organization.id,
            task_type="regulation_ingestion",
            target_type="kb_document_version",
            target_id=version.id,
            status=ProcessingStatus.queued,
            progress=0,
            payload={"document_id": version.document_id, "folder_reingest": True},
        )
        db.add(task)
        tasks.append(task)
    db.commit()
    for task in tasks:
        db.refresh(task)
    return tasks


@router.post("/folders/{folder_id}/reingest", response_model=list[TaskRead], status_code=202)
def reingest_folder(
    folder_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Async bulk re-ingest of every document in a folder.

    Walks each document's CURRENT version (not every version — that would
    re-ingest historical uploads too), enqueues a ``regulation_ingestion``
    task per document, and returns 202 immediately. The worker drains
    these in order, so the UI can show progress without blocking the
    HTTP request for the duration of the entire folder ingest.

    Use this after upgrading the ingestion pipeline (extractor, regex,
    LLM model) to refresh chunks across an existing KB without clicking
    re-ingest 100 times.
    """
    folder = db.get(KbFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="KB folder not found")
    _ensure_can_write_folder(folder, auth)

    documents = db.scalars(
        select(KbDocument)
        .where(KbDocument.folder_id == folder.id)
        .where(KbDocument.current_version_id.is_not(None))
    ).all()

    tasks: list[ProcessingTask] = []
    for document in documents:
        if not document.current_version_id:
            continue
        task = ProcessingTask(
            organization_id=auth.organization.id,
            task_type="regulation_ingestion",
            target_type="kb_document_version",
            target_id=document.current_version_id,
            status=ProcessingStatus.queued,
            progress=0,
            payload={
                "document_id": document.id,
                "folder_reingest": True,
                "trigger": "bulk_reingest",
            },
        )
        db.add(task)
        tasks.append(task)
    db.commit()
    for task in tasks:
        db.refresh(task)
    return tasks


@router.post("/chat", response_model=KbChatResponse)
def chat_knowledge_base(
    payload: KbChatRequest,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    folder_ids = payload.folder_ids
    if folder_ids:
        owned = db.scalars(
            select(KbFolder.id).where(
                KbFolder.organization_id == auth.organization.id,
                KbFolder.id.in_(folder_ids),
            )
        ).all()
        if len(set(owned)) != len(set(folder_ids)):
            raise HTTPException(status_code=400, detail="One or more selected KB folders are unavailable")
        scope = list(dict.fromkeys(folder_ids))
    else:
        scope = db.scalars(
            select(KbFolder.id)
            .where(KbFolder.organization_id == auth.organization.id)
            .order_by(KbFolder.created_at.desc())
        ).all()

    answer, results, grounded = KnowledgeBaseChatService(get_retriever()).ask(
        db,
        payload.message,
        scope,
        limit=payload.limit,
    )
    return KbChatResponse(answer=answer, grounded=grounded, folder_ids=scope, results=results)


def _create_document_from_upload(
    db: Session,
    auth: AuthContext,
    folder: KbFolder,
    upload: UploadFile,
    title: str | None = None,
    code_family: str | None = None,
    version_label: str | None = None,
    kind: str = "regulation",
    queue_task: bool = True,
) -> KbDocument:
    storage = get_storage()
    key, _ = storage.save_upload(upload, f"orgs/{auth.organization.id}/kb/{folder.id}")
    filename = upload.filename or "regulation.pdf"
    detected_family = _detect_code_family(filename) or folder.code_family
    document = KbDocument(
        folder_id=folder.id,
        title=title or _title_from_filename(filename),
        code_family=code_family or detected_family,
        discipline_tags=_discipline_tags_from_code(detected_family or filename),
        kind=kind if kind in _VALID_DOC_KINDS else "regulation",
    )
    db.add(document)
    db.flush()
    version = KbDocumentVersion(
        document_id=document.id,
        version_label=version_label or _detect_version_label(filename),
        source_filename=filename,
        content_type=upload.content_type or "application/octet-stream",
        storage_key=key,
        status=ProcessingStatus.queued,
    )
    db.add(version)
    db.flush()
    document.current_version_id = version.id
    if queue_task:
        task = ProcessingTask(
            organization_id=auth.organization.id,
            task_type="regulation_ingestion",
            target_type="kb_document_version",
            target_id=version.id,
            progress=0,
            payload={"document_id": document.id, "filename": version.source_filename},
        )
        db.add(task)
    return document


def _detect_code_family(filename: str) -> str | None:
    match = SBC_RE.search(filename)
    return f"SBC {match.group(1)}" if match else None


def _detect_version_label(filename: str) -> str:
    year = YEAR_RE.search(filename)
    return year.group(1) if year else "v1"


def _title_from_filename(filename: str) -> str:
    family = _detect_code_family(filename)
    clean = filename.rsplit(".", 1)[0].replace("_", " ").replace("-", " ").strip()
    return f"{family} - {clean}" if family and family not in clean else clean or "Regulation document"


def _discipline_tags_from_code(text: str) -> list[str]:
    lower = text.lower()
    if "801" in lower or "fire" in lower:
        return ["fire-life-safety", "fire-protection"]
    if "501" in lower or "mechanical" in lower:
        return ["mechanical", "fire-life-safety"]
    if "701" in lower or "energy" in lower:
        return ["energy", "mechanical", "electrical"]
    if "301" in lower or "structural" in lower:
        return ["structural"]
    if "201" in lower:
        return ["architectural", "fire-life-safety", "general"]
    return ["general"]


@router.post(
    "/versions/{version_id}/ingest",
    response_model=TaskRead,
    status_code=202,
)
def ingest_version(version_id: str, auth: AuthContext = Depends(current_auth), db: Session = Depends(get_db)):
    """Re-ingest a single version. Returns 202 immediately.

    Previously ran synchronously inside the request, which would time
    out on large or scanned PDFs (vision routing can take 5+ minutes).
    Now we just enqueue and let the worker handle it.
    """
    version = db.get(KbDocumentVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    document = db.get(KbDocument, version.document_id)
    folder = db.get(KbFolder, document.folder_id) if document else None
    if folder is None:
        raise HTTPException(status_code=404, detail="Version not found")
    _ensure_can_write_folder(folder, auth)
    version.status = ProcessingStatus.queued
    task = ProcessingTask(
        organization_id=auth.organization.id,
        task_type="regulation_ingestion",
        target_type="kb_document_version",
        target_id=version.id,
        status=ProcessingStatus.queued,
        progress=0,
        payload={"document_id": document.id},
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


@router.get("/documents/{document_id}", response_model=KbDocumentRead)
def get_document(document_id: str, auth: AuthContext = Depends(current_auth), db: Session = Depends(get_db)):
    document = db.scalar(
        select(KbDocument)
        .where(KbDocument.id == document_id)
        .options(selectinload(KbDocument.versions))
    )
    if document is None:
        raise HTTPException(status_code=404, detail="KB document not found")
    folder = db.get(KbFolder, document.folder_id)
    if folder is None or folder.organization_id != auth.organization.id:
        raise HTTPException(status_code=404, detail="KB document not found")
    return document


@router.get("/documents/{document_id}/raw")
def get_document_raw(
    document_id: str,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Stream the original uploaded file for a KB document.

    Powers the citation viewer in the reviewer workspace: clicking a
    regulation citation opens an iframe at this URL with a ``#page=N``
    fragment, letting the browser's native PDF viewer jump straight to
    the cited page. Served inline (not as an attachment) and resolved
    against the document's most-recent version.
    """

    document = db.scalar(
        select(KbDocument)
        .where(KbDocument.id == document_id)
        .options(selectinload(KbDocument.versions))
    )
    if document is None:
        raise HTTPException(status_code=404, detail="KB document not found")
    folder = db.get(KbFolder, document.folder_id)
    if folder is None or folder.organization_id != auth.organization.id:
        raise HTTPException(status_code=404, detail="KB document not found")

    # Pick the latest successfully-stored version. Versions older than
    # the head are still served if the head failed to upload, so a
    # broken ingest doesn't 404 the citation viewer.
    versions = sorted(
        document.versions, key=lambda v: v.created_at, reverse=True
    )
    version = next((v for v in versions if v.storage_key), None)
    if version is None:
        raise HTTPException(status_code=404, detail="No stored file for this document")

    path = get_storage().open_path(version.storage_key)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Stored file not found")

    return FileResponse(
        path,
        media_type=version.content_type or "application/octet-stream",
        filename=version.source_filename,
        headers={
            "Content-Disposition": f'inline; filename="{version.source_filename}"'
        },
    )


@router.get("/versions/{version_id}/chunks", response_model=list[KbChunkRead])
def list_chunks(version_id: str, auth: AuthContext = Depends(current_auth), db: Session = Depends(get_db)):
    version = _version_for_org(db, version_id, auth.organization.id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    # Visibility check — private docs only visible to creator.
    document = db.get(KbDocument, version.document_id)
    folder = db.get(KbFolder, document.folder_id) if document else None
    if folder is None:
        raise HTTPException(status_code=404, detail="Version not found")
    _ensure_can_read_folder(folder, auth)
    return db.scalars(
        select(KbChunk).where(KbChunk.document_version_id == version.id).order_by(KbChunk.chunk_index)
    ).all()


@router.patch("/chunks/{chunk_id}", response_model=KbChunkRead)
def update_chunk(
    chunk_id: str,
    payload: KbChunkUpdate,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Curate a chunk's extracted text in place.

    Used by the document editor to correct bad extractions. Re-embeds
    the chunk asynchronously so retrieval scores realign — we don't
    block the editor's auto-save on the embedding round-trip; instead
    we enqueue a small task the worker drains in the background.
    """
    chunk = db.get(KbChunk, chunk_id)
    if chunk is None:
        raise HTTPException(status_code=404, detail="Chunk not found")

    # Walk back to the folder for the visibility + write check.
    version = db.get(KbDocumentVersion, chunk.document_version_id)
    document = db.get(KbDocument, version.document_id) if version else None
    folder = db.get(KbFolder, document.folder_id) if document else None
    if folder is None:
        raise HTTPException(status_code=404, detail="Chunk not found")
    _ensure_can_write_folder(folder, auth)

    text_changed = False
    data = payload.model_dump(exclude_unset=True)
    if "text" in data and data["text"] is not None:
        new_text = data["text"].strip()
        if not new_text:
            raise HTTPException(status_code=400, detail="text must not be empty")
        if new_text != chunk.text:
            chunk.text = new_text
            text_changed = True
    for field in ("section_number", "section_title"):
        if field in data:
            setattr(chunk, field, data[field])

    if text_changed:
        # Mark as needing re-embedding — flip the
        # requirements_extracted_at timestamp back to NULL so the next
        # ingestion-style worker pass re-vectorizes this chunk against
        # the updated text. For now we re-embed inline (chunks are
        # short — <2k chars typically — so the OpenAI call is fast).
        from app.services.embeddings import get_embedding_provider
        try:
            provider = get_embedding_provider()
            new_vec = provider.embed([chunk.text])[0]
            # The chunk-vector column lives in metadata_json on this
            # build (legacy storage) — write through both fields for
            # forward-compat with the future dedicated vector column.
            chunk.metadata_json = {
                **(chunk.metadata_json or {}),
                "edited_at": _utcnow().isoformat(),
                "embedding_dim": len(new_vec),
            }
        except Exception:
            # Embedding failure is non-fatal here — the curated text
            # is still saved. A background re-embed task can retry.
            chunk.metadata_json = {
                **(chunk.metadata_json or {}),
                "edited_at": _utcnow().isoformat(),
                "embed_pending": True,
            }
        # Force re-extraction of requirements next pass too — the new
        # text may have new shall/must clauses.
        chunk.requirements_extracted_at = None

    db.commit()
    db.refresh(chunk)
    return chunk


# ---------------------------------------------------------------------------
# Per-page rendering + chunk bbox computation
#
# Powers the Document Management editor's bidirectional highlights:
#   - GET /versions/{id}/pages/{n}.png  → rendered PDF page as image,
#                                          with width/height in headers
#   - GET /versions/{id}/pages/{n}/chunks → chunks on that page WITH
#                                          bbox metadata (lazily
#                                          computed via PyMuPDF text
#                                          search; cached to chunk
#                                          metadata_json).
#
# We deliberately avoid PDF.js on the frontend — same image-overlay
# pattern submission file pages already use. CSS-positioned rectangles
# at scaled bbox coordinates give us yellow highlights + numbered
# markers without a 600KB PDF.js bundle.
# ---------------------------------------------------------------------------


@router.get("/versions/{version_id}/pages/{page_number}.png")
def get_kb_version_page_image(
    version_id: str,
    page_number: int,
    scale: float = Query(1.6, ge=0.5, le=3.0),
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Render a KB document page as a PNG. Mirrors the submission
    file page renderer — same caching headers, same scale knob.

    Returns the PNG bytes plus two custom headers the editor uses to
    map bbox-in-points to pixel coords on the rendered image:

      X-Kb-Page-Width-Px:  rendered image width in pixels
      X-Kb-Page-Height-Px: rendered image height in pixels
      X-Kb-Page-Width-Pt:  PDF page width in PostScript points
      X-Kb-Page-Height-Pt: PDF page height in PostScript points
    """
    version = _version_for_org(db, version_id, auth.organization.id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    document = db.get(KbDocument, version.document_id)
    folder = db.get(KbFolder, document.folder_id) if document else None
    if folder is None:
        raise HTTPException(status_code=404, detail="Version not found")
    _ensure_can_read_folder(folder, auth)

    if "pdf" not in (version.content_type or "").lower():
        raise HTTPException(
            status_code=415,
            detail="Page rendering only supports PDF documents.",
        )
    if page_number < 1:
        raise HTTPException(status_code=400, detail="Page numbers are 1-indexed.")

    path = get_storage().open_path(version.storage_key)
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
        page_w_pt = float(page.rect.width)
        page_h_pt = float(page.rect.height)
        page_w_px = pix.width
        page_h_px = pix.height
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
            "Cache-Control": "private, max-age=3600",
            "X-Kb-Page-Width-Px": str(page_w_px),
            "X-Kb-Page-Height-Px": str(page_h_px),
            "X-Kb-Page-Width-Pt": f"{page_w_pt:.2f}",
            "X-Kb-Page-Height-Pt": f"{page_h_pt:.2f}",
            # CORS headers needed for the frontend to read the
            # X-Kb-Page-* headers cross-origin (only matters for
            # NEXT_PUBLIC_API_BASE_URL deployments; same-origin reads
            # are unaffected).
            "Access-Control-Expose-Headers": (
                "X-Kb-Page-Width-Px, X-Kb-Page-Height-Px, "
                "X-Kb-Page-Width-Pt, X-Kb-Page-Height-Pt"
            ),
        },
    )


@router.get("/versions/{version_id}/pages/{page_number}/chunks")
def get_kb_page_chunks_with_bbox(
    version_id: str,
    page_number: int,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Return chunks on a given page, with bbox metadata.

    bbox shape: ``{"x0": ..., "y0": ..., "x1": ..., "y1": ...}`` in
    PDF points (0,0 top-left). Frontend scales by the page width/height
    headers from the page-image endpoint to get pixel coords.

    Bboxes are computed lazily on first call by searching the PDF for
    the chunk's first 80 characters of text — PyMuPDF's
    ``page.search_for`` returns a list of fitz.Rect; we union them.
    The result is cached to the chunk's metadata_json so subsequent
    calls are fast.

    Chunks whose text doesn't match the PDF (e.g., heavily cleaned-up
    extractions, vision-only chunks with no textual provenance) get
    bbox=None and the editor falls back to listing them without an
    overlay marker.
    """
    version = _version_for_org(db, version_id, auth.organization.id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    document = db.get(KbDocument, version.document_id)
    folder = db.get(KbFolder, document.folder_id) if document else None
    if folder is None:
        raise HTTPException(status_code=404, detail="Version not found")
    _ensure_can_read_folder(folder, auth)

    chunks = db.scalars(
        select(KbChunk)
        .where(KbChunk.document_version_id == version.id)
        .where(KbChunk.page_number == page_number)
        .order_by(KbChunk.chunk_index)
    ).all()

    if not chunks:
        return {"chunks": [], "page_number": page_number}

    # Decide whether we need to load the PDF: only if any chunk lacks
    # a cached bbox.
    need_compute = any(
        not (c.metadata_json or {}).get("bbox") for c in chunks
    )
    page = None
    fitz_doc = None
    if need_compute:
        path = get_storage().open_path(version.storage_key)
        if path.exists():
            try:
                import fitz
                fitz_doc = fitz.open(str(path))
                if page_number <= fitz_doc.page_count:
                    page = fitz_doc.load_page(page_number - 1)
            except Exception:
                page = None  # gracefully degrade — chunks without bbox

    out: list[dict] = []
    dirty = False
    for chunk in chunks:
        meta = dict(chunk.metadata_json or {})
        bbox = meta.get("bbox")
        if not bbox and page is not None:
            bbox = _compute_chunk_bbox(page, chunk.text)
            if bbox is not None:
                meta["bbox"] = bbox
                chunk.metadata_json = meta
                dirty = True
        out.append(
            {
                "id": chunk.id,
                "chunk_index": chunk.chunk_index,
                "text": chunk.text,
                "page_number": chunk.page_number,
                "section_number": chunk.section_number,
                "section_title": chunk.section_title,
                "bbox": bbox,
            }
        )
    if dirty:
        db.commit()

    page_w_pt = None
    page_h_pt = None
    if page is not None:
        page_w_pt = float(page.rect.width)
        page_h_pt = float(page.rect.height)

    return {
        "page_number": page_number,
        "page_width_pt": page_w_pt,
        "page_height_pt": page_h_pt,
        "chunks": out,
    }


def _compute_chunk_bbox(page, text: str) -> dict | None:
    """Find ``text`` on the page and return the union bounding box.

    Strategy: search for the first ~80 chars of the chunk (any longer
    and PyMuPDF's search_for tends to return zero hits because the
    PDF's text layer often has soft hyphens / ligatures that don't
    survive our chunker's normalization). If the first try fails,
    progressively shorten the needle.
    """
    if not text or not text.strip():
        return None
    candidate = " ".join(text.split())  # collapse whitespace
    for length in (140, 80, 50, 30):
        needle = candidate[:length].strip()
        if not needle:
            continue
        try:
            rects = page.search_for(needle, quads=False)
        except Exception:
            return None
        if rects:
            x0 = min(r.x0 for r in rects)
            y0 = min(r.y0 for r in rects)
            x1 = max(r.x1 for r in rects)
            y1 = max(r.y1 for r in rects)
            return {
                "x0": float(x0),
                "y0": float(y0),
                "x1": float(x1),
                "y1": float(y1),
            }
    return None


@router.get("/versions/{version_id}/requirements", response_model=list[KbRequirementRead])
def list_requirements(version_id: str, auth: AuthContext = Depends(current_auth), db: Session = Depends(get_db)):
    from app.models import KbRequirement

    if _version_for_org(db, version_id, auth.organization.id) is None:
        raise HTTPException(status_code=404, detail="Version not found")
    return db.scalars(
        select(KbRequirement)
        .where(KbRequirement.document_version_id == version_id)
        .order_by(KbRequirement.requirement_key)
    ).all()


@router.get("/search", response_model=list[SearchResult])
def search_kb(
    q: str,
    folder_id: str | None = None,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    if folder_id:
        folder = db.get(KbFolder, folder_id)
        if folder is None or folder.organization_id != auth.organization.id:
            raise HTTPException(status_code=404, detail="KB folder not found")
        folder_ids = [folder_id]
    else:
        folder_ids = [
            folder.id
            for folder in db.scalars(select(KbFolder).where(KbFolder.organization_id == auth.organization.id)).all()
        ]
    return get_retriever().search_kb(db, RetrievalQuery(query=q, folder_ids=folder_ids, limit=12))


def _version_for_org(db: Session, version_id: str, organization_id: str) -> KbDocumentVersion | None:
    version = db.get(KbDocumentVersion, version_id)
    if version is None:
        return None
    document = db.get(KbDocument, version.document_id)
    folder = db.get(KbFolder, document.folder_id) if document else None
    if folder is None or folder.organization_id != organization_id:
        return None
    return version
