"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  FileText,
  Layers,
  Maximize2,
  Minus,
  Plus,
  Sparkles,
} from "lucide-react";
import type { Finding, SubmissionFile } from "@/src/lib/types";
import {
  api,
  submissionFilePageImageUrl,
  submissionFileUrl,
} from "@/src/lib/api";

/**
 * Polished file viewer — the middle pane of the reviewer workspace.
 *
 * Shows EVERY file in the submission (design + context) as tabs, not
 * just the ones a particular finding cites. The reviewer can browse
 * the whole package while triaging — flip between the floor plan,
 * the code summary, the project narrative, and the egress diagram
 * without leaving the workspace.
 *
 * When a finding is selected, the file it cites is auto-activated
 * and a "cited by this finding" pill makes it visually obvious. The
 * reviewer can still flip to any other tab to look around.
 *
 * Behavior:
 *   - PDFs render as page images via the API, framed with our design
 *     tokens. Page navigation lets the reviewer scrub forward/back.
 *   - Non-PDF files (txt, markdown, images) fall back to the
 *     browser-native viewer via inline iframe.
 *   - Empty state only appears when the submission truly has no
 *     files — otherwise the reviewer always sees a real document.
 */

type ViewerTab = {
  file: SubmissionFile;
  rawUrl: string;
  /** 1-indexed page the cited evidence (if any) wants us to land on. */
  citedPage: number | null;
  /** True iff this file is cited by the active finding. */
  isCitedByFinding: boolean;
  /** All findings (across the submission) that cite this file. */
  fileFindings: Finding[];
  /** Discipline tags used by findings on this file (for the tab chip). */
  disciplines: string[];
};

const SEVERITY_MARKER_BG: Record<Finding["severity"], string> = {
  critical: "bg-alert text-white",
  high: "bg-risk text-white",
  medium: "bg-caution text-white",
  low: "bg-accent-blue text-white",
  advisory: "bg-muted text-white",
};

const SEVERITY_MARKER_RING: Record<Finding["severity"], string> = {
  critical: "ring-alert/50",
  high: "ring-risk/50",
  medium: "ring-caution/55",
  low: "ring-accent-blue/50",
  advisory: "ring-muted/55",
};

