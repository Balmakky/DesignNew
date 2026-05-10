"use client";

import { useEffect, useState } from "react";
import { ChevronRight, Sparkles } from "lucide-react";
import type { ReviewRun, Submission } from "@/src/lib/types";
import { api } from "@/src/lib/api";

/**
 * Agent activity primitives — the small animated bits that make the
 * platform feel alive while Asif is working.
 *
 * Pieces:
 *   - <AgentPulse />         — solid dot with two staggered halos.
 *   - <AgentThinkingDots />  — three bouncing dots, chat-style.
 *   - <AgentLiveRow />       — full active-review row that polls the
 *                              run, animates progress, and rotates a
 *                              "thinking" sub-line for the current
 *                              stage.
 *
 * Design rules:
 *   - Animations are subtle on purpose. This is a professional review
 *     tool, not a marketing demo. The point is to telegraph "the agent
 *     is working," not to dazzle.
 *   - Every animated element has a stationary fallback so reduced-
 *     motion users still see meaningful state (the dot, the bar, the
 *     stage label).
 *   - Polling stops the moment the run completes or fails. No idle
 *     network chatter.
 */

// ---------------------------------------------------------------------------
// Stage metadata — kept lightweight (mirrors AgentProgressTimeline but
// without the timeline's full STAGES export shape so this file stays
// self-contained).
// ---------------------------------------------------------------------------

const STAGE_LABELS: Record<string, string> = {
  queued: "Queued — waiting for a worker",
  classification: "Classifying the design package",
  applicability: "Working out which codes apply",
  retrieval: "Searching the rulebooks",
  synthesis: "Drafting findings against the design",
  verification: "Verifying every citation",
  completed: "Review complete",
};

const STAGE_THINKING: Record<string, string[]> = {
  classification: [
    "Reading the cover sheets",
    "Identifying drawing roles",
    "Mapping disciplines that need review",
  ],
  applicability: [
    "Reading the PAR snapshot",
    "Resolving occupancy + construction rules",
    "Filtering requirements by sprinkler / hazmat / height",
  ],
  retrieval: [
    "Querying the chunk index",
    "Ranking candidate clauses by relevance",
    "De-duplicating overlapping requirements",
  ],
  synthesis: [
    "Aligning each requirement to a design element",
    "Drafting the gap analysis",
    "Linking back to source pages",
  ],
  verification: [
    "Re-reading every cited clause",
    "Flagging ungrounded claims",
    "Tightening confidence scores",
  ],
};

// Approximate end-of-stage progress so we have something visual even
// when the worker hasn't bumped run.progress yet.
const STAGE_FALLBACK_PCT: Record<string, number> = {
  queued: 2,
  classification: 25,
  applicability: 45,
  retrieval: 70,
  synthesis: 92,
  verification: 100,
};

// ---------------------------------------------------------------------------
// AgentPulse — solid dot with two staggered halos expanding outward.
// ---------------------------------------------------------------------------

export function AgentPulse({
  size = "md",
  tone = "secondary",
}: {
  size?: "sm" | "md" | "lg";
  tone?: "secondary" | "caution" | "good";
}) {
  // Pixel sizing rather than tailwind tokens so the halos and the
  // solid dot share an identical bounding box — that's what makes the
  // ripple read as concentric. Tailwind's class-based sizing collides
  // with the absolute-positioned halos at scale-time.
  const px = size === "sm" ? 6 : size === "lg" ? 12 : 8;
  const colorBg =
    tone === "caution"
      ? "bg-caution"
      : tone === "good"
        ? "bg-good"
        : "bg-secondary";
  return (
    <span
      className="relative inline-block shrink-0"
      style={{ width: px, height: px }}
      aria-hidden
    >
      <span
        className={`absolute inset-0 rounded-full ${colorBg} animate-halo-pulse`}
      />
      <span
        className={`absolute inset-0 rounded-full ${colorBg} animate-halo-pulse`}
        style={{ animationDelay: "0.9s" }}
      />
      <span className={`absolute inset-0 rounded-full ${colorBg}`} />
    </span>
  );
}

// ---------------------------------------------------------------------------
// AgentThinkingDots — three dots bouncing, chat-style.
// ---------------------------------------------------------------------------

export function AgentThinkingDots({
  tone = "secondary",
  className = "",
}: {
  tone?: "secondary" | "muted";
  className?: string;
}) {
  const color = tone === "secondary" ? "bg-secondary" : "bg-muted";
  return (
    <span
      className={`inline-flex h-3 items-end gap-[3px] align-middle ${className}`}
      aria-label="Asif is thinking"
    >
      <span
        className={`h-1 w-1 rounded-full ${color} animate-bounce-dot`}
        style={{ animationDelay: "0ms" }}
      />
      <span
        className={`h-1 w-1 rounded-full ${color} animate-bounce-dot`}
        style={{ animationDelay: "160ms" }}
      />
      <span
        className={`h-1 w-1 rounded-full ${color} animate-bounce-dot`}
        style={{ animationDelay: "320ms" }}
      />
    </span>
  );
}

// ---------------------------------------------------------------------------
// AgentLiveRow — clickable strip with live-polling progress.
// ---------------------------------------------------------------------------

