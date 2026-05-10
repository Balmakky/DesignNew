"use client";

import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  FileSearch,
  Layers,
  ListChecks,
  Loader2,
  Search,
  ShieldCheck,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { ReviewRun } from "@/src/lib/types";
import { parseServerTime } from "@/src/lib/time";

/**
 * Agent-style review-progress timeline.
 *
 * Replaces the old single-line "Review in progress · 45%" strip with a
 * vertical timeline that shows ALL stages of the review pipeline at
 * once. The currently-running stage pulses; completed stages collapse
 * to a quiet checkmark with elapsed time; pending stages are dimmed.
 *
 * The goal is to make the wait *feel* like watching an agent think
 * rather than staring at a progress bar — concrete, evolving, and
 * accountable. Stage names + descriptions come from ReviewEngine.run()
 * which emits one of: classification, applicability, retrieval,
 * synthesis, verification, completed.
 *
 * On failure the same component flips to an error layout so there's
 * never a silent stall.
 */

type StageId =
  | "queued"
  | "classification"
  | "applicability"
  | "retrieval"
  | "synthesis"
  | "verification"
  | "completed";

type StageDef = {
  id: StageId;
  label: string;
  description: string;
  thinking: string[];
  icon: LucideIcon;
  approxPct: number; // approximate end-of-stage progress (matches engine)
};

const STAGES: StageDef[] = [
  {
    id: "classification",
    label: "Classifying the design package",
    description:
      "Reading the cover sheets and uploaded files to figure out what kind of project this is.",
    thinking: [
      "Identifying file roles (drawings, narratives, reports)",
      "Extracting project type, jurisdiction, and code edition",
      "Mapping disciplines that need review",
    ],
    icon: Layers,
    approxPct: 25,
  },
  {
    id: "applicability",
    label: "Evaluating applicability",
    description:
      "Working out which code requirements actually apply to your project from the PAR answers.",
    thinking: [
      "Reading the PAR snapshot",
      "Resolving occupancy + construction type rules",
      "Filtering requirements by sprinkler / hazmat / height",
    ],
    icon: ListChecks,
    approxPct: 45,
  },
  {
    id: "retrieval",
    label: "Searching code requirements",
    description:
      "Hybrid lexical + vector search across the selected regulation packs to surface the requirements that bear on this design.",
    thinking: [
      "Querying the chunk index",
      "Ranking candidate requirements by relevance",
      "De-duplicating overlapping clauses",
    ],
    icon: Search,
    approxPct: 70,
  },
  {
    id: "synthesis",
    label: "Drafting findings",
    description:
      "Comparing the design against each retrieved requirement and writing structured findings with citations.",
    thinking: [
      "Aligning each requirement to a design element",
      "Drafting requirement summary + gap analysis",
      "Linking back to the source page and section",
    ],
    icon: FileSearch,
    approxPct: 92,
  },
  {
    id: "verification",
    label: "Verifying citations",
    description:
      "Re-reading every cited clause to make sure the finding is actually grounded in the source — no hallucinations.",
    thinking: [
      "Re-checking each quote against the source chunk",
      "Flagging ungrounded claims",
      "Tightening confidence scores",
    ],
    icon: ShieldCheck,
    approxPct: 100,
  },
];

function stageStatus(
  stage: StageDef,
  current: StageId,
  pct: number,
): "done" | "active" | "pending" {
  const order: StageId[] = STAGES.map((s) => s.id);
  const currentIdx = order.indexOf(current);
  const myIdx = order.indexOf(stage.id);
  if (current === "completed") return "done";
  if (myIdx < currentIdx) return "done";
  if (myIdx === currentIdx) return "active";
  // Fall back to progress comparison so a stale stage label
  // (worker hasn't bumped the field yet) still shows something
  // sensible if progress is already past this stage.
  if (pct >= stage.approxPct) return "done";
  return "pending";
}

function fmtElapsed(ms: number): string {
  if (ms < 1000) return "<1s";
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem > 0 ? `${m}m ${rem}s` : `${m}m`;
}

