import type { ReactNode } from "react";

/**
 * PAR completeness score as a color-coded pill.
 *
 * Server returns a [0, 1] weighted score. We bucket it into three tones so
 * reviewers can tell at a glance whether a submission is safe to review.
 */
export function CompletenessPill({
  score,
  label,
  missingFields,
}: {
  score: number;
  label?: ReactNode;
  missingFields?: string[];
}) {
  const pct = Math.round((score ?? 0) * 100);
  const tone =
    score >= 0.85
      ? "border-good/30 bg-good-soft text-good"
      : score >= 0.5
        ? "border-caution/30 bg-caution-soft text-caution"
        : "border-risk/30 bg-risk-soft text-risk";

  const dot =
    score >= 0.85 ? "bg-good" : score >= 0.5 ? "bg-caution" : "bg-risk";

  const tooltip = missingFields?.length
    ? `Missing PAR fields: ${missingFields.join(", ")}`
    : "All PAR fields are populated";

  return (
    <span
      title={tooltip}
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${tone}`}
    >
      <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${dot}`} />
      <span>{label ?? "PAR completeness"}</span>
      <span className="tabular-nums">{pct}%</span>
    </span>
  );
}
