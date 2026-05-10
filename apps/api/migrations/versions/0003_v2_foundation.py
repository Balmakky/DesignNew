"""V2 foundation: Project / Submission / PAR / Jurisdiction / CodeEdition /
Report / FindingDecision / FindingComment + additive triage fields on
review_issues and kb_requirements.

Revision ID: 0003_v2_foundation
Revises: 0002_hybrid_search
Create Date: 2026-04-23

Additive-only migration — the existing session-based flow continues to
work unchanged. New tables and nullable columns layer on top so the UI
can migrate incrementally to the V2 IA (see docs/product-v2-prd.md).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0003_v2_foundation"
down_revision = "0002_hybrid_search"
branch_labels = None
depends_on = None


# ---------------------------------------------------------------------------
# Enum type names — sqlalchemy will emit these as native types on Postgres
# and as VARCHAR + CHECK constraints on SQLite via create_constraint=True.
# ---------------------------------------------------------------------------

PROJECT_PHASE = sa.Enum(
    "unknown",
    "schematic",
    "design_development",
    "construction_documents",
    "permit",
    "bidding",
    "construction_administration",
    name="projectphase",
)

SUBMISSION_STATUS = sa.Enum(
    "received",
    "preprocessing",
    "questions_ready",
    "in_review",
    "reviewed",
    "withdrawn",
    name="submissionstatus",
)

SPRINKLER_STATUS = sa.Enum(
    "full", "partial", "none", "unknown", name="sprinklerstatus"
)

MIXED_OCC_METHOD = sa.Enum(
    "separated", "non_separated", "single", "unknown", name="mixedoccupancymethod"
)

PAR_STATUS = sa.Enum("draft", "ready", name="parstatus")

FINDING_DECISION_KIND = sa.Enum(
    "open",
    "accepted",
    "dismissed",
    "needs_more_info",
    "reopened",
    name="findingdecisionkind",
)

REPORT_STATUS = sa.Enum("draft", "final", "archived", name="reportstatus")

FILE_ROLE = sa.Enum("design", "context", "regulation", name="filerole", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # 0001_initial_schema uses Base.metadata.create_all(bind), which reads the
    # CURRENT ORM and creates every table defined there — including every V2
    # table added later. On a fresh DB the V2 tables therefore exist before
    # 0003 ever runs, and calling create_table again would raise DuplicateTable.
    # Detect that shortcut and return early: the target schema state is already
    # in the DB. Real upgrades from a pre-V2 snapshot (where 0001 was frozen at
    # that moment) would not short-circuit and would fall through to the
    # create_table block below.
    inspector = sa.inspect(bind)
    if inspector.has_table("jurisdictions"):
        return

    # Native-enum creation on Postgres (idempotent; SQLite ignores create_type).
    if is_pg:
        for enum_type in (
            PROJECT_PHASE,
            SUBMISSION_STATUS,
            SPRINKLER_STATUS,
            MIXED_OCC_METHOD,
            PAR_STATUS,
            FINDING_DECISION_KIND,
            REPORT_STATUS,
        ):
            enum_type.create(bind, checkfirst=True)

    # -----------------------------------------------------------------------
    # jurisdictions
    # -----------------------------------------------------------------------
    op.create_table(
        "jurisdictions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("parent_id", sa.String(), sa.ForeignKey("jurisdictions.id"), nullable=True),
        sa.Column("code", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("amendments_document_id", sa.String(), sa.ForeignKey("kb_documents.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("organization_id", "code", name="uq_jurisdictions_org_code"),
    )

    # -----------------------------------------------------------------------
    # code_editions
    # -----------------------------------------------------------------------
    op.create_table(
        "code_editions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("family", sa.String(length=80), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("jurisdiction_id", sa.String(), sa.ForeignKey("jurisdictions.id"), nullable=True),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "organization_id", "family", "year", "jurisdiction_id",
            name="uq_code_editions_org_family_year_juris",
        ),
    )

    # -----------------------------------------------------------------------
    # projects
    # -----------------------------------------------------------------------
    op.create_table(
        "projects",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("project_number", sa.String(length=120), nullable=True),
        sa.Column("address", sa.String(length=500), nullable=True),
        sa.Column("jurisdiction_id", sa.String(), sa.ForeignKey("jurisdictions.id"), nullable=True),
        sa.Column("code_edition_id", sa.String(), sa.ForeignKey("code_editions.id"), nullable=True),
        sa.Column("phase", PROJECT_PHASE, nullable=False, server_default="unknown"),
        sa.Column("owner_name", sa.String(length=255), nullable=True),
        sa.Column("design_team", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_projects_org", "projects", ["organization_id"])

    # -----------------------------------------------------------------------
    # project_members
    # -----------------------------------------------------------------------
    op.create_table(
        "project_members",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("role", sa.String(length=40), nullable=False, server_default="reviewer"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("project_id", "user_id", name="uq_project_members_project_user"),
    )

    # -----------------------------------------------------------------------
    # submissions
    # -----------------------------------------------------------------------
    op.create_table(
        "submissions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("received_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("status", SUBMISSION_STATUS, nullable=False, server_default="received"),
        sa.Column("assigned_reviewer_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("legacy_session_id", sa.String(), sa.ForeignKey("sessions.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("project_id", "label", name="uq_submissions_project_label"),
    )
    op.create_index("ix_submissions_project", "submissions", ["project_id"])
    op.create_index("ix_submissions_status", "submissions", ["status"])

    # -----------------------------------------------------------------------
    # applicability_records (PAR)
    # -----------------------------------------------------------------------
    op.create_table(
        "applicability_records",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("submission_id", sa.String(), sa.ForeignKey("submissions.id"), nullable=True, unique=True),
        sa.Column("status", PAR_STATUS, nullable=False, server_default="draft"),
        sa.Column("occupancy", sa.String(length=40), nullable=True),
        sa.Column("mixed_occupancy_method", MIXED_OCC_METHOD, nullable=False, server_default="unknown"),
        sa.Column("construction_type", sa.String(length=20), nullable=True),
        sa.Column("sprinklered", SPRINKLER_STATUS, nullable=False, server_default="unknown"),
        sa.Column("height_ft", sa.Float(), nullable=True),
        sa.Column("stories", sa.Integer(), nullable=True),
        sa.Column("area_sqft", sa.Float(), nullable=True),
        sa.Column("fire_separation_ft", sa.Float(), nullable=True),
        sa.Column("hazardous_materials", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("additional_facts", sa.JSON(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("completeness_score", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )

    # -----------------------------------------------------------------------
    # submission_files
    # -----------------------------------------------------------------------
    op.create_table(
        "submission_files",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("submission_id", sa.String(), sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("role", FILE_ROLE, nullable=False),
        sa.Column("filename", sa.String(length=500), nullable=False),
        sa.Column("content_type", sa.String(length=160), nullable=False),
        sa.Column("storage_key", sa.String(length=1000), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("sheet_id", sa.String(length=80), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_submission_files_submission", "submission_files", ["submission_id"])

    # -----------------------------------------------------------------------
    # finding_decisions
    # -----------------------------------------------------------------------
    op.create_table(
        "finding_decisions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("issue_id", sa.String(), sa.ForeignKey("review_issues.id"), nullable=False),
        sa.Column("decision", FINDING_DECISION_KIND, nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("actor_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_finding_decisions_issue", "finding_decisions", ["issue_id"])

    # -----------------------------------------------------------------------
    # finding_comments
    # -----------------------------------------------------------------------
    op.create_table(
        "finding_comments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("issue_id", sa.String(), sa.ForeignKey("review_issues.id"), nullable=False),
        sa.Column("author_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("parent_comment_id", sa.String(), sa.ForeignKey("finding_comments.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_finding_comments_issue", "finding_comments", ["issue_id"])

    # -----------------------------------------------------------------------
    # reports
    # -----------------------------------------------------------------------
    op.create_table(
        "reports",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("submission_id", sa.String(), sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("review_run_id", sa.String(), sa.ForeignKey("review_runs.id"), nullable=True),
        sa.Column("reviewer_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", REPORT_STATUS, nullable=False, server_default="draft"),
        sa.Column("title", sa.String(length=500), nullable=False, server_default="Compliance Review Report"),
        sa.Column("executive_summary", sa.Text(), nullable=True),
        sa.Column("export_url", sa.String(length=1000), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("submission_id", "version", name="uq_reports_submission_version"),
    )

    # -----------------------------------------------------------------------
    # Additive columns on review_issues (V2 triage state)
    # -----------------------------------------------------------------------
    with op.batch_alter_table("review_issues") as batch:
        batch.add_column(sa.Column("submission_id", sa.String(), sa.ForeignKey("submissions.id"), nullable=True))
        batch.add_column(sa.Column("decision", sa.String(length=40), nullable=False, server_default="open"))
        batch.add_column(sa.Column("decision_reason", sa.Text(), nullable=True))
        batch.add_column(sa.Column("decision_by_id", sa.String(), sa.ForeignKey("users.id"), nullable=True))
        batch.add_column(sa.Column("decision_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("verifier_passed", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("clause_quote", sa.Text(), nullable=True))
        batch.add_column(sa.Column("applicability_snapshot", sa.JSON(), nullable=True))
    op.create_index("ix_review_issues_submission", "review_issues", ["submission_id"])
    op.create_index("ix_review_issues_decision", "review_issues", ["decision"])

    # -----------------------------------------------------------------------
    # Additive columns on kb_requirements (applicability predicate + edition)
    # -----------------------------------------------------------------------
    with op.batch_alter_table("kb_requirements") as batch:
        batch.add_column(sa.Column("applicability_predicate", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("code_edition_id", sa.String(), sa.ForeignKey("code_editions.id"), nullable=True))

    # -----------------------------------------------------------------------
    # Additive columns on review_runs (V2 link + reviewer)
    # -----------------------------------------------------------------------
    with op.batch_alter_table("review_runs") as batch:
        batch.add_column(sa.Column("submission_id", sa.String(), sa.ForeignKey("submissions.id"), nullable=True))
        batch.add_column(sa.Column("reviewer_id", sa.String(), sa.ForeignKey("users.id"), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    with op.batch_alter_table("review_runs") as batch:
        batch.drop_column("reviewer_id")
        batch.drop_column("submission_id")

    with op.batch_alter_table("kb_requirements") as batch:
        batch.drop_column("code_edition_id")
        batch.drop_column("applicability_predicate")

    op.drop_index("ix_review_issues_decision", table_name="review_issues")
    op.drop_index("ix_review_issues_submission", table_name="review_issues")
    with op.batch_alter_table("review_issues") as batch:
        batch.drop_column("applicability_snapshot")
        batch.drop_column("clause_quote")
        batch.drop_column("verifier_passed")
        batch.drop_column("decision_at")
        batch.drop_column("decision_by_id")
        batch.drop_column("decision_reason")
        batch.drop_column("decision")
        batch.drop_column("submission_id")

    op.drop_table("reports")
    op.drop_index("ix_finding_comments_issue", table_name="finding_comments")
    op.drop_table("finding_comments")
    op.drop_index("ix_finding_decisions_issue", table_name="finding_decisions")
    op.drop_table("finding_decisions")
    op.drop_index("ix_submission_files_submission", table_name="submission_files")
    op.drop_table("submission_files")
    op.drop_table("applicability_records")
    op.drop_index("ix_submissions_status", table_name="submissions")
    op.drop_index("ix_submissions_project", table_name="submissions")
    op.drop_table("submissions")
    op.drop_table("project_members")
    op.drop_index("ix_projects_org", table_name="projects")
    op.drop_table("projects")
    op.drop_table("code_editions")
    op.drop_table("jurisdictions")

    if is_pg:
        for enum_type in (
            REPORT_STATUS,
            FINDING_DECISION_KIND,
            PAR_STATUS,
            MIXED_OCC_METHOD,
            SPRINKLER_STATUS,
            SUBMISSION_STATUS,
            PROJECT_PHASE,
        ):
            enum_type.drop(bind, checkfirst=True)