export function AgentLiveRow({
  submission,
  projectName,
  onClick,
}: {
  submission: Submission;
  projectName?: string;
  onClick: () => void;
}) {
  const [run, setRun] = useState<ReviewRun | null>(null);
  const [thinkingIdx, setThinkingIdx] = useState(0);

  const isPreproc = submission.status === "preprocessing";
  const isInReview = submission.status === "in_review";

  // Poll the latest run while the submission is in_review. We don't
  // poll for preprocessing — that status comes from the submission
  // object itself, refreshed by the parent on its own cadence.
  useEffect(() => {
    if (!isInReview) return;
    let cancelled = false;
    let intervalId: number | null = null;

    async function tick() {
      try {
        const runs = await api.submissionReviews(submission.id);
        if (cancelled) return;
        const latest = runs[0] ?? null;
        setRun(latest);
        if (
          latest &&
          (latest.status === "completed" || latest.status === "failed")
        ) {
          if (intervalId !== null) {
            window.clearInterval(intervalId);
            intervalId = null;
          }
        }
      } catch {
        // Transient errors — next tick will retry.
      }
    }

    void tick();
    intervalId = window.setInterval(tick, 3000);

    // Foreground bump — backgrounded tabs throttle setInterval. When
    // the user comes back, do an immediate poll so the bar isn't stale.
    const onVisibility = () => {
      if (document.visibilityState === "visible") void tick();
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      cancelled = true;
      if (intervalId !== null) window.clearInterval(intervalId);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [isInReview, submission.id]);

  // Rotate the thinking sub-line every 2.4s.
  useEffect(() => {
    const id = window.setInterval(
      () => setThinkingIdx((i) => i + 1),
      2400,
    );
    return () => window.clearInterval(id);
  }, []);

  // Stage resolution — strip the colon-namespaced sub-stage so a
  // worker emitting "classification:reading_project_docs" matches
  // the parent "classification" entry.
  const stageRoot = run ? (run.stage ?? "").split(":")[0] : "";
  const stageLabel = isPreproc
    ? "Reading and classifying files"
    : (STAGE_LABELS[stageRoot] ?? "Asif is reviewing the design");
  const thinking = STAGE_THINKING[stageRoot] || null;
  const thinkingLine = thinking
    ? thinking[thinkingIdx % thinking.length]
    : null;

  // Progress — prefer the worker's value, fall back to stage envelope.
  const progress = isPreproc
    ? 4
    : run?.progress ?? STAGE_FALLBACK_PCT[stageRoot] ?? 0;
  const tone =
    isPreproc || stageRoot === "queued" ? "caution" : "secondary";

  const titleNode = projectName ? (
    <>
      {projectName}{" "}
      <span className="font-normal text-subtle">— {submission.label}</span>
    </>
  ) : (
    submission.label
  );

  return (
    <button
      type="button"
      onClick={onClick}
      className="focus-ring group relative flex flex-col gap-2.5 overflow-hidden rounded-md border border-hairline bg-surface px-4 py-3 text-left shadow-soft transition-all duration-200 ease-soft-out hover:-translate-y-0.5 hover:border-secondary/40 hover:shadow-raised"
    >
      <div className="flex items-center gap-3">
        <AgentPulse size="md" tone={tone} />
        <div className="min-w-0 flex-1">
          <div className="truncate text-[13px] font-semibold text-ink">
            {titleNode}
          </div>
          {/* Stage line — keyed off (stage,thinking-idx) so each rotation
              re-runs the fade-in animation. The Sparkles icon cues the
              line as agent-authored; the trailing dots cue ongoing work. */}
          <div
            key={`${stageRoot}:${thinkingIdx}`}
            className="mt-0.5 flex items-center gap-1.5 text-[11.5px] text-subtle animate-fade-in"
          >
            <Sparkles size={11} className="shrink-0 text-secondary" />
            <span className="truncate">
              {thinkingLine || stageLabel}
            </span>
            <AgentThinkingDots />
          </div>
        </div>
        <ChevronRight
          size={14}
          className="shrink-0 text-muted transition-transform group-hover:translate-x-0.5"
        />
      </div>

      {/* Progress bar with a sheen sliding across — gives the bar
          motion even when the percentage is pinned between polls. */}
      <div className="relative h-1 overflow-hidden rounded-full bg-panel">
        <div
          className={`h-full rounded-full transition-[width] duration-500 ease-soft-out ${
            tone === "caution" ? "bg-caution" : "bg-secondary"
          }`}
          style={{ width: `${Math.max(2, Math.min(100, progress))}%` }}
        />
        <span
          aria-hidden
          className="pointer-events-none absolute inset-y-0 left-0 w-1/3 animate-progress-sheen bg-gradient-to-r from-transparent via-white/70 to-transparent"
        />
      </div>
    </button>
  );
}

// ---------------------------------------------------------------------------
// AgentBadge — small inline badge for cards: "Asif is working".
// Use on submission cards in the grid so a card with active work shows
// it without needing the full live-row treatment.
// ---------------------------------------------------------------------------

export function AgentBadge({
  label = "Asif is working",
  tone = "caution",
}: {
  label?: string;
  tone?: "caution" | "secondary";
}) {
  const bg = tone === "caution" ? "bg-caution-soft" : "bg-secondary-soft";
  const fg = tone === "caution" ? "text-caution" : "text-secondary";
  const dot = tone === "caution" ? "caution" : "secondary";
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full ${bg} px-2 py-0.5 text-[10.5px] font-semibold ${fg}`}
    >
      <AgentPulse size="sm" tone={dot} />
      {label}
    </span>
  );
}
