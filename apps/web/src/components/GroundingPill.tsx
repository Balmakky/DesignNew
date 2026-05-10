import type { GroundingReport } from "@/src/lib/types";

/**
 * Visualises a finding's citation-grounding status (Track T3).
 *
 * Three states:
 *   * **grounded** — every falsifiable claim was found in the cited passage.
 *   * **ungrounded** — at least one claim isn't in the cited passage.
 *     Tooltip lists the offenders so the reviewer can see exactly what to
 *     scrutinise.
 *   * **unchecked** — this finding predates T3 (report is empty or missing).
 *     Neutral pill so reviewers know the check didn't run.
 */
export function GroundingPill({
  passed,
  report,
  compact = false,
}: {
  passed: boolean;
  report?: GroundingReport;
  compact?: boolean;
}) {
  const ungrounded = report?.ungrounded ?? [];
  const claimCount = report?.claims?.length ?? 0;
  const unchecked =
    !report || (claimCount === 0 && ungrounded.length === 0 && !passed);

  const pad = compact ? "px-1.5 py-0" : "px-2 py-0.5";
  const dotSize = "h-1.5 w-1.5";

  if (unchecked) {
    return (
      <span
        title="Grounding check didn't run for this finding (pre-T3 review run)."
        className={`inline-flex items-center gap-1.5 rounded-full border border-line bg-panel ${pad} text-[11px] font-medium text-subtle`}
      >
        <span aria-hidden className={`${dotSize} rounded-full bg-muted`} />
        {compact ? "Unchecked" : "Grounding unchecked"}
      </span>
    );
  }

  if (passed) {
    return (
      <span
        title={`All ${claimCount} specific claim${
          claimCount === 1 ? "" : "s"
        } in this finding matched the cited passage.`}
        className={`inline-flex items-center gap-1.5 rounded-full border border-good/30 bg-good-soft ${pad} text-[11px] font-medium text-good`}
      >
        <span aria-hidden className={`${dotSize} rounded-full bg-good`} />
        Grounded
      </span>
    );
  }

  const label = compact
    ? `${ungrounded.length} ungrounded`
    : ungrounded.length === 1
      ? "1 claim not in citation"
      : `${ungrounded.length} claims not in citation`;

  return (
    <span
      title={`Ungrounded: ${ungrounded.join(", ")}`}
      className={`inline-flex items-center gap-1.5 rounded-full border border-risk/30 bg-risk-soft ${pad} text-[11px] font-medium text-risk`}
    >
      <span aria-hidden className={`${dotSize} rounded-full bg-risk`} />
      {label}
    </span>
  );
}
