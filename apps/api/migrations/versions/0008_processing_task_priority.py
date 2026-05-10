"""Add priority lane to processing_tasks so reviews can preempt KB ingest.

Revision ID: 0008_processing_task_priority
Revises: 0007_global_chat_threads
Create Date: 2026-04-26

KB document ingestion and review execution share the same task queue,
processed FIFO. A bulk KB upload (10–100 docs) can therefore stall a
freshly launched review for hours. The user expectation is that
launching a review is an explicit, foreground action — it shouldn't
wait behind background ingestion.

This migration adds a single ``priority`` column (higher wins). The
worker's claim query becomes ``ORDER BY priority DESC, created_at ASC``
so review tasks (priority=10) jump ahead of ingestion tasks
(priority=0). Existing rows default to 0 — same FIFO behavior as
before — and the new column is indexed so the ORDER BY is cheap even
with thousands of queued tasks.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0008_processing_task_priority"
down_revision = "0007_global_chat_threads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "processing_tasks",
        sa.Column(
            "priority",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    # Composite index matching the worker's ORDER BY so the queue scan
    # stays O(log n) even when the queue grows. Filtered to queued rows
    # because that's the only state the worker queries on this index.
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_processing_tasks_queue_order
        ON processing_tasks (priority DESC, created_at ASC)
        WHERE status = 'queued';
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_processing_tasks_queue_order;")
    op.drop_column("processing_tasks", "priority")
