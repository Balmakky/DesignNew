"""Drop the legacy ``sessions`` pipeline and unify everything on ``submissions``.

Revision ID: 0006_unify_submissions
Revises: 0005_kb_tree_and_settings
Create Date: 2026-04-24

Destructive, one-way migration. Everything that referenced ``sessions``
is rewired to ``submissions`` and the legacy tables/columns disappear.
See docs/product-v2-prd.md and AUDIT_2026-04-24.md — the dual pipeline is
the single biggest source of bugs in the app (findings show up on one
screen but not the other, uploads go to the wrong table, chat lives on
sessions but reviews live on submissions, etc.). We agreed to take the
data hit rather than keep bridging.

What this migration does:

1. Purge every row from the derived/transactional tables (review runs,
   issues, evidence, decisions, comments, reports, chat, annotations,
   files, submissions, sessions). Refs will be re-seeded when the user
   uploads a new submission. KB documents, folders, org, users, PAR
   templates are all preserved.

2. ``submissions`` — promote to first-class owner of the review payload:
     * drop ``legacy_session_id`` (and its FK)
     * add ``selected_kb_folder_ids`` (JSON, default [])
     * add ``inferred_disciplines``  (JSON, default [])
     * add ``fact_model``            (JSON, default {})

3. ``review_runs``:
     * drop ``session_id`` (FK + column)
     * make ``submission_id`` NOT NULL

4. ``chat_threads``:
     * add ``submission_id`` FK to submissions, NOT NULL
     * drop ``session_id``

5. ``annotations``:
     * add ``submission_id``      FK to submissions,     NOT NULL
     * add ``submission_file_id`` FK to submission_files, nullable
     * drop ``file_id`` (was FK to session_files)
     * drop ``session_id``

6. Drop tables ``session_answers``, ``session_files``, ``sessions``.

Downgrade is intentionally unsupported — there is no way to recover
the pre-purge data and the ORM no longer knows about the legacy tables.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0006_unify_submissions"
down_revision = "0005_kb_tree_and_settings"
branch_labels = None
depends_on = None


# Tables purged in FK-safe order (children before parents). Each DELETE is
# wrapped in a try/except on table-missing so the migration is re-runnable on
# partially-initialized dev databases.
# Children before parents. ``annotations`` has FKs into ``review_issues``,
# ``submission_files`` and the legacy ``session_files`` / ``sessions``, so it
# must be cleared first.
_PURGE_ORDER = (
    "annotations",
    "issue_evidence",
    "finding_decisions",
    "finding_comments",
    "reports",
    "review_issues",
    "chat_messages",
    "chat_threads",
    "review_runs",
    "session_answers",
    "session_files",
    "submission_files",
    "applicability_records",
    "submissions",
    "sessions",
)


def _purge(bind: sa.engine.Connection) -> None:
    inspector = sa.inspect(bind)
    for table in _PURGE_ORDER:
        if inspector.has_table(table):
            bind.execute(sa.text(f"DELETE FROM {table}"))


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # -----------------------------------------------------------------------
    # 1. Purge everything that FKs into sessions or submissions. We need the
    #    tables empty before we can flip NOT NULL constraints and drop FKs.
    # -----------------------------------------------------------------------
    _purge(bind)

    # -----------------------------------------------------------------------
    # 2. submissions — drop legacy_session_id, add review-payload columns.
    # -----------------------------------------------------------------------
    with op.batch_alter_table("submissions") as batch:
        # drop the FK first on Postgres (batch_alter_table handles SQLite by
        # rebuilding the table). The constraint was created inline by 0003
        # and gets an auto-generated name; we'll rely on the ORM's default
        # naming via the column reference on SQLite.
        if is_pg:
            # On PG, the FK has an auto-generated name; introspect and drop.
            insp = sa.inspect(bind)
            for fk in insp.get_foreign_keys("submissions"):
                if fk["constrained_columns"] == ["legacy_session_id"]:
                    batch.drop_constraint(fk["name"], type_="foreignkey")
        batch.drop_column("legacy_session_id")
        batch.add_column(
            sa.Column(
                "selected_kb_folder_ids",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch.add_column(
            sa.Column(
                "inferred_disciplines",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch.add_column(
            sa.Column(
                "fact_model",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )

    # -----------------------------------------------------------------------
    # 3. review_runs — drop session_id, promote submission_id to NOT NULL.
    # -----------------------------------------------------------------------
    with op.batch_alter_table("review_runs") as batch:
        if is_pg:
            insp = sa.inspect(bind)
            for fk in insp.get_foreign_keys("review_runs"):
                if fk["constrained_columns"] == ["session_id"]:
                    batch.drop_constraint(fk["name"], type_="foreignkey")
        batch.drop_column("session_id")
        batch.alter_column("submission_id", existing_type=sa.String(), nullable=False)

    # -----------------------------------------------------------------------
    # 4. chat_threads — add submission_id, drop session_id.
    # -----------------------------------------------------------------------
    with op.batch_alter_table("chat_threads") as batch:
        batch.add_column(
            sa.Column(
                "submission_id",
                sa.String(),
                sa.ForeignKey("submissions.id"),
                nullable=False,
            )
        )
        if is_pg:
            insp = sa.inspect(bind)
            for fk in insp.get_foreign_keys("chat_threads"):
                if fk["constrained_columns"] == ["session_id"]:
                    batch.drop_constraint(fk["name"], type_="foreignkey")
        batch.drop_column("session_id")
    op.create_index(
        "ix_chat_threads_submission",
        "chat_threads",
        ["submission_id"],
    )

    # -----------------------------------------------------------------------
    # 5. annotations — add submission_id + submission_file_id, drop legacy.
    # -----------------------------------------------------------------------
    with op.batch_alter_table("annotations") as batch:
        batch.add_column(
            sa.Column(
                "submission_id",
                sa.String(),
                sa.ForeignKey("submissions.id"),
                nullable=False,
            )
        )
        batch.add_column(
            sa.Column(
                "submission_file_id",
                sa.String(),
                sa.ForeignKey("submission_files.id"),
                nullable=True,
            )
        )
        if is_pg:
            insp = sa.inspect(bind)
            for fk in insp.get_foreign_keys("annotations"):
                if fk["constrained_columns"] == ["session_id"]:
                    batch.drop_constraint(fk["name"], type_="foreignkey")
                elif fk["constrained_columns"] == ["file_id"]:
                    batch.drop_constraint(fk["name"], type_="foreignkey")
        batch.drop_column("file_id")
        batch.drop_column("session_id")
    op.create_index(
        "ix_annotations_submission",
        "annotations",
        ["submission_id"],
    )

    # -----------------------------------------------------------------------
    # 6. Drop legacy tables. Order matters: children before parents.
    # -----------------------------------------------------------------------
    op.drop_table("session_answers")
    op.drop_table("session_files")
    op.drop_table("sessions")


def downgrade() -> None:
    # One-way migration. The legacy sessions pipeline has been torn out
    # of the ORM and the purge destroyed the data, so there is nothing
    # meaningful to reverse to.
    raise NotImplementedError(
        "0006_drop_sessions_unify_on_submissions is a one-way migration."
    )
