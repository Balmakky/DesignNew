"use client";

import { ChevronRight } from "lucide-react";
import type { Finding, FindingDecisionKind } from "@/src/lib/types";
import { FindingDetail } from "./FindingDetail";

/**
 * Left-column triage list — collapsed-by-default rows, expand-to-detail.
 *
 * The reviewer scans a tight, scannable column of findings. Each row
 * is roughly the height of a single line of text plus padding (~34px)
 * — severity bar on the left, issue code, title, status indicator,
 * confidence — and clicking expands the row inline to host the full
 * detail surface (Description / Rationale / Citations / Suggested
 * Fix + decision bar). One expanded row at a time keeps the column
 * usable without paging or scrolling sideways.
 *
 * Density rules:
 *   - 13px title, 11px metadata, 6px row gap.
 *   - Severity = a 3px coloured strip on the left edge (no chunky
 *     icon tiles in the collapsed state).
 *   - Status renders as a small coloured dot, not a pill, so it
 *     doesn't fight the title for attention.
 *   - The same severity hue is reused on the marker overlay over the
 *     design page in the centre column; hovering either side
 *     highlights the other.
 */

export type SeverityKey = Finding["severity"];

const SEVERITY_BAR: Record<SeverityKey, string> = {
  critical: "bg-alert",
  high: "bg-risk",
  medium: "bg-caution",
  low: "bg-accent-blue",
  advisory: "bg-muted",
};

const SEVERITY_RING: Record<SeverityKey, string> = {
  critical: "ring-alert/35",
  high: "ring-risk/35",
  medium: "ring-caution/40",
  low: "ring-accent-blue/35",
  advisory: "ring-muted/45",
};

const DECISION_DOT: Record<string, string> = {
  accepted: "bg-good",
  dismissed: "bg-muted",
  needs_more_info: "bg-caution",
  reopened: "bg-accent-blue",
  ungrounded: "bg-risk",
  open: "bg-transparent border border-line",
};

const DECISION_LABEL: Record<string, string> = {
  accepted: "Confirmed",
  dismissed: "Dismissed",
  needs_more_info: "Needs info",
  reopened: "Reopened",
  ungrounded: "Ungrounded",
  open: "Open",
};

export function FindingList({
  findings,
  activeId,
  hoverId,
  onSelect,
  onCollapse,
  onHover,
  numbers,
  onDecision,
  saving,
  submissionId,
  onAskAi,
  onChallenge,
}: {
  findings: Finding[];
  activeId: string | null;
  hoverId?: string | null;
  onSelect: (id: string) => void;
  /** Called when the user collapses the active row (chevron click). */
  onCollapse?: () => void;
  onHover?: (id: string | null) => void;
  numbers?: Record<string, number>;
  onDecision: (
    kind: FindingDecisionKind,
    reason?: string,
  ) => Promise<void> | void;
  saving: boolean;
  submissionId: string;
  /** Page-level handler that flips the right column to AI Chat. */
  onAskAi?: (finding: Finding) => void;
  /** Page-level handler that flips to AI Chat with a challenge seed. */
  onChallenge?: (finding: Finding) => void;
}) {
  if (findings.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-line bg-surface px-4 py-6 text-center text-[12px] text-subtle">
        <div className="font-semibold text-ink">No findings match</div>
        <p className="mt-1 text-[11.5px]">
          Clear with{" "}
          <kbd className="rounded border border-line bg-panel px-1 font-mono text-[10px]">
            0
          </kbd>{" "}
          to see everything.
        </p>
      </div>
    );
  }

  return (
    <ul
      role="listbox"
      aria-label="Findings"
      className="flex flex-col gap-1"
    >
      {findings.map((f) => {
        const isActive = f.id === activeId;
        if (isActive) {
          return (
            <li
              key={f.id}
              id={`finding-row-${f.id}`}
              role="option"
              aria-selected
              className={`relative overflow-hidden rounded-md border bg-surface ring-1 ring-offset-0 ${SEVERITY_RING[f.severity]} border-line shadow-soft`}
            >
              <ExpandedRow
                finding={f}
                number={numbers?.[f.id]}
                onCollapse={onCollapse ?? (() => onSelect(f.id))}
                onDecision={onDecision}
                saving={saving}
                submissionId={submissionId}
                onAskAi={onAskAi ? () => onAskAi(f) : undefined}
                onChallenge={
                  onChallenge ? () => onChallenge(f) : undefined
                }
              />
            </li>
          );
        }
        return (
          <CollapsedRow
            key={f.id}
            finding={f}
            number={numbers?.[f.id]}
            isHover={hoverId === f.id}
            onSelect={() => onSelect(f.id)}
            onHover={onHover}
          />
        );
      })}
    </ul>
  );
}

// ---------------------------------------------------------------------------
// Collapsed row — single-line, ~34px tall
// ---------------------------------------------------------------------------

