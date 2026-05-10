"""Smart DB bootstrap + upgrade — used as the Fly release_command.

The historical alembic migrations (0001 through 0014) were authored
incrementally over the project's life. At some point, ``0001_initial_
schema`` was regenerated against the current model set, which means
it now creates tables with columns later migrations also try to
add — making them fail with DuplicateColumn on a fresh database.

Fix: on a fresh DB (no ``alembic_version`` table), skip the broken
incremental replay entirely. Use ``Base.metadata.create_all`` to
materialize the current schema directly from the SQLAlchemy models,
then ``alembic stamp head`` so every future deploy can run
``alembic upgrade head`` cleanly to apply only the migrations that
were created *after* the regeneration.

On an existing DB, behaviour is unchanged: run
``alembic upgrade head`` normally.

Why not just fix every migration to be idempotent? Two reasons:
  1. There are ~14 historical migrations; patching each takes time
     and risks subtle ordering bugs.
  2. The right invariant is "fresh DB matches the regenerated 0001
     schema" — which ``create_all`` enforces directly. Replaying
     migrations on top of that would just be busywork.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Add /app/apps/api to sys.path so `from app.db ...` resolves
# regardless of where this script is invoked from.
SCRIPT_DIR = Path(__file__).resolve().parent
API_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(API_DIR))

from sqlalchemy import inspect, text  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.db.session import engine  # noqa: E402
from app.db.base import Base  # noqa: E402

# Importing app.models populates Base.metadata with every model class
# (mappers register on import). This must happen *before* create_all.
from app import models as _models  # noqa: F401, E402

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("upgrade_db")


def main() -> None:
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())

    alembic_ini = API_DIR / "alembic.ini"
    cfg = Config(str(alembic_ini))

    if "alembic_version" not in table_names:
        # Fresh DB. Materialize the current schema directly from
        # models, then mark every migration as applied so future
        # deploys only run new migrations on top.
        log.info("→ Fresh DB detected.")

        # pgvector extension must exist before tables with Vector
        # columns are created. ``CREATE EXTENSION IF NOT EXISTS`` is
        # idempotent, so this is safe to run on every cold start.
        if engine.dialect.name == "postgresql":
            with engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            log.info("→ pgvector extension verified.")

        log.info("→ Running Base.metadata.create_all (current schema).")
        Base.metadata.create_all(engine)

        log.info("→ Stamping alembic to head.")
        command.stamp(cfg, "head")

        log.info("→ DB bootstrapped.")
        return

    # Existing DB — standard alembic upgrade path.
    log.info("→ Existing DB — running alembic upgrade head.")
    command.upgrade(cfg, "head")
    log.info("→ Migrations applied.")


if __name__ == "__main__":
    main()
