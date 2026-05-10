"""Verification vs. Documentation Gap mode on review_issues.

Revision ID: 0014_review_issue_verification
Revises: 0013_submission_classification
Create Date: 2026-05-01

Adds two columns:

    verification_mode  — "verification" | "documentation_gap"
                         Default "documentation_gap" so legacy rows
                         (and any finding the synthesizer doesn't
                         explicitly tag) render as gap-mode.
    verdict            — "compliant" | "non_compliant" | "borderline"
                         Set only when verification_mode = "verification".
                         NULL otherwise.

This is the storage half of the Verification vs. Documentation Gap
split. The report renderer reads these to produce the headline
"X verified (Y compliant, Z non-compliant) + W gaps" split — replacing
the undifferentiated "13 findings, all open" the wizard currently
shows. The split changes how the platform *feels* far more than any
other single change: same data, different framing, much clearer
reviewer experience.

Existing rows get verification_mode = "documentation_gap" via the
column default, which preserves their pre-migration semantics
(everything was implicitly a gap finding because the synthesizer
prompt was gap-flavoured).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0014_review_issue_verification"
down_revision = "0013_submission_classification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "review_issues",
        sa.Column(
            "verification_mode",
            sa.String(length=40),
            server_default="documentation_gap",
            nullable=False,
        ),
    )
    op.add_column(
        "review_issues",
        sa.Column("verdict", sa.String(length=40), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("review_issues", "verdict")
    op.drop_column("review_issues", "verification_mode")
