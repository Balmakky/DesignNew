"""Add password hashing + sessions table for real (non-stub) auth.

Revision ID: 0010_real_auth
Revises: 0009_kb_document_kind
Create Date: 2026-04-26

The dev-stub auth (``get_or_create_dev_context``) returns the same admin
user for every request, which is fine for local dev but obviously can't
ship to beta users. This migration:

  1. Adds ``password_hash`` to ``users`` (nullable for existing rows).
  2. Creates ``sessions`` for cookie-backed auth (stable across restarts,
     revocable per-row, doesn't put PII into JWT claims).
  3. Adds an index on ``sessions.token_hash`` for the per-request lookup.

The auth resolver in ``deps.current_auth`` decides at request time
whether to use the dev stub or real sessions, gated on whether
``settings.auth_secret`` is set. So this migration is safe to run on
existing dev environments — they keep working with the stub until the
operator flips ``AUTH_SECRET`` on.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0010_real_auth"
down_revision = "0009_kb_document_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("password_hash", sa.String(length=512), nullable=True),
    )

    op.create_table(
        "sessions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # We store the SHA-256 hash of the random token, never the raw
        # token. If the DB leaks, attackers can't replay sessions —
        # they only see hashes that don't reverse without the original.
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("user_agent", sa.String(length=512), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "last_used_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_sessions_token_hash",
        "sessions",
        ["token_hash"],
        unique=True,
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_sessions_user_id", table_name="sessions")
    op.drop_index("ix_sessions_token_hash", table_name="sessions")
    op.drop_table("sessions")
    op.drop_column("users", "password_hash")