/**
 * Pick the stage to render given whatever the worker last wrote.
 *
 * Robustness rules — in priority order:
 *   1. If the run is completed, show "completed".
 *   2. If the run is queued (no stage yet), show "queued".
 *   3. Backend may emit a colon-namespaced sub-stage label
 *      (e.g. ``"classification:reading_project_docs"``) — strip
 *      everything after the first colon and match the parent.
 *   4. Trust ``run.stage`` if it matches a known stage.
 *   5. Otherwise infer the stage from progress %, so an unknown or
 *      stale stage label (e.g. a new worker stage we haven't shipped
 *      to the frontend yet) doesn't leave the user staring at an
 *      eternally-pinned "Classifying…".
 */
function deriveCurrentStage(run: ReviewRun, pct: number): StageId {
  if (run.status === "completed") return "completed";
  if (run.status === "queued") return "queued";
  const stageRoot = (run.stage ?? "").split(":")[0];
  const matched = STAGES.find((s) => s.id === stageRoot);
  if (matched) return matched.id;
  // Infer from progress %. Walk stages and pick the first whose
  // approxPct envelope hasn't been crossed.
  for (const s of STAGES) {
    if (pct < s.approxPct) return s.id;
  }
  return STAGES[STAGES.length - 1].id;
}

/**
 * Map a sub-stage tail (everything after the first colon in
 * ``run.stage``) to the matching ``thinking`` line from the parent
 * stage. Falls back to ``null`` so the rotator keeps cycling its
 * generic placeholder lines.
 */
const SUBSTAGE_LABELS: Record<string, string> = {
  inventory: "Scanning sheet inventory",
  reading_project_docs: "Reading project narratives end-to-end",
  vision: "Reading project drawings page-by-page",
};

function deriveSubStageLine(run: ReviewRun): string | null {
  const colonIdx = (run.stage ?? "").indexOf(":");
  if (colonIdx < 0) return null;
  const tail = run.stage.slice(colonIdx + 1).trim();
  return SUBSTAGE_LABELS[tail] ?? null;
}

