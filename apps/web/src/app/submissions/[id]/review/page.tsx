"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Keyboard, ListChecks, Maximize2, Minimize2, Sparkles, X } from "lucide-react";
import { api } from "@/src/lib/api";
import type {
  ApplicabilityRecord,
  Finding,
  FindingDecisionKind,
  Project,
  ReviewRun,
  Submission,
  SubmissionFile,
} from "@/src/lib/types";
import { PageShell, Panel, StatusPill } from "@/src/components/ui";
import { CompletenessPill } from "@/src/components/CompletenessPill";
import { FindingList } from "@/src/components/FindingList";
import { EvidenceViewer } from "@/src/components/EvidenceViewer";
import { ReviewerHeader } from "@/src/components/ReviewerHeader";
import { ReviewerRightColumn } from "@/src/components/ReviewerRightColumn";
import { SubmissionTabs } from "@/src/components/SubmissionTabs";
import { AgentProgressTimeline } from "@/src/components/AgentProgressTimeline";
import { ResizeHandle } from "@/src/components/ReviewLayout";

/**
 * Reviewer workspace — three-column triage surface.
 *
 *   [ Findings ]   [ Design viewer ]   [ Comments / AI Chat ]
 *      ~420px           flex                  ~340px
 *
 * Each column is independently scrolling so the reviewer can move the
 * eye around the workspace without losing position elsewhere. The
 * dividers between columns are drag-handles — width preferences are
 * persisted to localStorage so the chosen layout survives reloads.
 *
 * Design rules (matching the reference image):
 *
 *   - Workspace header above the columns carries identity, the
 *     compliance score, and the two terminal actions (Export +
 *     Proceed to Register).
 *
 *   - Findings list is colour-anchored: each card's left rail picks
 *     up the severity hue. The same hue colours the numbered marker
 *     overlaid on the design page in the centre column, and hovering
 *     either side highlights the other.
 *
 *   - Filtering happens via the existing severity strip; we keep the
 *     keyboard shortcut bindings the previous reviewer page provided
 *     (j/k, A/D/N/R, 1-5, ?) so muscle memory survives.
 *
 *   - Layout presets / density toggles from the previous version are
 *     gone — the redesign commits to one canonical three-column
 *     surface. Resize handles between the columns let reviewers tune
 *     widths if the defaults don't fit their screen.
 */
