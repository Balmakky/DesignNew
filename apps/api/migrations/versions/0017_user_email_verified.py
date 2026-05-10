"""Add users.email_verified_at — flips on when the user clicks the
verify link sent at signup.

Revision ID: 0017_user_email_verified
Revises: 0016_rbac_owner_member
Create Date: 2026-05-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0017_user_email_verified"
down_revision = "0016_rbac_owner_member"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("email_verified_at", sa.DateTime(), nullable=True),
    )
    # Pre-existing users (created via dev stub or direct DB seed) get
    # verified-at set to their created_at — they're real internal
    # accounts, no point making them re-verify.
    op.execute(
        "UPDATE users SET email_verified_at = created_at "
        "WHERE email_verified_at IS NULL"
    )


def downgrade() -> None:
    op.drop_column("users", "email_verified_at")
