export type ProcessingStatus = "queued" | "running" | "completed" | "failed";
export type FileRole = "design" | "context" | "regulation";

// ---------------------------------------------------------------------------
// Submission files — replaces the deprecated SessionFile type.
// ---------------------------------------------------------------------------

export type SubmissionFile = {
  id: string;
  role: FileRole;
  filename: string;
  content_type: string;
  size_bytes: number;
  page_count?: number | null;
  metadata_json: Record<string, unknown>;
  created_at: string;
};

export type KbFolder = {
  id: string;
  name: string;
  description?: string | null;
  code_family?: string | null;
  version?: string | null;
  parent_folder_id?: string | null;
  // "org" = Public Knowledge Base (org-shared); "user" = Private
  // Knowledge Base (only the creator can read/write).
  visibility: "org" | "user";
  // Ingestion mode.
  //   "regulation" — Regulations → Rules. Extracts normative clauses.
  //   "smart_rag"  — Smart RAG. Chunks + embeddings, no extraction.
  // Folders are scoped to one mode (server enforces tree consistency
  // and overrides KbDocument.kind on upload to match).
  kind: "regulation" | "smart_rag";
  created_by_user_id?: string | null;
  // Aggregates surfaced by the card grid; zero when uncounted.
  document_count: number;
  subfolder_count: number;
  processing_count: number;
  created_at: string;
  updated_at: string;
};

export type KbFolderBreadcrumb = {
  id: string;
  name: string;
};

export type KbFolderTreeNode = {
  id: string;
  name: string;
  parent_folder_id?: string | null;
  document_count: number;
  subfolder_count: number;
};

export type KbFolderCreate = {
  name: string;
  description?: string | null;
  code_family?: string | null;
  version?: string | null;
  parent_folder_id?: string | null;
  visibility?: "org" | "user";
  kind?: "regulation" | "smart_rag";
};

export type KbFolderUpdate = {
  name?: string | null;
  description?: string | null;
  code_family?: string | null;
  version?: string | null;
  parent_folder_id?: string | null;
};

export type IngestHealth =
  | "queued"
  | "running"
  | "healthy"
  | "needs_re_ingest"
  | "no_requirements"
  | "failed";

export type KbDocumentVersion = {
  id: string;
  version_label: string;
  source_filename: string;
  content_type: string;
  status: ProcessingStatus;
  metadata_json: Record<string, unknown>;
  created_at: string;
  // Live counts populated at request time. Tick up while ingestion is
  // in flight, settle once status flips to completed.
  chunk_count: number;
  requirement_count: number;
  ingest_health: IngestHealth;
};

export type Paged<T> = {
  items: T[];
  total: number;
  has_more: boolean;
};

export type KbDocumentKind = "regulation" | "reference" | "standard";

export type KbDocument = {
  id: string;
  folder_id: string;
  title: string;
  code_family?: string | null;
  discipline_tags: string[];
  current_version_id?: string | null;
  versions: KbDocumentVersion[];
  // "regulation" → run requirement extraction
  // "reference"  → chunk + embed only (no requirements)
  // "standard"   → reserved for mixed normative/informative docs
  kind: KbDocumentKind;
  created_at: string;
};

export type Evidence = {
  id: string;
  evidence_type: "regulation" | "design" | string;
  source_id?: string | null;
  source_title: string;
  page_number?: number | null;
  section_number?: string | null;
  chunk_id?: string | null;
  snippet: string;
  coordinates?: Record<string, unknown> | null;
};

export type ReviewIssue = {
  id: string;
  issue_code: string;
  title: string;
  discipline: string;
  severity: "critical" | "high" | "medium" | "low" | "advisory";
  confidence: number;
  status: "open" | "needs_more_info" | "resolved" | "dismissed";
  applies_because: string;
  requirement_summary: string;
  gap_analysis: string;
  recommendation: string;
  reasoning_summary: string;
  evidence: Evidence[];
};

export type ReviewRun = {
  id: string;
  submission_id: string;
  status: ProcessingStatus;
  selected_kb_folder_ids: string[];
  progress: number;
  stage: string;
  summary?: string | null;
  error_message?: string | null;
  trace: Record<string, unknown>;
  issues: ReviewIssue[];
  created_at: string;
  updated_at: string;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant" | string;
  content: string;
  citations: Record<string, unknown>[];
  created_at: string;
};

export type KbChunk = {
  id: string;
  chunk_index: number;
  text: string;
  page_number?: number | null;
  section_number?: string | null;
  section_title?: string | null;
  discipline_tags: string[];
};