export default function SubmissionReviewPage({
  params,
}: {
  params: { id: string };
}) {
  const submissionId = params.id;

  const [submission, setSubmission] = useState<Submission | null>(null);
  const [project, setProject] = useState<Project | null>(null);
  const [par, setPar] = useState<ApplicabilityRecord | null>(null);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [submissionFiles, setSubmissionFiles] = useState<SubmissionFile[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [hoverId, setHoverId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [severityFilter, setSeverityFilter] = useState<string>("all");
  const [helpOpen, setHelpOpen] = useState(false);
  // Latest ReviewRun for this submission — drives the live progress
  // timeline and triggers a refetch when a run completes.
  const [activeRun, setActiveRun] = useState<ReviewRun | null>(null);

  // Right column tab + seeded chat prompt — lifted to the page so the
  // FindingDetail "Ask AI" / "Challenge" buttons can flip the right
  // column to the chat tab and pre-load a question.
  const [rightTab, setRightTab] = useState<"comments" | "chat">("comments");
  const [chatSeed, setChatSeed] = useState<string | null>(null);

  // Findings-fullscreen view mode. When true, the Findings column
  // takes the full reviewer area and the Design + Comments columns
  // are hidden — useful for triaging through a long list quickly
  // without context-switching to the design viewer between cards.
  // Transient state — not persisted; the next reload returns to the
  // standard three-column layout.
  const [findingsFullscreen, setFindingsFullscreen] = useState(false);

  // Esc exits fullscreen if it's active. Runs before the shortcut-
  // help-modal Esc handler — both check the state they own, so
  // there's no conflict.
  useEffect(() => {
    if (!findingsFullscreen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setFindingsFullscreen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [findingsFullscreen]);

  const handleAskAi = useCallback(() => {
    setRightTab("chat");
    setChatSeed(null); // no specific seed — let the chip menu drive
  }, []);
  const handleChallenge = useCallback((finding: Finding) => {
    setRightTab("chat");
    // Pre-seed a challenge prompt the reviewer can edit before sending.
    setChatSeed(
      `I want to challenge ${finding.issue_code}. The AI flagged: "${finding.title}". Can you defend or reconsider this finding?`,
    );
  }, []);

  // Three-column width state — persisted across reloads.
  const layout = useReviewerColumnWidths();

  const listScrollerRef = useRef<HTMLDivElement | null>(null);

  const fetchFindings = useCallback(async () => {
    const findingsList = await api.submissionFindings(submissionId);
    setFindings(findingsList);
    setActiveId((prev) =>
      prev && findingsList.some((f) => f.id === prev)
        ? prev
        : findingsList[0]?.id ?? null,
    );
  }, [submissionId]);

  const hydrate = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const sub = await api.submission(submissionId);
      setSubmission(sub);
      const [proj, , runs, fls] = await Promise.all([
        api.project(sub.project_id),
        fetchFindings(),
        api.submissionReviews(submissionId).catch(() => [] as ReviewRun[]),
        api.submissionFiles(submissionId).catch(() => [] as SubmissionFile[]),
      ]);
      setProject(proj);
      setActiveRun(runs[0] ?? null);
      setSubmissionFiles(fls);
      try {
        setPar(await api.getPar(submissionId));
      } catch {
        setPar(null);
      }
    } catch (err) {
      setError((err as Error).message || "Failed to load review workspace");
    } finally {
      setLoading(false);
    }
  }, [submissionId, fetchFindings]);

  useEffect(() => {
    hydrate();
  }, [hydrate]);

  // Poll the latest review run while it's in flight; refetch findings
  // + submission status when the run flips to completed. Same pattern
  // as the previous version — interval keyed off the run's status so
  // the poll teardown stays stable.
  const inFlight =
    activeRun?.status === "queued" || activeRun?.status === "running";
  useEffect(() => {
    if (!inFlight) return;

    let cancelled = false;

    const tick = async () => {
      try {
        const runs = await api.submissionReviews(submissionId);
        if (cancelled) return;
        const latest = runs[0] ?? null;
        setActiveRun(latest);
        if (latest && latest.status === "completed") {
          await Promise.all([
            fetchFindings(),
            api.submission(submissionId).then(setSubmission),
          ]);
        }
      } catch {
        // Swallow transient poll errors — the next tick will retry.
      }
    };

    const id = window.setInterval(tick, 2500);
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        void tick();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      cancelled = true;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [inFlight, submissionId, fetchFindings]);

  // -------------------------------------------------------------------
  // Derived data.
  // -------------------------------------------------------------------
  const visible = useMemo(() => {
    if (severityFilter === "all") return findings;
    return findings.filter((f) => f.severity === severityFilter);
  }, [findings, severityFilter]);

  const active = useMemo(
    () => visible.find((f) => f.id === activeId) ?? null,
    [visible, activeId],
  );

  // Numbered map across the visible list — the same number is rendered
  // on the issue card and on the colour-matched marker overlay over
  // the design page in the centre column.
  const findingNumbers = useMemo(() => {
    const map: Record<string, number> = {};
    visible.forEach((f, i) => {
      map[f.id] = i + 1;
    });
    return map;
  }, [visible]);

  const severityCounts = useMemo(() => {
    const by: Record<string, number> = {
      critical: 0,
      high: 0,
      medium: 0,
      low: 0,
      advisory: 0,
    };
    for (const f of findings) {
      by[f.severity] = (by[f.severity] ?? 0) + 1;
    }
    return by;
  }, [findings]);

  // -------------------------------------------------------------------
  // Decision persistence.
  // -------------------------------------------------------------------
  const recordDecision = useCallback(
    async (kind: FindingDecisionKind, reason?: string) => {
      if (!active) return;
      setSaving(true);
      try {
        await api.recordFindingDecision(active.id, {
          decision: kind,
          reason,
        });
        setFindings((prev) =>
          prev.map((f) =>
            f.id === active.id
              ? {
                  ...f,
                  decision: kind,
                  decision_reason: reason ?? null,
                  decision_at: new Date().toISOString(),
                }
              : f,
          ),
        );
      } catch (err) {
        setError((err as Error).message || "Failed to save decision");
      } finally {
        setSaving(false);
      }
    },
    [active],
  );

  // -------------------------------------------------------------------
  // Keyboard shortcuts — preserved from the previous version.
  // -------------------------------------------------------------------
  const moveActive = useCallback(
    (delta: number | "first" | "last") => {
      if (visible.length === 0) return;
      const currentIdx = Math.max(
        0,
        visible.findIndex((f) => f.id === activeId),
      );
      let next = currentIdx;
      if (delta === "first") next = 0;
      else if (delta === "last") next = visible.length - 1;
      else
        next = Math.min(
          Math.max(currentIdx + delta, 0),
          visible.length - 1,
        );
      const nextId = visible[next]?.id ?? null;
      setActiveId(nextId);
      if (nextId) {
        const node = document.getElementById(`finding-row-${nextId}`);
        node?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    },
    [visible, activeId],
  );

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      switch (e.key) {
        case "j":
        case "ArrowDown":
          e.preventDefault();
          moveActive(1);
          break;
        case "k":
        case "ArrowUp":
          e.preventDefault();
          moveActive(-1);
          break;
        case "g":
          if (!e.shiftKey) {
            e.preventDefault();
            moveActive("first");
          }
          break;
        case "G":
          e.preventDefault();
          moveActive("last");
          break;
        case "a":
        case "A":
          e.preventDefault();
          void recordDecision("accepted");
          break;
        case "d":
        case "D":
          e.preventDefault();
          void recordDecision("dismissed");
          break;
        case "n":
        case "N":
          e.preventDefault();
          void recordDecision("needs_more_info");
          break;
        case "r":
        case "R":
          e.preventDefault();
          void recordDecision("reopened");
          break;
        case "?":
          e.preventDefault();
          setHelpOpen((v) => !v);
          break;
        case "Escape":
          setHelpOpen((v) => {
            if (v) e.preventDefault();
            return false;
          });
          break;
        case "1":
          setSeverityFilter("critical");
          break;
        case "2":
          setSeverityFilter("high");
          break;
        case "3":
          setSeverityFilter("medium");
          break;
        case "4":
          setSeverityFilter("low");
          break;
        case "5":
          setSeverityFilter("advisory");
          break;
        case "0":
          setSeverityFilter("all");
          break;
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [moveActive, recordDecision]);

  // -------------------------------------------------------------------
  // Render.
  // -------------------------------------------------------------------
  const title = submission
    ? `${project?.name ?? "Project"} · ${submission.label}`
    : "Submission review";

  const severityFilters: ReadonlyArray<{
    value: string;
    label: string;
    key: string;
  }> = [
    { value: "all", label: "All", key: "0" },
    { value: "critical", label: "Critical", key: "1" },
    { value: "high", label: "High", key: "2" },
    { value: "medium", label: "Medium", key: "3" },
    { value: "low", label: "Low", key: "4" },
    { value: "advisory", label: "Advisory", key: "5" },
  ];

  return (
    <PageShell
      title={title}
      eyebrow="Reviewer workspace"
      crumbs={[
        { href: "/", label: "Home" },
        { href: "/projects", label: "Projects" },
        project
          ? { href: `/projects/${project.id}`, label: project.name }
          : { label: "Project" },
        submission
          ? {
              href: `/submissions/${submission.id}`,
              label: submission.label,
            }
          : { label: "Submission" },
        { label: "Review" },
      ]}
      width="full"
      actions={
        <div className="flex items-center gap-2">
          {par ? (
            <Link
              href={`/submissions/${submissionId}/par`}
              title="Edit PAR"
              className="focus-ring"
            >
              <CompletenessPill score={par.completeness_score} />
            </Link>
          ) : null}
          {submission ? <StatusPill value={submission.status} /> : null}
          <button
            type="button"
            onClick={() => setHelpOpen(true)}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-secondary hover:text-secondary"
          >
            <Keyboard size={14} /> Shortcuts
            <kbd className="ml-1 rounded border border-line bg-panel px-1 py-0.5 font-mono text-[10px] text-subtle">
              ?
            </kbd>
          </button>
        </div>
      }
    >
      <SubmissionTabs submissionId={submissionId} className="mb-4" />

      {loading ? (
        <Panel padded className="text-[14px] text-subtle">
          Loading findings…
        </Panel>
      ) : error ? (
        <Panel
          padded
          className="border-risk/30 bg-risk-soft text-[14px] text-risk"
        >
          {error}
        </Panel>
      ) : (
        <div className="flex flex-col gap-2">
          {/* Workspace header — identity, compliance score, terminal CTAs. */}
          <ReviewerHeader
            projectName={project?.name ?? "Project"}
            submissionLabel={submission?.label ?? "Submission"}
            fileCount={submissionFiles.length}
            findings={findings}
            submissionId={submissionId}
          />

          {/* Live run progress — visible while the worker is in flight
              or the last run failed. */}
          {activeRun &&
          (activeRun.status === "queued" ||
            activeRun.status === "running" ||
            activeRun.status === "failed") ? (
            <AgentProgressTimeline run={activeRun} />
          ) : null}

          {/* Severity filter strip — quietly above the columns so the
              workspace below stays free of toolbar chrome. */}
          {findings.length > 0 ? (
            <SeverityFilterStrip
              filters={severityFilters}
              counts={severityCounts}
              total={findings.length}
              activeValue={severityFilter}
              onChange={setSeverityFilter}
            />
          ) : null}

          {findings.length === 0 &&
          (!activeRun ||
            activeRun.status === "completed" ||
            activeRun.status === "failed") ? (
            <ReviewEmptyState
              activeRun={activeRun}
              submissionId={submissionId}
            />
          ) : null}

          {findings.length > 0 ? (
            <div
              className={`flex items-stretch gap-2 ${
                layout.hydrated ? "" : "invisible"
              }`}
              style={{ height: "calc(100vh - 220px)" }}
            >
              {/* Left — findings list. The active card expands inline
                  to host the full detail surface (Description /
                  Rationale / Citations / Suggested Fix + decision
                  bar). Clicking the active card's chevron collapses
                  it back to the compact preview. In fullscreen mode
                  this column takes the full row width — the centre
                  and right columns are hidden. */}
              <section
                className="flex h-full min-w-0 flex-col overflow-hidden rounded-lg border border-line bg-surface shadow-soft"
                style={
                  findingsFullscreen
                    ? { flex: "1 1 0%" }
                    : { width: layout.leftPx, flex: "0 0 auto" }
                }
              >
                <FindingsColumnHeader
                  visibleCount={visible.length}
                  totalCount={findings.length}
                  fullscreen={findingsFullscreen}
                  onToggleFullscreen={() =>
                    setFindingsFullscreen((v) => !v)
                  }
                />
                <div
                  ref={listScrollerRef}
                  className="thin-scroll h-full overflow-y-auto px-1.5 py-1.5"
                >
                  <FindingList
                    findings={visible}
                    activeId={activeId}
                    hoverId={hoverId}
                    onSelect={setActiveId}
                    onCollapse={() => setActiveId(null)}
                    onHover={setHoverId}
                    numbers={findingNumbers}
                    onDecision={recordDecision}
                    saving={saving}
                    submissionId={submissionId}
                    onAskAi={handleAskAi}
                    onChallenge={handleChallenge}
                  />
                </div>
              </section>

              {/* Resize handle + centre + right column are hidden in
                  fullscreen mode. The DOM structure is preserved (no
                  remount) so column widths and scroll positions survive
                  the toggle. */}
              {!findingsFullscreen ? (
                <>
                  <ResizeHandle
                    ariaLabel="Resize findings list"
                    onResize={(d) => layout.bumpLeftPx(d)}
                  />

                  {/* Centre — design viewer with colour-matched marker
                      overlay column down the right edge of the page. */}
                  <section className="flex h-full min-w-0 flex-1 flex-col overflow-hidden rounded-lg border border-line bg-surface shadow-soft">
                    <EvidenceViewer
                      finding={active}
                      submissionId={submissionId}
                      files={submissionFiles}
                      findings={findings}
                      activeId={activeId}
                      hoverId={hoverId}
                      onHover={setHoverId}
                      onSelect={setActiveId}
                      numbers={findingNumbers}
                    />
                  </section>

                  <ResizeHandle
                    ariaLabel="Resize comments pane"
                    onResize={(d) => layout.bumpRightPx(-d)}
                  />

                  {/* Right — Comments stub + AI Chat dock. Tab + seed
                      prompt are lifted into page state so the
                      FindingDetail buttons (Ask AI / Challenge) can
                      drive them. */}
                  <section
                    className="flex h-full min-w-0 flex-col overflow-hidden rounded-lg border border-line bg-surface shadow-soft"
                    style={{ width: layout.rightPx, flex: "0 0 auto" }}
                  >
                    <ReviewerRightColumn
                      finding={active}
                      totalFindings={findings.length}
                      tab={rightTab}
                      onTabChange={setRightTab}
                      seedPrompt={chatSeed}
                      onSeedConsumed={() => setChatSeed(null)}
                    />
                  </section>
                </>
              ) : null}
            </div>
          ) : null}
        </div>
      )}

      {helpOpen ? <ShortcutHelp onClose={() => setHelpOpen(false)} /> : null}
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Three-column width state — minimal hook with localStorage persistence
// ---------------------------------------------------------------------------

const STORAGE_KEY = "wh.reviewer.cols.v2";
const DEFAULT_LEFT = 420;
const DEFAULT_RIGHT = 340;
const MIN_LEFT = 280;
const MAX_LEFT = 720;
const MIN_RIGHT = 280;
const MAX_RIGHT = 560;

function useReviewerColumnWidths() {
  const [hydrated, setHydrated] = useState(false);
  const [leftPx, setLeftPxState] = useState(DEFAULT_LEFT);
  const [rightPx, setRightPxState] = useState(DEFAULT_RIGHT);

  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as { l?: number; r?: number };
        if (typeof parsed.l === "number") {
          setLeftPxState(
            Math.min(MAX_LEFT, Math.max(MIN_LEFT, parsed.l)),
          );
        }
        if (typeof parsed.r === "number") {
          setRightPxState(
            Math.min(MAX_RIGHT, Math.max(MIN_RIGHT, parsed.r)),
          );
        }
      }
    } catch {
      // ignore — fall back to defaults
    }
    setHydrated(true);
  }, []);

  // Persist on change; only after hydration so we don't write defaults
  // back over a saved value during the first render.
  useEffect(() => {
    if (!hydrated) return;
    try {
      window.localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ l: leftPx, r: rightPx }),
      );
    } catch {
      // ignore
    }
  }, [hydrated, leftPx, rightPx]);

  const setLeftPx = (px: number) => {
    setLeftPxState(Math.min(MAX_LEFT, Math.max(MIN_LEFT, px)));
  };
  const setRightPx = (px: number) => {
    setRightPxState(Math.min(MAX_RIGHT, Math.max(MIN_RIGHT, px)));
  };
  // Functional bump variants — required by the resize handles. Each
  // pointermove tick fires onResize(delta) with a small per-frame
  // delta. If we computed `currentPx + delta` from the closure-
  // captured value, every tick would compute against the same stale
  // render-time value and only the first delta would apply. Using the
  // setter's functional form ensures we always read the latest state.
  const bumpLeftPx = (delta: number) => {
    setLeftPxState((curr) =>
      Math.min(MAX_LEFT, Math.max(MIN_LEFT, curr + delta)),
    );
  };
  const bumpRightPx = (delta: number) => {
    setRightPxState((curr) =>
      Math.min(MAX_RIGHT, Math.max(MIN_RIGHT, curr + delta)),
    );
  };

  return {
    hydrated,
    leftPx,
    rightPx,
    setLeftPx,
    setRightPx,
    bumpLeftPx,
    bumpRightPx,
  };
}

