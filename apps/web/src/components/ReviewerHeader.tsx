"use client";

import Link from "next/link";
import { ArrowRight, Download, FileText } from "lucide-react";
import {
  complianceScore,
  complianceTone,
  totalOpenPenalty,
} from "@/src/lib/compliance";
import type { Finding } from "@/src/lib/types";

/**
 * Workspace header — single tight row.
 *
 *   [Project · Submission   N files · M findings]   [Score / 100  ▓▓▓░ ]   [Export]  [Proceed]
 *
 * The header is the only "chrome" between the SubmissionTabs and the
 * three working columns, so it stays small (~40px) and dense. The
 * compliance score is the visual anchor: a tone-coded number, an
 * inline mini-bar, and a one-line explainer ("−12 from open" / "all
 * clear") so the reviewer reads health in a glance.
 */

export function ReviewerHeader({
  projectName,
  submissionLabel,
  fileCount,
  findings,
  submissionId,
}: {
  projectName: string;
  submissionLabel: string;
  fileCount: number;
  findings: Finding[];
  submissionId: string;
}) {
  const score = complianceScore(findings);
  const tone = complianceTone(score);
  const penalty = totalOpenPenalty(findings);
  const noFindings = findings.length === 0;

  return (
    <header className="flex flex-wrap items-center gap-3 rounded-md border border-line bg-surface px-3 py-2">
      {/* Identity — title + counts in a single line. */}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <h1 className="truncate text-[13px] font-semibold leading-tight text-ink">
            {projectName}
            <span className="text-muted"> · </span>
            <span className="font-medium text-ink/80">{submissionLabel}</span>
          </h1>
          <span className="inline-flex items-center gap-1 text-[11px] text-subtle">
            <FileText size={10} className="text-muted" aria-hidden />
            <span className="tabular-nums">
              {fileCount} {fileCount === 1 ? "file" : "files"}
            </span>
            <span className="text-hairline">·</span>
            <span className="tabular-nums">
              {findings.length}{" "}
              {findings.length === 1 ? "finding" : "findings"}
            </span>
          </span>
        </div>
      </div>

      <ComplianceInline
        score={score}
        tone={tone}
        penalty={penalty}
        noFindings={noFindings}
      />

      <div className="flex shrink-0 items-center gap-1.5">
        <Link
          href={`/submissions/${submissionId}/report`}
          className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
        >
          <Download size={11} />
          Export
        </Link>
        <Link
          href={`/submissions/${submissionId}/register`}
          className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[12px] font-semibold text-white shadow-soft transition-colors hover:bg-secondary/90"
        >
          Proceed to Register
          <ArrowRight size={11} />
        </Link>
      </div>
    </header>
  );
}

// ---------------------------------------------------------------------------
// Inline compliance score — tight number + mini-bar + one-line explainer
// ---------------------------------------------------------------------------

const TONE_FILL: Record<ReturnType<typeof complianceTone>, string> = {
  good: "bg-good",
  caution: "bg-caution",
  risk: "bg-risk",
};
const TONE_TEXT: Record<ReturnType<typeof complianceTone>, string> = {
  good: "text-good",
  caution: "text-caution",
  risk: "text-risk",
};
const TONE_TRACK: Record<ReturnType<typeof complianceTone>, string> = {
  good: "bg-good/15",
  caution: "bg-caution/15",
  risk: "bg-risk/15",
};

function ComplianceInline({
  score,
  tone,
  penalty,
  noFindings,
}: {
  score: number;
  tone: ReturnType<typeof complianceTone>;
  penalty: number;
  noFindings: boolean;
}) {
  if (noFindings) {
    return (
      <div className="flex items-center gap-2 text-[11px] text-muted">
        <span className="text-[10px] uppercase tracking-[0.1em] text-subtle">
          Compliance
        </span>
        <span className="tabular-nums">— / 100</span>
        <span className="text-muted">awaiting review</span>
      </div>
    );
  }
  return (
    <div className="flex items-center gap-2">
      <span className="text-[10px] uppercase tracking-[0.1em] text-subtle">
        Compliance
      </span>
      <span className={`tabular-nums text-[14px] font-semibold ${TONE_TEXT[tone]}`}>
        {score}
        <span className="ml-0.5 text-[10.5px] text-subtle">/100</span>
      </span>
      <div
        className={`relative h-1 w-24 overflow-hidden rounded-full ${TONE_TRACK[tone]}`}
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={score}
        aria-label={`Compliance score ${score} of 100`}
      >
        <div
          className={`h-full rounded-full transition-[width] duration-300 ease-soft-out ${TONE_FILL[tone]}`}
          style={{ width: `${score}%` }}
        />
      </div>
      <span className="text-[10.5px] tabular-nums text-subtle">
        {penalty > 0 ? `−${penalty} pts open` : "all clear"}
      </span>
    </div>
  );
}