export type KbRequirement = {
  id: string;
  requirement_key: string;
  summary: string;
  normative_text: string;
  applicability: Record<string, unknown>;
  discipline_tags: string[];
  confidence: number;
};

export type SearchResult = {
  source_type: "kb_chunk" | "kb_requirement" | "submission_file";
  source_id: string;
  title: string;
  score: number;
  snippet: string;
  metadata: Record<string, unknown>;
};

export type KbChatResponse = {
  answer: string;
  grounded: boolean;
  folder_ids: string[];
  results: SearchResult[];
};

export type SystemConfig = {
  llm_provider: string;
  llm_enabled: boolean;
  llm_model: string;
  ingestion_llm_model: string;
  ingestion_batch_size: number;
  document_adapter: string;
  storage_adapter: string;
  embedding_provider: string;
  embedding_dimensions: number;
  retriever_reranker: string;
  retriever_rrf_k: number;
};

export type IngestionModelTier = "fast" | "balanced" | "premium";

export type IngestionModelOption = {
  id: string;
  label: string;
  description: string;
  tier: IngestionModelTier;
  cost_rank: number;
};

export type IngestionModelConfig = {
  provider: string;
  current_model: string;
  is_override: boolean;
  env_default: string;
  options: IngestionModelOption[];
};

// ---------------------------------------------------------------------------
// V2 types (Projects, Submissions, PAR)
// ---------------------------------------------------------------------------

export type ProjectPhase =
  | "unknown"
  | "schematic"
  | "design_development"
  | "construction_documents"
  | "permit"
  | "bidding"
  | "construction_administration";

export type SubmissionStatus =
  | "received"
  | "preprocessing"
  | "questions_ready"
  | "in_review"
  | "revisions_requested"
  | "approved"
  | "closed";

export type ParStatus = "draft" | "confirmed" | "stale";

export type SprinklerStatus = "unknown" | "none" | "partial" | "full";
export type MixedOccupancyMethod =
  | "unknown"
  | "single"
  | "non_separated"
  | "separated";

export type Project = {
  id: string;
  name: string;
  project_number?: string | null;
  address?: string | null;
  jurisdiction_id?: string | null;
  code_edition_id?: string | null;
  phase: ProjectPhase;
  owner_name?: string | null;
  design_team?: string | null;
  description?: string | null;
  is_archived: boolean;
  created_at: string;
  updated_at: string;
};

export type Submission = {
  id: string;
  project_id: string;
  label: string;
  received_at: string;
  status: SubmissionStatus;
  assigned_reviewer_id?: string | null;
  description?: string | null;
  created_at: string;
  // KB folder ids the reviewer used last time. The Context page's
  // "Regenerate analysis" button reuses this list so the user doesn't
  // have to re-pick every time.
  selected_kb_folder_ids?: string[];
};

export type ApplicabilityRecord = {
  id: string;
  project_id: string;
  submission_id?: string | null;
  status: ParStatus;
  occupancy?: string | null;
  mixed_occupancy_method: MixedOccupancyMethod;
  construction_type?: string | null;
  sprinklered: SprinklerStatus;
  height_ft?: number | null;
  stories?: number | null;
  area_sqft?: number | null;
  fire_separation_ft?: number | null;
  hazardous_materials: boolean;
  additional_facts: Record<string, unknown>;
  notes?: string | null;
  completeness_score: number;
  created_at: string;
  updated_at: string;
};

export type ApplicabilityRecordUpsert = {
  occupancy?: string | null;
  mixed_occupancy_method?: MixedOccupancyMethod | null;
  construction_type?: string | null;
  sprinklered?: SprinklerStatus | null;
  height_ft?: number | null;
  stories?: number | null;
  area_sqft?: number | null;
  fire_separation_ft?: number | null;
  hazardous_materials?: boolean | null;
  additional_facts?: Record<string, unknown> | null;
  notes?: string | null;
  status?: ParStatus | null;
};

// ---------------------------------------------------------------------------
// AI-driven dynamic PAR field — the LLM proposes these per-project so the
// reviewer can capture facts the static schema doesn't ask for (atria,
// helipads, refrigerated storage, special process equipment, etc.).
// They live alongside the user-fillable values inside
// ApplicabilityRecord.additional_facts under the reserved keys
// "_dynamic_fields" (the spec list) and "_field_evidence" (per-field
// citation back to the design page that triggered the suggestion).
// ---------------------------------------------------------------------------

export type DynamicParFieldType = "number" | "select" | "text" | "boolean";

