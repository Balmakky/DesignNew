"""Per-file classification columns on submission_files.

Revision ID: 0013_submission_classification
Revises: 0012_kb_chunk_extraction_state
Create Date: 2026-05-01

Adds three nullable string columns:

    document_kind   — drawing | specification | narrative | calculation
                       | report | other
    discipline      — architectural | structural | civil | mechanical |
                       electrical | plumbing | fire-life-safety | landscape
                       | interior | accessibility | general | narrative |
                       unknown
    document_role   — cover_sheet | sheet_index | code_summary |
                       life_safety_plan | floor_plan | site_plan |
                       section | elevation | detail | schedule |
                       spec_section | calc_report | narrative | render |
                       other

Set by ``submission_classifier.classify_submission_file`` at upload
time. Existing rows stay NULL — the inventory builder and retrievers
treat NULL as "unknown" and fall back to the legacy filename-only
heuristics so reviews on pre-migration submissions keep working.

The columns are deliberately plain strings (not enum types) so we
can extend the vocabulary without database migrations as new doc
types appear in real client packages.

Indexed on ``(submission_id, document_kind)`` so the discipline-aware
retriever can fetch "all design files in this submission" in one
query without a sequential scan.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0013_submission_classification"
down_revision = "0012_kb_chunk_extraction_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "submission_files",
        sa.Column("document_kind", sa.String(length=40), nullable=True),
    )
    op.add_column(
        "submission_files",
        sa.Column("discipline", sa.String(length=40), nullable=True),
    )
    op.add_column(
        "submission_files",
        sa.Column("document_role", sa.String(length=40), nullable=True),
    )
    op.create_index(
        "ix_submission_files_submission_id_document_kind",
        "submission_files",
        ["submission_id", "document_kind"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_submission_files_submission_id_document_kind",
        table_name="submission_files",
    )
    op.drop_column("submission_files", "document_role")
    op.drop_column("submission_files", "discipline")
    op.drop_column("submission_files", "document_kind")
