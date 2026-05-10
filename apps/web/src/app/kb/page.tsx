"use client";

import { ChangeEvent, FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  Bot,
  ChevronRight,
  FileText,
  Folder,
  FolderPlus,
  Home,
  Loader2,
  MoreHorizontal,
  Pencil,
  RefreshCw,
  SendHorizontal,
  Sparkles,
  Trash2,
  UploadCloud,
  X,
} from "lucide-react";
import { api } from "@/src/lib/api";
import {
  runUploadQueue,
  type UploadItem,
} from "@/src/lib/uploadQueue";
import { FolderCoverageCard } from "@/src/components/kb/FolderCoverageCard";
import { FolderRetrievalPlayground } from "@/src/components/kb/FolderRetrievalPlayground";
import { UploadModeModal } from "@/src/components/kb/UploadModeModal";
import type {
  KbDocument,
  KbDocumentVersion,
  KbFolder,
  KbFolderBreadcrumb,
  SearchResult,
} from "@/src/lib/types";
import {
  Badge,
  Button,
  Divider,
  EmptyState,
  FieldLabel,
  Input,
  PageShell,
  Panel,
  Progress,
  ScoreBar,
  SectionHeading,
  Segmented,
  StatusPill,
  Textarea,
} from "@/src/components/ui";

// Empty default = relative URLs (e.g. "/api/kb/...") proxied through
// Next.js's rewrites to the api container. Same-origin → the wh_session
// cookie travels with every request automatically. Override with
// NEXT_PUBLIC_API_BASE_URL only when you need to hit the api on a
// different host (and even then, prefer the proxy for cookie hygiene).
const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";

type KbChatTurn = {
  role: "user" | "assistant";
  content: string;
  grounded?: boolean;
  results?: SearchResult[];
};

type FolderMenuState = { folderId: string } | null;

type FolderEditorState =
  | { mode: "create"; parentId: string | null }
  | { mode: "edit"; folder: KbFolder }
  | null;

