"use client";

/**
 * KB Document Editor — side-by-side curation surface.
 *
 *   ┌───────────────────────────────────────────────────────────┐
 *   │  Header: title · breadcrumb · "Complete Editing" button    │
 *   ├──────────────────┬────────────────────────────────────────┤
 *   │                  │                                         │
 *   │   PDF page       │   Page N · M chunks                     │
 *   │   (browser PDF   │                                         │
 *   │    viewer at     │   ┌── chunk 1 ──────────────────────┐  │
 *   │    #page=N)      │   │ § 1005.1 General                │  │
 *   │                  │   │ [editable text area]            │  │
 *   │                  │   └─────────────────────────────────┘  │
 *   │                  │                                         │
 *   │                  │   ┌── chunk 2 ──────────────────────┐  │
 *   │                  │   │ ...                             │  │
 *   │                  │   └─────────────────────────────────┘  │
 *   │                  │                                         │
 *   │   ◀  7 / 2148  ▶ │   Auto-save status: "Saved 2s ago"      │
 *   └──────────────────┴────────────────────────────────────────┘
 *
 * Edits to chunk text are debounced and PATCHed to /api/kb/chunks/{id}.
 * The API re-embeds the chunk (or queues a re-embed) so retrieval scores
 * stay aligned with the curated text.
 *
 * Keyboard:
 *   - ←/→  : prev/next page
 *   - Esc  : back to the parent folder
 *
 * Why a per-page slice instead of streaming the whole 2k-page doc:
 *   The browser PDF viewer renders one page at a time; pre-fetching all
 *   chunks (often 20k+ rows for a regulation) would tank the editor.
 *   We load the chunk list once and slice it client-side per page —
 *   the chunk list payload is small enough (text + metadata) for that
 *   to be free.
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  ArrowLeft,
  Check,
  ChevronLeft,
  ChevronRight,
  Loader2,
  Save,
  Sparkles,
} from "lucide-react";
import { api, kbDocumentRawUrl } from "@/src/lib/api";
import type { KbChunk, KbDocument } from "@/src/lib/types";
import {
  AssistantMarkdown,
} from "@/src/components/AssistantMarkdown";

type Bbox = { x0: number; y0: number; x1: number; y1: number };
type PageImage = {
  objectUrl: string;
  widthPx: number;
  heightPx: number;
  widthPt: number;
  heightPt: number;
};

type SaveState =
  | { kind: "idle" }
  | { kind: "saving"; chunkId: string }
  | { kind: "saved"; at: number }
  | { kind: "error"; message: string };

export default function KbDocumentEditPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const documentId = params.id;

  const [doc, setDoc] = useState<KbDocument | null>(null);
  const [chunks, setChunks] = useState<KbChunk[]>([]);
  // Per-chunk editable buffer — separate from `chunks` so we don't
  // overwrite mid-keystroke when the server sends back the saved row.
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [save, setSave] = useState<SaveState>({ kind: "idle" });
  // View mode for the right pane. "preview" renders the chunk text as
  // markdown (clean read view, click a chunk to switch it to edit
  // inline). "code" shows everything as editable textareas (the
  // raw-edit mode you'd use to power-curate a document end to end).
  // Mirrors the toggle from the previous WhiteHelmet platform.
  const [viewMode, setViewMode] = useState<"preview" | "code">("preview");

  // Pending save timers per-chunk so each chunk debounces independently
  // (typing in chunk A doesn't reset chunk B's debounce).
  const debounceRefs = useRef<Map<string, ReturnType<typeof setTimeout>>>(
    new Map(),
  );

  // ---- Initial load
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .document(documentId)
      .then((d) => {
        if (cancelled) return;
        setDoc(d);
        const versionId = d.current_version_id ?? d.versions?.[0]?.id;
        if (!versionId) {
          setError("No ingested version found for this document.");
          setLoading(false);
          return;
        }
        return api.chunks(versionId).then((cs) => {
          if (cancelled) return;
          setChunks(cs);
          // Seed drafts with current text so the textareas are
          // controlled inputs from the first render.
          setDrafts(
            Object.fromEntries(cs.map((c) => [c.id, c.text])),
          );
          // Default to first page that has any chunks.
          const first = cs.find((c) => c.page_number != null)?.page_number ?? 1;
          setPage(first);
        });
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Failed to load document");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [documentId]);

  // ---- Page index — group chunks by page once, then slice per render.
  const chunksByPage = useMemo(() => {
    const map = new Map<number, KbChunk[]>();
    for (const c of chunks) {
      const p = c.page_number ?? 0;
      if (!map.has(p)) map.set(p, []);
      map.get(p)!.push(c);
    }
    return map;
  }, [chunks]);

  const totalPages = useMemo(() => {
    let max = 1;
    for (const c of chunks) {
      if (c.page_number && c.page_number > max) max = c.page_number;
    }
    return max;
  }, [chunks]);

  const pagesWithChunks = useMemo(
    () =>
      Array.from(chunksByPage.keys())
        .filter((p) => p > 0)
        .sort((a, b) => a - b),
    [chunksByPage],
  );

  const currentChunks = chunksByPage.get(page) ?? [];

  // ---- Per-page bbox + image state. Refetched whenever the page
  // number changes. We stash bboxes by chunk id so the right column
  // can highlight the correct overlay on hover and the left pane
  // knows where to draw markers.
  const [pageImage, setPageImage] = useState<PageImage | null>(null);
  const [bboxes, setBboxes] = useState<Record<string, Bbox | null>>({});
  const [pageWidthPt, setPageWidthPt] = useState<number | null>(null);
  const [pageHeightPt, setPageHeightPt] = useState<number | null>(null);
  // Highlight state for bidirectional hover. When a chunk on the
  // right is hovered, this is its id → glow the matching overlay on
  // the left. Vice versa for hovering an overlay.
  const [hoveredChunkId, setHoveredChunkId] = useState<string | null>(null);
  const versionId = doc?.current_version_id ?? doc?.versions?.[0]?.id ?? null;

  useEffect(() => {
    if (!versionId) return;
    let cancelled = false;
    let createdUrl: string | null = null;
    setPageImage(null);
    Promise.all([
      api.kbPageImage(versionId, page, 1.6),
      api.kbPageChunks(versionId, page),
    ])
      .then(([img, chunkBundle]) => {
        if (cancelled) {
          URL.revokeObjectURL(img.objectUrl);
          return;
        }
        createdUrl = img.objectUrl;
        setPageImage(img);
        setPageWidthPt(chunkBundle.page_width_pt);
        setPageHeightPt(chunkBundle.page_height_pt);
        const next: Record<string, Bbox | null> = {};
        for (const c of chunkBundle.chunks) next[c.id] = c.bbox;
        setBboxes(next);
      })
      .catch(() => {
        // Non-fatal — overlays just don't render. The right column
        // still works; the left pane shows the iframe fallback.
      });
    return () => {
      cancelled = true;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [versionId, page]);

  // ---- Keyboard shortcuts: ← / → navigate pages, Esc goes back.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      // Ignore if user is typing inside a textarea/input.
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "TEXTAREA" || target.tagName === "INPUT")
      ) {
        return;
      }
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        setPage((p) => Math.max(1, p - 1));
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        setPage((p) => Math.min(totalPages, p + 1));
      } else if (e.key === "Escape" && doc) {
        router.push(`/kb${doc.folder_id ? `?folder=${doc.folder_id}` : ""}`);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [totalPages, doc, router]);

  // ---- Cleanup pending debounces on unmount.
  useEffect(() => {
    return () => {
      for (const t of debounceRefs.current.values()) clearTimeout(t);
    };
  }, []);

  // ---- Edit handler: update local draft + schedule debounced save.
  const handleChunkEdit = useCallback(
    (chunkId: string, nextText: string) => {
      setDrafts((prev) => ({ ...prev, [chunkId]: nextText }));
      const existing = debounceRefs.current.get(chunkId);
      if (existing) clearTimeout(existing);
      const handle = setTimeout(() => {
        void persist(chunkId, nextText);
      }, 800);
      debounceRefs.current.set(chunkId, handle);
    },
    // persist is stable by reference (uses refs), so no deps needed
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  async function persist(chunkId: string, text: string) {
    setSave({ kind: "saving", chunkId });
    try {
      const updated = await api.updateChunk(chunkId, { text });
      // Reconcile: replace the chunk in the list with the server's
      // version (in case the server normalized whitespace, etc.).
      setChunks((prev) =>
        prev.map((c) => (c.id === chunkId ? { ...c, ...updated } : c)),
      );
      setSave({ kind: "saved", at: Date.now() });
    } catch (err) {
      setSave({
        kind: "error",
        message: err instanceof Error ? err.message : "Save failed",
      });
    }
  }

  // Build the PDF URL with the page anchor — the browser viewer honours
  // #page=N. We use a key on the iframe so changing pages forces a
  // navigation (some browsers debounce hash-only changes).
  const pdfUrl = doc?.current_version_id
    ? `${kbDocumentRawUrl(documentId)}#page=${page}&zoom=page-fit&toolbar=0`
    : "";

  // ---- Header / completion
  const [completing, setCompleting] = useState(false);
  async function completeEditing() {
    // Flush any pending debounces before navigating away. The API
    // doesn't have a "mark reviewed" flag yet — for now Complete
    // Editing just ensures all in-flight edits are saved, then routes
    // back to the folder.
    setCompleting(true);
    const pending = Array.from(debounceRefs.current.entries());
    debounceRefs.current.clear();
    await Promise.all(
      pending.map(async ([chunkId, handle]) => {
        clearTimeout(handle);
        const text = drafts[chunkId];
        if (text != null) {
          try {
            await api.updateChunk(chunkId, { text });
          } catch {
            /* surfaced by save state */
          }
        }
      }),
    );
    setCompleting(false);
    if (doc) router.push("/kb");
  }

  // ---- Render
  if (loading) {
    return (
      <div className="grid h-full place-items-center text-[13px] text-subtle">
        <span className="inline-flex items-center gap-2">
          <Loader2 size={14} className="animate-spin" /> Loading document…
        </span>
      </div>
    );
  }
  if (error || !doc) {
    return (
      <div className="mx-auto max-w-2xl px-6 py-10">
        <div className="rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error || "Document not found"}
        </div>
        <Link
          href="/kb"
          className="mt-4 inline-flex items-center gap-1 text-[13px] font-medium text-secondary hover:underline"
        >
          <ArrowLeft size={13} /> Back to Knowledge Hub
        </Link>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col bg-bg">
      {/* Header */}
      <header className="flex items-center gap-3 border-b border-line bg-surface px-5 py-3">
        <Link
          href="/kb"
          className="focus-ring grid h-8 w-8 place-items-center rounded-md text-subtle transition-colors hover:bg-panel hover:text-ink"
          title="Back to Knowledge Hub (Esc)"
        >
          <ArrowLeft size={15} />
        </Link>
        <div className="min-w-0 flex-1">
          <div className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-secondary">
            Document Management
          </div>
          <h1 className="truncate text-[16px] font-semibold tracking-tight text-ink">
            {doc.title}
          </h1>
        </div>
        <SaveIndicator state={save} />
        <button
          type="button"
          onClick={completeEditing}
          disabled={completing}
          className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:opacity-60"
        >
          {completing ? (
            <Loader2 size={13} className="animate-spin" />
          ) : (
            <Check size={13} />
          )}
          Complete Editing
        </button>
      </header>

      {/* Body — two columns */}
      <div className="grid flex-1 grid-cols-[minmax(0,1fr)_minmax(0,1fr)] overflow-hidden">
        {/* Left: PDF */}
        <div className="flex flex-col border-r border-line bg-panel/30">
          <div className="flex items-center justify-center gap-3 border-b border-hairline bg-surface/60 px-3 py-2 text-[12.5px]">
            <button
              type="button"
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1}
              className="focus-ring grid h-7 w-7 place-items-center rounded-md text-subtle hover:bg-panel hover:text-ink disabled:opacity-40"
              title="Previous page (←)"
            >
              <ChevronLeft size={14} />
            </button>
            <PageInput
              page={page}
              total={totalPages}
              onChange={(p) => setPage(Math.min(totalPages, Math.max(1, p)))}
            />
            <button
              type="button"
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              disabled={page >= totalPages}
              className="focus-ring grid h-7 w-7 place-items-center rounded-md text-subtle hover:bg-panel hover:text-ink disabled:opacity-40"
              title="Next page (→)"
            >
              <ChevronRight size={14} />
            </button>
          </div>
          <div className="thin-scroll relative flex-1 overflow-auto bg-panel/50 px-4 py-4">
            {pageImage ? (
              <PageWithOverlays
                pageImage={pageImage}
                pageWidthPt={pageWidthPt}
                pageHeightPt={pageHeightPt}
                chunks={currentChunks}
                bboxes={bboxes}
                hoveredChunkId={hoveredChunkId}
                onHover={setHoveredChunkId}
              />
            ) : (
              <div className="grid h-full place-items-center text-[13px] text-subtle">
                <span className="inline-flex items-center gap-2">
                  <Loader2 size={13} className="animate-spin" /> Rendering page…
                </span>
              </div>
            )}
          </div>
        </div>

        {/* Right: chunks for the current page */}
        <div className="flex flex-col overflow-hidden">
          <div className="flex items-center justify-between gap-2 border-b border-hairline bg-surface/60 px-4 py-2 text-[12.5px]">
            <div className="flex items-center gap-3">
              {/* Preview / Code toggle — preview renders markdown
                  cleanly; code shows raw editable textareas. */}
              <div className="inline-flex rounded-md border border-line bg-surface p-0.5">
                <button
                  type="button"
                  onClick={() => setViewMode("preview")}
                  className={`focus-ring rounded px-2.5 py-0.5 text-[11.5px] font-semibold transition-colors ${
                    viewMode === "preview"
                      ? "bg-secondary text-white"
                      : "text-subtle hover:text-ink"
                  }`}
                >
                  Preview
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode("code")}
                  className={`focus-ring rounded px-2.5 py-0.5 text-[11.5px] font-semibold transition-colors ${
                    viewMode === "code"
                      ? "bg-secondary text-white"
                      : "text-subtle hover:text-ink"
                  }`}
                >
                  Code
                </button>
              </div>
              <div className="text-subtle">
                <span className="font-semibold text-ink">Page {page}</span>{" "}
                · {currentChunks.length}{" "}
                {currentChunks.length === 1 ? "chunk" : "chunks"}
              </div>
            </div>
            <PageJumper
              pages={pagesWithChunks}
              current={page}
              onPick={setPage}
            />
          </div>
          <div className="thin-scroll flex-1 overflow-y-auto px-4 py-4">
            {currentChunks.length === 0 ? (
              <EmptyChunks />
            ) : (
              <div className="flex flex-col gap-3">
                {currentChunks.map((chunk, idx) => (
                  <ChunkEditor
                    key={chunk.id}
                    index={idx + 1}
                    chunk={chunk}
                    value={drafts[chunk.id] ?? chunk.text}
                    onChange={(v) => handleChunkEdit(chunk.id, v)}
                    mode={viewMode}
                    hovered={hoveredChunkId === chunk.id}
                    onHover={(h) =>
                      setHoveredChunkId(h ? chunk.id : null)
                    }
                    hasBbox={!!bboxes[chunk.id]}
                  />
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Subcomponents
// ---------------------------------------------------------------------------

function SaveIndicator({ state }: { state: SaveState }) {
  if (state.kind === "idle") {
    return (
      <span className="text-[11.5px] text-subtle">Edits are auto-saved</span>
    );
  }
  if (state.kind === "saving") {
    return (
      <span className="inline-flex items-center gap-1 text-[11.5px] text-secondary">
        <Loader2 size={11} className="animate-spin" /> Saving…
      </span>
    );
  }
  if (state.kind === "saved") {
    return (
      <span className="inline-flex items-center gap-1 text-[11.5px] text-good">
        <Check size={11} /> Saved
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 text-[11.5px] text-risk">
      <Save size={11} /> {state.message}
    </span>
  );
}

function PageInput({
  page,
  total,
  onChange,
}: {
  page: number;
  total: number;
  onChange: (n: number) => void;
}) {
  const [text, setText] = useState(String(page));
  // Keep input synced when page changes externally (prev/next buttons,
  // pageJumper picks).
  useEffect(() => {
    setText(String(page));
  }, [page]);
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        const n = parseInt(text, 10);
        if (!Number.isNaN(n)) onChange(n);
      }}
      className="inline-flex items-center gap-1 text-ink"
    >
      <input
        value={text}
        onChange={(e) => setText(e.target.value.replace(/[^0-9]/g, ""))}
        className="w-12 rounded border border-line bg-surface px-1 py-0.5 text-center font-mono text-[12px] focus:border-secondary focus:outline-none"
      />
      <span className="text-subtle">/ {total}</span>
    </form>
  );
}

function PageJumper({
  pages,
  current,
  onPick,
}: {
  pages: number[];
  current: number;
  onPick: (n: number) => void;
}) {
  if (pages.length === 0) return null;
  const idx = pages.indexOf(current);
  const prev = idx > 0 ? pages[idx - 1] : null;
  const next = idx >= 0 && idx < pages.length - 1 ? pages[idx + 1] : null;
  return (
    <div className="inline-flex items-center gap-1 text-[11px] text-subtle">
      {prev != null ? (
        <button
          type="button"
          onClick={() => onPick(prev)}
          className="rounded px-1.5 py-0.5 font-mono text-secondary hover:bg-secondary/10"
          title="Jump to previous page with chunks"
        >
          ← p.{prev}
        </button>
      ) : null}
      {next != null ? (
        <button
          type="button"
          onClick={() => onPick(next)}
          className="rounded px-1.5 py-0.5 font-mono text-secondary hover:bg-secondary/10"
          title="Jump to next page with chunks"
        >
          p.{next} →
        </button>
      ) : null}
    </div>
  );
}

function EmptyChunks() {
  return (
    <div className="grid h-full place-items-center px-6 text-center text-[13px] text-subtle">
      <div>
        <Sparkles size={20} className="mx-auto mb-2 text-secondary/60" />
        <p>No chunks extracted from this page.</p>
        <p className="mt-1 text-[11.5px]">
          Use the page nav above to jump to a page that has content.
        </p>
      </div>
    </div>
  );
}

function ChunkEditor({
  index,
  chunk,
  value,
  onChange,
  mode,
  hovered,
  onHover,
  hasBbox,
}: {
  index: number;
  chunk: KbChunk;
  value: string;
  onChange: (v: string) => void;
  mode: "preview" | "code";
  hovered: boolean;
  onHover: (hovered: boolean) => void;
  hasBbox: boolean;
}) {
  // Preview mode shows rendered markdown by default; click to flip
  // that one chunk into edit mode (so you don't have to flip the
  // whole pane to fix one typo). Code mode = always editable.
  const [previewEditing, setPreviewEditing] = useState(false);
  const editing = mode === "code" || previewEditing;

  // Auto-grow the textarea to fit content.
  const ref = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    if (!editing) return;
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = el.scrollHeight + "px";
  }, [value, editing]);

  return (
    <div
      onMouseEnter={() => onHover(true)}
      onMouseLeave={() => onHover(false)}
      className={`rounded-lg border bg-surface px-3 py-2.5 shadow-soft transition-colors ${
        hovered
          ? "border-secondary ring-2 ring-secondary/20"
          : "border-line"
      }`}
    >
      <div className="flex items-center gap-2">
        <span
          className={`grid h-5 w-5 shrink-0 place-items-center rounded-full text-[10px] font-bold text-white ${
            hovered ? "bg-secondary-600" : "bg-secondary"
          }`}
          title={hasBbox ? "Hover to highlight on PDF" : "No bbox match on PDF"}
        >
          {index}
        </span>
        {chunk.section_number ? (
          <span className="font-mono text-[11px] text-secondary">
            § {chunk.section_number}
          </span>
        ) : null}
        {chunk.section_title ? (
          <span className="truncate text-[12px] font-semibold text-ink">
            {chunk.section_title}
          </span>
        ) : null}
        <span className="ml-auto text-[10px] tabular-nums text-subtle">
          chunk {chunk.chunk_index}
        </span>
      </div>
      {editing ? (
        <textarea
          ref={ref}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onBlur={() => mode === "preview" && setPreviewEditing(false)}
          autoFocus={mode === "preview" && previewEditing}
          spellCheck={false}
          className="thin-scroll mt-2 w-full resize-none rounded-md border border-hairline bg-panel/30 px-2.5 py-2 font-mono text-[12px] leading-5 text-ink focus:border-secondary focus:bg-surface focus:outline-none"
          rows={4}
        />
      ) : (
        <button
          type="button"
          onClick={() => setPreviewEditing(true)}
          title="Click to edit"
          className="mt-2 w-full rounded-md border border-transparent bg-secondary/[0.04] px-2.5 py-2 text-left transition-colors hover:border-secondary/20 hover:bg-secondary/[0.07]"
        >
          <AssistantMarkdown
            text={value}
            sectionToSourceKey={EMPTY_SECTION_INDEX}
          />
        </button>
      )}
    </div>
  );
}

// Stable empty Map so the markdown renderer doesn't get a new
// section-source index on every keystroke (would defeat memoisation).
const EMPTY_SECTION_INDEX: Map<string, string> = new Map();

// ---------------------------------------------------------------------------
// PageWithOverlays — left-pane image + bbox highlights + numbered markers
// ---------------------------------------------------------------------------

function PageWithOverlays({
  pageImage,
  pageWidthPt,
  pageHeightPt,
  chunks,
  bboxes,
  hoveredChunkId,
  onHover,
}: {
  pageImage: PageImage;
  pageWidthPt: number | null;
  pageHeightPt: number | null;
  chunks: KbChunk[];
  bboxes: Record<string, Bbox | null>;
  hoveredChunkId: string | null;
  onHover: (chunkId: string | null) => void;
}) {
  // Scale: pixels per PDF point. Use the rendered image's pixel
  // dimensions over the PDF's point dimensions. If we don't have
  // PDF point dimensions (e.g. bbox compute failed), the overlays
  // are skipped and we just show the page image.
  const pxPerPointX =
    pageWidthPt && pageWidthPt > 0 ? pageImage.widthPx / pageWidthPt : null;
  const pxPerPointY =
    pageHeightPt && pageHeightPt > 0 ? pageImage.heightPx / pageHeightPt : null;
  const canOverlay = pxPerPointX !== null && pxPerPointY !== null;

  return (
    <div className="mx-auto max-w-[800px]">
      <div className="relative inline-block w-full overflow-hidden rounded-md border border-line bg-white shadow-soft">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={pageImage.objectUrl}
          alt="PDF page"
          className="block h-auto w-full select-none"
          draggable={false}
        />
        {canOverlay
          ? chunks.map((chunk, idx) => {
              const bbox = bboxes[chunk.id];
              if (!bbox) return null;
              const left = bbox.x0 * pxPerPointX!;
              const top = bbox.y0 * pxPerPointY!;
              const width = (bbox.x1 - bbox.x0) * pxPerPointX!;
              const height = (bbox.y1 - bbox.y0) * pxPerPointY!;
              // Convert from rendered-pixel coords to percentage of the
              // image's intrinsic size, so the overlay scales with the
              // <img> as the panel resizes. The img has w-full so its
              // displayed size != natural size.
              const leftPct = (left / pageImage.widthPx) * 100;
              const topPct = (top / pageImage.heightPx) * 100;
              const widthPct = (width / pageImage.widthPx) * 100;
              const heightPct = (height / pageImage.heightPx) * 100;
              const active = hoveredChunkId === chunk.id;
              return (
                <div
                  key={chunk.id}
                  onMouseEnter={() => onHover(chunk.id)}
                  onMouseLeave={() => onHover(null)}
                  className="group absolute cursor-pointer transition-colors"
                  style={{
                    left: `${leftPct}%`,
                    top: `${topPct}%`,
                    width: `${widthPct}%`,
                    height: `${heightPct}%`,
                    background: active
                      ? "rgba(250, 204, 21, 0.45)"
                      : "rgba(250, 204, 21, 0.25)",
                    boxShadow: active
                      ? "inset 0 0 0 2px rgba(202, 138, 4, 0.9)"
                      : "inset 0 0 0 1px rgba(202, 138, 4, 0.45)",
                    borderRadius: 2,
                  }}
                >
                  <span
                    className={`absolute -top-2.5 -left-2.5 grid h-5 w-5 place-items-center rounded-full text-[10px] font-bold text-white shadow-soft transition-transform ${
                      active ? "scale-110 bg-risk" : "bg-secondary"
                    }`}
                    style={{ pointerEvents: "none" }}
                  >
                    {idx + 1}
                  </span>
                </div>
              );
            })
          : null}
      </div>
    </div>
  );
}
