"""Add `rfis` table — Request for Information register.

Revision ID: 0015_rfi
Revises: 0014_review_issue_verification
Create Date: 2026-05-04

The RFI table holds formal questions the reviewer issues back to the
design team when a Documentation Gap finding can't be resolved without
more information. Each row is generated from one source ReviewIssue
(via ``issue_id``) by the rfi_generator service, which:

  - assigns a project-scoped sequential ``rfi_number`` (durable for
    the life of the project — RFI-001 today must remain RFI-001 next
    month even after a re-run),
  - rewrites the finding's gap-analysis + recommendation into formal
    RFI prose (``question`` + ``suggested_response``),
  - copies the clause / drawing references for the printed RFI page.

UniqueConstraint(project_id, rfi_number) enforces the per-project
numbering invariant. The cascade rules let a project / submission be
deleted without orphaning rows; the SET NULL on issue_id lets a
finding be purged while the RFI survives in the register.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0015_rfi"
down_revision = "0014_review_issue_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rfis",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "submission_id",
            sa.String(),
            sa.ForeignKey("submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "issue_id",
            sa.String(),
            sa.ForeignKey("review_issues.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("rfi_number", sa.Integer(), nullable=False),
        sa.Column("subject", sa.String(length=500), nullable=False),
        sa.Column("discipline", sa.String(length=120), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("suggested_response", sa.Text(), nullable=True),
        sa.Column("clause_reference", sa.String(length=160), nullable=True),
        sa.Column("drawing_reference", sa.String(length=160), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "issued",
                "responded",
                "closed",
                "withdrawn",
                name="rfistatus",
            ),
            nullable=False,
            server_default="draft",
        ),
        sa.Column("issued_at", sa.DateTime(), nullable=True),
        sa.Column("response_text", sa.Text(), nullable=True),
        sa.Column("responded_at", sa.DateTime(), nullable=True),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_by_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "metadata_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "project_id", "rfi_number", name="uq_rfis_project_rfi_number"
        ),
    )
    op.create_index("ix_rfis_project_id", "rfis", ["project_id"])
    op.create_index("ix_rfis_submission_id", "rfis", ["submission_id"])
    op.create_index("ix_rfis_issue_id", "rfis", ["issue_id"])


def downgrade() -> None:
    op.drop_index("ix_rfis_issue_id", table_name="rfis")
    op.drop_index("ix_rfis_submission_id", table_name="rfis")
    op.drop_index("ix_rfis_project_id", table_name="rfis")
    op.drop_table("rfis")
    # Drop the enum type — Postgres keeps it around after the table
    # goes if we don't.
    op.execute("DROP TYPE IF EXISTS rfistatus")