export type DynamicParFieldOption = {
  value: string;
  label: string;
};

export type DynamicParField = {
  id: string;
  label: string;
  type: DynamicParFieldType;
  options: DynamicParFieldOption[];
  unit: string;
  needed_by: string[];
  why_it_matters: string;
  evidence_pages: string[];
  suggested_value: string | number | boolean | null;
  required: boolean;
};

export type ParFieldEvidence = {
  value: unknown;
  confidence: number;
  source: string;
};

// ---------------------------------------------------------------------------
// Reviewer ↔ AI talkback on findings (Track T5 — challenge threads)
// ---------------------------------------------------------------------------

export type ChallengeAiAction = "concede" | "counter" | "clarify";

export type IssueChallengeMessage = {
  id: string;
  issue_id: string;
  role: "reviewer" | "assistant" | "system";
  content: string;
  ai_action: ChallengeAiAction | null;
  metadata: { citations?: { ref: string; quote: string }[] } & Record<
    string,
    unknown
  >;
  created_at: string;
};

export type ChallengeThreadResponse = {
  thread: IssueChallengeMessage[];
  issue: {
    id: string;
    status: Finding["status"];
    severity: Finding["severity"];
    confidence: number;
  };
};

// ---------------------------------------------------------------------------
// V2 Finding + triage (Track T4 — reviewer workspace)
// ---------------------------------------------------------------------------

export type FindingDecisionKind =
  | "open"
  | "accepted"
  | "dismissed"
  | "needs_more_info"
  | "reopened";

export type FindingEvidence = {
  id: string;
  evidence_type: "regulation" | "design" | string;
  source_id?: string | null;
  source_title: string;
  page_number?: number | null;
  section_number?: string | null;
  chunk_id?: string | null;
  snippet: string;
  coordinates?: Record<string, unknown> | null;
};

export type GroundingClaim = {
  text: string;
  grounded: boolean;
  quote?: string | null;
};

export type GroundingReport = {
  grounded?: boolean;
  best_quote?: string | null;
  claims?: GroundingClaim[];
  ungrounded?: string[];
};

export type Finding = {
  id: string;
  issue_code: string;
  title: string;
  discipline: string;
  severity: "critical" | "high" | "medium" | "low" | "advisory";
  confidence: number;
  status: "open" | "needs_more_info" | "resolved" | "dismissed";
  decision: FindingDecisionKind | string;
  decision_reason?: string | null;
  decision_by_id?: string | null;
  decision_at?: string | null;
  applies_because: string;
  requirement_summary: string;
  gap_analysis: string;
  recommendation: string;
  reasoning_summary: string;
  verifier_passed: boolean;
  clause_quote?: string | null;
  applicability_snapshot: Record<string, unknown>;
  grounding_report: GroundingReport;
  // Verification vs. Documentation Gap split. Defaults to
  // documentation_gap on legacy rows (pre-migration 0014).
  verification_mode?: "verification" | "documentation_gap";
  verdict?: "compliant" | "non_compliant" | "borderline" | null;
  evidence: FindingEvidence[];
  review_run_id: string;
};

export type FindingDecision = {
  id: string;
  issue_id: string;
  decision: string;
  reason?: string | null;
  actor_user_id?: string | null;
  created_at: string;
};

// ---------------------------------------------------------------------------
// RFI — Request for Information
// ---------------------------------------------------------------------------

export type RfiStatus =
  | "draft"
  | "issued"
  | "responded"
  | "closed"
  | "withdrawn";

export type Rfi = {
  id: string;
  project_id: string;
  submission_id: string;
  /** Source finding id; null if the source finding was deleted after
   *  the RFI was promoted (the RFI survives in the project register). */
  issue_id: string | null;
  /** Project-scoped sequential integer. Display via `display_number`. */
  rfi_number: number;
  /** Backend-formatted "RFI-001" string. */
  display_number: string;
  subject: string;
  discipline: string;
  question: string;
  suggested_response: string | null;
  clause_reference: string | null;
  drawing_reference: string | null;
  status: RfiStatus;
  issued_at: string | null;
  response_text: string | null;
  responded_at: string | null;
  closed_at: string | null;
  created_by_id: string | null;
  metadata_json: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export type RfiGenerateResponse = {
  rfis: Rfi[];
  requested: number;
  created: number;
  skipped: number;
};

export type RfiUpdate = Partial<{
  subject: string;
  question: string;
  suggested_response: string | null;
  clause_reference: string | null;
  drawing_reference: string | null;
  status: RfiStatus;
  response_text: string | null;
}>;
