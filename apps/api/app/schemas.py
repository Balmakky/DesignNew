from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models import (
    FileRole,
    IssueSeverity,
    IssueStatus,
    MixedOccupancyMethod,
    ParStatus,
    ProcessingStatus,
    ProjectPhase,
    ReportStatus,
    RfiStatus,
    SprinklerStatus,
    SubmissionStatus,
)


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class UserRead(ORMModel):
    id: str
    email: str
    display_name: str


class OrganizationRead(ORMModel):
    id: str
    name: str
    slug: str


class DevSessionRead(BaseModel):
    user: UserRead
    organization: OrganizationRead


class SubmissionFileRead(ORMModel):
    id: str
    role: FileRole
    filename: str
    content_type: str
    size_bytes: int
    page_count: int | None = None
    sheet_id: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class KbFolderCreate(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    description: str | None = None
    code_family: str | None = None
    version: str | None = None
    parent_folder_id: str | None = None
    # "org"  — Public Knowledge Base, shared with everyone in the org.
    # "user" — Private Knowledge Base, only visible to the creator.
    # Defaults to "org" when omitted (preserves the historical
    # behaviour where every new folder was org-shared).
    visibility: str = Field(default="org", pattern="^(org|user)$")
    # Ingestion mode for this folder.
    #   "regulation" — extract normative requirements (shall/must/may)
    #                  into kb_requirements; powers the review engine.
    #   "smart_rag"  — chunks + embeddings only; powers retrieval-only
    #                  flows like the assistant chat / context fetch.
    # Defaults to "regulation" so existing API clients keep working.
    kind: str = Field(default="regulation", pattern="^(regulation|smart_rag)$")


class KbFolderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    description: str | None = None
    code_family: str | None = None
    version: str | None = None
    # Pass an explicit null to move a folder to the root.
    parent_folder_id: str | None = Field(default=None)


class KbFolderRead(ORMModel):
    id: str
    name: str
    description: str | None
    code_family: str | None
    version: str | None
    parent_folder_id: str | None = None
    visibility: str = "org"
    kind: str = "regulation"
    created_by_user_id: str | None = None
    # Aggregates surfaced in the card grid. These are derived at query time —
    # not stored on the folder row — so renames/uploads don't need to
    # denormalize. See KbFolderStats in app.api.kb._folder_reads.
    document_count: int = 0
    subfolder_count: int = 0
    processing_count: int = 0
    created_at: datetime
    updated_at: datetime


class KbFolderBreadcrumb(BaseModel):
    id: str
    name: str


class KbFolderTreeNode(ORMModel):
    id: str
    name: str
    parent_folder_id: str | None = None
    document_count: int = 0
    subfolder_count: int = 0


class KbDocumentVersionRead(ORMModel):
    id: str
    version_label: str
    source_filename: str
    content_type: str
    status: ProcessingStatus
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    # Live counts and health — populated at endpoint time, not stored
    # on the row. Tick up during in-flight ingestion (so the user
    # watches chunks land), settle once status flips to completed.
    chunk_count: int = 0
    requirement_count: int = 0
    # Derived health badge:
    #   "queued"           — task hasn't started yet
    #   "running"          — ingestion in progress (counts ticking up)
    #   "healthy"          — completed, no batch errors, has output
    #   "needs_re_ingest"  — completed but had silent batch failures
    #   "no_requirements"  — completed but produced 0 requirements
    #                        (only flagged when LLM was enabled)
    #   "failed"           — task failed outright
    ingest_health: str = "queued"


class KbDocumentRead(ORMModel):
    id: str
    folder_id: str
    title: str
    code_family: str | None
    discipline_tags: list[str] = Field(default_factory=list)
    current_version_id: str | None
    versions: list[KbDocumentVersionRead] = Field(default_factory=list)
    # "regulation" | "reference" | "standard" — "reference" docs skip
    # the requirement-extraction step. Defaults to "regulation".
    kind: str = "regulation"
    created_at: datetime


# Paginated wrapper used by list endpoints that can grow large
# (folders, documents). Frontend pages through with limit/offset.
class PagedKbFolders(BaseModel):
    items: list["KbFolderRead"]
    total: int
    has_more: bool


class PagedKbDocuments(BaseModel):
    items: list["KbDocumentRead"]
    total: int
    has_more: bool


class KbChunkRead(ORMModel):
    id: str
    chunk_index: int
    text: str
    page_number: int | None
    section_number: str | None
    section_title: str | None
    discipline_tags: list[str] = Field(default_factory=list)


class KbChunkUpdate(BaseModel):
    """Patch a chunk's curated text. Used by the document editor to
    correct bad extractions in place. Optional fields: anything
    omitted is left untouched. The API re-embeds the chunk on text
    change so retrieval scores stay aligned."""

    text: str | None = Field(default=None, min_length=1)
    section_number: str | None = None
    section_title: str | None = None


class KbRequirementRead(ORMModel):
    id: str
    requirement_key: str
    summary: str
    normative_text: str
    applicability: dict[str, Any] = Field(default_factory=dict)
    discipline_tags: list[str] = Field(default_factory=list)
    confidence: float


class SearchResult(BaseModel):
    source_type: Literal["kb_chunk", "kb_requirement", "submission_file"]
    source_id: str
    title: str
    score: float
    snippet: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class TaskRead(ORMModel):
    id: str
    task_type: str
    status: ProcessingStatus
    target_type: str
    target_id: str
    progress: int
    error_message: str | None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class ReviewLaunch(BaseModel):
    selected_kb_folder_ids: list[str]


class IssueEvidenceRead(ORMModel):
    id: str
    evidence_type: str
    source_id: str | None
    source_title: str
    page_number: int | None
    section_number: str | None
    chunk_id: str | None
    snippet: str
    coordinates: dict[str, Any] | None = None


class ReviewIssueRead(ORMModel):
    id: str
    issue_code: str
    title: str
    discipline: str
    severity: IssueSeverity
    confidence: float
    status: IssueStatus
    applies_because: str
    requirement_summary: str
    gap_analysis: str
    recommendation: str
    reasoning_summary: str
    # Verification vs. Documentation Gap split. See models.ReviewIssue.
    verification_mode: str = "documentation_gap"
    verdict: str | None = None
    evidence: list[IssueEvidenceRead] = Field(default_factory=list)


class ReviewRunRead(ORMModel):
    id: str
    submission_id: str
    status: ProcessingStatus
    selected_kb_folder_ids: list[str] = Field(default_factory=list)
    progress: int
    stage: str
    summary: str | None
    error_message: str | None
    trace: dict[str, Any] = Field(default_factory=dict)
    issues: list[ReviewIssueRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    # Optional — when set, append to an existing thread. When omitted,
    # the assistant endpoint creates a new thread (so the reviewer can
    # have multiple parallel conversations per submission and keep
    # them in the sidebar history).
    thread_id: str | None = None


class KbChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    folder_ids: list[str] = Field(default_factory=list)
    limit: int = Field(default=6, ge=1, le=12)


class ChatMessageRead(ORMModel):
    id: str
    role: str
    content: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime


class ChatResponse(BaseModel):
    thread_id: str
    messages: list[ChatMessageRead]


class KbChatResponse(BaseModel):
    answer: str
    grounded: bool = True
    folder_ids: list[str] = Field(default_factory=list)
    results: list[SearchResult] = Field(default_factory=list)


class AnnotationRead(ORMModel):
    id: str
    submission_id: str
    issue_id: str | None
    submission_file_id: str | None
    page_number: int | None
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)


class AnnotationCreate(BaseModel):
    issue_id: str | None = None
    submission_file_id: str | None = None
    page_number: int | None = None
    kind: str = "marker"
    payload: dict[str, Any] = Field(default_factory=dict)


class SystemConfigRead(BaseModel):
    llm_provider: str
    llm_enabled: bool
    llm_model: str
    # Separate model used for bulk KB ingestion (cheaper tier, batched calls).
    ingestion_llm_model: str
    ingestion_batch_size: int
    document_adapter: str
    storage_adapter: str
    embedding_provider: str
    embedding_dimensions: int
    retriever_reranker: str
    retriever_rrf_k: int


class IngestionModelOption(BaseModel):
    """One selectable option in the global ingestion-model picker.

    ``tier`` drives the colored chip on the Settings card; ``cost_rank`` is
    an int sort key (1 = cheapest) so the UI can order without hard-coding
    model names.
    """

    id: str
    label: str
    description: str
    tier: Literal["fast", "balanced", "premium"]
    cost_rank: int


class IngestionModelConfig(BaseModel):
    provider: str
    current_model: str
    is_override: bool
    env_default: str
    options: list[IngestionModelOption]


class IngestionModelUpdate(BaseModel):
    # Pass explicit ``null`` to clear the override and fall back to env.
    model_id: str | None = None


class ReembedRequest(BaseModel):
    folder_ids: list[str] = Field(default_factory=list)
    document_version_ids: list[str] = Field(default_factory=list)


class ReembedSummary(BaseModel):
    chunks_updated: int
    requirements_updated: int
    embedding_provider: str
    embedding_dimensions: int
    pgvector_persisted: bool


class ReseedPredicatesSummary(BaseModel):
    """Result of re-seeding applicability predicates onto sample KB requirements.

    ``updated`` counts requirements that had an empty predicate and got one
    attached. ``skipped`` counts those that already had a predicate. ``missing``
    lists requirement keys from the seed that weren't present in the DB.
    """

    updated: int
    skipped: int
    missing: list[str]


# ---------------------------------------------------------------------------
# V2 schemas (Track T1)
# ---------------------------------------------------------------------------


class JurisdictionCreate(BaseModel):
    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=255)
    parent_id: str | None = None
    amendments_document_id: str | None = None


