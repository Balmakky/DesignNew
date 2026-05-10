from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_auth
from app.core.config import settings
from app.db.session import get_db
from app.models import AppSetting
from app.schemas import (
    IngestionModelConfig,
    IngestionModelOption,
    IngestionModelUpdate,
    SystemConfigRead,
)
from app.services.auth import AuthContext
from app.services.embeddings import get_embedding_provider
from app.services.llm import (
    INGESTION_MODEL_CATALOG,
    INGESTION_MODEL_SETTING_KEY,
    get_ingestion_llm_provider,
    get_llm_provider,
    is_valid_ingestion_model_id,
    resolve_ingestion_model,
)
from app.services.reranker import get_reranker

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/config", response_model=SystemConfigRead)
def system_config(
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(current_auth),
) -> SystemConfigRead:
    llm = get_llm_provider()
    # Surface the org-resolved ingestion model (admin override if set, env
    # default otherwise) so the Settings > Status card shows what new
    # uploads will actually use.
    resolved_model, _ = resolve_ingestion_model(db, auth.organization.id)
    ingestion_llm = get_ingestion_llm_provider(model_override=resolved_model)
    embedder = get_embedding_provider()
    reranker = get_reranker()
    return SystemConfigRead(
        llm_provider=llm.label,
        llm_enabled=llm.is_enabled,
        llm_model=llm.label,
        ingestion_llm_model=ingestion_llm.label,
        ingestion_batch_size=settings.ingestion_batch_size,
        document_adapter="local-document-service",
        storage_adapter="local-object-storage",
        embedding_provider=embedder.label,
        embedding_dimensions=embedder.dimensions,
        retriever_reranker=reranker.label,
        retriever_rrf_k=settings.retriever_rrf_k,
    )


# ---------------------------------------------------------------------------
# Ingestion model picker (Settings > Ingestion)
# ---------------------------------------------------------------------------


def _catalog_options() -> list[IngestionModelOption]:
    # The catalog is a list of plain dicts in app.services.llm so the module
    # stays Pydantic-free for quick imports. Cast it into schemas here.
    return [
        IngestionModelOption(
            id=str(opt["id"]),
            label=str(opt["label"]),
            description=str(opt["description"]),
            tier=str(opt["tier"]),  # type: ignore[arg-type]
            cost_rank=int(opt["cost_rank"]),
        )
        for opt in INGESTION_MODEL_CATALOG
    ]


@router.get("/ingestion-model", response_model=IngestionModelConfig)
def get_ingestion_model(
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(current_auth),
) -> IngestionModelConfig:
    """Return the picker config — catalog + the current effective model."""
    current_model, is_override = resolve_ingestion_model(db, auth.organization.id)
    provider = settings.llm_provider.lower()
    return IngestionModelConfig(
        provider=provider,
        current_model=current_model,
        is_override=is_override,
        env_default=settings.anthropic_ingestion_model,
        options=_catalog_options(),
    )


@router.put("/ingestion-model", response_model=IngestionModelConfig)
def set_ingestion_model(
    payload: IngestionModelUpdate,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(current_auth),
) -> IngestionModelConfig:
    """Write (or clear) the admin override for the ingestion model.

    ``model_id=null`` removes the override and falls back to the env default.
    Any non-null ``model_id`` must match an entry in ``INGESTION_MODEL_CATALOG``;
    we refuse arbitrary strings so the picker UI and the backend stay in
    lockstep.
    """
    org_id = auth.organization.id
    row = db.scalar(
        select(AppSetting).where(
            AppSetting.organization_id == org_id,
            AppSetting.key == INGESTION_MODEL_SETTING_KEY,
        )
    )

    if payload.model_id is None:
        if row is not None:
            db.delete(row)
            db.commit()
        return get_ingestion_model(db=db, auth=auth)  # type: ignore[return-value]

    if not is_valid_ingestion_model_id(payload.model_id):
        raise HTTPException(
            status_code=400,
            detail=f"Unknown ingestion model id '{payload.model_id}'. "
            "Pick one of the values returned by GET /api/system/ingestion-model.",
        )

    if row is None:
        row = AppSetting(
            organization_id=org_id,
            key=INGESTION_MODEL_SETTING_KEY,
            value=payload.model_id,
        )
        db.add(row)
    else:
        row.value = payload.model_id
    db.commit()

    return get_ingestion_model(db=db, auth=auth)  # type: ignore[return-value]
