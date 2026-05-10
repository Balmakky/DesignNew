import type {
  ApplicabilityRecord,
  ApplicabilityRecordUpsert,
  Finding,
  FindingDecision,
  FindingDecisionKind,
  IngestionModelConfig,
  KbChatResponse,
  KbChunk,
  KbDocument,
  KbFolder,
  KbFolderBreadcrumb,
  KbFolderCreate,
  KbFolderTreeNode,
  KbFolderUpdate,
  KbRequirement,
  Paged,
  Project,
  ReviewRun,
  Submission,
  SubmissionFile,
  SystemConfig,
} from "./types";

// Empty string = same-origin fetches (e.g. "/api/projects"), which
// next.config.js rewrites internally to the api container over the
// Docker network. This makes the app work identically whether you hit
// the web container directly on localhost:3000 or through a Cloudflare
// Tunnel — the browser never has to know where the API actually lives.
// Set NEXT_PUBLIC_API_BASE_URL to override (e.g. when running the
// frontend outside Docker against a remote API).
const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";

/** Direct URL to a submission file's raw content — used by inline document previewers. */
export function submissionFileUrl(submissionId: string, fileId: string): string {
  return `${API_BASE}/api/submissions/${submissionId}/files/${fileId}/content`;
}

/**
 * Server-rendered image URL for a single page of a submission PDF —
 * used by the polished design viewer in the reviewer workspace. Page
 * numbers are 1-indexed. Returns 415 for non-PDF files; the viewer
 * falls back to an "Open in new tab" link in that case.
 */
export function submissionFilePageImageUrl(
  submissionId: string,
  fileId: string,
  pageNumber: number,
  scale = 1.6,
): string {
  return `${API_BASE}/api/submissions/${submissionId}/files/${fileId}/pages/${pageNumber}?scale=${scale}`;
}

/**
 * Direct URL to a KB document's raw file (PDF, etc.). Powers the
 * citation viewer modal in the reviewer workspace — append `#page=N`
 * to deep-link the browser PDF viewer to the cited page.
 */
export function kbDocumentRawUrl(documentId: string): string {
  return `${API_BASE}/api/kb/documents/${documentId}/raw`;
}

/**
 * ApiError preserves the HTTP status alongside the parsed message so
 * call sites can branch on specific codes (e.g. 409 = "wait, retry
 * later") without string-matching the message.
 */
