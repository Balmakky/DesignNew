"""Allow chat threads to be platform-scoped (no submission) for the
global agentic assistant.

Revision ID: 0007_global_chat_threads
Revises: 0006_unify_submissions
Create Date: 2026-04-26

The platform-level AI assistant page needs a single thread per
organization, not per submission. Migration 0006 made
``chat_threads.submission_id`` NOT NULL with a FK to ``submissions``,
so we couldn't insert a thread that wasn't tied to one. This migration:

  1. Adds ``chat_threads.organization_id`` (FK to organizations) so we
     can locate global threads.
  2. Backfills it from each thread's submission's project's
     organization_id (every existing thread is per-submission).
  3. Makes ``submission_id`` NULLABLE so global threads can leave it
     empty.
  4. Adds a partial index on (organization_id) for fast "find the
     global thread for this org" lookups when submission_id IS NULL.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0007_global_chat_threads"
down_revision = "0006_unify_submissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # 1. Add organization_id column (nullable for now so backfill works).
    op.add_column(
        "chat_threads",
        sa.Column("organization_id", sa.String(), nullable=True),
    )

    # 2. Backfill from the submission → project → organization chain.
    op.execute(
        """
        UPDATE chat_threads ct
        SET organization_id = p.organization_id
        FROM submissions s
        JOIN projects p ON s.project_id = p.id
        WHERE ct.submission_id = s.id
          AND ct.organization_id IS NULL;
        """
    )

    # 3. Make submission_id nullable so the global assistant can create
    #    threads without one.
    op.alter_column(
        "chat_threads",
        "submission_id",
        existing_type=sa.String(),
        nullable=True,
    )

    # 4. Foreign key for organization_id (postgres only — SQLite handles
    #    relationships without the explicit constraint).
    if is_pg:
        op.create_foreign_key(
            "chat_threads_organization_id_fkey",
            "chat_threads",
            "organizations",
            ["organization_id"],
            ["id"],
        )
        # Partial index — fast path for the assistant page's "find the
        # one global thread for this org" query.
        op.execute(
            """
            CREATE INDEX IF NOT EXISTS ix_chat_threads_org_global
            ON chat_threads (organization_id)
            WHERE submission_id IS NULL;
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        op.execute("DROP INDEX IF EXISTS ix_chat_threads_org_global;")
        op.drop_constraint(
            "chat_threads_organization_id_fkey",
            "chat_threads",
            type_="foreignkey",
        )
    op.alter_column(
        "chat_threads",
        "submission_id",
        existing_type=sa.String(),
        nullable=False,
    )
    op.drop_column("chat_threads", "organization_id")
