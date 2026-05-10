"""Add ``kind`` column to ``kb_documents`` so reference / handbook docs
can skip requirement extraction.

Revision ID: 0009_kb_document_kind
Revises: 0008_processing_task_priority
Create Date: 2026-04-26

The ingestion pipeline runs every uploaded PDF through a normative-
clause extraction step that produces ``KbRequirement`` rows. That step
is correct for code documents (SBC, IBC, ASCE) but actively harmful
for reference manuals like ASHRAE handbooks: the LLM hallucinates
"requirements" out of property tables, equations, and copyright
footers. The user now picks a kind on upload — either ``regulation``
(extract requirements) or ``reference`` (chunk + embed for retrieval
only, no requirements). ``standard`` is reserved for future use
(ASTM / ISO with mixed normative + informative content).

Defaults to ``regulation`` so existing documents keep their current
behavior. The ingestion service branches on this column when deciding
whether to run requirement extraction.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0009_kb_document_kind"
down_revision = "0008_processing_task_priority"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "kb_documents",
        sa.Column(
            "kind",
            sa.String(length=40),
            nullable=False,
            server_default="regulation",
        ),
    )
    # Index — folder-listing queries filter by kind in the UI to show
    # "regulations only" / "references only" toggles, and the ingestion
    # worker also queries by kind when re-ingesting.
    op.create_index(
        "ix_kb_documents_kind",
        "kb_documents",
        ["kind"],
    )


def downgrade() -> None:
    op.drop_index("ix_kb_documents_kind", table_name="kb_documents")
    op.drop_column("kb_documents", "kind")
