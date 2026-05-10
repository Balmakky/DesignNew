import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.api import (
    admin,
    assistant,
    auth,
    kb,
    org,
    projects,
    rfis,
    submissions,
    system,
    tasks,
)
from app.core.config import settings
from app.db.base import Base
from app.db.session import engine
from app.services.auth import get_or_create_dev_context
from app.db.session import SessionLocal

log = logging.getLogger("constructiq.startup")


# Sentry — initialised before FastAPI is constructed so request errors
# get captured. SENTRY_DSN empty in dev → SDK is a no-op.
if settings.sentry_dsn:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            environment=settings.sentry_environment,
            traces_sample_rate=settings.sentry_traces_sample_rate,
            send_default_pii=False,  # we don't want emails in event payloads
            integrations=[FastApiIntegration(), SqlalchemyIntegration()],
        )
        log.info("Sentry initialised (env=%s)", settings.sentry_environment)
    except ImportError:
        log.warning(
            "SENTRY_DSN is set but sentry_sdk is not installed — "
            "errors won't be captured."
        )

app = FastAPI(
    title="ConstructIQ Compliance API",
    version="0.1.0",
    description="AI-assisted construction design analysis and compliance review platform.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix="/api")
app.include_router(kb.router, prefix="/api")
app.include_router(tasks.router, prefix="/api")
app.include_router(system.router, prefix="/api")
app.include_router(admin.router, prefix="/api")
# V2 routes (Track T1)
app.include_router(projects.router, prefix="/api")
app.include_router(projects.jurisdictions_router, prefix="/api")
app.include_router(projects.code_editions_router, prefix="/api")
app.include_router(submissions.router, prefix="/api")
app.include_router(submissions.findings_router, prefix="/api")
app.include_router(rfis.router, prefix="/api")
app.include_router(org.router, prefix="/api")
app.include_router(org.public_router, prefix="/api")
app.include_router(assistant.router, prefix="/api")


@app.on_event("startup")
def startup() -> None:
    # SQLite dev/test uses create_all for convenience (no Alembic).
    # Postgres schema is owned by Alembic migrations — create_all would
    # race with `alembic upgrade` and leave tables half-applied.
    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine)
    try:
        with SessionLocal() as db:
            get_or_create_dev_context(db)
    except (OperationalError, ProgrammingError) as exc:
        # First boot before `alembic upgrade head`: tables don't exist yet.
        # Don't crash the app — let the operator run migrations, then the
        # dev context will be created lazily on first auth request.
        log.warning(
            "Skipping dev context bootstrap — schema not ready yet "
            "(run `alembic upgrade head`). Detail: %s",
            exc.orig if hasattr(exc, "orig") else exc,
        )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Kubernetes / Fly.io style health endpoint. Same payload as
    /health — separate path so the platform can hit /healthz without
    routing collisions on /api/health."""
    return {"status": "ok"}