export function EvidenceViewer({
  finding,
  submissionId,
  files,
  /**
   * Full submission findings list — used to:
   *   - count "X issues on this file" per tab
   *   - render numbered overlay markers down the right edge of the
   *     currently visible page
   *   - sync hover state with the left-column issue list
   */
  findings = [],
  /** activeId / hoverId / onHover / onSelect plumb the cross-column
      hover-sync that makes the colour-matched overlays interactive. */
  activeId = null,
  hoverId = null,
  onHover,
  onSelect,
  numbers,
}: {
  finding: Finding | null;
  submissionId: string;
  files: SubmissionFile[];
  findings?: Finding[];
  activeId?: string | null;
  hoverId?: string | null;
  onHover?: (id: string | null) => void;
  onSelect?: (id: string) => void;
  numbers?: Record<string, number>;
}) {
  // Build one tab per submission file. Tabs are always present —
  // even when no finding is selected — so the reviewer can browse
  // the whole package on demand.
  const tabs = useMemo<ViewerTab[]>(() => {
    // Map { source_id → cited_page } from the active finding's design
    // evidence. Used to mark "cited by this finding" tabs and pre-seed
    // the page on auto-activation.
    const citedMap = new Map<string, number | null>();
    if (finding) {
      for (const ev of finding.evidence) {
        if (
          (ev.evidence_type === "design" ||
            ev.evidence_type === "design_visual") &&
          ev.source_id
        ) {
          // First citation wins for the page seed; later citations of
          // the same file just confirm it's cited.
          if (!citedMap.has(ev.source_id)) {
            citedMap.set(ev.source_id, ev.page_number ?? null);
          }
        }
      }
    }

    // Sort: design files first, then context files. Within a role,
    // alphabetical by filename so the tab strip is stable across
    // findings.
    const ordered = [...files].sort((a, b) => {
      const roleOrder = (r: string) =>
        r === "design" ? 0 : r === "context" ? 1 : 2;
      const ra = roleOrder(a.role);
      const rb = roleOrder(b.role);
      if (ra !== rb) return ra - rb;
      return a.filename.localeCompare(b.filename);
    });

    // Bucket every finding by the file(s) it cites — drives the
    // per-tab "X issues" chip and the numbered-marker overlay.
    const fileToFindings = new Map<string, Finding[]>();
    const fileToDisciplines = new Map<string, Set<string>>();
    for (const f of findings) {
      const seenFiles = new Set<string>();
      for (const ev of f.evidence) {
        if (
          (ev.evidence_type === "design" ||
            ev.evidence_type === "design_visual") &&
          ev.source_id &&
          !seenFiles.has(ev.source_id)
        ) {
          seenFiles.add(ev.source_id);
          if (!fileToFindings.has(ev.source_id)) {
            fileToFindings.set(ev.source_id, []);
          }
          fileToFindings.get(ev.source_id)!.push(f);
          if (!fileToDisciplines.has(ev.source_id)) {
            fileToDisciplines.set(ev.source_id, new Set());
          }
          if (f.discipline) {
            fileToDisciplines.get(ev.source_id)!.add(f.discipline);
          }
        }
      }
    }

    return ordered.map((file) => ({
      file,
      rawUrl: submissionFileUrl(submissionId, file.id),
      citedPage: citedMap.has(file.id) ? citedMap.get(file.id) ?? null : null,
      isCitedByFinding: citedMap.has(file.id),
      fileFindings: fileToFindings.get(file.id) ?? [],
      disciplines: Array.from(fileToDisciplines.get(file.id) ?? []),
    }));
  }, [finding, files, submissionId, findings]);

  // Tab selection model: by default, the active tab is *derived* from
  // the finding's citation (auto-mode). When the reviewer manually
  // clicks a different tab, we remember that override in `manualTabId`
  // and use it instead. The override is cleared whenever the finding
  // changes — so navigating findings always shows the cited file
  // again, but browsing within a finding sticks to the user's pick.
  //
  // Why a derived value instead of two useEffects? An earlier version
  // used effects-on-effects (effect 1 set activeIndex; effect 2 set
  // page) and they raced — the FIRST navigation between findings
  // produced stale state because effect 2 fired with the previous
  // active tab while effect 1 was still scheduling the new index.
  // The reviewer had to click twice to see the right page. Computing
  // the active tab synchronously during render eliminates the race.
  const [manualTabId, setManualTabId] = useState<string | null>(null);
  const [page, setPage] = useState<number>(1);
  const [pageCount, setPageCount] = useState<number | null>(null);
  const [imgLoading, setImgLoading] = useState(true);
  const [imgError, setImgError] = useState(false);
  // Zoom level for the design page image — 1.0 = fit-to-width.
  // Reviewers need to read fine print on drawings; we let them scale
  // up to 4× and pan via the parent scroll container. Reset on file/
  // page change so they don't carry a 4× zoom from sheet A-101 onto
  // a wholly different sheet by accident.
  const [zoom, setZoom] = useState(1);
  // Click-and-drag pan inside the scrollable page area when zoomed
  // in — same UX as a PDF viewer or Figma. We track pan state in a
  // ref (writes during a drag don't need to trigger re-renders) and
  // mirror just the on/off into React state so we can swap the
  // grab/grabbing cursor and disable text selection during the drag.
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const panStateRef = useRef<{
    startX: number;
    startY: number;
    scrollX: number;
    scrollY: number;
  } | null>(null);
  const [isPanning, setIsPanning] = useState(false);

  // Clear the manual override the moment the finding changes — the
  // reviewer's expectation is "click a finding → see its cited file".
  const lastFindingIdRef = useRef<string | null>(null);
  if (lastFindingIdRef.current !== (finding?.id ?? null)) {
    lastFindingIdRef.current = finding?.id ?? null;
    if (manualTabId !== null) setManualTabId(null);
  }

  // Compute the active tab synchronously. Priority order:
  //   1. user's manual override (if it still resolves to a real tab)
  //   2. the tab cited by the active finding (if any)
  //   3. the first design tab
  //   4. the first tab overall
  const active = useMemo<ViewerTab | undefined>(() => {
    if (tabs.length === 0) return undefined;
    if (manualTabId) {
      const found = tabs.find((t) => t.file.id === manualTabId);
      if (found) return found;
    }
    const cited = tabs.find((t) => t.isCitedByFinding);
    if (cited) return cited;
    const firstDesign = tabs.find((t) => t.file.role === "design");
    if (firstDesign) return firstDesign;
    return tabs[0];
  }, [tabs, manualTabId]);

  const activeFileId = active?.file.id ?? null;
  const activeCitedPage = active?.citedPage ?? null;

  // When the active *file* changes (different document), reset page
  // state and refetch the page count. We deliberately key only on
  // file.id (not citedPage), because the cited page may flip from
  // null → number → null as the reviewer clicks between findings
  // that all reference the same file at the same page; we don't
  // want a flicker every time.
  useEffect(() => {
    if (!activeFileId) {
      setPageCount(null);
      return;
    }
    setPage(activeCitedPage ?? 1);
    setImgLoading(true);
    setImgError(false);
    setZoom(1); // reset zoom when switching files
    let cancelled = false;
    api
      .submissionFilePageCount(submissionId, activeFileId)
      .then((res) => {
        if (cancelled) return;
        setPageCount(res.page_count || 1);
      })
      .catch(() => {
        if (cancelled) return;
        setPageCount(null);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentionally
    // skip activeCitedPage so a citedPage change without a file change
    // (same file, different finding pointing at same page) doesn't
    // re-fire the loader.
  }, [activeFileId, submissionId]);

  // Separate effect: when the *finding* changes, jump back to the
  // citation page on the active file (if any). This keeps navigation
  // between findings predictable — clicking finding A at page 5 then
  // finding B at page 12 (same file) snaps to the right page.
  useEffect(() => {
    if (activeCitedPage && activeCitedPage !== page) {
      setPage(activeCitedPage);
      setImgLoading(true);
      setImgError(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [finding?.id, activeFileId]);

  // True empty state — only when the submission has zero files (or
  // the derived `active` somehow couldn't resolve, which shouldn't
  // happen but we guard anyway).
  if (tabs.length === 0 || !active) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-12 text-center">
        <span className="grid h-14 w-14 place-items-center rounded-full bg-accent-blue/10 text-accent-blue">
          <Layers size={22} />
        </span>
        <div className="text-[15px] font-semibold text-ink">
          No files in this submission
        </div>
        <p className="max-w-xs text-[13px] leading-6 text-subtle">
          Upload a design package on the Documents tab to see it here
          alongside the findings.
        </p>
      </div>
    );
  }

  const file = active.file;
  const contentType = (file.content_type || "").toLowerCase();
  const isPdf = contentType.includes("pdf");
  const isImage = contentType.startsWith("image/");
  const pageImageUrl = isPdf
    ? submissionFilePageImageUrl(submissionId, file.id, page)
    : null;
  // The src we'll show inside the zoom-aware wrapper. PDF pages are
  // rendered via the API-provided page image; raw image files (PNG /
  // JPG / etc.) are loaded directly. Either way, the zoom wrapper +
  // pan handlers below treat them identically.
  const displayImageSrc = pageImageUrl ?? (isImage ? active.rawUrl : null);
  const canPrev = page > 1;
  const canNext = pageCount == null ? true : page < pageCount;

  // Findings that cite the currently visible page of the active file.
  // Drives the numbered marker rail rendered down the right edge of
  // the page image — each marker is colour-matched to its finding's
  // severity and links back to the issue card on the left.
  const pageMarkers = useMemo(() => {
    if (!active) return [] as Array<{ finding: Finding; number: number }>;
    const out: Array<{ finding: Finding; number: number }> = [];
    for (const f of active.fileFindings) {
      const ev = f.evidence.find(
        (e) =>
          e.source_id === active.file.id &&
          (e.evidence_type === "design" ||
            e.evidence_type === "design_visual"),
      );
      // If the citation pins a specific page, only show the marker on
      // that page. If it doesn't, show the marker on every page (no
      // page info means "this file in general").
      if (ev && (ev.page_number == null || ev.page_number === page)) {
        out.push({
          finding: f,
          number: numbers?.[f.id] ?? 0,
        });
      }
    }
    // Stable order = the same order the left column shows (by number).
    out.sort((a, b) => a.number - b.number);
    return out;
  }, [active, page, numbers]);

  // Find the cited snippet from the active finding (if any) for THIS
  // file — surfaces it as a small "cited from this page" card under
  // the page image so the visual is anchored to the textual claim.
  const citedSnippet = useMemo(() => {
    if (!finding || !active.isCitedByFinding) return null;
    const ev = finding.evidence.find(
      (e) =>
        e.source_id === file.id &&
        (e.evidence_type === "design" || e.evidence_type === "design_visual"),
    );
    return ev?.snippet ? { text: ev.snippet, page: ev.page_number } : null;
  }, [finding, active.isCitedByFinding, file.id]);

  // ── Drag-to-pan handlers ────────────────────────────────────────
  // Only engage when zoomed past 100% (no point panning a fit-to-
  // width view). We rely on the browser's PointerEvent API +
  // setPointerCapture so the drag survives the cursor crossing the
  // container boundary — releasing the mouse anywhere ends the pan
  // cleanly. Clicks on real interactive elements (zoom buttons,
  // tabs, links, the audit-snippet text) are ignored so panning
  // never clobbers a button click.
  const onPanPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (zoom <= 1) return;
    if (e.button !== 0) return; // primary button only
    const target = e.target as HTMLElement;
    if (target.closest("button, a, input, textarea")) return;
    const el = scrollerRef.current;
    if (!el) return;
    el.setPointerCapture(e.pointerId);
    panStateRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      scrollX: el.scrollLeft,
      scrollY: el.scrollTop,
    };
    setIsPanning(true);
  };

  const onPanPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const state = panStateRef.current;
    const el = scrollerRef.current;
    if (!state || !el) return;
    const dx = e.clientX - state.startX;
    const dy = e.clientY - state.startY;
    el.scrollLeft = state.scrollX - dx;
    el.scrollTop = state.scrollY - dy;
  };

  const onPanPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const el = scrollerRef.current;
    if (el && el.hasPointerCapture(e.pointerId)) {
      el.releasePointerCapture(e.pointerId);
    }
    panStateRef.current = null;
    setIsPanning(false);
  };

  // Group tabs by role for the strip header so design + context are
  // visually separated. Reviewers can spot the right document type
  // at a glance.
  const designTabs = tabs.filter((t) => t.file.role === "design");
  const contextTabs = tabs.filter((t) => t.file.role === "context");
  const otherTabs = tabs.filter(
    (t) => t.file.role !== "design" && t.file.role !== "context",
  );

  return (
    <div className="flex h-full flex-col overflow-hidden bg-panel/30">
      {/* File-tabs strip — ALL submission files, grouped by role.
          The cited tab is highlighted with a small AI/Sparkles pill
          so the reviewer instantly sees which file the AI thinks is
          relevant for the active finding. */}
      <div className="thin-scroll flex shrink-0 items-stretch gap-1 overflow-x-auto border-b border-line bg-surface px-2 py-1.5">
        {designTabs.length > 0 ? (
          <FileTabGroup
            label="Design"
            tabs={designTabs}
            activeFileId={file.id}
            onSelect={setManualTabId}
            tone="design"
          />
        ) : null}
        {designTabs.length > 0 && contextTabs.length > 0 ? (
          <span className="my-1 w-px shrink-0 self-stretch bg-line" />
        ) : null}
        {contextTabs.length > 0 ? (
          <FileTabGroup
            label="Context"
            tabs={contextTabs}
            activeFileId={file.id}
            onSelect={setManualTabId}
            tone="context"
          />
        ) : null}
        {otherTabs.length > 0 ? (
          <FileTabGroup
            label="Other"
            tabs={otherTabs}
            activeFileId={file.id}
            onSelect={setManualTabId}
            tone="other"
          />
        ) : null}
      </div>

      {/* Active file header — filename, role pill, page count, and
          an "Open file" escape hatch. Slim by design. */}
      <header className="flex shrink-0 items-center gap-3 border-b border-line bg-surface px-5 py-2.5">
        <span
          className={`grid h-8 w-8 shrink-0 place-items-center rounded-md ${
            file.role === "design"
              ? "bg-accent-blue/10 text-accent-blue"
              : "bg-secondary-soft text-secondary"
          }`}
        >
          {file.role === "design" ? (
            <FileText size={14} />
          ) : (
            <BookOpen size={14} />
          )}
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-[13px] font-semibold text-ink">
            {file.filename}
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-subtle">
            <span
              className={`rounded-full px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
                file.role === "design"
                  ? "bg-accent-blue/10 text-accent-blue"
                  : "bg-secondary-soft text-secondary"
              }`}
            >
              {file.role}
            </span>
            {active.isCitedByFinding ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-secondary px-1.5 py-0.5 text-[10px] font-semibold text-white">
                <Sparkles size={9} />
                cited by this finding
              </span>
            ) : null}
            {pageCount ? (
              <span className="tabular-nums">
                page {page} of {pageCount}
              </span>
            ) : null}
          </div>
        </div>
        <a
          href={active.rawUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[11.5px] font-semibold text-ink transition-colors hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
          title="Open the full file in a new tab"
        >
          <ExternalLink size={11} />
          Open file
        </a>
      </header>

      {/* Page area — internal scroll. Cmd/Ctrl-scroll inside the
          viewer zooms (Figma / PDF muscle memory); plain scroll pans.
          When zoomed past 100% the same container becomes a
          drag-to-pan surface.

          Structure:
            <relative wrapper>          ← layout box
              <scroller>                ← scrolls; holds the page image
                ... zoomable content ...
              </scroller>
              <overlay>                 ← stays pinned to viewport corner
                ZoomControls + MarkerRail
              </overlay>
            </relative wrapper>

          The overlay is OUTSIDE the scroller, so it doesn't move when
          the user pans or zooms — markers and zoom buttons stay in
          the top-right of the visible viewport regardless of scroll
          state. */}
      <div className="relative min-h-0 flex-1">
        <div
          ref={scrollerRef}
          onPointerDown={onPanPointerDown}
          onPointerMove={onPanPointerMove}
          onPointerUp={onPanPointerUp}
          onPointerCancel={onPanPointerUp}
          onWheel={(e) => {
            if (!(e.ctrlKey || e.metaKey)) return;
            e.preventDefault();
            const dir = e.deltaY < 0 ? 1 : -1;
            setZoom((z) => {
              const next = +(z + dir * 0.1).toFixed(2);
              return Math.min(4, Math.max(0.5, next));
            });
          }}
          className={`thin-scroll absolute inset-0 overflow-auto p-6 ${
            zoom > 1
              ? isPanning
                ? "cursor-grabbing select-none"
                : "cursor-grab"
              : ""
          }`}
        >
        {displayImageSrc ? (
          <>
            <div
              className={zoom <= 1 ? "mx-auto" : ""}
              style={{
                // Wrapper width grows with zoom. We set both `width`
                // AND `minWidth` so the percentage isn't clamped by
                // `mx-auto`'s margin-auto algorithm when the wrapper
                // exceeds the parent's content area.
                width: `${Math.max(100, zoom * 100)}%`,
                minWidth: `${Math.max(100, zoom * 100)}%`,
                maxWidth: zoom <= 1 ? "920px" : "none",
              }}
            >
              {/* Inner card. Two critical bits:
                    - `w-full` — the inner card MUST be explicitly
                      sized to its parent wrapper. Without this, the
                      `overflow-hidden` on the card collapses it to
                      the image's intrinsic width (shrink-to-fit),
                      which breaks the zoom: the image stays its
                      natural size regardless of the wrapper's
                      percentage width.
                    - `overflow-hidden` keeps the rounded corners
                      from being defeated by the image bleeding
                      past them. */}
              <div className="w-full overflow-hidden rounded-lg border border-line bg-surface shadow-soft">
                {imgError ? (
                  <PageFallback rawUrl={active.rawUrl} />
                ) : (
                  <>
                    {imgLoading ? <PageSkeleton /> : null}
                    {/* Re-key by URL so swapping pages or files
                        reloads. The image fills the inner card,
                        which fills the wrapper, which scales with
                        zoom — works the same whether the src is a
                        rendered PDF page or a raw PNG/JPG. */}
                    <img
                      key={displayImageSrc}
                      src={displayImageSrc}
                      alt={
                        isPdf
                          ? `${file.filename} — page ${page}`
                          : file.filename
                      }
                      onLoad={() => setImgLoading(false)}
                      onError={() => {
                        setImgLoading(false);
                        setImgError(true);
                      }}
                      style={{
                        display: "block",
                        width: "100%",
                        height: "auto",
                      }}
                      className={`transition-opacity duration-300 ${
                        imgLoading ? "opacity-0" : "opacity-100"
                      }`}
                      draggable={false}
                    />
                  </>
                )}
              </div>
              {/* Cited snippet — only shown when the active tab is
                  the one the finding cites AND the citation has a
                  snippet. */}
              {citedSnippet ? (
                <div className="mt-4 rounded-md border border-secondary/30 bg-secondary-soft/30 px-4 py-3 shadow-soft">
                  <div className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-[0.1em] text-secondary">
                    <Sparkles size={10} />
                    Cited from this page
                  </div>
                  <p className="mt-1 line-clamp-3 text-[12.5px] leading-6 text-ink/85">
                    &ldquo;{citedSnippet.text}&rdquo;
                  </p>
                </div>
              ) : null}
            </div>
          </>
        ) : (
          // Non-image, non-PDF (e.g. .txt, .md, raw HTML) → iframe
          // fallback. Zoom doesn't apply here; the user can click
          // "Open file" in the header to view it full-screen.
          <PageFallback rawUrl={active.rawUrl} />
        )}
        </div>

        {/* Viewport-pinned overlay — sits OUTSIDE the scroller so the
            zoom controls and marker rail stay in the visible top-right
            no matter how the user pans or zooms. `pointer-events-none`
            on the wrapper lets the page underneath stay interactive
            (clicks pass through); each child re-enables pointer
            events for itself. */}
        <div className="pointer-events-none absolute inset-y-0 right-0 z-20 flex flex-col items-end p-2">
          <div className="pointer-events-auto">
            <ZoomControls
              zoom={zoom}
              onZoomIn={() =>
                setZoom((z) => Math.min(4, +(z + 0.25).toFixed(2)))
              }
              onZoomOut={() =>
                setZoom((z) => Math.max(0.5, +(z - 0.25).toFixed(2)))
              }
              onReset={() => setZoom(1)}
            />
          </div>
          {displayImageSrc && pageMarkers.length > 0 ? (
            <div className="pointer-events-auto mt-2 flex max-h-[calc(100%-3rem)] flex-col items-end gap-1.5 overflow-y-auto thin-scroll pr-0.5">
              <PageMarkerRail
                markers={pageMarkers}
                activeId={activeId}
                hoverId={hoverId}
                onHover={onHover}
                onSelect={onSelect}
              />
            </div>
          ) : null}
        </div>
      </div>

      {/* Page nav — bottom bar, only for PDFs. */}
      {isPdf ? (
        <footer className="flex shrink-0 items-center justify-center gap-3 border-t border-line bg-surface px-5 py-2">
          <button
            type="button"
            onClick={() => {
              if (canPrev) {
                setPage((p) => p - 1);
                setImgLoading(true);
                setImgError(false);
              }
            }}
            disabled={!canPrev}
            className="focus-ring inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[11.5px] font-semibold text-ink transition-colors hover:border-secondary hover:bg-secondary-soft hover:text-secondary disabled:cursor-not-allowed disabled:opacity-40"
            aria-label="Previous page"
          >
            <ChevronLeft size={13} />
            Prev
          </button>
          <div className="flex items-center gap-1.5 text-[12px] tabular-nums text-subtle">
            <span>page</span>
            <input
              type="number"
              min={1}
              max={pageCount ?? undefined}
              value={page}
              onChange={(e) => {
                const next = parseInt(e.target.value, 10);
                if (Number.isFinite(next) && next >= 1) {
                  if (pageCount && next > pageCount) return;
                  setPage(next);
                  setImgLoading(true);
                  setImgError(false);
                }
              }}
              className="focus-ring w-14 rounded-md border border-line bg-surface px-2 py-1 text-center font-mono text-[12px] text-ink"
            />
            {pageCount ? <span>of {pageCount}</span> : null}
          </div>
          <button
            type="button"
            onClick={() => {
              if (canNext) {
                setPage((p) => p + 1);
                setImgLoading(true);
                setImgError(false);
              }
            }}
            disabled={!canNext}
            className="focus-ring inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[11.5px] font-semibold text-ink transition-colors hover:border-secondary hover:bg-secondary-soft hover:text-secondary disabled:cursor-not-allowed disabled:opacity-40"
            aria-label="Next page"
          >
            Next
            <ChevronRight size={13} />
          </button>
          {active.citedPage && page !== active.citedPage ? (
            <button
              type="button"
              onClick={() => {
                setPage(active.citedPage as number);
                setImgLoading(true);
                setImgError(false);
              }}
              className="focus-ring ml-2 rounded-md border border-secondary/30 bg-secondary-soft px-2.5 py-1 text-[11px] font-semibold text-secondary hover:border-secondary hover:bg-secondary hover:text-white"
            >
              Back to citation (p.{active.citedPage})
            </button>
          ) : null}
        </footer>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// File-tab group — labelled cluster of file tabs (Design / Context)
// ---------------------------------------------------------------------------

function FileTabGroup({
  label,
  tabs,
  activeFileId,
  onSelect,
  tone,
}: {
  label: string;
  tabs: ViewerTab[];
  activeFileId: string;
  onSelect: (fileId: string) => void;
  tone: "design" | "context" | "other";
}) {
  const labelTone =
    tone === "design"
      ? "text-accent-blue"
      : tone === "context"
        ? "text-secondary"
        : "text-subtle";
  return (
    <div className="flex shrink-0 items-center gap-1">
      <span
        className={`shrink-0 px-1 text-[10px] font-semibold uppercase tracking-[0.12em] ${labelTone}`}
      >
        {label}
      </span>
      {tabs.map((tab) => {
        const isActive = tab.file.id === activeFileId;
        const issueCount = tab.fileFindings.length;
        // Show at most two disciplines as chips; collapse the rest into
        // a "+N" tail. Keeps the tab readable when a sheet has findings
        // from a half-dozen specialists.
        const disciplineChips = tab.disciplines.slice(0, 2);
        const extraDisciplines = Math.max(
          0,
          tab.disciplines.length - disciplineChips.length,
        );
        const primaryDiscipline = disciplineChips[0];
        return (
          <button
            key={tab.file.id}
            type="button"
            onClick={() => onSelect(tab.file.id)}
            className={`focus-ring flex shrink-0 items-center gap-1.5 rounded border px-2 py-1 text-left text-[11.5px] transition-colors ${
              isActive
                ? "border-secondary/40 bg-surface text-ink shadow-soft"
                : "border-transparent text-subtle hover:bg-panel/60 hover:text-ink"
            }`}
            title={
              tab.disciplines.length > 0
                ? `${tab.file.filename} · ${tab.disciplines.join(", ")}`
                : tab.file.filename
            }
          >
            <span className="max-w-[180px] truncate font-medium">
              {tab.file.filename}
            </span>
            {primaryDiscipline ? (
              <span className="rounded-full border border-line bg-panel/60 px-1 py-px text-[9.5px] font-medium uppercase tracking-wide text-subtle">
                {primaryDiscipline}
                {extraDisciplines > 0 ? `+${extraDisciplines}` : ""}
              </span>
            ) : null}
            {issueCount > 0 ? (
              <span
                className={`inline-flex items-center gap-0.5 rounded-full px-1 py-px text-[9.5px] font-semibold ${
                  issueCount > 2
                    ? "bg-risk-soft text-risk"
                    : "bg-caution-soft text-caution"
                }`}
                title={`${issueCount} ${
                  issueCount === 1 ? "issue" : "issues"
                } on this file`}
              >
                <AlertTriangle size={8} strokeWidth={2.5} />
                {issueCount}
              </span>
            ) : null}
            {tab.isCitedByFinding ? (
              <Sparkles
                size={10}
                className="shrink-0 text-secondary"
                aria-label="cited by active finding"
              />
            ) : null}
          </button>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Skeleton + fallback
// ---------------------------------------------------------------------------

function PageSkeleton() {
  // Aspect ratio loosely matches a US-letter portrait page so the layout
  // doesn't jump when the real image arrives. shimmering the lines gives
  // a clear "loading" cue without being noisy.
  return (
    <div className="aspect-[8.5/11] w-full animate-pulse bg-panel" />
  );
}

function PageFallback({ rawUrl }: { rawUrl: string }) {
  // Used for non-PDF files (txt, images) and when image rendering fails.
  // The browser can still render them via the inline content endpoint.
  return (
    <div className="mx-auto max-w-[920px] overflow-hidden rounded-lg border border-line bg-surface shadow-soft">
      <iframe
        src={rawUrl}
        title="File preview"
        className="h-[75vh] w-full border-0 bg-surface"
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Floating zoom controls — visible while reading a PDF page
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// PageMarkerRail — colour-matched numbered overlays beside the active page
// ---------------------------------------------------------------------------
//
// Findings don't carry pixel-precise bboxes (only the KB editor's chunk
// highlights do). What we *do* know is which page each finding cites.
// So the markers live as a sticky vertical rail along the right edge
// of the page-image scroller — one numbered, severity-coloured pill per
// finding that cites the visible page.
//
// Hovering a marker bumps the matching issue card on the left, and
// hovering an issue card bumps the matching marker. Clicking a marker
// selects the finding. Numbers and colours are the same on both sides
// so the reviewer can map issues to the page without reading text.

function PageMarkerRail({
  markers,
  activeId,
  hoverId,
  onHover,
  onSelect,
}: {
  markers: Array<{ finding: Finding; number: number }>;
  activeId: string | null;
  hoverId: string | null;
  onHover?: (id: string | null) => void;
  onSelect?: (id: string) => void;
}) {
  // Layout-only — the absolute-positioned wrapper in the parent
  // takes care of pinning to the viewport corner, so this just
  // arranges the markers in a vertical stack.
  return (
    <div className="flex flex-col items-end gap-1.5">
      {markers.map(({ finding: f, number }) => {
        const isActive = f.id === activeId;
        const isHover = !isActive && hoverId === f.id;
        const tone = SEVERITY_MARKER_BG[f.severity];
        const ring = SEVERITY_MARKER_RING[f.severity];
        return (
          <button
            key={f.id}
            type="button"
            onMouseEnter={() => onHover?.(f.id)}
            onMouseLeave={() => onHover?.(null)}
            onClick={() => onSelect?.(f.id)}
            title={`${f.issue_code} · ${f.title}`}
            className={`pointer-events-auto grid h-5 w-5 place-items-center rounded-full text-[10px] font-semibold tabular-nums shadow-soft transition-all duration-150 ease-soft-out ${tone} ${
              isActive
                ? `scale-110 ring-2 ${ring}`
                : isHover
                  ? `scale-105 ring-2 ${ring}`
                  : "opacity-90 hover:opacity-100"
            }`}
            aria-label={`Finding ${number}: ${f.title}`}
          >
            {number || "·"}
          </button>
        );
      })}
    </div>
  );
}

function ZoomControls({
  zoom,
  onZoomIn,
  onZoomOut,
  onReset,
}: {
  zoom: number;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onReset: () => void;
}) {
  // Layout-only — the absolute-positioned overlay in the parent
  // handles viewport pinning, so this just renders the pill.
  return (
    <div
      className="flex items-center gap-1 rounded-full border border-line bg-surface/95 px-1.5 py-1 shadow-raised backdrop-blur"
      title="Zoom — or hold ⌘/Ctrl and scroll"
    >
      <button
        type="button"
        onClick={onZoomOut}
        disabled={zoom <= 0.5}
        className="focus-ring grid h-7 w-7 place-items-center rounded-full text-ink hover:bg-panel disabled:cursor-not-allowed disabled:text-muted disabled:hover:bg-transparent"
        title="Zoom out"
        aria-label="Zoom out"
      >
        <Minus size={13} />
      </button>
      <button
        type="button"
        onClick={onReset}
        className="focus-ring inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-semibold tabular-nums text-ink hover:bg-panel"
        title="Reset zoom (100%)"
      >
        <Maximize2 size={11} />
        {Math.round(zoom * 100)}%
      </button>
      <button
        type="button"
        onClick={onZoomIn}
        disabled={zoom >= 4}
        className="focus-ring grid h-7 w-7 place-items-center rounded-full text-ink hover:bg-panel disabled:cursor-not-allowed disabled:text-muted disabled:hover:bg-transparent"
        title="Zoom in"
        aria-label="Zoom in"
      >
        <Plus size={13} />
      </button>
    </div>
  );
}