export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
    this.name = "ApiError";
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}/api${path}`, {
    ...init,
    cache: "no-store",
    // Always send the session cookie. Same-origin requests get it for
    // free; cross-origin (e.g. when NEXT_PUBLIC_API_BASE_URL points
    // at a different host) need this explicit "include" so the auth
    // cookie travels.
    credentials: "include",
    headers:
      init?.body instanceof FormData
        ? init.headers
        : { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) {
    // FastAPI errors are JSON of the form {"detail": "..."} or
    // {"detail": [{...validation...}]}. Pull the human message out
    // instead of throwing the raw JSON string at the user.
    const raw = await res.text();
    let detail = raw;
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        if (typeof parsed.detail === "string") {
          detail = parsed.detail;
        } else if (Array.isArray(parsed.detail)) {
          // Pydantic validation error array — collapse to readable line.
          detail = parsed.detail
            .map((d: { msg?: string; loc?: unknown[] }) =>
              d.loc ? `${d.loc.join(".")}: ${d.msg ?? ""}` : (d.msg ?? ""),
            )
            .filter(Boolean)
            .join("; ");
        }
      }
    } catch {
      /* not JSON — fall back to raw text */
    }
    throw new ApiError(res.status, detail || `Request failed: ${res.status}`);
  }
  // 204 responses (e.g. DELETE /kb/folders/{id}) have no body — return
  // ``null`` instead of crashing res.json().
  if (res.status === 204) {
    return null as T;
  }
  return (await res.json()) as T;
}

// ---------------------------------------------------------------------------
// Auth
// ---------------------------------------------------------------------------

export type CurrentUser = {
  user_id: string;
  email: string;
  display_name: string;
  organization_id: string;
  organization_name: string;
  /**
   * Org membership role — drives client-side hide-vs-disable for
   * Owner-only UI affordances (project create, KB write, member
   * management). Server enforces too — this is just to avoid
   * rendering dead buttons.
   */
  role: "owner" | "member";
};

export const auth = {
  me: () => request<CurrentUser>("/auth/me"),
  /**
   * Soft variant for the initial "am I logged in?" probe.
   *
   * Returns null on 401 (unauthed) or 503 (real auth not enabled in
   * dev) instead of throwing, so the auth gate doesn't surface a
   * dev-mode error overlay for the entirely expected case of a
   * visitor landing on /login while not signed in. Other errors
   * still throw because they represent real problems (backend down,
   * cors misconfigured, etc.).
   */
  meSoft: async (): Promise<CurrentUser | null> => {
    try {
      return await request<CurrentUser>("/auth/me");
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 503)) {
        return null;
      }
      throw err;
    }
  },
  signup: (body: {
    email: string;
    password: string;
    display_name: string;
    organization_name?: string;
  }) =>
    request<CurrentUser>("/auth/signup", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  login: (body: { email: string; password: string }) =>
    request<CurrentUser>("/auth/login", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  logout: () => request<null>("/auth/logout", { method: "POST" }),

  // ──────────────────── Verify / reset / resend ────────────────────

  verifyEmail: (token: string) =>
    request<null>("/auth/verify-email", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),

  resendVerification: () =>
    request<null>("/auth/resend-verification", { method: "POST" }),

  forgotPassword: (email: string) =>
    request<null>("/auth/forgot-password", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),

  resetPassword: (token: string, password: string) =>
    request<CurrentUser>("/auth/reset-password", {
      method: "POST",
      body: JSON.stringify({ token, password }),
    }),

  acceptInvite: (body: {
    token: string;
    display_name?: string;
    password?: string;
  }) =>
    request<CurrentUser>("/auth/accept-invite", {
      method: "POST",
      body: JSON.stringify({
        token: body.token,
        display_name: body.display_name ?? "",
        password: body.password ?? "",
      }),
    }),
};

// ───────────────────────────────────────────────────────────────────────
// Org members + invites
// ───────────────────────────────────────────────────────────────────────

export type OrgMember = {
  user_id: string;
  email: string;
  display_name: string;
  role: "owner" | "member";
  created_at: string;
};

export type OrgInvite = {
  id: string;
  email: string;
  role: "owner" | "member";
  invited_by_id: string | null;
  invited_by_name: string | null;
  created_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
};

export const org = {
  listMembers: () => request<OrgMember[]>("/org/members"),
  updateRole: (userId: string, role: "owner" | "member") =>
    request<OrgMember>(`/org/members/${userId}`, {
      method: "PATCH",
      body: JSON.stringify({ role }),
    }),
  removeMember: (userId: string) =>
    request<null>(`/org/members/${userId}`, { method: "DELETE" }),
  listInvites: () => request<OrgInvite[]>("/org/invites"),
  sendInvite: (email: string, role: "owner" | "member") =>
    request<OrgInvite>("/org/invites", {
      method: "POST",
      body: JSON.stringify({ email, role }),
    }),
  revokeInvite: (inviteId: string) =>
    request<null>(`/org/invites/${inviteId}`, { method: "DELETE" }),
};

export const api = {
  systemConfig: () => request<SystemConfig>("/system/config"),
  ingestionModel: () => request<IngestionModelConfig>("/system/ingestion-model"),
  setIngestionModel: (model_id: string | null) =>
    request<IngestionModelConfig>("/system/ingestion-model", {
      method: "PUT",
      body: JSON.stringify({ model_id }),
    }),

  // Knowledge base
  folders: (
    parentId?: string | null,
    includeRoot = true,
    visibility: "all" | "org" | "user" = "all",
    kind: "all" | "regulation" | "smart_rag" = "all",
  ) => {
    const params = new URLSearchParams();
    if (parentId) params.set("parent_id", parentId);
    if (!includeRoot) params.set("include_root", "false");
    if (visibility !== "all") params.set("visibility", visibility);
    if (kind !== "all") params.set("kind", kind);
    const qs = params.toString();
    return request<KbFolder[]>(`/kb/folders${qs ? `?${qs}` : ""}`);
  },
  folderTree: () => request<KbFolderTreeNode[]>("/kb/folders/tree"),
  folder: (folderId: string) => request<KbFolder>(`/kb/folders/${folderId}`),
  folderBreadcrumbs: (folderId: string) =>
    request<KbFolderBreadcrumb[]>(`/kb/folders/${folderId}/breadcrumbs`),
  createFolder: (body: KbFolderCreate) =>
    request<KbFolder>("/kb/folders", { method: "POST", body: JSON.stringify(body) }),
  updateFolder: (folderId: string, body: KbFolderUpdate) =>
    request<KbFolder>(`/kb/folders/${folderId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteFolder: (folderId: string, options?: { force?: boolean }) => {
    const qs = options?.force ? "?force=true" : "";
    return request<null>(`/kb/folders/${folderId}${qs}`, { method: "DELETE" });
  },
  /**
   * What would a force-delete on this folder actually destroy? Returns
   * counts of folders/documents/versions/chunks/requirements so the UI
   * can render an honest confirmation dialog.
   */
  folderDeletePreview: (folderId: string) =>
    request<{
      folders: number;
      documents: number;
      versions: number;
      chunks: number;
      requirements: number;
    }>(`/kb/folders/${folderId}/delete-preview`),
  /**
   * Paginated documents for a folder. Default page size 50; bump
   * ``limit`` for big folders or to load everything at once. The
   * response is an envelope: ``{items, total, has_more}``.
   *
   * Each version on each document carries live ``chunk_count`` /
   * ``requirement_count`` and a derived ``ingest_health`` badge.
   */
  /**
   * Test-retrieval endpoint — runs the same hybrid retriever the
   * review engine uses, scoped optionally to a single folder. Returns
   * the top-K matches with their score, snippet, and source metadata
   * so the UI can render a "is retrieval working?" panel.
   */
  searchKb: (query: string, folderId?: string) => {
    const params = new URLSearchParams({ q: query });
    if (folderId) params.set("folder_id", folderId);
    return request<{
      source_type: "kb_chunk" | "kb_requirement" | "submission_file";
      source_id: string;
      title: string;
      score: number;
      snippet: string;
      metadata: Record<string, unknown>;
    }[]>(`/kb/search?${params.toString()}`);
  },
  documents: (folderId: string, opts?: { limit?: number; offset?: number }) => {
    const params = new URLSearchParams();
    if (opts?.limit != null) params.set("limit", String(opts.limit));
    if (opts?.offset != null) params.set("offset", String(opts.offset));
    const qs = params.toString();
    return request<Paged<KbDocument>>(
      `/kb/folders/${folderId}/documents${qs ? `?${qs}` : ""}`,
    );
  },
  document: (documentId: string) =>
    request<KbDocument>(`/kb/documents/${documentId}`),
  chunks: (versionId: string) =>
    request<KbChunk[]>(`/kb/versions/${versionId}/chunks`),
  updateChunk: (
    chunkId: string,
    body: { text?: string; section_number?: string | null; section_title?: string | null },
  ) =>
    request<KbChunk>(`/kb/chunks/${chunkId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  /**
   * Fetch the rendered KB page image. Returns the blob URL the editor
   * sets as the <img> src, plus the four X-Kb-Page-* dimensions
   * needed to scale bbox coords to pixel offsets.
   */
  kbPageImage: async (
    versionId: string,
    page: number,
    scale = 1.6,
  ): Promise<{
    objectUrl: string;
    widthPx: number;
    heightPx: number;
    widthPt: number;
    heightPt: number;
  }> => {
    const url = `${API_BASE}/api/kb/versions/${versionId}/pages/${page}.png?scale=${scale}`;
    const res = await fetch(url, { credentials: "include" });
    if (!res.ok) {
      throw new ApiError(res.status, `Page render failed: ${res.status}`);
    }
    const blob = await res.blob();
    return {
      objectUrl: URL.createObjectURL(blob),
      widthPx: parseInt(res.headers.get("X-Kb-Page-Width-Px") || "0", 10),
      heightPx: parseInt(res.headers.get("X-Kb-Page-Height-Px") || "0", 10),
      widthPt: parseFloat(res.headers.get("X-Kb-Page-Width-Pt") || "0"),
      heightPt: parseFloat(res.headers.get("X-Kb-Page-Height-Pt") || "0"),
    };
  },
  /**
   * Chunks for one page with bbox metadata for highlight overlays.
   * Bboxes are computed lazily server-side on first call and cached
   * to chunk metadata for subsequent fetches.
   */
  kbPageChunks: (versionId: string, page: number) =>
    request<{
      page_number: number;
      page_width_pt: number | null;
      page_height_pt: number | null;
      chunks: Array<{
        id: string;
        chunk_index: number;
        text: string;
        page_number: number | null;
        section_number: string | null;
        section_title: string | null;
        bbox: { x0: number; y0: number; x1: number; y1: number } | null;
      }>;
    }>(`/kb/versions/${versionId}/pages/${page}/chunks`),
  requirements: (versionId: string) =>
    request<KbRequirement[]>(`/kb/versions/${versionId}/requirements`),
  kbChat: (message: string, folder_ids: string[] = [], limit = 6) =>
    request<KbChatResponse>("/kb/chat", {
      method: "POST",
      body: JSON.stringify({ message, folder_ids, limit }),
    }),
  uploadKbDocument: (
    folderId: string,
    file: File,
    title?: string,
    versionLabel = "v1",
  ) => {
    const params = new URLSearchParams({ version_label: versionLabel });
    if (title) params.set("title", title);
    const form = new FormData();
    form.append("upload", file);
    return request<KbDocument>(
      `/kb/folders/${folderId}/documents?${params}`,
      { method: "POST", body: form },
    );
  },
  uploadKbDocumentsBulk: (
    folderId: string,
    files: File[],
    autoIngest = true,
  ) => {
    const form = new FormData();
    files.forEach((file) => form.append("files", file));
    return request<KbDocument[]>(
      `/kb/folders/${folderId}/documents/bulk?auto_ingest=${autoIngest}`,
      { method: "POST", body: form },
    );
  },
  ingestVersion: (versionId: string) =>
    request(`/kb/versions/${versionId}/ingest`, { method: "POST" }),
  ingestFolder: (folderId: string) =>
    request(`/kb/folders/${folderId}/ingest`, { method: "POST" }),
  /**
   * Async bulk re-ingest. Re-queues every document in the folder via
   * the worker queue and returns 202 immediately. Use after upgrading
   * the ingestion pipeline to refresh an entire folder without clicking
   * re-ingest one-by-one.
   */
  reingestFolder: (folderId: string) =>
    request(`/kb/folders/${folderId}/reingest`, { method: "POST" }),

  // Projects
  projects: () => request<Project[]>("/projects"),
  project: (projectId: string) => request<Project>(`/projects/${projectId}`),
  createProject: (body: {
    name: string;
    project_number?: string | null;
    address?: string | null;
    phase?: string;
    description?: string | null;
    owner_name?: string | null;
    design_team?: string | null;
  }) =>
    request<Project>("/projects", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateProject: (
    projectId: string,
    body: Partial<{
      name: string;
      project_number: string | null;
      address: string | null;
      phase: string;
      description: string | null;
      owner_name: string | null;
      design_team: string | null;
      is_archived: boolean;
    }>,
  ) =>
    request<Project>(`/projects/${projectId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteProject: (projectId: string) =>
    request<null>(`/projects/${projectId}`, { method: "DELETE" }),

  // Submissions
  submissions: (projectId: string) =>
    request<Submission[]>(
      `/submissions?project_id=${encodeURIComponent(projectId)}`,
    ),
  submission: (submissionId: string) =>
    request<Submission>(`/submissions/${submissionId}`),
  createSubmission: (body: {
    project_id: string;
    label?: string | null;
    description?: string | null;
  }) =>
    request<Submission>("/submissions", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateSubmission: (
    submissionId: string,
    body: {
      label?: string | null;
      description?: string | null;
      assigned_reviewer_id?: string | null;
      status?: string;
    },
  ) =>
    request<Submission>(`/submissions/${submissionId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteSubmission: (submissionId: string) =>
    request<null>(`/submissions/${submissionId}`, { method: "DELETE" }),

  /** Two-pass AI extraction over every uploaded file (design + context).
   *
   * Returns the standard PAR field suggestions, per-field evidence
   * (source page + confidence), AND a list of project-specific
   * dynamic fields the LLM thinks the reviewer needs to capture for
   * an accurate review. Powers both the wizard's "AI extraction" step
   * and the Context tab's "Re-run AI extraction" button.
   */
  extractSubmissionContext: (submissionId: string) =>
    request<{
      suggestions: {
        project_summary?: string | null;
        occupancy?: string | null;
        construction_type?: string | null;
        sprinklered?: string | null;
        height_ft?: number | null;
        stories?: number | null;
        area_sqft?: number | null;
        fire_separation_ft?: number | null;
        hazardous_materials?: boolean | null;
        mixed_occupancy_method?: string | null;
        suggested_disciplines?: string[];
        notes?: string | null;
        dynamic_fields?: import("./types").DynamicParField[];
        field_evidence?: Record<string, import("./types").ParFieldEvidence>;
        // §A Project Header keys auto-extracted from the cover sheet
        // and project_observer (project_name, project_location,
        // jurisdiction, architect_of_record, etc.). These land in
        // ``additional_facts`` under the same keys the form reads
        // (PAR_FACT_KEYS in parSchema.ts).
        header_facts?: Record<string, string | number | boolean>;
      };
      suggested_folder_ids: string[];
      files_inspected: string[];
      concerns?: string[];
      llm_used: string;
      error?: string;
    }>(`/submissions/${submissionId}/extract-context`, { method: "POST" }),

  // PAR (Project Applicability Record)
  getPar: (submissionId: string) =>
    request<ApplicabilityRecord>(`/submissions/${submissionId}/par`),
  upsertPar: (submissionId: string, body: ApplicabilityRecordUpsert) =>
    request<ApplicabilityRecord>(`/submissions/${submissionId}/par`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  copyParFromProject: (submissionId: string) =>
    request<ApplicabilityRecord>(
      `/submissions/${submissionId}/par/copy-from-project`,
      { method: "POST" },
    ),

  // Submission files + review launch
  submissionFiles: (submissionId: string) =>
    request<SubmissionFile[]>(`/submissions/${submissionId}/files`),
  deleteSubmissionFile: (submissionId: string, fileId: string) =>
    request<null>(`/submissions/${submissionId}/files/${fileId}`, {
      method: "DELETE",
    }),
  /** Page count for a submission PDF — drives the design viewer's
   * prev/next/jump-to-page chrome. Returns 1 for non-PDF files. */
  submissionFilePageCount: (submissionId: string, fileId: string) =>
    request<{ page_count: number; content_type: string }>(
      `/submissions/${submissionId}/files/${fileId}/page-count`,
    ),
  uploadSubmissionFile: (
    submissionId: string,
    role: "design" | "context",
    file: File,
  ) => {
    const form = new FormData();
    form.append("upload", file);
    return request<SubmissionFile>(
      `/submissions/${submissionId}/files?role=${role}`,
      { method: "POST", body: form },
    );
  },
  submissionReviews: (submissionId: string) =>
    request<ReviewRun[]>(`/submissions/${submissionId}/reviews`),

  // ────────────────────────────────────────────────────────────────────
  // Reviewer AI assistant — multi-thread chat scoped to one submission
  // ────────────────────────────────────────────────────────────────────

  /** Send the user's message to the assistant and get back the
   * assistant's reply + the structured tool_calls. Pass ``threadId``
   * to append to an existing thread; omit it to start a new one (the
   * server returns the new thread_id + auto-generated title).
   */
  assistantSend: (
    submissionId: string,
    message: string,
    threadId?: string | null,
  ) =>
    request<{
      thread_id: string;
      thread_title: string | null;
      user_message_id: string;
      assistant_message_id: string;
      text: string;
      tool_calls: Array<{
        name: string;
        input: Record<string, unknown>;
        result: string;
        error?: boolean;
      }>;
      iterations: number;
    }>(`/submissions/${submissionId}/assistant`, {
      method: "POST",
      body: JSON.stringify({
        message,
        ...(threadId ? { thread_id: threadId } : {}),
      }),
    }),

  /** Persisted conversation for one thread (or the most-recent thread
   * when ``threadId`` is omitted).
   */
  assistantHistory: (submissionId: string, threadId?: string | null) =>
    request<{
      thread_id: string | null;
      title: string | null;
      messages: Array<{
        id: string;
        role: "user" | "assistant" | string;
        content: string;
        tool_calls: Array<{
          name: string;
          input: Record<string, unknown>;
          result: string;
          error?: boolean;
        }>;
        created_at: string | null;
      }>;
    }>(
      `/submissions/${submissionId}/assistant/history${
        threadId ? `?thread_id=${encodeURIComponent(threadId)}` : ""
      }`,
    ),

  /** List every chat thread for this submission, newest-first. Used
   * by the sidebar to show conversation history. */
  assistantListThreads: (submissionId: string) =>
    request<{
      threads: Array<{
        id: string;
        title: string;
        message_count: number;
        created_at: string | null;
        updated_at: string | null;
      }>;
    }>(`/submissions/${submissionId}/assistant/threads`),

  /** Delete a single chat thread (and its messages). */
  assistantDeleteThread: (submissionId: string, threadId: string) =>
    request<null>(
      `/submissions/${submissionId}/assistant/threads/${encodeURIComponent(threadId)}`,
      { method: "DELETE" },
    ),

  /** Wipe ALL assistant conversations for this submission. */
  assistantClear: (submissionId: string) =>
    request<null>(`/submissions/${submissionId}/assistant/history`, {
      method: "DELETE",
    }),

  /**
   * Per-finding inline AI question. One-shot, no server-side history —
   * the frontend stores Q&A in localStorage keyed by issue_code so the
   * conversation survives reloads without a DB write per question.
   */
  askAboutFinding: (
    submissionId: string,
    issueCode: string,
    question: string,
  ) =>
    request<{
      issue_code: string;
      question: string;
      answer: string;
      tool_calls: Array<Record<string, unknown>>;
      iterations: number;
    }>(`/submissions/${submissionId}/findings/${issueCode}/ask`, {
      method: "POST",
      body: JSON.stringify({ question }),
    }),

  // ────────────────────────────────────────────────────────────────────
  // Platform-level (global) assistant — agentic chat with action tools
  // ────────────────────────────────────────────────────────────────────

  globalAssistantSend: (message: string, focusSubmissionId?: string | null) =>
    request<{
      thread_id: string;
      user_message_id: string;
      assistant_message_id: string;
      text: string;
      tool_calls: Array<{
        name: string;
        input: Record<string, unknown>;
        result: string;
        error?: boolean;
      }>;
      iterations: number;
    }>(`/assistant`, {
      method: "POST",
      body: JSON.stringify({
        message,
        focus_submission_id: focusSubmissionId ?? null,
      }),
    }),
  globalAssistantHistory: () =>
    request<{
      thread_id: string | null;
      messages: Array<{
        id: string;
        role: "user" | "assistant" | string;
        content: string;
        tool_calls: Array<{
          name: string;
          input: Record<string, unknown>;
          result: string;
          error?: boolean;
        }>;
        created_at: string | null;
      }>;
    }>(`/assistant/history`),
  globalAssistantClear: () =>
    request<null>(`/assistant`, { method: "DELETE" }),
  launchSubmissionReview: (
    submissionId: string,
    selected_kb_folder_ids: string[],
  ) =>
    request<ReviewRun>(`/submissions/${submissionId}/reviews`, {
      method: "POST",
      body: JSON.stringify({ selected_kb_folder_ids }),
    }),

  // Findings (reviewer workspace)
  submissionFindings: (submissionId: string) =>
    request<Finding[]>(`/submissions/${submissionId}/findings`),
  recordFindingDecision: (
    issueId: string,
    body: { decision: FindingDecisionKind; reason?: string | null },
  ) =>
    request<FindingDecision>(`/findings/${issueId}/decisions`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  findingDecisions: (issueId: string) =>
    request<FindingDecision[]>(`/findings/${issueId}/decisions`),

  // ────────────────────────────────────────────────────────────────────
  // Reviewer talkback — challenge a finding, get an AI response
  // ────────────────────────────────────────────────────────────────────

  /** Load the reviewer ↔ AI challenge thread for one finding. */
  challengeThread: (issueId: string) =>
    request<import("./types").IssueChallengeMessage[]>(
      `/findings/${issueId}/challenge`,
    ),

  /** Post a reviewer challenge; returns the updated thread + the
   * (possibly-demoted) finding state the backend just wrote. */
  postChallenge: (issueId: string, message: string) =>
    request<import("./types").ChallengeThreadResponse>(
      `/findings/${issueId}/challenge`,
      {
        method: "POST",
        body: JSON.stringify({ message }),
      },
    ),

  // ────────────────────────────────────────────────────────────────────
  // RFI — Request for Information
  // ────────────────────────────────────────────────────────────────────

  /** Promote a list of finding ids to RFIs. Returns the newly-created
   *  RFIs plus requested/created/skipped counts. Idempotent — findings
   *  already promoted on this project are silently skipped. */
  generateRfis: (submissionId: string, issueIds: string[]) =>
    request<import("./types").RfiGenerateResponse>(
      `/submissions/${submissionId}/rfis/generate`,
      {
        method: "POST",
        body: JSON.stringify({ issue_ids: issueIds }),
      },
    ),

  listSubmissionRfis: (submissionId: string) =>
    request<import("./types").Rfi[]>(`/submissions/${submissionId}/rfis`),

  listProjectRfis: (projectId: string) =>
    request<import("./types").Rfi[]>(`/projects/${projectId}/rfis`),

  getRfi: (rfiId: string) =>
    request<import("./types").Rfi>(`/rfis/${rfiId}`),

  updateRfi: (rfiId: string, payload: import("./types").RfiUpdate) =>
    request<import("./types").Rfi>(`/rfis/${rfiId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  deleteRfi: (rfiId: string) =>
    request<null>(`/rfis/${rfiId}`, { method: "DELETE" }),

  /** Submission RFI batch as Procore-importable CSV. */
  submissionRfisCsvUrl: (submissionId: string) =>
    `${API_BASE}/api/submissions/${submissionId}/rfis.csv`,

  /** Project-wide RFI register as CSV. */
  projectRfisCsvUrl: (projectId: string) =>
    `${API_BASE}/api/projects/${projectId}/rfis.csv`,
};
