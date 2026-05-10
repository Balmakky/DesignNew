import type { Finding } from "./types";

/**
 * Compliance scoring — derived client-side from findings.
 *
 * The reviewer page surfaces a single Compliance Score in the header.
 * We start at 100 and subtract a per-finding penalty for every finding
 * that is still *open* or has been *reopened*. Accepting a fix or
 * dismissing the finding (with reason) clears the penalty — the design
 * is now considered compliant on that point.
 *
 * Severity → penalty
 *   critical  −25
 *   high      −10
 *   medium     −5
 *   low        −2
 *   advisory   −1
 *
 * The penalty table is intentionally coarse and deterministic so the
 * score is easy to predict and explain. If a project ends up with
 * enough open criticals to drive the score below zero, we floor at
 * zero — we don't want a negative compliance pill in the UI.
 *
 * Findings flagged by the verifier as *ungrounded* (verifier_passed
 * false with at least one claim attempted) are still penalised because
 * the reviewer hasn't decided yet. They count exactly like an open
 * finding of their declared severity.
 *
 * Note we deliberately do **not** reduce the penalty by the AI's
 * confidence score. Confidence is a tool to help the reviewer triage
 * fast, not a discount on real-world risk.
 */

export type FindingSeverity = Finding["severity"];

export const SEVERITY_PENALTY: Record<FindingSeverity, number> = {
  critical: 25,
  high: 10,
  medium: 5,
  low: 2,
  advisory: 1,
};

/**
 * Decisions that *clear* a finding's penalty:
 *   - accepted   → reviewer agreed; the design will be fixed.
 *   - dismissed  → reviewer rejected the finding; no real risk.
 * Decisions that *keep* the penalty:
 *   - open
 *   - reopened
 *   - needs_more_info  (we don't know yet — keep penalising)
 */
function isOpenForScoring(decision: string | null | undefined): boolean {
  return (
    decision === "open" ||
    decision === "reopened" ||
    decision === "needs_more_info" ||
    decision == null ||
    decision === ""
  );
}

export function severityPenalty(severity: FindingSeverity): number {
  return SEVERITY_PENALTY[severity] ?? 0;
}

/** Sum of all open-finding penalties — useful for the header score. */
export function totalOpenPenalty(findings: Finding[]): number {
  let total = 0;
  for (const f of findings) {
    if (isOpenForScoring(f.decision)) {
      total += severityPenalty(f.severity);
    }
  }
  return total;
}

export function complianceScore(findings: Finding[]): number {
  return Math.max(0, 100 - totalOpenPenalty(findings));
}

/**
 * Bucketed tone for the compliance score badge — used by the header
 * to switch between green (good) / amber (caution) / red (risk)
 * progress-bar fills without leaking severity tokens into the page.
 */
export function complianceTone(
  score: number,
): "good" | "caution" | "risk" {
  if (score >= 85) return "good";
  if (score >= 60) return "caution";
  return "risk";
}
