"""Citation grounding (Track T3): add review_issues.grounding_report JSON.

Revision ID: 0004_citation_grounding
Revises: 0003_v2_foundation
Create Date: 2026-04-23

Additive-only migration. The new column defaults to an empty dict so
issues generated before T3 landed stay queryable — the reviewer
workspace UI just won't surface a grounding pill for them, which is the
correct behavior since they weren't checked.

See also: apps/api/app/services/citation_grounding.py and
docs/product-v2-prd.md § "Accuracy program".
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0004_citation_grounding"
down_revision = "0003_v2_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # On a freshly-bootstrapped DB the initial-schema migration (0001)
    # was regenerated from the current models and already includes
    # `grounding_report` — so re-adding it would error with
    # DuplicateColumn. Skip if it already exists. This pattern keeps
    # the migration safe on both fresh DBs (column already there from
    # 0001) and historical DBs that pre-date 0001's regeneration
    # (column needs adding here).
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("review_issues")}
    if "grounding_report" not in cols:
        # server_default="'{}'" keeps SQLite (used in tests) and
        # Postgres (production) happy with the same DDL. SQLAlchemy's
        # JSON column serializes to TEXT on SQLite.
        op.add_column(
            "review_issues",
            sa.Column(
                "grounding_report",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
        )
        # Drop server default once the backfill is settled — we want
        # the application layer to be the source of truth for shape.
        with op.batch_alter_table("review_issues") as batch_op:
            batch_op.alter_column(
                "grounding_report", server_default=None
            )


def downgrade() -> None:
    with op.batch_alter_table("review_issues") as batch_op:
        batch_op.drop_column("grounding_report")
