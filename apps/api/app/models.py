import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def new_id() -> str:
    return str(uuid.uuid4())


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class FileRole(str, enum.Enum):
    design = "design"
    context = "context"
    regulation = "regulation"


class ProcessingStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    completed = "completed"
    failed = "failed"


class IssueSeverity(str, enum.Enum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"
    advisory = "advisory"


class IssueStatus(str, enum.Enum):
    open = "open"
    needs_more_info = "needs_more_info"
    resolved = "resolved"
    dismissed = "dismissed"


class Organization(Base, TimestampMixin):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)

    users: Mapped[list["Membership"]] = relationship(back_populates="organization")


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Argon2 password hash. NULL for legacy dev-stub users that pre-date
    # real auth — those accounts can't log in with a password until they
    # set one (we'll surface a "set password" flow later).
    password_hash: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Set when the user clicks the verify-email link sent on signup.
    # NULL means "not verified". We don't gate login on this (would
    # block the user before they can re-request the email) but we do
    # gate sensitive actions (invite others, generate RFIs) until set.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    memberships: Mapped[list["Membership"]] = relationship(back_populates="user")
    sessions: Mapped[list["AuthSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Membership(Base, TimestampMixin):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("organization_id", "user_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    role: Mapped[str] = mapped_column(String(50), default="admin", nullable=False)

    organization: Mapped[Organization] = relationship(back_populates="users")
    user: Mapped[User] = relationship(back_populates="memberships")


class AuthSession(Base):
    """Cookie-backed session row.

    The cookie carries an itsdangerous-signed bundle (user_id +
    random token). On each request we re-verify the signature, then
    look up the matching ``token_hash`` here. ``last_used_at`` ticks
    forward, ``expires_at`` is rolled forward on use ("rolling" sessions
    so active users stay logged in indefinitely), ``revoked_at`` lets
    operators force-logout a session without deleting the row (useful
    for audit).
    """

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions")


class KbFolder(Base, TimestampMixin):
    __tablename__ = "kb_folders"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    # Self-referential parent link — NULL means "root folder" in the org. The
    # tree is rendered as a card-grid Knowledge Hub with breadcrumb nav; we
    # don't cap depth at the DB layer, but the API rejects cycles on rename.
    parent_folder_id: Mapped[str | None] = mapped_column(ForeignKey("kb_folders.id"))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    code_family: Mapped[str | None] = mapped_column(String(120))
    version: Mapped[str | None] = mapped_column(String(80))
    # ── Visibility (org-shared vs user-private) ──
    # "org"  — visible to every member of the organization. Default for
    #          regulation packs (SBC, IBC, etc.) and any folder created
    #          from the Public Knowledge Base tab.
    # "user" — only visible to the user who created it. Used for
    #          personal scratch KBs ("my project notes", "internal
    #          drafts") that shouldn't leak to teammates.
    # When `visibility = "user"`, `created_by_user_id` is the only user
    # who can read or write this folder + its descendants. Owners of the
    # org do NOT have implicit read access — privacy is the contract.
    visibility: Mapped[str] = mapped_column(
        String(16), default="org", nullable=False
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    # ── Ingestion mode ──
    # "regulation" — structured pipeline. Each document is chunked,
    #                embedded, and the LLM extracts normative clauses
    #                (shall/must/may) into kb_requirements that drive
    #                the review engine. Use for: SBC, IBC, ASCE,
    #                ASHRAE, NFPA, etc.
    # "smart_rag"  — retrieval-only pipeline. Chunked + embedded; no
    #                requirement extraction. Retrievable by semantic
    #                similarity from chat / assistant / any context-
    #                fetch tool. Use for: project briefs, design
    #                narratives, meeting notes, internal handbooks.
    #
    # Folders are scoped to one mode so the user can't accidentally
    # mix the two. The mode propagates to every document uploaded into
    # the folder — smart_rag at folder level maps to KbDocument.kind =
    # "reference" inside the ingestion pipeline (which already knows
    # how to skip the requirement-extraction step for that kind).
    kind: Mapped[str] = mapped_column(
        String(16), default="regulation", nullable=False
    )

    documents: Mapped[list["KbDocument"]] = relationship(back_populates="folder")
    parent: Mapped["KbFolder | None"] = relationship(
        remote_side="KbFolder.id",
        back_populates="children",
    )
    children: Mapped[list["KbFolder"]] = relationship(back_populates="parent")


class AppSetting(Base, TimestampMixin):
    """Per-organization key/value store for overridable system settings.

    Today's only key is ``ingestion_anthropic_model`` — the admin-picked
    Anthropic model used for bulk requirement extraction on newly uploaded
    KB documents. The env var ``ANTHROPIC_INGESTION_MODEL`` provides the
    default; this row, when present, overrides it.
    """

    __tablename__ = "app_settings"
    __table_args__ = (UniqueConstraint("organization_id", "key"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class KbDocument(Base, TimestampMixin):
    __tablename__ = "kb_documents"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    folder_id: Mapped[str] = mapped_column(ForeignKey("kb_folders.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    code_family: Mapped[str | None] = mapped_column(String(120))
    discipline_tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    current_version_id: Mapped[str | None] = mapped_column(String)
    # "regulation"  — run requirement extraction (SBC, IBC, ASCE…)
    # "reference"   — chunk + embed only, no requirements
    #                 (handbooks, design guides, ASHRAE)
    # "standard"    — reserved for mixed normative/informative docs
    #                 (ASTM, ISO) — defaults to regulation for now
    kind: Mapped[str] = mapped_column(String(40), default="regulation", nullable=False)

    folder: Mapped[KbFolder] = relationship(back_populates="documents")
    versions: Mapped[list["KbDocumentVersion"]] = relationship(back_populates="document")


class KbDocumentVersion(Base, TimestampMixin):
    __tablename__ = "kb_document_versions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("kb_documents.id"), nullable=False)
    version_label: Mapped[str] = mapped_column(String(120), default="v1", nullable=False)
    source_filename: Mapped[str] = mapped_column(String(500), nullable=False)
    content_type: Mapped[str] = mapped_column(String(160), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    status: Mapped[ProcessingStatus] = mapped_column(Enum(ProcessingStatus), default=ProcessingStatus.queued)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    document: Mapped[KbDocument] = relationship(back_populates="versions")
    chunks: Mapped[list["KbChunk"]] = relationship(back_populates="version", cascade="all, delete-orphan")
    requirements: Mapped[list["KbRequirement"]] = relationship(back_populates="version")


class KbChunk(Base, TimestampMixin):
    __tablename__ = "kb_chunks"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    document_version_id: Mapped[str] = mapped_column(ForeignKey("kb_document_versions.id"), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer)
    section_number: Mapped[str | None] = mapped_column(String(120))
    section_title: Mapped[str | None] = mapped_column(String(500))
    discipline_tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Set when the requirement-extraction LLM has finished processing
    # this chunk (success or "no requirements found" — both count as
    # "we don't need to look at this chunk again"). NULL means the
    # chunk has been embedded but not yet sent to requirement
    # extraction. Used by the resumable ingestion pipeline so a
    # zombie-reclaimed task picks up where the previous worker died
    # instead of re-processing every chunk from scratch.
    requirements_extracted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    version: Mapped[KbDocumentVersion] = relationship(back_populates="chunks")


class KbRequirement(Base, TimestampMixin):
    __tablename__ = "kb_requirements"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    document_version_id: Mapped[str] = mapped_column(ForeignKey("kb_document_versions.id"), nullable=False)
    chunk_id: Mapped[str | None] = mapped_column(ForeignKey("kb_chunks.id"))
    requirement_key: Mapped[str] = mapped_column(String(180), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    normative_text: Mapped[str] = mapped_column(Text, nullable=False)
    applicability: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    discipline_tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)

    # V2 (T2 + T5). Structured applicability predicate evaluable against a PAR.
    applicability_predicate: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    code_edition_id: Mapped[str | None] = mapped_column(ForeignKey("code_editions.id"))

    version: Mapped[KbDocumentVersion] = relationship(back_populates="requirements")


class ReviewRun(Base, TimestampMixin):
    __tablename__ = "review_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"), nullable=False)
    reviewer_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    status: Mapped[ProcessingStatus] = mapped_column(Enum(ProcessingStatus), default=ProcessingStatus.queued)
    selected_kb_folder_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    stage: Mapped[str] = mapped_column(String(120), default="queued")
    summary: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    trace: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    submission: Mapped["Submission"] = relationship(back_populates="review_runs")
    issues: Mapped[list["ReviewIssue"]] = relationship(back_populates="review_run", cascade="all, delete-orphan")


class ReviewIssue(Base, TimestampMixin):
    __tablename__ = "review_issues"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    review_run_id: Mapped[str] = mapped_column(ForeignKey("review_runs.id"), nullable=False)
    issue_code: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    discipline: Mapped[str] = mapped_column(String(120), nullable=False)
    severity: Mapped[IssueSeverity] = mapped_column(Enum(IssueSeverity), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[IssueStatus] = mapped_column(Enum(IssueStatus), default=IssueStatus.open)
    applies_because: Mapped[str] = mapped_column(Text, nullable=False)
    requirement_summary: Mapped[str] = mapped_column(Text, nullable=False)
    gap_analysis: Mapped[str] = mapped_column(Text, nullable=False)
    recommendation: Mapped[str] = mapped_column(Text, nullable=False)
    reasoning_summary: Mapped[str] = mapped_column(Text, nullable=False)

    # V2 triage fields (T1). All nullable / default-valued to stay additive.
    submission_id: Mapped[str | None] = mapped_column(ForeignKey("submissions.id"))
    decision: Mapped[str] = mapped_column(String(40), default="open", nullable=False)  # FindingDecisionKind
    decision_reason: Mapped[str | None] = mapped_column(Text)
    decision_by_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    decision_at: Mapped[datetime | None] = mapped_column(DateTime)
    verifier_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    clause_quote: Mapped[str | None] = mapped_column(Text)
    applicability_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # T3: per-claim citation grounding report.
    # Shape: {grounded: bool, best_quote: str|null, claims: [{text, grounded, quote}], ungrounded: [str]}
    grounding_report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    # Verification vs. Documentation Gap split. Lets the report
    # render "X verified, Y gaps" instead of one undifferentiated
    # findings list.
    #
    #   verification_mode = "verification"      → the agent had enough
    #     evidence to evaluate compliance. Look at `verdict` for the
    #     compliant/non_compliant/borderline outcome.
    #   verification_mode = "documentation_gap" → the agent couldn't
    #     verify because the package is missing the document/value
    #     that would let it evaluate. The recommendation describes
    #     what's needed.
    #
    # Default "documentation_gap" so legacy rows (and findings the
    # synthesizer didn't tag) render as gap-mode in the report —
    # which matches their existing semantics.
    verification_mode: Mapped[str] = mapped_column(
        String(40), default="documentation_gap", nullable=False
    )
    # When verification_mode = "verification", one of:
    #   "compliant"     — design satisfies the rule
    #   "non_compliant" — design violates the rule
    #   "borderline"    — design is ambiguous; close to threshold
    # NULL on documentation_gap findings.
    verdict: Mapped[str | None] = mapped_column(String(40))

    review_run: Mapped[ReviewRun] = relationship(back_populates="issues")
    evidence: Mapped[list["IssueEvidence"]] = relationship(back_populates="issue", cascade="all, delete-orphan")


class IssueEvidence(Base, TimestampMixin):
    __tablename__ = "issue_evidence"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    issue_id: Mapped[str] = mapped_column(ForeignKey("review_issues.id"), nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(60), nullable=False)
    source_id: Mapped[str | None] = mapped_column(String)
    source_title: Mapped[str] = mapped_column(String(500), nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer)
    section_number: Mapped[str | None] = mapped_column(String(120))
    chunk_id: Mapped[str | None] = mapped_column(String)
    snippet: Mapped[str] = mapped_column(Text, nullable=False)
    coordinates: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    issue: Mapped[ReviewIssue] = relationship(back_populates="evidence")


class ChatThread(Base, TimestampMixin):
    __tablename__ = "chat_threads"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    # NULL when this thread belongs to the platform-level assistant
    # (the global /assistant page) rather than to a single submission's
    # review chat.
    submission_id: Mapped[str | None] = mapped_column(
        ForeignKey("submissions.id"), nullable=True
    )
    # Required for global threads; populated for submission-scoped
    # threads too (mirror of the submission's project's org) so we can
    # locate threads by org without joining through projects.
    organization_id: Mapped[str | None] = mapped_column(
        ForeignKey("organizations.id"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(255), default="Submission chat")

    messages: Mapped[list["ChatMessage"]] = relationship(back_populates="thread", cascade="all, delete-orphan")


class ChatMessage(Base, TimestampMixin):
    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(ForeignKey("chat_threads.id"), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    thread: Mapped[ChatThread] = relationship(back_populates="messages")


class Annotation(Base, TimestampMixin):
    __tablename__ = "annotations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"), nullable=False)
    issue_id: Mapped[str | None] = mapped_column(ForeignKey("review_issues.id"))
    submission_file_id: Mapped[str | None] = mapped_column(ForeignKey("submission_files.id"))
    page_number: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(80), default="marker")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ProcessingTask(Base, TimestampMixin):
    __tablename__ = "processing_tasks"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    task_type: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[ProcessingStatus] = mapped_column(Enum(ProcessingStatus), default=ProcessingStatus.queued)
    target_type: Mapped[str] = mapped_column(String(120), nullable=False)
    target_id: Mapped[str] = mapped_column(String, nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Higher = sooner. Workers ORDER BY priority DESC, created_at ASC,
    # so foreground actions (review_execution = 10) jump ahead of
    # background work (regulation_ingestion = 0). Same FIFO behavior
    # within a priority band.
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class AuditEvent(Base, TimestampMixin):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_id: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Invite(Base, TimestampMixin):
    """Pending email-based invite to join an organization.

    Flow: Owner sends an invite (POST /api/invites), platform persists
    a row + emails the recipient a signed-token link. Recipient clicks
    the link, signs up (or signs in if they already have an account
    with that email), and the platform consumes the token — creating
    the Membership and stamping `accepted_at`.

    The signed token in the email is the source of truth for invite
    *validity* (expires after 7 days, signed with AUTH_SECRET); the
    DB row exists so Owners can see pending invites + revoke them
    before acceptance.
    """

    __tablename__ = "invites"
    __table_args__ = (UniqueConstraint("organization_id", "email", "accepted_at"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Lower-cased email the invite was sent to. Compared case-
    # insensitively against the recipient's signup email at consume
    # time.
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    # Role the recipient gets when they accept ("owner" | "member").
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="member")
    # Owner who sent the invite (for "Invited by Maya" display).
    invited_by_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # Stamped when the recipient successfully consumes the invite.
    # NULL means pending (still listed in the Owner's pending-invites
    # tray); non-NULL invites are kept for audit but hidden from the
    # tray.
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Stamped when the Owner revokes a pending invite. Doesn't delete
    # the row — keeps a trail. A revoked invite cannot be accepted
    # even if its signed token is still within the 7-day window.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ---------------------------------------------------------------------------
# V2 foundation (Track T1): Project / Submission / PAR / Jurisdiction /
# CodeEdition / Report / FindingDecision / FindingComment.
#
# Additive — existing Session-based flow continues to work. See
# docs/product-v2-prd.md for the full rationale.
# ---------------------------------------------------------------------------


class ProjectPhase(str, enum.Enum):
    unknown = "unknown"
    schematic = "schematic"
    design_development = "design_development"
    construction_documents = "construction_documents"
    permit = "permit"
    bidding = "bidding"
    construction_administration = "construction_administration"


class SubmissionStatus(str, enum.Enum):
    received = "received"
    preprocessing = "preprocessing"
    questions_ready = "questions_ready"
    in_review = "in_review"
    reviewed = "reviewed"
    withdrawn = "withdrawn"


class SprinklerStatus(str, enum.Enum):
    full = "full"
    partial = "partial"
    none_ = "none"
    unknown = "unknown"


class MixedOccupancyMethod(str, enum.Enum):
    separated = "separated"
    non_separated = "non_separated"
    single = "single"
    unknown = "unknown"


class ParStatus(str, enum.Enum):
    draft = "draft"
    ready = "ready"


class FindingDecisionKind(str, enum.Enum):
    open = "open"
    accepted = "accepted"
    dismissed = "dismissed"
    needs_more_info = "needs_more_info"
    reopened = "reopened"


class ReportStatus(str, enum.Enum):
    draft = "draft"
    final = "final"
    archived = "archived"


class Jurisdiction(Base, TimestampMixin):
    __tablename__ = "jurisdictions"
    __table_args__ = (UniqueConstraint("organization_id", "code"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("jurisdictions.id"))
    code: Mapped[str] = mapped_column(String(80), nullable=False)  # e.g. "US", "US-CA", "US-NY-NYC"
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    amendments_document_id: Mapped[str | None] = mapped_column(ForeignKey("kb_documents.id"))

    parent: Mapped["Jurisdiction | None"] = relationship(remote_side="Jurisdiction.id")


class CodeEdition(Base, TimestampMixin):
    __tablename__ = "code_editions"
    __table_args__ = (UniqueConstraint("organization_id", "family", "year", "jurisdiction_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    family: Mapped[str] = mapped_column(String(80), nullable=False)  # e.g. "IBC", "NFPA-13"
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    jurisdiction_id: Mapped[str | None] = mapped_column(ForeignKey("jurisdictions.id"))
    label: Mapped[str] = mapped_column(String(255), nullable=False)  # "IBC 2021"


class Project(Base, TimestampMixin):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    created_by_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    project_number: Mapped[str | None] = mapped_column(String(120))
    address: Mapped[str | None] = mapped_column(String(500))
    jurisdiction_id: Mapped[str | None] = mapped_column(ForeignKey("jurisdictions.id"))
    code_edition_id: Mapped[str | None] = mapped_column(ForeignKey("code_editions.id"))
    phase: Mapped[ProjectPhase] = mapped_column(Enum(ProjectPhase), default=ProjectPhase.unknown, nullable=False)
    owner_name: Mapped[str | None] = mapped_column(String(255))
    design_team: Mapped[str | None] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    members: Mapped[list["ProjectMember"]] = relationship(back_populates="project", cascade="all, delete-orphan")
    submissions: Mapped[list["Submission"]] = relationship(back_populates="project", cascade="all, delete-orphan")


class ProjectMember(Base, TimestampMixin):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    role: Mapped[str] = mapped_column(String(40), default="reviewer", nullable=False)  # reviewer/owner/viewer

    project: Mapped[Project] = relationship(back_populates="members")


class ApplicabilityRecord(Base, TimestampMixin):
    """Project Applicability Record (PAR) — scopes retrieval + applicability."""

    __tablename__ = "applicability_records"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    submission_id: Mapped[str | None] = mapped_column(ForeignKey("submissions.id"), unique=True)
    status: Mapped[ParStatus] = mapped_column(Enum(ParStatus), default=ParStatus.draft, nullable=False)

    # Core code-scope fields (all nullable during draft; required to mark ready).
    occupancy: Mapped[str | None] = mapped_column(String(40))  # e.g. "A-2", "B", "I-2"
    mixed_occupancy_method: Mapped[MixedOccupancyMethod] = mapped_column(
        Enum(MixedOccupancyMethod), default=MixedOccupancyMethod.unknown, nullable=False
    )
    construction_type: Mapped[str | None] = mapped_column(String(20))  # e.g. "II-B", "V-A"
    sprinklered: Mapped[SprinklerStatus] = mapped_column(
        Enum(SprinklerStatus), default=SprinklerStatus.unknown, nullable=False
    )
    height_ft: Mapped[float | None] = mapped_column(Float)
    stories: Mapped[int | None] = mapped_column(Integer)
    area_sqft: Mapped[float | None] = mapped_column(Float)
    fire_separation_ft: Mapped[float | None] = mapped_column(Float)
    hazardous_materials: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    additional_facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    notes: Mapped[str | None] = mapped_column(Text)

    # 0..1 score of how complete the PAR is. Used for UI progress + gating.
    completeness_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)


class Submission(Base, TimestampMixin):
    """One design package version inside a Project.

    Since the legacy ``sessions`` pipeline was torn out in migration
    0006, a Submission is now the sole owner of the review payload:
    files, preprocessing facts, KB scope, review runs, annotations
    and chat threads all hang off here.
    """

    __tablename__ = "submissions"
    __table_args__ = (UniqueConstraint("project_id", "label"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    label: Mapped[str] = mapped_column(String(80), nullable=False)  # "S-001"
    received_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    status: Mapped[SubmissionStatus] = mapped_column(
        Enum(SubmissionStatus), default=SubmissionStatus.received, nullable=False
    )
    assigned_reviewer_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    # The user who created this submission. Sessions are user-private —
    # only the creator (and Owners, for oversight) can read or mutate
    # the submission and everything that hangs off it. NULL only for
    # legacy rows that pre-date the RBAC migration; the migration
    # backfills these to the org's earliest Owner so reads are still
    # well-defined.
    created_by_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    description: Mapped[str | None] = mapped_column(Text)
    # Inferred by the preprocessor from the uploaded design set
    # (legacy ReviewSession.inferred_disciplines / fact_model).
    inferred_disciplines: Mapped[list[str]] = mapped_column(JSON, default=list)
    fact_model: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # KB folders the reviewer chose at launch time (legacy
    # ReviewSession.selected_kb_folder_ids). Mirrors the value stored
    # on each ReviewRun; the copy here lets the UI pre-select folders
    # on a subsequent launch without rescanning history.
    selected_kb_folder_ids: Mapped[list[str]] = mapped_column(JSON, default=list)

    project: Mapped[Project] = relationship(back_populates="submissions")
    files: Mapped[list["SubmissionFile"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan"
    )
    review_runs: Mapped[list["ReviewRun"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan"
    )


class SubmissionFile(Base, TimestampMixin):
    """Files attached directly to a Submission (V2 path)."""

    __tablename__ = "submission_files"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"), nullable=False)
    role: Mapped[FileRole] = mapped_column(Enum(FileRole), nullable=False)
    filename: Mapped[str] = mapped_column(String(500), nullable=False)
    content_type: Mapped[str] = mapped_column(String(160), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    extracted_text: Mapped[str | None] = mapped_column(Text)
    sheet_id: Mapped[str | None] = mapped_column(String(80))  # T8 — drawing sheet number
    # Per-file classification (set at upload time by
    # submission_classifier.classify_submission_file). Drives routing
    # inside the inventory builder, the design-evidence retriever's
    # discipline filter, and the agent's find_sheets / find_spec_section
    # tools. NULL on legacy uploads — pipelines treat that as "unknown"
    # and fall back to filename-only behaviour.
    document_kind: Mapped[str | None] = mapped_column(String(40))
    discipline: Mapped[str | None] = mapped_column(String(40))
    document_role: Mapped[str | None] = mapped_column(String(40))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    submission: Mapped[Submission] = relationship(back_populates="files")


class FindingDecision(Base, TimestampMixin):
    """Audit-trail entry on a finding's triage state."""

    __tablename__ = "finding_decisions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    issue_id: Mapped[str] = mapped_column(ForeignKey("review_issues.id"), nullable=False)
    decision: Mapped[FindingDecisionKind] = mapped_column(
        Enum(FindingDecisionKind), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text)
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))


class FindingComment(Base, TimestampMixin):
    """Threaded comment on a finding."""

    __tablename__ = "finding_comments"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    issue_id: Mapped[str] = mapped_column(ForeignKey("review_issues.id"), nullable=False)
    author_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    parent_comment_id: Mapped[str | None] = mapped_column(ForeignKey("finding_comments.id"))


class IssueChallenge(Base):
    """Reviewer-vs-AI talkback thread on a finding.

    A reviewer can challenge any finding ("this doesn't apply because
    §X.Y exception 2 is met") and the AI responds with one of three
    structured actions:

      - concede: the reviewer is right, the finding should be dismissed
        (UI auto-dismisses on confirmation).
      - counter: the AI defends the finding with citations.
      - clarify: the AI asks for more information.

    Every exchange is persisted as a row in this table so the
    conversation is auditable and so future review runs (and the
    org-level data flywheel) can incorporate prior reviewer
    reasoning.
    """

    __tablename__ = "issue_challenges"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    issue_id: Mapped[str] = mapped_column(
        ForeignKey("review_issues.id", ondelete="CASCADE"), nullable=False
    )
    # "reviewer" | "assistant" | "system"
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Set on assistant rows; null for reviewer rows.
    ai_action: Mapped[str | None] = mapped_column(String(20))
    actor_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Report(Base, TimestampMixin):
    """Versioned deliverable per submission."""

    __tablename__ = "reports"
    __table_args__ = (UniqueConstraint("submission_id", "version"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"), nullable=False)
    review_run_id: Mapped[str | None] = mapped_column(ForeignKey("review_runs.id"))
    reviewer_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[ReportStatus] = mapped_column(Enum(ReportStatus), default=ReportStatus.draft, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="Compliance Review Report")
    executive_summary: Mapped[str | None] = mapped_column(Text)
    export_url: Mapped[str | None] = mapped_column(String(1000))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


# ---------------------------------------------------------------------------
# RFI — Request for Information
# ---------------------------------------------------------------------------
#
# An RFI is a formal question the reviewer issues back to the design
# team when a Documentation Gap finding can't be resolved without more
# information from them. Each RFI is generated from one source finding
# (the issue_id FK), rewritten into formal RFI prose by the
# rfi_generator service, and assigned a project-scoped sequential
# number that's stable for the life of the project — RFI-001 today
# must remain RFI-001 next month even after a re-run.
#
# Lifecycle: draft → issued → responded → closed (or withdrawn at any
# point). The reviewer drives those transitions; the generator only
# creates rows in `draft` status.


class RfiStatus(str, enum.Enum):
    draft = "draft"
    issued = "issued"
    responded = "responded"
    closed = "closed"
    withdrawn = "withdrawn"


class Rfi(Base, TimestampMixin):
    """Request for Information generated from a Documentation Gap finding."""

    __tablename__ = "rfis"
    # Project-scoped uniqueness — RFI-001 is unique within a project but
    # two different projects can both have an RFI-001.
    __table_args__ = (UniqueConstraint("project_id", "rfi_number"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)

    # Scoping FKs. project_id is the durability anchor — RFI numbers
    # live with the project across submission re-runs.
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    submission_id: Mapped[str] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Source finding the RFI was rewritten from. Nullable + SET NULL on
    # delete so a freestanding RFI (or one whose source was purged)
    # still survives in the project's RFI register.
    issue_id: Mapped[str | None] = mapped_column(
        ForeignKey("review_issues.id", ondelete="SET NULL"), index=True
    )

    # Project-scoped sequential number, stored once at generate time,
    # never recomputed. Display as ``RFI-{rfi_number:03d}`` in the UI.
    rfi_number: Mapped[int] = mapped_column(Integer, nullable=False)

    # The deliverable content. ``subject`` is the heading; ``question``
    # is the formal RFI question text rewritten by the LLM from the
    # source finding's gap_analysis + recommendation; ``suggested_response``
    # gives the design team a starting point so they don't reply with
    # "what do you mean?".
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    discipline: Mapped[str] = mapped_column(String(120), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    suggested_response: Mapped[str | None] = mapped_column(Text)

    # Source references for traceability on the printed RFI page.
    clause_reference: Mapped[str | None] = mapped_column(String(160))
    drawing_reference: Mapped[str | None] = mapped_column(String(160))

    # Lifecycle. Created in draft; reviewer flips to issued when sending
    # to the design team; design team's reply lands in response_text and
    # status moves to responded; reviewer closes when satisfied.
    status: Mapped[RfiStatus] = mapped_column(
        Enum(RfiStatus), default=RfiStatus.draft, nullable=False
    )
    issued_at: Mapped[datetime | None] = mapped_column(DateTime)
    response_text: Mapped[str | None] = mapped_column(Text)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)

    # Audit — who promoted the source finding to an RFI.
    created_by_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    # Free-form metadata for export hooks (Procore RFI id, attachment
    # references, etc.) so we don't need a migration every time we
    # integrate with another tracker.
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

