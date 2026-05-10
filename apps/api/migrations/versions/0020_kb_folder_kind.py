"""KB folder ingestion mode — Regulations → Rules vs Smart RAG.

Revision ID: 0020_kb_folder_kind
Revises: 0019_kb_visibility
Create Date: 2026-05-10

Adds ``kind`` to ``kb_folders``:
  - "regulation" (default) — folders running the structured pipeline
    that extracts normative requirements (shall/must/may) into
    ``kb_requirements``. The review engine retrieves these to write
    findings.
  - "smart_rag" — folders running the retrieval-only pipeline. Chunks
    + embeddings only, no requirement extraction. Used for project
    briefs, design narratives, internal handbooks, etc.

Existing folders backfill to ``kind = "regulation"`` to preserve the
historical behaviour. The application UI now scopes the Knowledge Hub
to one mode at a time via tabs at the top of the page.

Idempotent — same pattern as 0019.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0020_kb_folder_kind"
down_revision = "0019_kb_visibility"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("kb_folders")}

    if "kind" not in cols:
        op.add_column(
            "kb_folders",
            sa.Column(
                "kind",
                sa.String(length=16),
                nullable=False,
                server_default="regulation",
            ),
        )
        # Once the backfill settles, the app layer is the source of
        # truth for the default — it depends on which tab the user is
        # creating the folder from. Drop the server default to avoid
        # silently overriding application intent.
        with op.batch_alter_table("kb_folders") as batch_op:
            batch_op.alter_column("kind", server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("kb_folders") as batch_op:
        batch_op.drop_column("kind")