// ---------------------------------------------------------------------------
// Severity filter strip — calm row above the columns
// ---------------------------------------------------------------------------

const SEVERITY_DOT: Record<string, string> = {
  all: "",
  critical: "bg-alert",
  high: "bg-risk",
  medium: "bg-caution",
  low: "bg-accent-blue",
  advisory: "bg-muted",
};

function SeverityFilterStrip({
  filters,
  counts,
  total,
  activeValue,
  onChange,
}: {
  filters: ReadonlyArray<{ value: string; label: string; key: string }>;
  counts: Record<string, number>;
  total: number;
  activeValue: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1.5">
      <span className="text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
        Severity
      </span>
      <div className="flex flex-wrap items-center gap-1">
        {filters.map(({ value, label, key }) => {
          const isActive = activeValue === value;
          const count = value === "all" ? total : counts[value] ?? 0;
          const dotTone = SEVERITY_DOT[value];
          return (
            <button
              key={value}
              type="button"
              onClick={() => onChange(value)}
              className={`focus-ring inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-medium transition-colors ${
                isActive
                  ? "border-ink bg-ink text-white"
                  : "border-line bg-surface text-subtle hover:border-ink/40 hover:text-ink"
              }`}
              title={`${label} · press ${key}`}
            >
              {dotTone ? (
                <span className={`h-1 w-1 rounded-full ${dotTone}`} />
              ) : null}
              <span>{label}</span>
              <span
                className={`tabular-nums ${
                  isActive ? "text-white/75" : "text-muted"
                }`}
              >
                {count}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Empty state — shown when there are no findings and no in-flight run
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Findings column header — title, count, fullscreen toggle
// ---------------------------------------------------------------------------

function FindingsColumnHeader({
  visibleCount,
  totalCount,
  fullscreen,
  onToggleFullscreen,
}: {
  visibleCount: number;
  totalCount: number;
  fullscreen: boolean;
  onToggleFullscreen: () => void;
}) {
  // The Esc-to-exit hint only renders in fullscreen mode so it doesn't
  // clutter the standard view. Same for the icon flip — Maximize2 in
  // 3-column mode (action: expand), Minimize2 in fullscreen (action:
  // restore).
  return (
    <div className="flex shrink-0 items-center justify-between gap-2 border-b border-line bg-panel/30 px-2.5 py-1.5">
      <div className="flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-[0.12em] text-subtle">
        <ListChecks size={11} className="text-secondary" />
        <span>Findings</span>
        <span className="font-mono normal-case tracking-normal text-muted">
          {visibleCount === totalCount
            ? `${totalCount}`
            : `${visibleCount} / ${totalCount}`}
        </span>
      </div>
      <div className="flex items-center gap-1.5">
        {fullscreen ? (
          <span className="hidden md:inline-flex items-center gap-1 text-[10px] uppercase tracking-[0.1em] text-muted">
            <kbd className="rounded border border-line bg-surface px-1 py-px font-mono text-[10px] text-subtle">
              Esc
            </kbd>
            to exit
          </span>
        ) : null}
        <button
          type="button"
          onClick={onToggleFullscreen}
          aria-pressed={fullscreen}
          aria-label={
            fullscreen ? "Exit fullscreen findings" : "Expand findings to fullscreen"
          }
          title={
            fullscreen
              ? "Exit fullscreen — restore the three-column layout"
              : "Expand findings to fill the workspace"
          }
          className="focus-ring inline-flex items-center gap-1 rounded-md border border-line bg-surface px-1.5 py-1 text-[10.5px] font-semibold text-subtle transition-colors hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
        >
          {fullscreen ? <Minimize2 size={11} /> : <Maximize2 size={11} />}
          <span className="hidden sm:inline">
            {fullscreen ? "Restore" : "Expand"}
          </span>
        </button>
      </div>
    </div>
  );
}

function ReviewEmptyState({
  activeRun,
  submissionId,
}: {
  activeRun: ReviewRun | null;
  submissionId: string;
}) {
  const finishedNoFindings =
    activeRun && activeRun.status === "completed";
  const failed = activeRun && activeRun.status === "failed";
  const neverRun = !activeRun;

  return (
    <div className="rounded-xl border border-hairline bg-surface p-10 text-center shadow-soft animate-fade-in-up">
      <div className="mx-auto grid h-14 w-14 place-items-center rounded-full bg-secondary-soft text-secondary">
        <Sparkles size={22} />
      </div>
      <h2 className="mt-4 text-[16px] font-semibold text-ink">
        {finishedNoFindings
          ? "Review finished with no findings"
          : failed
            ? "Review couldn't finish"
            : "No review yet"}
      </h2>
      <p className="mx-auto mt-2 max-w-md text-[13px] leading-6 text-subtle">
        {finishedNoFindings ? (
          <>
            The agent completed but didn&rsquo;t produce any findings. That
            usually means the design met every requirement in the
            regulations you selected — or those regulations don&rsquo;t
            apply to this project type. Try the <strong>Context</strong>{" "}
            tab to verify your applicability fields, or relaunch with a
            different set of regulation packs.
          </>
        ) : failed ? (
          <>
            The worker hit an error mid-review. Check the run history
            for details, then relaunch from the <strong>Context</strong>{" "}
            tab.
          </>
        ) : (
          <>
            Launch a review to compare this submission against the codes
            you select. The agent reads your design + uploaded context,
            retrieves the relevant clauses, and produces structured
            findings with citations.
          </>
        )}
      </p>
      <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
        <Link
          href={`/submissions/${submissionId}/context`}
          className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90"
        >
          {neverRun ? "Set up & launch review" : "Open Context tab"}
        </Link>
        <Link
          href={`/submissions/${submissionId}/documents`}
          className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-4 py-2 text-[13px] font-semibold text-ink hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
        >
          Manage documents
        </Link>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Keyboard shortcut help modal — preserved from the previous version
// ---------------------------------------------------------------------------

function ShortcutHelp({ onClose }: { onClose: () => void }) {
  const groups: Array<{
    heading: string;
    rows: Array<[string, string]>;
  }> = [
    {
      heading: "Navigate",
      rows: [
        ["j", "Next finding"],
        ["k", "Previous finding"],
        ["↓ / ↑", "Next / previous"],
        ["g", "First finding"],
        ["G", "Last finding"],
      ],
    },
    {
      heading: "Decide",
      rows: [
        ["A", "Confirm"],
        ["N", "Needs more info"],
        ["D", "Reject"],
        ["R", "Reopen"],
      ],
    },
    {
      heading: "Filter",
      rows: [
        ["1", "Critical only"],
        ["2", "High only"],
        ["3", "Medium only"],
        ["4", "Low only"],
        ["5", "Advisory only"],
        ["0", "Clear filter"],
      ],
    },
    {
      heading: "Other",
      rows: [
        ["?", "Toggle this panel"],
        ["Esc", "Close this panel"],
      ],
    },
  ];
  return (
    <div
      role="dialog"
      aria-modal="true"
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="w-[640px] max-w-[92vw] rounded-xl border border-line bg-surface shadow-raised"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-line px-6 py-4">
          <div className="flex items-center gap-2">
            <Keyboard size={15} className="text-secondary" />
            <h3 className="text-[14px] font-semibold text-ink">
              Keyboard shortcuts
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="focus-ring rounded-md border border-line bg-surface p-1 text-subtle hover:border-ink hover:text-ink"
          >
            <X size={13} />
          </button>
        </div>
        <div className="grid gap-5 p-6 sm:grid-cols-2">
          {groups.map((group) => (
            <div key={group.heading}>
              <div className="mb-2 text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
                {group.heading}
              </div>
              <ul className="flex flex-col gap-1.5">
                {group.rows.map(([key, label]) => (
                  <li
                    key={key}
                    className="flex items-center justify-between gap-3 text-[13px]"
                  >
                    <span className="text-ink">{label}</span>
                    <kbd className="rounded border border-line bg-panel px-1.5 py-0.5 font-mono text-[11px] text-ink">
                      {key}
                    </kbd>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
