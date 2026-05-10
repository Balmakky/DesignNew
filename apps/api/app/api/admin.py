"""Admin-scoped endpoints for retrieval maintenance.

Ships the re-embed backfill: after upgrading the embedding provider or
changing the vector dimensions, call `POST /api/admin/reembed` to recompute
vectors for existing chunks and requirements in-place. This is idempotent
and safe to re-run.
"""

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_auth
from app.db.session import get_db
from app.models import KbChunk, KbDocument, KbDocumentVersion, KbFolder, KbRequirement
from app.schemas import ReembedRequest, ReembedSummary, ReseedPredicatesSummary
from app.seed import SAMPLES as SAMPLE_REQUIREMENTS
from app.services.auth import AuthContext
from app.services.embeddings import get_embedding_provider
from app.services.ingestion import _is_postgres, _persist_pgvector

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/reembed", response_model=ReembedSummary)
def reembed(
    payload: ReembedRequest,
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
) -> ReembedSummary:
    embedder = get_embedding_provider()

    # Scope versions to the caller's organization via folder → organization.
    version_stmt = (
        select(KbDocumentVersion)
        .join(KbDocument, KbDocumentVersion.document_id == KbDocument.id)
        .join(KbFolder, KbDocument.folder_id == KbFolder.id)
        .where(KbFolder.organization_id == auth.organization.id)
    )
    if payload.document_version_ids:
        version_stmt = version_stmt.where(KbDocumentVersion.id.in_(payload.document_version_ids))
    if payload.folder_ids:
        version_stmt = version_stmt.where(KbDocument.folder_id.in_(payload.folder_ids))

    version_ids = [v.id for v in db.scalars(version_stmt).all()]
    if not version_ids:
        return ReembedSummary(
            chunks_updated=0,
            requirements_updated=0,
            embedding_provider=embedder.label,
            embedding_dimensions=embedder.dimensions,
            pgvector_persisted=_is_postgres(db),
        )

    chunks = (
        db.scalars(select(KbChunk).where(KbChunk.document_version_id.in_(version_ids)))
        .all()
    )
    chunk_vectors: list[list[float]] = []
    if chunks:
        chunk_vectors = embedder.embed_batch(chunk.text or "" for chunk in chunks)
        for chunk, vector in zip(chunks, chunk_vectors):
            chunk.metadata_json = {
                **(chunk.metadata_json or {}),
                "embedding": vector,
                "embedding_provider": embedder.label,
            }

    requirements = (
        db.scalars(select(KbRequirement).where(KbRequirement.document_version_id.in_(version_ids)))
        .all()
    )
    req_vectors: list[list[float]] = []
    if requirements:
        req_vectors = embedder.embed_batch(
            f"{req.summary}\n{req.normative_text}" for req in requirements
        )
        for req, vector in zip(requirements, req_vectors):
            req.applicability = {**(req.applicability or {}), "_embedding": vector}

    db.flush()
    _persist_pgvector(db, "kb_chunks", {c.id: v for c, v in zip(chunks, chunk_vectors)})
    _persist_pgvector(db, "kb_requirements", {r.id: v for r, v in zip(requirements, req_vectors)})
    db.commit()

    return ReembedSummary(
        chunks_updated=len(chunks),
        requirements_updated=len(requirements),
        embedding_provider=embedder.label,
        embedding_dimensions=embedder.dimensions,
        pgvector_persisted=_is_postgres(db),
    )


@router.post("/reseed-predicates", response_model=ReseedPredicatesSummary)
def reseed_predicates(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
) -> ReseedPredicatesSummary:
    """Attach sample applicability predicates to KB requirements in-place.

    After an existing environment upgrades to T2, any previously-seeded sample
    requirements have an empty ``applicability_predicate`` and the verifier
    has nothing to decide on. This endpoint walks the sample list and, for
    each requirement whose key matches, sets its predicate if empty. It never
    overwrites a hand-authored predicate.
    """
    by_key = {s.requirement_key: s for s in SAMPLE_REQUIREMENTS}

    # Scope to the caller's organization.
    req_stmt = (
        select(KbRequirement)
        .join(KbDocumentVersion, KbRequirement.document_version_id == KbDocumentVersion.id)
        .join(KbDocument, KbDocumentVersion.document_id == KbDocument.id)
        .join(KbFolder, KbDocument.folder_id == KbFolder.id)
        .where(KbFolder.organization_id == auth.organization.id)
        .where(KbRequirement.requirement_key.in_(list(by_key.keys())))
    )
    requirements = db.scalars(req_stmt).all()
    present_keys = {req.requirement_key for req in requirements}

    updated = 0
    skipped = 0
    for req in requirements:
        sample = by_key[req.requirement_key]
        if not req.applicability_predicate:
            req.applicability_predicate = sample.predicate
            updated += 1
        else:
            skipped += 1
    db.commit()

    missing = sorted(set(by_key.keys()) - present_keys)
    return ReseedPredicatesSummary(updated=updated, skipped=skipped, missing=missing)