function CollapsedRow({
  finding,
  number,
  isHover,
  onSelect,
  onHover,
}: {
  finding: Finding;
  number?: number;
  isHover: boolean;
  onSelect: () => void;
  onHover?: (id: string | null) => void;
}) {
  const f = finding;
  const decisionDot = DECISION_DOT[f.decision] ?? DECISION_DOT.open;
  const decisionLabel = DECISION_LABEL[f.decision] ?? f.decision;
  const confidencePct = Math.round(f.confidence * 100);
  return (
    <li
      id={`finding-row-${f.id}`}
      role="option"
      aria-selected={false}
      onClick={onSelect}
      onMouseEnter={() => onHover?.(f.id)}
      onMouseLeave={() => onHover?.(null)}
      className={`group relative flex cursor-pointer items-stretch overflow-hidden rounded-md border transition-colors ${
        isHover
          ? "border-line bg-panel/40"
          : "border-transparent hover:border-line hover:bg-panel/30"
      }`}
    >
      <span
        aria-hidden
        className={`w-[3px] shrink-0 ${SEVERITY_BAR[f.severity]}`}
        title={`Severity: ${f.severity}`}
      />
      <div className="flex min-w-0 flex-1 items-start gap-2 px-2.5 py-2">
        {number != null ? (
          <span className="mt-px shrink-0 font-mono text-[10px] tabular-nums text-muted">
            {number}.
          </span>
        ) : null}
        <span
          className="mt-px shrink-0 font-mono text-[10px] uppercase tracking-[0.04em] text-subtle"
          title={f.issue_code}
        >
          {f.issue_code}
        </span>
        {/* Title — up to 2 lines so longer findings stay readable
            without blowing up row height. The expanded card removes
            the clamp entirely; this is preview-mode density. */}
        <span
          className={`min-w-0 flex-1 line-clamp-2 break-words text-[12.5px] font-medium leading-[1.35] ${
            isHover ? "text-ink" : "text-ink/90"
          }`}
          title={f.title}
        >
          {f.title}
        </span>
        <span className="mt-px hidden lg:inline shrink-0 text-[10.5px] tabular-nums text-muted">
          {confidencePct}%
        </span>
        <span
          aria-label={`Decision: ${decisionLabel}`}
          title={decisionLabel}
          className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${decisionDot}`}
        />
        <ChevronRight
          size={11}
          aria-hidden
          className="mt-1 shrink-0 text-muted transition-transform group-hover:translate-x-0.5"
        />
      </div>
    </li>
  );
}

// ---------------------------------------------------------------------------
// Expanded row — header + inline FindingDetail (embedded mode)
// ---------------------------------------------------------------------------

function ExpandedRow({
  finding,
  number,
  onCollapse,
  onDecision,
  saving,
  submissionId,
  onAskAi,
  onChallenge,
}: {
  finding: Finding;
  number?: number;
  onCollapse: () => void;
  onDecision: (
    kind: FindingDecisionKind,
    reason?: string,
  ) => Promise<void> | void;
  saving: boolean;
  submissionId: string;
  onAskAi?: () => void;
  onChallenge?: () => void;
}) {
  const f = finding;
  const decisionDot = DECISION_DOT[f.decision] ?? DECISION_DOT.open;
  const decisionLabel = DECISION_LABEL[f.decision] ?? f.decision;
  const confidencePct = Math.round(f.confidence * 100);
  return (
    <div className="flex items-stretch">
      <span
        aria-hidden
        className={`w-[3px] shrink-0 ${SEVERITY_BAR[f.severity]}`}
      />
      <div className="min-w-0 flex-1">
        {/* Compact header bar — same shape as the collapsed row, plus
            a chevron-down so the expansion affordance is obvious. */}
        <button
          type="button"
          onClick={onCollapse}
          className="focus-ring flex w-full items-start gap-2 px-2.5 py-2.5 text-left"
          aria-label="Collapse finding"
        >
          {number != null ? (
            <span className="mt-0.5 shrink-0 font-mono text-[10px] tabular-nums text-muted">
              {number}.
            </span>
          ) : null}
          <span className="mt-0.5 shrink-0 font-mono text-[10px] uppercase tracking-[0.04em] text-subtle">
            {f.issue_code}
          </span>
          {/* Active card — title wraps fully. The expanded surface is
              where the user is committing to read this finding, so
              clipping the title would defeat the purpose. */}
          <span className="min-w-0 flex-1 break-words text-[13.5px] font-semibold leading-[1.35] text-ink">
            {f.title}
          </span>
          <span className="mt-0.5 hidden lg:inline shrink-0 text-[10.5px] tabular-nums text-muted">
            {confidencePct}%
          </span>
          <span
            aria-label={`Decision: ${decisionLabel}`}
            title={decisionLabel}
            className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${decisionDot}`}
          />
          <ChevronRight
            size={11}
            aria-hidden
            className="mt-1 shrink-0 rotate-90 text-muted"
          />
        </button>
        <div className="border-t border-line/70">
          <FindingDetail
            finding={f}
            onDecision={onDecision}
            saving={saving}
            submissionId={submissionId}
            embedded
            onAskAi={onAskAi}
            onChallenge={onChallenge}
          />
        </div>
      </div>
    </div>
  );
}