export default function KbPage() {
  // Two KB tiers, picked at the top of the page:
  //   "org"  — Public Knowledge Base. Org-shared regulation packs (SBC,
  //            IBC, etc.). Only Owners can create/edit/delete folders
  //            here; everyone in the org sees them.
  //   "user" — My Private Knowledge Base. Personal scratch space —
  //            only the creator can read or write. Useful for drafts,
  //            internal-only notes, project-specific reference docs.
  // Two top-level tabs at the top of the Knowledge Hub:
  //
  //   "regulation" — Regulations → Rules. Documents go through the
  //                  full structured pipeline: chunked → embedded →
  //                  LLM extracts normative clauses (shall/must/may)
  //                  into kb_requirements that drive the review
  //                  engine. Use for SBC / IBC / NFPA / ASCE / etc.
  //
  //   "smart_rag" —  Retrieval-only. Documents are chunked + embedded
  //                  but no requirement extraction runs. Retrievable
  //                  by semantic similarity from chat / assistant /
  //                  any context-fetch tool. Use for project briefs,
  //                  design narratives, internal handbooks, etc.
  //
  // Folders are scoped to one mode (server-enforced) so a Smart RAG
  // folder can never accidentally hold a regulation, or vice versa.
  // The mode selection persists across reloads via localStorage.
  const [mode, setMode] = useState<"regulation" | "smart_rag">("regulation");
  // Public / Private — secondary toggle inside each mode.
  const [scope, setScope] = useState<"org" | "user">("org");
  // ``currentFolderId`` = null means we're at the KB root.
  const [currentFolderId, setCurrentFolderId] = useState<string | null>(null);
  const [currentFolder, setCurrentFolder] = useState<KbFolder | null>(null);
  const [childFolders, setChildFolders] = useState<KbFolder[]>([]);
  const [breadcrumbs, setBreadcrumbs] = useState<KbFolderBreadcrumb[]>([]);
  const [documents, setDocuments] = useState<KbDocument[]>([]);
  const [docsTotal, setDocsTotal] = useState(0);
  const [docsHasMore, setDocsHasMore] = useState(false);
  const [docsLoadingMore, setDocsLoadingMore] = useState(false);
  // Page size for the documents list. 50 is a beta-safe default — most
  // folders will fit in one page; users only see "Load more" when they
  // genuinely have a long list.
  const docsPageSize = 50;
  const [loading, setLoading] = useState(false);

  const [folderMenu, setFolderMenu] = useState<FolderMenuState>(null);
  const [editor, setEditor] = useState<FolderEditorState>(null);

  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [noticeTone, setNoticeTone] = useState<"info" | "good" | "risk">("info");
  // Files staged for upload — set when the user picks files; cleared
  // when they confirm or cancel the upload mode dialog. The dialog
  // defaults its mode pick to the active folder's mode but lets the
  // user override per upload (e.g. drop a one-off design narrative
  // into a Regulations folder without the LLM trying to extract
  // shall/must clauses from it).
  const [pendingUpload, setPendingUpload] = useState<File[] | null>(null);
  // Per-file upload state. Replaces the old "Uploading X/Y…" string
  // with concrete progress + retry status per file. The queue runs up
  // to 3 in parallel and retries transient failures automatically.
  const [uploads, setUploads] = useState<UploadItem[]>([]);

  const [chatText, setChatText] = useState("");
  const [chatScope, setChatScope] = useState<"current" | "all">("current");
  const [chatBusy, setChatBusy] = useState(false);
  const [chatTurns, setChatTurns] = useState<KbChatTurn[]>([]);
  const chatEndRef = useRef<HTMLDivElement | null>(null);

  const refresh = useCallback(
    async (
      folderId: string | null,
      currentScope: "org" | "user",
      currentMode: "regulation" | "smart_rag" = mode,
    ) => {
      setLoading(true);
      try {
        const docResponse = folderId
          ? await api.documents(folderId, { limit: docsPageSize, offset: 0 })
          : null;
        const [kids, folder, crumbs] = await Promise.all([
          // Root view filters by both mode (Regulations / Smart RAG)
          // and visibility (Public / Private). Inside a folder we don't
          // filter — children inherit the parent's mode + visibility
          // (enforced server-side at create time).
          api.folders(
            folderId ?? undefined,
            true,
            folderId ? "all" : currentScope,
            folderId ? "all" : currentMode,
          ),
          folderId ? api.folder(folderId) : Promise.resolve(null),
          folderId ? api.folderBreadcrumbs(folderId) : Promise.resolve([]),
        ]);
        setChildFolders(kids);
        setCurrentFolder(folder);
        setBreadcrumbs(crumbs);
        setDocuments(docResponse?.items ?? []);
        setDocsTotal(docResponse?.total ?? 0);
        setDocsHasMore(docResponse?.has_more ?? false);
      } catch (err) {
        setNotice(err instanceof Error ? err.message : "Failed to load knowledge hub");
        setNoticeTone("risk");
      } finally {
        setLoading(false);
      }
    },
    // docsPageSize is captured below; intentionally not a dependency so
    // changing it doesn't refetch — the user clicks "Load more" instead.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  useEffect(() => {
    refresh(currentFolderId, scope, mode);
  }, [currentFolderId, scope, mode, refresh]);

  // Persist mode + scope so reloading lands the user back where they were.
  useEffect(() => {
    try {
      const raw = window.localStorage.getItem("wh.kb.tabs.v1");
      if (raw) {
        const parsed = JSON.parse(raw) as {
          mode?: "regulation" | "smart_rag";
          scope?: "org" | "user";
        };
        if (parsed.mode === "smart_rag" || parsed.mode === "regulation") {
          setMode(parsed.mode);
        }
        if (parsed.scope === "user" || parsed.scope === "org") {
          setScope(parsed.scope);
        }
      }
    } catch {
      // ignore — fall back to defaults
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    try {
      window.localStorage.setItem(
        "wh.kb.tabs.v1",
        JSON.stringify({ mode, scope }),
      );
    } catch {
      // ignore
    }
  }, [mode, scope]);

  // Live polling while ingestion is in flight. The bulk upload returns
  // 202 immediately and the worker drains the queue in the background,
  // so the user needs to see status badges flip from queued → running →
  // completed without hitting refresh. We sample every 4s as long as
  // anything in the current folder is still queued or running, and back
  // off as soon as the queue is empty.
  useEffect(() => {
    if (!currentFolderId) return;
    const inFlight = documents.some((doc) =>
      doc.versions.some(
        (v) => v.status === "queued" || v.status === "running",
      ),
    );
    if (!inFlight) return;
    const handle = window.setInterval(() => {
      refresh(currentFolderId, scope, mode);
    }, 4000);
    return () => window.clearInterval(handle);
  }, [currentFolderId, documents, refresh]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [chatTurns.length, chatBusy]);

  useEffect(() => {
    if (!folderMenu) return;
    const handler = () => setFolderMenu(null);
    document.addEventListener("click", handler);
    return () => document.removeEventListener("click", handler);
  }, [folderMenu]);

  function navigateTo(folderId: string | null) {
    setCurrentFolderId(folderId);
    setFolderMenu(null);
  }

  async function loadMoreDocuments() {
    if (!currentFolderId || docsLoadingMore) return;
    setDocsLoadingMore(true);
    try {
      const next = await api.documents(currentFolderId, {
        limit: docsPageSize,
        offset: documents.length,
      });
      setDocuments((prev) => [...prev, ...next.items]);
      setDocsTotal(next.total);
      setDocsHasMore(next.has_more);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to load more documents");
      setNoticeTone("risk");
    } finally {
      setDocsLoadingMore(false);
    }
  }

  async function handleSaveFolder(payload: {
    name: string;
    description: string;
    code_family: string;
    version: string;
  }) {
    if (!editor) return;
    try {
      if (editor.mode === "create") {
        // New folders inherit the active tab's visibility. If we're
        // creating inside an existing folder, the parent's visibility
        // wins (server enforces this too — mixed-visibility trees are
        // rejected).
        const visibility: "org" | "user" =
          currentFolder?.visibility ?? scope;
        const folderKind: "regulation" | "smart_rag" =
          currentFolder?.kind ?? mode;
        await api.createFolder({
          name: payload.name,
          description: payload.description || null,
          code_family: payload.code_family || null,
          version: payload.version || null,
          parent_folder_id: editor.parentId,
          visibility,
          kind: folderKind,
        });
        setNotice(`Folder "${payload.name}" created.`);
      } else {
        await api.updateFolder(editor.folder.id, {
          name: payload.name,
          description: payload.description || null,
          code_family: payload.code_family || null,
          version: payload.version || null,
        });
        setNotice(`Folder "${payload.name}" updated.`);
      }
      setNoticeTone("good");
      setEditor(null);
      await refresh(currentFolderId, scope);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Folder save failed");
      setNoticeTone("risk");
    }
  }

  async function handleDeleteFolder(folder: KbFolder) {
    const empty = folder.document_count === 0 && folder.subfolder_count === 0;

    // Empty folder — fast path, simple confirmation.
    if (empty) {
      if (
        !window.confirm(
          `Delete folder "${folder.name}"? This cannot be undone.`,
        )
      ) {
        return;
      }
      try {
        await api.deleteFolder(folder.id);
        setNotice(`Folder "${folder.name}" deleted.`);
        setNoticeTone("good");
        await refresh(currentFolderId, scope);
      } catch (err) {
        setNotice(err instanceof Error ? err.message : "Folder delete failed");
        setNoticeTone("risk");
      }
      return;
    }

    // Non-empty folder — fetch preview counts, show full blast radius
    // to the user before letting them confirm. Force-delete cascades
    // through subfolders, documents, versions, chunks, requirements,
    // processing tasks, and storage blobs.
    let preview;
    try {
      preview = await api.folderDeletePreview(folder.id);
    } catch (err) {
      setNotice(
        err instanceof Error
          ? err.message
          : "Failed to compute folder contents before delete.",
      );
      setNoticeTone("risk");
      return;
    }

    const lines = [
      `Delete folder "${folder.name}" AND all of its contents?`,
      "",
      `This will permanently destroy:`,
      `  • ${preview.folders} folder(s) including this one`,
      `  • ${preview.documents} document(s)`,
      `  • ${preview.versions} document version(s)`,
      `  • ${preview.chunks.toLocaleString()} chunk(s)`,
      `  • ${preview.requirements.toLocaleString()} extracted requirement(s)`,
      "",
      "This cannot be undone. Re-ingestion is required to recover.",
    ];
    if (!window.confirm(lines.join("\n"))) {
      return;
    }
    try {
      await api.deleteFolder(folder.id, { force: true });
      setNotice(
        `Deleted folder "${folder.name}" with ${preview.documents} document(s).`,
      );
      setNoticeTone("good");
      await refresh(currentFolderId, scope);
    } catch (err) {
      setNotice(
        err instanceof Error ? err.message : "Recursive folder delete failed",
      );
      setNoticeTone("risk");
    }
  }

  /**
   * Run the upload queue for a list of File objects against the current
   * folder. Used by both the initial change-event handler and the
   * "Retry failed" button.
   *
   * Concurrency: 3 in flight. Per-file retries: 3 attempts with
   * exponential backoff (1s/2s/4s + jitter). Real upload progress per
   * file via XHR. Each successful upload bumps the document grid live.
   */
  async function runUploads(files: File[], kind: "regulation" | "reference") {
    if (!files.length || !currentFolderId) return;
    setBusy("upload");
    setNoticeTone("info");
    setNotice(`Uploading ${files.length} file${files.length === 1 ? "" : "s"}…`);

    // Refresh the document grid every couple of successes so new
    // entries appear with their queued/running badges while the
    // remaining files are still uploading.
    let lastSuccessCount = 0;

    const result = await runUploadQueue(
      files,
      (file) => {
        const versionLabel = "v1";
        const params = new URLSearchParams({
          version_label: versionLabel,
          kind,
        });
        return `${API_BASE}/api/kb/folders/${currentFolderId}/documents?${params}`;
      },
      {
        concurrency: 3,
        maxAttempts: 3,
        retryBaseMs: 1000,
        onChange: (items) => {
          setUploads(items);
          const ok = items.filter((i) => i.status === "success").length;
          if (ok > lastSuccessCount && (ok - lastSuccessCount >= 2 || ok === items.length)) {
            lastSuccessCount = ok;
            // Background refresh — don't block other uploads.
            refresh(currentFolderId, scope);
          }
        },
      },
    );

    if (result.failed.length === 0) {
      setNotice(`Queued ${result.succeeded.length} document(s) for ingestion.`);
      setNoticeTone("good");
    } else {
      setNotice(
        `Queued ${result.succeeded.length}/${files.length}. ${result.failed.length} failed — click "Retry failed" below to try again.`,
      );
      setNoticeTone(result.succeeded.length > 0 ? "info" : "risk");
    }
    await refresh(currentFolderId, scope);
    setBusy(null);
  }

  function handleUpload(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (files.length === 0) return;
    // Stage files; the modal asks the user which mode to ingest with.
    setPendingUpload(files);
  }

  function retryFailed() {
    const failedFiles = uploads
      .filter((i) => i.status === "failed")
      .map((i) => i.file);
    if (!failedFiles.length) return;
    // Retry with the same default the modal would suggest — the
    // folder's mode. Failed files are typically transient errors
    // (timeout, rate limit), not a kind-mis-pick.
    const fallbackKind: "regulation" | "reference" =
      currentFolder?.kind === "smart_rag" ? "reference" : "regulation";
    runUploads(failedFiles, fallbackKind);
  }

  function clearUploadList() {
    setUploads([]);
  }

  async function reingestFolder() {
    if (!currentFolderId) return;
    setBusy("reingest");
    setNotice("Re-ingesting the current folder. Scanned PDFs may take a few minutes.");
    setNoticeTone("info");
    try {
      await api.ingestFolder(currentFolderId);
      await refresh(currentFolderId, scope);
      setNotice("Folder re-ingestion started.");
      setNoticeTone("good");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Re-ingest failed");
      setNoticeTone("risk");
    } finally {
      setBusy(null);
    }
  }

  async function askKnowledgeBase(event: FormEvent) {
    event.preventDefault();
    if (chatBusy) return;
    const message = chatText.trim();
    if (!message) return;
    if (chatScope === "current" && !currentFolderId) return;
    setChatTurns((current) => [...current, { role: "user", content: message }]);
    setChatText("");
    setChatBusy(true);
    try {
      const response = await api.kbChat(
        message,
        chatScope === "current" && currentFolderId ? [currentFolderId] : [],
      );
      setChatTurns((current) => [
        ...current,
        {
          role: "assistant",
          content: response.answer,
          grounded: response.grounded,
          results: response.results,
        },
      ]);
    } catch (err) {
      setChatTurns((current) => [
        ...current,
        {
          role: "assistant",
          content:
            err instanceof Error ? err.message : "Knowledge base chat failed",
          grounded: false,
          results: [],
        },
      ]);
    } finally {
      setChatBusy(false);
    }
  }

  const folderStats = useMemo(() => {
    const chunkCount = documents.reduce((total, doc) => {
      const first = doc.versions[0];
      const value =
        first?.metadata_json &&
        typeof (first.metadata_json as { chunk_count?: unknown }).chunk_count === "number"
          ? (first.metadata_json as { chunk_count: number }).chunk_count
          : 0;
      return total + value;
    }, 0);
    const reqCount = documents.reduce((total, doc) => {
      const first = doc.versions[0];
      const value =
        first?.metadata_json &&
        typeof (first.metadata_json as { requirement_count?: unknown })
          .requirement_count === "number"
          ? (first.metadata_json as { requirement_count: number }).requirement_count
          : 0;
      return total + value;
    }, 0);
    const statusCounts = documents.reduce(
      (acc, doc) => {
        const status = doc.versions[0]?.status ?? "queued";
        acc[status] = (acc[status] ?? 0) + 1;
        return acc;
      },
      {} as Record<string, number>,
    );
    const completed = statusCounts.completed ?? 0;
    const running = statusCounts.running ?? statusCounts.queued ?? 0;
    const failed = statusCounts.failed ?? 0;
    return {
      chunkCount,
      reqCount,
      completed,
      running,
      failed,
      total: documents.length,
    };
  }, [documents]);

  function citationLabel(result: SearchResult) {
    const section =
      typeof result.metadata.section_number === "string"
        ? result.metadata.section_number
        : null;
    const requirementKey =
      typeof result.metadata.requirement_key === "string"
        ? result.metadata.requirement_key
        : null;
    const page =
      typeof result.metadata.page_number === "number"
        ? `p.${result.metadata.page_number}`
        : null;
    return (
      [section, requirementKey, page].filter(Boolean).join(" · ") ||
      result.source_type.replaceAll("_", " ")
    );
  }

  const suggestions = [
    "What does SBC 301 say about fire resistance ratings?",
    "Which chapters mention stairs or egress?",
    "Summarize sprinkler-related requirements in this pack.",
  ];

  const atRoot = currentFolderId === null;
  const chatScopeLabel = atRoot
    ? "entire hub"
    : currentFolder?.name ?? "current folder";

  // ---------------------------------------------------------------------
  // Render
  // ---------------------------------------------------------------------

  return (
    <PageShell
      title="Knowledge Hub"
      eyebrow="Browse code packs, ingested documents, and extracted requirements"
      width="wide"
      actions={
        <div className="flex items-center gap-2">
          <Button
            tone="neutral"
            size="sm"
            onClick={() =>
              setEditor({ mode: "create", parentId: currentFolderId })
            }
            disabled={busy !== null}
          >
            <FolderPlus size={14} />
            {atRoot ? "New code pack" : "New subfolder"}
          </Button>
          {!atRoot ? (
            <>
              <Button
                tone="neutral"
                size="sm"
                onClick={reingestFolder}
                disabled={busy !== null || documents.length === 0}
                loading={busy === "reingest"}
              >
                <RefreshCw size={14} />
                Re-ingest
              </Button>
              {/* Type picker removed — the folder's mode (Regulations →
                  Rules vs Smart RAG, picked at the top of the page)
                  is now the single source of truth. The server
                  inherits document kind from the folder on upload. */}
              <label
                className={`focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-md bg-brand-600 px-3.5 py-1.5 text-[13px] font-semibold text-white transition-colors hover:bg-brand-700 ${
                  busy ? "pointer-events-none opacity-50" : ""
                }`}
              >
                <UploadCloud size={14} />
                Upload documents
                <input
                  className="hidden"
                  type="file"
                  accept=".pdf,.txt,.md"
                  multiple
                  onChange={handleUpload}
                />
              </label>
            </>
          ) : null}
        </div>
      }
    >
      {/* The KB Copilot rail used to live to the right of this column.
          It's been folded into the platform-wide AI assistant — open it
          from the sparkles button in the top-right of the nav. The KB
          page is now single-column. */}
      <div className="grid gap-5">
        {/* Top-of-page navigation — primary tabs are the ingestion
            modes (Regulations → Rules / Smart RAG), with Public /
            Private as a secondary toggle inside each. The two modes
            run completely different pipelines, so making the choice
            visible at all times is the most important affordance on
            this page. */}
        {atRoot ? (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-1 rounded-lg border border-line bg-surface p-1 shadow-soft">
              <button
                type="button"
                onClick={() => setMode("regulation")}
                title="Extract normative clauses (shall/must/may) from code books — drives the review engine."
                className={`focus-ring rounded-md px-4 py-2 text-[13.5px] font-semibold transition-colors ${
                  mode === "regulation"
                    ? "bg-secondary text-white shadow-soft"
                    : "text-subtle hover:bg-panel/60 hover:text-ink"
                }`}
              >
                Regulations → Rules
              </button>
              <button
                type="button"
                onClick={() => setMode("smart_rag")}
                title="Retrieval-only RAG — chunks + embeddings, no clause extraction. Use for project context, narratives, internal handbooks."
                className={`focus-ring rounded-md px-4 py-2 text-[13.5px] font-semibold transition-colors ${
                  mode === "smart_rag"
                    ? "bg-secondary text-white shadow-soft"
                    : "text-subtle hover:bg-panel/60 hover:text-ink"
                }`}
              >
                Smart RAG
              </button>
            </div>
            <div className="inline-flex w-fit rounded-md border border-line bg-panel/50 p-0.5">
              <button
                type="button"
                onClick={() => setScope("org")}
                className={`focus-ring rounded px-2.5 py-1 text-[12px] font-semibold transition-colors ${
                  scope === "org"
                    ? "bg-surface text-ink shadow-soft"
                    : "text-subtle hover:text-ink"
                }`}
              >
                Public
              </button>
              <button
                type="button"
                onClick={() => setScope("user")}
                className={`focus-ring rounded px-2.5 py-1 text-[12px] font-semibold transition-colors ${
                  scope === "user"
                    ? "bg-surface text-ink shadow-soft"
                    : "text-subtle hover:text-ink"
                }`}
              >
                Private
              </button>
            </div>
          </div>
        ) : null}

        {/* Mode helper card at the root — explains what the active
            mode does, since the difference between the two pipelines
            is invisible after a document is uploaded. */}
        {atRoot ? (
          <ModeExplainerCard mode={mode} />
        ) : null}
        <div className="grid gap-4">
          {/* Breadcrumbs */}
          <Panel padded tone="inset" className="!py-3">
            <Breadcrumbs
              crumbs={[
                { id: null, name: "Knowledge Hub" },
                ...breadcrumbs.map((c) => ({ id: c.id, name: c.name })),
              ]}
              onNavigate={navigateTo}
            />
          </Panel>

          {/* Header / active folder card */}
          {currentFolder ? (
            <Panel padded tone="raised">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.12em] text-subtle">
                    {currentFolder.parent_folder_id ? "Subfolder" : "Code pack"}
                  </div>
                  <h2 className="mt-1 text-lg font-semibold tracking-tightest text-ink">
                    {currentFolder.name}
                  </h2>
                  {currentFolder.description ? (
                    <p className="mt-1 max-w-2xl text-[13px] leading-6 text-subtle">
                      {currentFolder.description}
                    </p>
                  ) : null}
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    {currentFolder.code_family ? (
                      <Badge tone="brand" mono>
                        {currentFolder.code_family}
                      </Badge>
                    ) : null}
                    {currentFolder.version ? (
                      <Badge tone="neutral" mono>
                        v{currentFolder.version}
                      </Badge>
                    ) : null}
                    <Badge tone="neutral">
                      {currentFolder.subfolder_count}{" "}
                      {currentFolder.subfolder_count === 1 ? "subfolder" : "subfolders"}
                    </Badge>
                    <Badge tone="neutral">
                      {currentFolder.document_count}{" "}
                      {currentFolder.document_count === 1 ? "document" : "documents"}
                    </Badge>
                  </div>
                </div>
                <div className="flex w-full max-w-xs shrink-0 flex-col gap-2 rounded-md border border-hairline bg-panel/50 p-3">
                  <div className="flex items-center justify-between text-[11px] text-subtle">
                    <span>Ingestion progress</span>
                    <span className="tabular-nums">
                      {folderStats.completed}/{Math.max(1, folderStats.total)} ready
                    </span>
                  </div>
                  <Progress
                    value={folderStats.completed}
                    max={Math.max(1, folderStats.total)}
                    tone={
                      folderStats.failed > 0
                        ? "risk"
                        : folderStats.running > 0
                          ? "caution"
                          : "good"
                    }
                  />
                  <div className="flex items-center justify-between text-[11px] text-subtle">
                    <span className="tabular-nums">
                      {folderStats.chunkCount.toLocaleString()} chunks
                    </span>
                    <span className="tabular-nums">
                      {folderStats.reqCount.toLocaleString()} requirements
                    </span>
                  </div>
                </div>
              </div>
            </Panel>
          ) : null}

          {notice ? (
            <div
              className={`flex items-start gap-2 rounded-md border px-3 py-2 text-[13px] ${
                noticeTone === "good"
                  ? "border-good/30 bg-good-soft text-good"
                  : noticeTone === "risk"
                    ? "border-risk/30 bg-risk-soft text-risk"
                    : "border-accent/20 bg-accent-soft text-accent"
              }`}
            >
              <span className="flex-1">{notice}</span>
              <button
                className="shrink-0 text-current opacity-70 hover:opacity-100"
                onClick={() => setNotice(null)}
                type="button"
                aria-label="Dismiss"
              >
                <X size={14} />
              </button>
            </div>
          ) : null}

          {/* Per-file upload progress panel — replaces the old
              "Uploading 3/10" string with a real list of files, each
              with its own progress bar, retry counter, and error
              message on failure. Auto-collapses when the queue is
              fully drained and the user dismisses it. */}
          {uploads.length > 0 ? (
            <Panel padded className="!py-3">
              <div className="mb-2 flex items-center justify-between">
                <div className="text-[11px] font-semibold uppercase tracking-[0.1em] text-subtle">
                  Uploads
                </div>
                <div className="flex items-center gap-2">
                  {uploads.some((i) => i.status === "failed") &&
                  busy === null ? (
                    <button
                      type="button"
                      onClick={retryFailed}
                      className="focus-ring rounded-md border border-secondary/40 bg-secondary-soft/40 px-2 py-1 text-[11.5px] font-semibold text-secondary hover:bg-secondary-soft/70"
                    >
                      Retry failed (
                      {uploads.filter((i) => i.status === "failed").length})
                    </button>
                  ) : null}
                  {busy === null &&
                  uploads.every(
                    (i) => i.status === "success" || i.status === "failed",
                  ) ? (
                    <button
                      type="button"
                      onClick={clearUploadList}
                      className="focus-ring rounded-md border border-line bg-surface px-2 py-1 text-[11.5px] text-subtle hover:bg-panel"
                    >
                      Dismiss
                    </button>
                  ) : null}
                </div>
              </div>
              <div className="flex flex-col gap-1.5">
                {uploads.map((item) => (
                  <UploadRow key={item.id} item={item} />
                ))}
              </div>
            </Panel>
          ) : null}

          {/* Subfolder grid */}
          <Panel padded>
            <SectionHeading
              title={atRoot ? "Code packs" : "Subfolders"}
              caption={
                atRoot
                  ? "Top-level folders grouped by regulation or jurisdiction."
                  : "Folders nested inside this pack."
              }
              action={
                <div className="text-[11px] tabular-nums text-subtle">
                  {childFolders.length}{" "}
                  {childFolders.length === 1 ? "folder" : "folders"}
                </div>
              }
            />

            {loading ? (
              <div className="flex items-center gap-2 py-6 text-[13px] text-subtle">
                <Loader2 size={14} className="animate-spin" />
                Loading…
              </div>
            ) : childFolders.length === 0 ? (
              <EmptyState
                tone="compact"
                title={atRoot ? "No code packs yet" : "No subfolders"}
                body={
                  atRoot
                    ? "Create a top-level code pack to start organizing regulations."
                    : "Add subfolders to group this pack by chapter, discipline, or edition."
                }
                icon={<FolderPlus size={16} />}
                action={
                  <Button
                    tone="brand"
                    size="sm"
                    onClick={() =>
                      setEditor({ mode: "create", parentId: currentFolderId })
                    }
                  >
                    <FolderPlus size={14} />
                    {atRoot ? "Create code pack" : "Create subfolder"}
                  </Button>
                }
              />
            ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
                {childFolders.map((folder) => (
                  <FolderCard
                    key={folder.id}
                    folder={folder}
                    onOpen={() => navigateTo(folder.id)}
                    onEdit={() => setEditor({ mode: "edit", folder })}
                    onDelete={() => handleDeleteFolder(folder)}
                    menuOpen={folderMenu?.folderId === folder.id}
                    onToggleMenu={(event) => {
                      event.stopPropagation();
                      setFolderMenu(
                        folderMenu?.folderId === folder.id
                          ? null
                          : { folderId: folder.id },
                      );
                    }}
                  />
                ))}
              </div>
            )}
          </Panel>

          {/* Coverage dashboard — quality assurance rollup. Shown
              only inside a folder, only when there's at least one
              document to summarise. Numbers come from the documents
              already loaded into state, so no extra round-trip. */}
          {!atRoot && documents.length > 0 && currentFolder ? (
            <FolderCoverageCard
              documents={documents}
              folderKind={currentFolder.kind}
            />
          ) : null}

          {/* Test-retrieval playground — search box that proves the
              folder is queryable. Lives below the coverage card so
              the operator's eye lands on quality first, then on a
              tool to verify it. */}
          {!atRoot && documents.length > 0 && currentFolder ? (
            <FolderRetrievalPlayground folderId={currentFolder.id} />
          ) : null}

          {/* Documents list — shown only inside a folder */}
          {!atRoot ? (
            <Panel padded>
              <SectionHeading
                title="Documents"
                caption={
                  currentFolder
                    ? `Each document in ${currentFolder.name} is chunked, embedded, and indexed.`
                    : undefined
                }
                action={
                  <div className="text-[11px] tabular-nums text-subtle">
                    {documents.length}{" "}
                    {documents.length === 1 ? "document" : "documents"}
                  </div>
                }
              />

              {documents.length === 0 ? (
                <EmptyState
                  tone="compact"
                  title="No documents yet"
                  body="Upload SBC PDFs, specification excerpts, or text files. We'll extract, chunk, embed, and index them for retrieval."
                  icon={<UploadCloud size={16} />}
                  action={
                    <label
                      className={`focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-md bg-brand-600 px-3.5 py-1.5 text-[13px] font-semibold text-white transition-colors hover:bg-brand-700 ${
                        busy ? "pointer-events-none opacity-50" : ""
                      }`}
                    >
                      <UploadCloud size={14} />
                      Upload documents
                      <input
                        className="hidden"
                        type="file"
                        accept=".pdf,.txt,.md"
                        multiple
                        onChange={handleUpload}
                      />
                    </label>
                  }
                />
              ) : (
                <>
                  <div className="grid gap-2">
                    {documents.map((doc) => {
                      const version = doc.versions[0];
                      // Live counts from the API — tick up while the
                      // worker is ingesting, settle once status flips
                      // to completed. Falls back to 0 for old docs
                      // that pre-date this field.
                      const chunkCount = version?.chunk_count ?? 0;
                      const reqCount = version?.requirement_count ?? 0;
                      return (
                        <div
                          key={doc.id}
                          className="group flex items-center gap-3 rounded-md border border-hairline bg-surface px-4 py-3 transition-all hover:border-brand/30 hover:shadow-soft"
                        >
                          <Link
                            href={`/kb/documents/${doc.id}/edit`}
                            className="flex min-w-0 flex-1 items-center gap-3"
                            title="Open in document editor"
                          >
                            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-panel text-subtle group-hover:bg-brand-soft group-hover:text-brand">
                              <FileText size={14} />
                            </span>
                            <div className="min-w-0 flex-1">
                              <div className="truncate text-sm font-semibold text-ink group-hover:text-brand-ink">
                                {doc.title}
                              </div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-subtle">
                                <span>{doc.code_family || "Code"}</span>
                                <span>·</span>
                                <span>{doc.versions.length} version(s)</span>
                                {chunkCount > 0 ? (
                                  <>
                                    <span>·</span>
                                    <span className="tabular-nums">
                                      {chunkCount.toLocaleString()} chunks
                                    </span>
                                  </>
                                ) : null}
                                {reqCount > 0 ? (
                                  <>
                                    <span>·</span>
                                    <span className="tabular-nums">
                                      {reqCount.toLocaleString()} requirements
                                    </span>
                                  </>
                                ) : null}
                              </div>
                            </div>
                          </Link>
                          {version ? (
                            <IngestHealthPill version={version} />
                          ) : null}
                          <Link
                            href={`/kb/documents/${doc.id}/edit`}
                            className="focus-ring inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2 py-1 text-[11.5px] font-semibold text-ink hover:border-secondary hover:text-secondary"
                            title="Side-by-side PDF + editable chunks"
                          >
                            <Pencil size={11} /> Manage
                          </Link>
                        </div>
                      );
                    })}
                  </div>
                  {/* Pagination strip — only renders if there's more
                      to load. "Load more" appends to the current list
                      so the user keeps their scroll position. */}
                  {docsHasMore || documents.length < docsTotal ? (
                    <div className="mt-3 flex items-center justify-between rounded-md border border-hairline bg-panel/30 px-3 py-2 text-[12px] text-subtle">
                      <span className="tabular-nums">
                        Showing{" "}
                        <strong className="text-ink">
                          {documents.length}
                        </strong>{" "}
                        of{" "}
                        <strong className="text-ink">
                          {docsTotal.toLocaleString()}
                        </strong>{" "}
                        documents
                      </span>
                      {docsHasMore ? (
                        <button
                          type="button"
                          onClick={loadMoreDocuments}
                          disabled={docsLoadingMore}
                          className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-3 py-1 text-[12px] font-semibold text-ink hover:border-brand/40 disabled:cursor-not-allowed disabled:opacity-60"
                        >
                          {docsLoadingMore ? (
                            <Loader2 size={12} className="animate-spin" />
                          ) : null}
                          Load more
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                </>
              )}
            </Panel>
          ) : null}
        </div>

      </div>

      {/* Upload-mode confirmation modal — appears after the user
          picks files but before the upload kicks off. Defaults the
          mode to the folder's mode but lets the user override per
          upload. */}
      {pendingUpload && currentFolder ? (
        <UploadModeModal
          files={pendingUpload}
          folderKind={currentFolder.kind}
          folderName={currentFolder.name}
          onCancel={() => {
            setPendingUpload(null);
            setNotice("Upload cancelled.");
            setNoticeTone("info");
          }}
          onConfirm={(kind) => {
            const files = pendingUpload;
            setPendingUpload(null);
            void runUploads(files, kind);
          }}
        />
      ) : null}

      {/* Folder editor modal */}
      {editor ? (
        <FolderEditor
          initial={
            editor.mode === "edit"
              ? {
                  name: editor.folder.name,
                  description: editor.folder.description ?? "",
                  code_family: editor.folder.code_family ?? "",
                  version: editor.folder.version ?? "",
                }
              : {
                  name: "",
                  description: "",
                  code_family: currentFolder?.code_family ?? "",
                  version: currentFolder?.version ?? "",
                }
          }
          title={
            editor.mode === "edit"
              ? `Edit "${editor.folder.name}"`
              : editor.parentId
                ? `New subfolder in ${currentFolder?.name ?? "this folder"}`
                : "New code pack"
          }
          submitLabel={editor.mode === "edit" ? "Save changes" : "Create folder"}
          onCancel={() => setEditor(null)}
          onSubmit={handleSaveFolder}
        />
      ) : null}
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Subcomponents
// ---------------------------------------------------------------------------

function Breadcrumbs({
  crumbs,
  onNavigate,
}: {
  crumbs: { id: string | null; name: string }[];
  onNavigate: (id: string | null) => void;
}) {
  return (
    <nav className="flex flex-wrap items-center gap-1 text-[12px] text-subtle">
      {crumbs.map((crumb, index) => {
        const isLast = index === crumbs.length - 1;
        return (
          <span key={`${crumb.id ?? "root"}-${index}`} className="flex items-center gap-1">
            {index > 0 ? <ChevronRight size={12} className="text-muted" /> : null}
            {isLast ? (
              <span className="inline-flex items-center gap-1 rounded-sm px-1 font-medium text-ink">
                {index === 0 ? <Home size={12} /> : null}
                {crumb.name}
              </span>
            ) : (
              <button
                onClick={() => onNavigate(crumb.id)}
                className="focus-ring-inset inline-flex items-center gap-1 rounded-sm px-1 hover:text-ink"
                type="button"
              >
                {index === 0 ? <Home size={12} /> : null}
                {crumb.name}
              </button>
            )}
          </span>
        );
      })}
    </nav>
  );
}

function ModeExplainerCard({
  mode,
}: {
  mode: "regulation" | "smart_rag";
}) {
  // Two different pipelines — the user needs to know which one runs
  // when they upload, because the cost/latency/output differ
  // materially. Card is intentionally low-contrast so it explains
  // without dominating.
  if (mode === "regulation") {
    return (
      <div className="rounded-lg border border-line bg-surface px-4 py-3 shadow-soft">
        <div className="flex items-start gap-3">
          <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-md bg-secondary-soft text-secondary">
            <FileText size={13} />
          </span>
          <div className="min-w-0 flex-1">
            <div className="text-[12.5px] font-semibold text-ink">
              Regulations → Rules
            </div>
            <p className="mt-0.5 text-[11.5px] leading-5 text-subtle">
              Documents go through the structured pipeline: vision OCR →
              chunked → embedded → LLM extracts <em>shall / must / may</em>{" "}
              clauses into normalised requirements. The review engine
              cites these requirements when writing findings. Use for
              code books — SBC, IBC, ASCE, ASHRAE, NFPA.
            </p>
          </div>
        </div>
      </div>
    );
  }
  return (
    <div className="rounded-lg border border-line bg-surface px-4 py-3 shadow-soft">
      <div className="flex items-start gap-3">
        <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-md bg-accent-blue/10 text-accent-blue">
          <Sparkles size={13} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[12.5px] font-semibold text-ink">
            Smart RAG
          </div>
          <p className="mt-0.5 text-[11.5px] leading-5 text-subtle">
            Documents are chunked + embedded for semantic retrieval —
            no clause extraction. Faster + cheaper to ingest. The
            assistant chat and any context-fetch tool can pull from
            these. Use for project briefs, design narratives, meeting
            notes, internal handbooks, design guides.
          </p>
        </div>
      </div>
    </div>
  );
}

function FolderCard({
  folder,
  onOpen,
  onEdit,
  onDelete,
  menuOpen,
  onToggleMenu,
}: {
  folder: KbFolder;
  onOpen: () => void;
  onEdit: () => void;
  onDelete: () => void;
  menuOpen: boolean;
  onToggleMenu: (event: React.MouseEvent) => void;
}) {
  const updated = relativeDate(folder.updated_at);
  const status =
    folder.processing_count > 0
      ? { label: "Ingesting", tone: "caution" as const }
      : folder.document_count > 0
        ? { label: "Ready", tone: "good" as const }
        : { label: "Empty", tone: "neutral" as const };

  return (
    <div
      onClick={onOpen}
      role="button"
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onOpen();
        }
      }}
      className="group relative flex cursor-pointer flex-col gap-3 rounded-lg border border-hairline bg-surface p-4 shadow-soft transition-all hover:-translate-y-0.5 hover:border-brand/40 hover:shadow-raised"
    >
      <div className="flex items-start gap-3">
        <span
          className={`grid h-10 w-10 shrink-0 place-items-center rounded-md transition-colors ${
            folder.processing_count > 0
              ? "bg-caution-soft text-caution"
              : folder.document_count > 0
                ? "bg-brand-soft text-brand"
                : "bg-panel text-subtle"
          }`}
        >
          <Folder size={18} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <div className="truncate text-[15px] font-semibold text-ink group-hover:text-brand-ink">
              {folder.name}
            </div>
          </div>
          <div className="mt-0.5 truncate text-[12px] text-subtle">
            {folder.description ||
              [folder.code_family, folder.version ? `v${folder.version}` : null]
                .filter(Boolean)
                .join(" · ") ||
              "No description"}
          </div>
        </div>
        <div className="relative">
          <button
            type="button"
            onClick={onToggleMenu}
            className="focus-ring grid h-7 w-7 place-items-center rounded-md text-subtle opacity-0 transition-opacity hover:bg-panel hover:text-ink group-hover:opacity-100 data-[open=true]:opacity-100"
            data-open={menuOpen}
            aria-label="Folder actions"
          >
            <MoreHorizontal size={14} />
          </button>
          {menuOpen ? (
            <div
              onClick={(event) => event.stopPropagation()}
              className="absolute right-0 top-8 z-20 w-40 overflow-hidden rounded-md border border-hairline bg-surface-raised shadow-raised"
            >
              <button
                type="button"
                onClick={() => {
                  onEdit();
                }}
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-ink hover:bg-panel"
              >
                <Pencil size={12} /> Rename…
              </button>
              <button
                type="button"
                onClick={() => {
                  onDelete();
                }}
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-risk hover:bg-risk-soft/60"
              >
                <Trash2 size={12} /> Delete
              </button>
            </div>
          ) : null}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {folder.visibility === "user" ? (
          <Badge tone="caution">Private</Badge>
        ) : null}
        {folder.code_family ? (
          <Badge tone="brand" mono>
            {folder.code_family}
          </Badge>
        ) : null}
        {folder.version ? (
          <Badge tone="neutral" mono>
            v{folder.version}
          </Badge>
        ) : null}
        <Badge tone={status.tone}>{status.label}</Badge>
        {folder.processing_count > 0 ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-caution-soft px-1.5 py-0.5 text-[10px] font-semibold text-caution">
            <Loader2 size={9} className="animate-spin" />
            {folder.processing_count} ingesting
          </span>
        ) : null}
      </div>

      <Divider />

      <div className="flex items-center justify-between text-[12px] text-subtle">
        <div className="flex items-center gap-3">
          <span
            className="inline-flex items-center gap-1"
            title={`${folder.document_count} document${folder.document_count === 1 ? "" : "s"}`}
          >
            <FileText size={11} />
            <span className="tabular-nums font-semibold text-ink">
              {folder.document_count}
            </span>
            <span>{folder.document_count === 1 ? "doc" : "docs"}</span>
          </span>
          {folder.subfolder_count > 0 ? (
            <span
              className="inline-flex items-center gap-1"
              title={`${folder.subfolder_count} subfolder${folder.subfolder_count === 1 ? "" : "s"}`}
            >
              <Folder size={11} />
              <span className="tabular-nums font-semibold text-ink">
                {folder.subfolder_count}
              </span>
              <span>{folder.subfolder_count === 1 ? "subfolder" : "subfolders"}</span>
            </span>
          ) : null}
        </div>
        <span className="truncate text-[11px]" title={folder.updated_at}>
          {updated}
        </span>
      </div>
    </div>
  );
}

function FolderEditor({
  initial,
  title,
  submitLabel,
  onCancel,
  onSubmit,
}: {
  initial: {
    name: string;
    description: string;
    code_family: string;
    version: string;
  };
  title: string;
  submitLabel: string;
  onCancel: () => void;
  onSubmit: (payload: {
    name: string;
    description: string;
    code_family: string;
    version: string;
  }) => Promise<void> | void;
}) {
  const [name, setName] = useState(initial.name);
  const [description, setDescription] = useState(initial.description);
  const [codeFamily, setCodeFamily] = useState(initial.code_family);
  const [version, setVersion] = useState(initial.version);
  const [saving, setSaving] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    try {
      await onSubmit({
        name: name.trim(),
        description: description.trim(),
        code_family: codeFamily.trim(),
        version: version.trim(),
      });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-ink/30 p-4"
      onClick={onCancel}
    >
      <Panel
        padded
        tone="raised"
        className="w-full max-w-lg"
        as="div"
      >
        <form onSubmit={submit} onClick={(event) => event.stopPropagation()} className="grid gap-4">
          <div className="flex items-start justify-between gap-4">
            <div>
              <h3 className="text-base font-semibold tracking-tightest text-ink">{title}</h3>
              <p className="mt-0.5 text-[12px] text-subtle">
                Folders organize regulations into code packs and subfolders for targeted review scopes.
              </p>
            </div>
            <button
              type="button"
              onClick={onCancel}
              className="focus-ring grid h-7 w-7 place-items-center rounded-md text-subtle hover:bg-panel hover:text-ink"
              aria-label="Close"
            >
              <X size={14} />
            </button>
          </div>

          <div className="grid gap-2">
            <FieldLabel>Name</FieldLabel>
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="e.g. SBC 201 — General Building Code"
              autoFocus
            />
          </div>
          <div className="grid gap-2">
            <FieldLabel>Description</FieldLabel>
            <Textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="Short description (optional)"
              rows={3}
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-2">
              <FieldLabel>Code family</FieldLabel>
              <Input
                value={codeFamily}
                onChange={(event) => setCodeFamily(event.target.value)}
                placeholder="SBC, IBC, NFPA…"
              />
            </div>
            <div className="grid gap-2">
              <FieldLabel>Version</FieldLabel>
              <Input
                value={version}
                onChange={(event) => setVersion(event.target.value)}
                placeholder="2024"
              />
            </div>
          </div>

          <div className="mt-2 flex items-center justify-end gap-2">
            <Button type="button" tone="ghost" size="sm" onClick={onCancel}>
              Cancel
            </Button>
            <Button
              type="submit"
              tone="brand"
              size="sm"
              loading={saving}
              disabled={!name.trim() || saving}
            >
              {submitLabel}
            </Button>
          </div>
        </form>
      </Panel>
    </div>
  );
}

function relativeDate(iso: string): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "—";
  const diff = Date.now() - then;
  const mins = Math.round(diff / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(iso).toLocaleDateString();
}

// ---------------------------------------------------------------------------
// Per-file upload row
// ---------------------------------------------------------------------------

function fmtSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

// ---------------------------------------------------------------------------
// IngestHealthPill — color-coded badge driven by version.ingest_health.
// More informative than the raw status pill: distinguishes "completed
// healthy" from "completed but had silent batch failures" from "completed
// but produced 0 requirements" — all three previously rendered as a
// generic green "Completed" tick.
// ---------------------------------------------------------------------------

function IngestHealthPill({ version }: { version: KbDocumentVersion }) {
  const health = version.ingest_health;
  const config: Record<
    string,
    { label: string; cls: string; title: string }
  > = {
    queued: {
      label: "Queued",
      cls: "bg-panel text-subtle",
      title: "Waiting for a worker to start ingestion.",
    },
    running: {
      label: "Running",
      cls: "bg-secondary-soft text-secondary",
      title: "Worker is parsing the PDF and extracting requirements.",
    },
    healthy: {
      label: "Healthy",
      cls: "bg-good-soft text-good",
      title: "Ingestion finished cleanly with no errors.",
    },
    needs_re_ingest: {
      label: "Needs re-ingest",
      cls: "bg-caution-soft text-caution",
      title:
        "One or more extraction batches failed silently. Re-ingest to recover the missing requirements.",
    },
    no_requirements: {
      label: "No requirements",
      cls: "bg-caution-soft text-caution",
      title:
        "Completed but produced 0 requirements with the LLM enabled. The document may be a reference or the extractor missed normative content.",
    },
    failed: {
      label: "Failed",
      cls: "bg-risk-soft text-risk",
      title: "Worker hit an error and didn't finish. Retry by re-ingesting.",
    },
  };
  const c = config[health] ?? config.queued;
  return (
    <span
      title={c.title}
      className={`inline-flex shrink-0 items-center rounded-full px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-wide ${c.cls}`}
    >
      {c.label}
    </span>
  );
}

function UploadRow({ item }: { item: UploadItem }) {
  const pct = Math.min(100, Math.round(item.progress * 100));
  const isFailed = item.status === "failed";
  const isSuccess = item.status === "success";
  const isUploading = item.status === "uploading";
  const isQueued = item.status === "queued";

  return (
    <div className="flex flex-col gap-1 rounded-md border border-hairline bg-surface px-3 py-2">
      <div className="flex items-center gap-2 text-[12.5px]">
        <span className="truncate text-ink" title={item.file.name}>
          {item.file.name}
        </span>
        <span className="text-[11px] text-muted">
          ({fmtSize(item.file.size)})
        </span>
        <span className="ml-auto inline-flex items-center gap-1 text-[11.5px]">
          {isQueued ? (
            <span className="text-muted">Queued</span>
          ) : isUploading ? (
            <span className="text-secondary">
              Uploading {pct}%
              {item.attempts > 1 ? ` · attempt ${item.attempts}` : ""}
            </span>
          ) : isSuccess ? (
            <span className="text-good">✓ Queued for ingestion</span>
          ) : (
            <span className="text-risk">Failed</span>
          )}
        </span>
      </div>
      <div
        className={`h-1 overflow-hidden rounded-full ${
          isFailed ? "bg-risk-soft" : "bg-panel"
        }`}
      >
        <div
          className={`h-full transition-[width] duration-200 ease-soft-out ${
            isFailed
              ? "bg-risk"
              : isSuccess
                ? "bg-good"
                : "bg-secondary"
          }`}
          style={{ width: isSuccess ? "100%" : `${pct}%` }}
        />
      </div>
      {item.error ? (
        <div className="text-[11px] leading-snug text-risk">
          {item.error}
        </div>
      ) : null}
    </div>
  );
}
