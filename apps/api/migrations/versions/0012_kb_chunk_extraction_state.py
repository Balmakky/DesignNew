"""Per-chunk extraction state for resumable ingestion.

Revision ID: 0012_kb_chunk_extraction_state
Revises: 0011_issue_challenges
Create Date: 2026-04-28

Big regulations (SBC 801 ≈ 600 pages, 7000+ chunks) used to ingest as
one giant transaction — every chunk's requirement extraction had to
finish before any of them got persisted. If the worker died at chunk
6500/7000, the next worker started over at chunk 0 with no record of
the work already done. The death loop made multi-thousand-chunk
documents effectively unfinishable.

This migration adds ``kb_chunks.requirements_extracted_at``: a
nullable timestamp set the moment a chunk's batch finishes and its
requirements (if any) are committed. The ingestion pipeline now
reads this column to skip already-processed chunks on restart, so a
crash is bounded to the in-flight batch (≤ batch_size chunks of
work lost, never the whole document).

The column is indexed on (document_version_id, requirements_extracted_at)
so the "find unprocessed chunks for this version" query stays cheap
even on documents with many chunks.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0012_kb_chunk_extraction_state"
down_revision = "0011_issue_challenges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "kb_chunks",
        sa.Column(
            "requirements_extracted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_kb_chunks_extraction_state",
        "kb_chunks",
        ["document_version_id", "requirements_extracted_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_kb_chunks_extraction_state",
        table_name="kb_chunks",
    )
    op.drop_column("kb_chunks", "requirements_extracted_at")
