"""Issue challenges — reviewer talkback threads on findings.

Revision ID: 0011_issue_challenges
Revises: 0010_real_auth
Create Date: 2026-04-28

Reviewers can now challenge any finding inline — write an objection
("this doesn't apply because §X.Y exception 2 is met") and get a
structured response from the AI: concede, counter, or clarify. Each
exchange is persisted as a thread so the conversation is auditable
and so future review runs can incorporate prior reviewer reasoning.

Schema:

  issue_challenges
    id              uuid pk
    issue_id        FK → review_issues.id (cascade delete)
    role            'reviewer' | 'assistant' | 'system'
    content         text — the message body
    ai_action       'concede' | 'counter' | 'clarify' | null  (null for reviewer-authored rows)
    actor_user_id   FK → users.id (the reviewer; null for AI rows)
    metadata_json   JSON — citations the AI used in its response, etc.
    created_at      timestamp

The indexes carry the per-finding lookup (the reviewer's UI loads
the whole thread for one issue) and a created_at index for sorting
within a thread.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0011_issue_challenges"
down_revision = "0010_real_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "issue_challenges",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "issue_id",
            sa.String(length=64),
            sa.ForeignKey("review_issues.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("ai_action", sa.String(length=20), nullable=True),
        sa.Column(
            "actor_user_id",
            sa.String(length=64),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "metadata_json",
            sa.JSON(),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_issue_challenges_issue_id",
        "issue_challenges",
        ["issue_id"],
    )
    op.create_index(
        "ix_issue_challenges_issue_id_created_at",
        "issue_challenges",
        ["issue_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_issue_challenges_issue_id_created_at",
        table_name="issue_challenges",
    )
    op.drop_index(
        "ix_issue_challenges_issue_id",
        table_name="issue_challenges",
    )
    op.drop_table("issue_challenges")
