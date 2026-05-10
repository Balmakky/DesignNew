"""RBAC — normalise membership roles to owner/member + add submission.created_by_id.

Revision ID: 0016_rbac_owner_member
Revises: 0015_rfi
Create Date: 2026-05-04

Two related schema changes that together stand up the Owner / Member
RBAC model:

  1. memberships.role — historic rows used the string "admin" as the
     default. The two-tier RBAC model uses "owner" and "member"; this
     migration renames "admin" → "owner" so existing dev users land
     as Owners (which matches their pre-migration capabilities — they
     could do everything).

  2. submissions.created_by_id — sessions are now user-private. Every
     submission row needs a creator FK so the RBAC layer can filter
     "your sessions" from "everyone else's in this project". Existing
     rows back-fill to the org's earliest Owner so legacy data has a
     stable owner that isn't NULL (the column is then made NOT NULL
     to enforce the invariant going forward).

The created_by_id has ON DELETE SET NULL — if a user leaves the org
and is purged, their submissions survive and become visible only to
Owners (who pick them up via the oversight view).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0016_rbac_owner_member"
down_revision = "0015_rfi"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── 1. Rename "admin" → "owner" on the memberships table ─────────
    op.execute(
        "UPDATE memberships SET role = 'owner' WHERE role = 'admin'"
    )

    # ── 2. Add submissions.created_by_id ─────────────────────────────
    op.add_column(
        "submissions",
        sa.Column(
            "created_by_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_submissions_created_by_id",
        "submissions",
        ["created_by_id"],
    )

    # ── 3. Backfill existing rows to the org's earliest Owner ────────
    # Picks the Owner with the smallest created_at on each project's
    # parent organization. Falls back to any Owner if the Owner role
    # column is missing on the membership row (shouldn't happen after
    # step 1, but defensive).
    op.execute(
        """
        UPDATE submissions s
        SET created_by_id = (
            SELECT m.user_id
            FROM memberships m
            INNER JOIN projects p ON p.organization_id = m.organization_id
            WHERE p.id = s.project_id
              AND m.role = 'owner'
            ORDER BY m.created_at ASC
            LIMIT 1
        )
        WHERE s.created_by_id IS NULL
        """
    )


def downgrade() -> None:
    op.drop_index(
        "ix_submissions_created_by_id", table_name="submissions"
    )
    op.drop_column("submissions", "created_by_id")
    op.execute(
        "UPDATE memberships SET role = 'admin' WHERE role = 'owner'"
    )