export function AgentProgressTimeline({ run }: { run: ReviewRun }) {
  const [now, setNow] = useState(() => Date.now());
  const [thinkingIdx, setThinkingIdx] = useState(0);
  // Wall-clock at which we last received a fresh ``run`` snapshot from
  // the parent's poll. Drives the "Updated Xs ago" liveness chip so the
  // user can see polling is alive even when the percentage hasn't
  // budged for a stage that takes a while.
  const [lastSyncAt, setLastSyncAt] = useState(() => Date.now());

  // Drive the elapsed counter and the rotating "thinking" sub-line
  // ticker. Both are local UI animation only — the parent already
  // polls the run state.
  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    const rotate = window.setInterval(
      () => setThinkingIdx((i) => i + 1),
      2400,
    );
    return () => {
      window.clearInterval(tick);
      window.clearInterval(rotate);
    };
  }, []);

  // Each time the parent hands us a new run object (poll tick),
  // reset the "Updated Xs ago" counter. Compared by id+updated_at so
  // a re-render with the same snapshot doesn't wrongly reset the
  // freshness chip.
  const syncKey = `${run.id}:${run.updated_at}:${run.progress}:${run.stage}:${run.status}`;
  useEffect(() => {
    setLastSyncAt(Date.now());
  }, [syncKey]);

  const isFailed = run.status === "failed";
  const isQueued = run.status === "queued";
  const isCompleted = run.status === "completed";
  // Robust UTC parsing — see lib/time.ts for the timezone-suffix
  // backstory. Without this, naive timestamps from the API inflate
  // ``elapsed`` by the user's local UTC offset.
  const startedAtDate = parseServerTime(run.created_at);
  // If completed, freeze the elapsed clock at run.updated_at - run.created_at
  // so the badge stops climbing once the work is done.
  const completedAtDate = isCompleted
    ? parseServerTime(run.updated_at)
    : null;
  const endMs = completedAtDate
    ? completedAtDate.getTime()
    : now;
  const elapsed = startedAtDate
    ? Math.max(0, endMs - startedAtDate.getTime())
    : 0;
  const sinceSync = Math.max(0, now - lastSyncAt);

  const pct = Math.min(100, Math.max(0, run.progress || 0));
  const currentStage = useMemo(
    () => deriveCurrentStage(run, pct),
    [run, pct],
  );
  // Pinned sub-stage line — when present, replaces the rotating
  // generic "thinking" line so the user sees what the worker is
  // really doing instead of a generic placeholder.
  const subStageLine = useMemo(() => deriveSubStageLine(run), [run]);
  // Server-supplied summary (e.g. "Reading project doc 3/12: study.pdf")
  // — when the backend writes ``review_run.summary`` during a phase,
  // we render it under the active stage as the most concrete
  // forward-motion signal we've got.
  const liveSummary =
    typeof run.summary === "string" && run.summary.trim().length > 0
      ? run.summary.trim()
      : null;

  if (isFailed) {
    return (
      <div className="overflow-hidden rounded-xl border border-risk/30 bg-risk-soft shadow-soft">
        <div className="flex items-start gap-3 px-5 py-4">
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-risk text-white">
            <AlertTriangle size={16} />
          </span>
          <div className="flex-1">
            <div className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-risk">
              Review failed
            </div>
            <div className="mt-1 text-[13.5px] text-ink">
              The agent hit an error while processing this submission.
            </div>
            {run.error_message ? (
              <pre className="mt-2 whitespace-pre-wrap rounded border border-risk/20 bg-surface px-3 py-2 font-mono text-[11.5px] leading-relaxed text-ink/90">
                {run.error_message}
              </pre>
            ) : null}
            <div className="mt-2 text-[11.5px] text-subtle">
              Fix the underlying issue, then launch a new review from the
              Context tab.
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="overflow-hidden rounded-xl border border-secondary/20 bg-surface shadow-soft">
      {/* Header — top-line state + headline progress bar */}
      <div className="flex items-start gap-3 border-b border-line/60 bg-secondary-soft/30 px-5 py-4">
        <span className="relative grid h-10 w-10 shrink-0 place-items-center rounded-full bg-secondary text-white">
          <Loader2 size={16} className="animate-spin" />
          {/* Soft thinking pulse — radiates from the icon to give a
              "the agent is working" cue even when the bar is between
              stage transitions. */}
          <span className="pointer-events-none absolute inset-0 -z-0 animate-ping rounded-full bg-secondary/30" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline justify-between gap-3">
            <div>
              <div className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-secondary">
                {isQueued ? "Queued for a worker" : "Agent reviewing your design"}
              </div>
              <div className="mt-0.5 text-[14px] font-semibold text-ink">
                {isQueued
                  ? "Will start in a moment…"
                  : (STAGES.find((s) => s.id === currentStage)?.label ??
                      "Working…")}
              </div>
            </div>
            <div className="flex items-center gap-2 text-[11.5px] tabular-nums text-subtle">
              <span className="rounded-full bg-panel px-2 py-0.5 font-semibold text-ink">
                {pct}%
              </span>
              <span aria-hidden>·</span>
              <span>{fmtElapsed(elapsed)} elapsed</span>
              {!isQueued && !isFailed && !isCompleted ? (
                <>
                  <span aria-hidden>·</span>
                  <span
                    className="inline-flex items-center gap-1.5"
                    title="The browser polls the server every couple of seconds — this resets each time fresh state arrives."
                  >
                    <span
                      aria-hidden
                      className={`relative inline-block h-1.5 w-1.5 rounded-full ${
                        sinceSync < 4000 ? "bg-good" : "bg-caution"
                      }`}
                    >
                      <span
                        aria-hidden
                        className={`absolute inset-0 rounded-full ${
                          sinceSync < 4000 ? "bg-good/60" : "bg-caution/60"
                        } animate-ping`}
                      />
                    </span>
                    {sinceSync < 1500
                      ? "just now"
                      : `${Math.floor(sinceSync / 1000)}s ago`}
                  </span>
                </>
              ) : null}
            </div>
          </div>
          <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-panel">
            <div
              className="h-full rounded-full bg-secondary transition-[width] duration-500 ease-out"
              style={{ width: `${Math.max(pct, isQueued ? 4 : pct)}%` }}
            />
            {/* A subtle indeterminate shimmer rides on top of the
                bar while the agent is actively working — provides
                forward-motion even when ``pct`` hasn't ticked between
                polls (e.g. parallel synthesis crunching for ~30s on
                a single percentage value). */}
            {!isCompleted && !isFailed ? (
              <div
                aria-hidden
                className="-mt-1.5 h-1.5 w-1/4 rounded-full bg-gradient-to-r from-transparent via-white/55 to-transparent animate-progress-sheen"
              />
            ) : null}
          </div>
        </div>
      </div>

      {/* Vertical stage timeline */}
      <ol className="relative px-5 py-4">
        {STAGES.map((stage, i) => {
          const status = stageStatus(stage, currentStage, pct);
          const Icon = stage.icon;
          const isLast = i === STAGES.length - 1;
          const thinking = stage.thinking[thinkingIdx % stage.thinking.length];
          return (
            <li
              key={stage.id}
              className="relative flex items-start gap-3 pb-4 last:pb-0"
            >
              {/* Connecting line */}
              {!isLast ? (
                <span
                  aria-hidden
                  className={`absolute left-[15px] top-9 h-[calc(100%-1.5rem)] w-px ${
                    status === "done" ? "bg-good/50" : "bg-line"
                  }`}
                />
              ) : null}
              <span
                className={`relative grid h-8 w-8 shrink-0 place-items-center rounded-full transition-colors ${
                  status === "done"
                    ? "bg-good/15 text-good"
                    : status === "active"
                      ? "bg-secondary text-white"
                      : "bg-panel text-muted"
                }`}
              >
                {status === "done" ? (
                  <Check size={14} />
                ) : status === "active" ? (
                  <Icon size={14} />
                ) : (
                  <Icon size={14} />
                )}
                {status === "active" ? (
                  <span
                    aria-hidden
                    className="absolute inset-0 -z-10 animate-ping rounded-full bg-secondary/40"
                  />
                ) : null}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline gap-2">
                  <span
                    className={`text-[13px] font-semibold ${
                      status === "active"
                        ? "text-ink"
                        : status === "done"
                          ? "text-good"
                          : "text-muted"
                    }`}
                  >
                    {stage.label}
                  </span>
                  {status === "done" ? (
                    <span className="text-[10.5px] text-muted">done</span>
                  ) : status === "active" ? (
                    <span className="text-[10.5px] font-semibold uppercase tracking-[0.12em] text-secondary">
                      now
                    </span>
                  ) : null}
                </div>
                {status === "active" ? (
                  <div className="mt-0.5 text-[12px] leading-5 text-subtle">
                    {stage.description}
                  </div>
                ) : null}
                {status === "active" ? (
                  // Prefer the server-supplied live summary (e.g.
                  // "Reading project doc 3/12: study.pdf") over the
                  // generic rotating "thinking" placeholder. Fall back
                  // to the sub-stage label, then to the rotator. The
                  // ``key`` prop forces a re-fade animation each time
                  // the message changes.
                  (() => {
                    const concrete =
                      liveSummary ??
                      (subStageLine ? `${subStageLine}…` : null);
                    const display = concrete ?? `${thinking}…`;
                    return (
                      <div
                        key={display}
                        className="mt-2 flex items-center gap-1.5 rounded-md border border-secondary/20 bg-secondary-soft/40 px-2.5 py-1.5 text-[11.5px] text-secondary animate-fade-in-up"
                      >
                        <Loader2
                          size={11}
                          className="shrink-0 animate-spin"
                        />
                        <span className="truncate">{display}</span>
                      </div>
                    );
                  })()
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>

      {/* Footer — friendly reminder you can leave the page */}
      <div className="border-t border-line/60 bg-panel/30 px-5 py-2.5 text-[11.5px] text-muted">
        Findings will stream in here the moment the agent finishes. You can
        leave this page and come back — the worker keeps running.
      </div>
    </div>
  );
}