class JurisdictionRead(ORMModel):
    id: str
    code: str
    name: str
    parent_id: str | None = None
    amendments_document_id: str | None = None
    created_at: datetime


class CodeEditionCreate(BaseModel):
    family: str = Field(min_length=1, max_length=80)
    year: int = Field(ge=1900, le=2100)
    jurisdiction_id: str | None = None
    label: str = Field(min_length=1, max_length=255)


class CodeEditionRead(ORMModel):
    id: str
    family: str
    year: int
    jurisdiction_id: str | None = None
    label: str
    created_at: datetime


class ProjectMemberRead(ORMModel):
    id: str
    user_id: str
    role: str


class ProjectCreate(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    project_number: str | None = None
    address: str | None = None
    jurisdiction_id: str | None = None
    code_edition_id: str | None = None
    phase: ProjectPhase = ProjectPhase.unknown
    owner_name: str | None = None
    design_team: str | None = None
    description: str | None = None


class ProjectUpdate(BaseModel):
    name: str | None = None
    project_number: str | None = None
    address: str | None = None
    jurisdiction_id: str | None = None
    code_edition_id: str | None = None
    phase: ProjectPhase | None = None
    owner_name: str | None = None
    design_team: str | None = None
    description: str | None = None
    is_archived: bool | None = None


class ProjectRead(ORMModel):
    id: str
    name: str
    project_number: str | None = None
    address: str | None = None
    jurisdiction_id: str | None = None
    code_edition_id: str | None = None
    phase: ProjectPhase
    owner_name: str | None = None
    design_team: str | None = None
    description: str | None = None
    is_archived: bool
    created_at: datetime
    updated_at: datetime
    members: list[ProjectMemberRead] = Field(default_factory=list)


class ApplicabilityRecordUpsert(BaseModel):
    occupancy: str | None = None
    mixed_occupancy_method: MixedOccupancyMethod | None = None
    construction_type: str | None = None
    sprinklered: SprinklerStatus | None = None
    height_ft: float | None = None
    stories: int | None = None
    area_sqft: float | None = None
    fire_separation_ft: float | None = None
    hazardous_materials: bool | None = None
    additional_facts: dict[str, Any] | None = None
    notes: str | None = None
    status: ParStatus | None = None


class ApplicabilityRecordRead(ORMModel):
    id: str
    project_id: str
    submission_id: str | None = None
    status: ParStatus
    occupancy: str | None = None
    mixed_occupancy_method: MixedOccupancyMethod
    construction_type: str | None = None
    sprinklered: SprinklerStatus
    height_ft: float | None = None
    stories: int | None = None
    area_sqft: float | None = None
    fire_separation_ft: float | None = None
    hazardous_materials: bool
    additional_facts: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None
    completeness_score: float
    created_at: datetime
    updated_at: datetime


class SubmissionCreate(BaseModel):
    project_id: str
    label: str | None = None  # auto-generated if omitted (S-001, S-002, ...)
    description: str | None = None
    assigned_reviewer_id: str | None = None


class SubmissionUpdate(BaseModel):
    label: str | None = None
    description: str | None = None
    assigned_reviewer_id: str | None = None
    status: SubmissionStatus | None = None


class SubmissionRead(ORMModel):
    id: str
    project_id: str
    label: str
    received_at: datetime
    status: SubmissionStatus
    assigned_reviewer_id: str | None = None
    description: str | None = None
    inferred_disciplines: list[str] = Field(default_factory=list)
    fact_model: dict[str, Any] = Field(default_factory=dict)
    selected_kb_folder_ids: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class PreprocessRead(BaseModel):
    """Result of running the classifier on a submission's uploaded files.

    The legacy flow returned a list of free-text clarification questions to
    pose to the reviewer. With the PAR structured form that's no longer
    needed — the reviewer fills the PAR directly — so we just surface what
    the classifier inferred. The UI uses this to pre-fill PAR hints and
    show which disciplines will drive retrieval.
    """

    submission: SubmissionRead
    classification: dict[str, Any] = Field(default_factory=dict)


class FindingRead(ORMModel):
    """V2 finding read model for the reviewer workspace (Track T4).

    Intentionally distinct from ``ReviewIssueRead``: this schema includes
    the triage + verification columns (``decision``, ``verifier_passed``,
    ``clause_quote``, ``applicability_snapshot``, ``grounding_report``)
    that the workspace UI needs, and ``ReviewIssueRead`` stays stable for
    the legacy session-based review page.
    """

    id: str
    issue_code: str
    title: str
    discipline: str
    severity: IssueSeverity
    confidence: float
    status: IssueStatus
    decision: str
    decision_reason: str | None = None
    decision_by_id: str | None = None
    decision_at: datetime | None = None
    applies_because: str
    requirement_summary: str
    gap_analysis: str
    recommendation: str
    reasoning_summary: str
    verifier_passed: bool
    clause_quote: str | None = None
    applicability_snapshot: dict[str, Any] = Field(default_factory=dict)
    grounding_report: dict[str, Any] = Field(default_factory=dict)
    # Verification vs. Documentation Gap split — drives the report
    # header's "X verified + Y gaps" headline metric and the per-
    # finding mode chip.
    verification_mode: str = "documentation_gap"
    verdict: str | None = None
    evidence: list[IssueEvidenceRead] = Field(default_factory=list)
    review_run_id: str


class FindingDecisionRead(ORMModel):
    id: str
    issue_id: str
    decision: str
    reason: str | None = None
    actor_user_id: str | None = None
    created_at: datetime


class FindingDecisionCreate(BaseModel):
    decision: Literal["open", "accepted", "dismissed", "needs_more_info", "reopened"]
    reason: str | None = None


class FindingCommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    parent_comment_id: str | None = None


class FindingCommentRead(ORMModel):
    id: str
    issue_id: str
    author_user_id: str | None = None
    body: str
    parent_comment_id: str | None = None
    created_at: datetime


class ReportCreate(BaseModel):
    submission_id: str
    review_run_id: str | None = None
    title: str | None = None
    executive_summary: str | None = None


class ReportRead(ORMModel):
    id: str
    submission_id: str
    review_run_id: str | None = None
    reviewer_id: str | None = None
    version: int
    status: ReportStatus
    title: str
    executive_summary: str | None = None
    export_url: str | None = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# RFI — Request for Information
# ---------------------------------------------------------------------------


class RfiRead(ORMModel):
    id: str
    project_id: str
    submission_id: str
    issue_id: str | None = None
    rfi_number: int
    # Display-formatted "RFI-001" string — set by the router so the
    # frontend never has to format-pad on its own.
    display_number: str
    subject: str
    discipline: str
    question: str
    suggested_response: str | None = None
    clause_reference: str | None = None
    drawing_reference: str | None = None
    status: RfiStatus
    issued_at: datetime | None = None
    response_text: str | None = None
    responded_at: datetime | None = None
    closed_at: datetime | None = None
    created_by_id: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class RfiGenerateRequest(BaseModel):
    """Body for POST /submissions/{id}/rfis/generate.

    ``issue_ids`` is the list of finding ids the reviewer wants to
    promote to RFIs. The generator will silently skip ids that are
    already promoted, that aren't documentation_gap mode, or that
    don't belong to the submission.
    """

    issue_ids: list[str] = Field(default_factory=list)


class RfiGenerateResponse(BaseModel):
    rfis: list[RfiRead]
    requested: int
    created: int
    skipped: int


class RfiUpdate(BaseModel):
    """Partial update — only the fields the reviewer can edit pre-issue,
    plus lifecycle transitions."""

    subject: str | None = None
    question: str | None = None
    suggested_response: str | None = None
    clause_reference: str | None = None
    drawing_reference: str | None = None
    status: RfiStatus | None = None
    response_text: str | None = None
