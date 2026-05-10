"""KB visibility — split into Public (org-shared) and Private (user-only).

Revision ID: 0019_kb_visibility
Revises: 0018_invites
Create Date: 2026-05-06

Adds two columns to ``kb_folders``:
  - ``visibility``       — "org" (default) or "user".
  - ``created_by_user_id`` — FK to users.id, NULL for legacy data.

Existing folders default to ``visibility = "org"`` so the old behaviour
(everything shared org-wide) is preserved. New private folders set
``visibility = "user"`` and pin themselves to their creator.

Idempotent — checks the column list before adding so a regenerated
0001_initial_schema (which already includes these columns) doesn't
fail on DuplicateColumn. Same pattern as 0004_citation_grounding.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0019_kb_visibility"
down_revision = "0018_invites"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("kb_folders")}

    if "visibility" not in cols:
        op.add_column(
            "kb_folders",
            sa.Column(
                "visibility",
                sa.String(length=16),
                nullable=False,
                server_default="org",
            ),
        )
        # Drop the server default once the backfill is settled — the
        # application layer owns the "what's the default for a new
        # folder?" decision (it depends on which tab the user is on).
        with op.batch_alter_table("kb_folders") as batch_op:
            batch_op.alter_column("visibility", server_default=None)

    if "created_by_user_id" not in cols:
        op.add_column(
            "kb_folders",
            sa.Column(
                "created_by_user_id",
                sa.String(),
                sa.ForeignKey("users.id"),
                nullable=True,
            ),
        )


def downgrade() -> None:
    with op.batch_alter_table("kb_folders") as batch_op:
        batch_op.drop_column("created_by_user_id")
        batch_op.drop_column("visibility")
