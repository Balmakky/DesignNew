"""KB folder tree + per-org app settings.

Revision ID: 0005_kb_tree_and_settings
Revises: 0004_citation_grounding
Create Date: 2026-04-24

Two additive changes, safe to re-run:

1. ``kb_folders.parent_folder_id`` (nullable, self-FK). Existing rows stay
   at the root. The Knowledge Hub UI renders a card grid with breadcrumb
   navigation; nesting is enforced at the API layer (no cycles), not at
   the DB layer.

2. ``app_settings`` — a tiny key/value table per organization. Its first
   tenant is the global ingestion model picker: rows with
   key=``ingestion_anthropic_model`` override the env default for all
   newly uploaded KB documents in that org.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0005_kb_tree_and_settings"
down_revision = "0004_citation_grounding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- KB folder tree -----------------------------------------------------
    # SQLite can't add a FK constraint to an existing column via a plain
    # ADD COLUMN, so we add the column bare and let SQLAlchemy's ORM layer
    # enforce the relationship. Postgres is fine either way.
    with op.batch_alter_table("kb_folders") as batch:
        batch.add_column(
            sa.Column("parent_folder_id", sa.String(), nullable=True)
        )
    op.create_index(
        "ix_kb_folders_parent_folder_id",
        "kb_folders",
        ["parent_folder_id"],
    )

    # --- App settings -------------------------------------------------------
    op.create_table(
        "app_settings",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("organization_id", "key", name="uq_app_settings_org_key"),
    )
    op.create_index("ix_app_settings_org", "app_settings", ["organization_id"])


def downgrade() -> None:
    op.drop_index("ix_app_settings_org", table_name="app_settings")
    op.drop_table("app_settings")

    op.drop_index("ix_kb_folders_parent_folder_id", table_name="kb_folders")
    with op.batch_alter_table("kb_folders") as batch:
        batch.drop_column("parent_folder_id")
