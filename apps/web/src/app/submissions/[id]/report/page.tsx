"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  ArrowLeft,
  Download,
  FileText,
  Loader2,
  Printer,
  ShieldCheck,
} from "lucide-react";
import {
  api,
  submissionFilePageImageUrl,
} from "@/src/lib/api";
import type {
  ApplicabilityRecord,
  Finding,
  Project,
  Submission,
  SubmissionFile,
} from "@/src/lib/types";

/**
 * Compliance Review Report — enterprise-grade summary.
 *
 * One scrollable page that reads like a real engineering report:
 *   §1 Cover sheet (project / submission / reviewer / date)
 *   §2 Executive summary (auto-generated, no LLM call)
 *   §3 Severity & decision metrics
 *   §4 Design submission inventory (with first-page thumbnails)
 *   §5 Project applicability record (PAR)
 *   §6 Critical & high findings (full detail cards)
 *   §7 All findings by discipline (compact table)
 *   §8 Methodology & disclaimer
 *
 * The page is built so that hitting "Print → Save as PDF" produces a
 * crisp deliverable — page break controls, hidden chrome, and a serif
 * body for the report itself. The same URL works as a polished web view.
 *
 * No new backend endpoints — everything is composed from data we
 * already expose for the Review and Register tabs, plus the existing
 * page-image route for design previews.
 */

// ---------------------------------------------------------------------------
// Format / display helpers
// ---------------------------------------------------------------------------

const SEVERITY_RANK: Record<string, number> = {
  critical: 0,
  high: 1,
  medium: 2,
  low: 3,
  advisory: 4,
};

const SEVERITY_LABEL: Record<string, string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
  advisory: "Advisory",
};

// Print-safe colours — every severity carries a printable hue and a
// deeper text shade so the badges read clearly when colour is preserved
// AND when the user prints in greyscale (because of the contrast).
const SEVERITY_PRINT: Record<
  string,
  { bg: string; text: string; border: string }
> = {
  critical: { bg: "#FBE6E9", text: "#8C1F2A", border: "#D13545" },
  high: { bg: "#FBE6E9", text: "#A01F2A", border: "#D13545" },
  medium: { bg: "#FCF1D9", text: "#7A5A06", border: "#B7860B" },
  low: { bg: "#E2E5FB", text: "#2D32A6", border: "#444BE7" },
  advisory: { bg: "#EEF1F2", text: "#5A5E66", border: "#8A8F97" },
};

const DECISION_LABEL: Record<string, string> = {
  open: "Open",
  accepted: "Accepted",
  dismissed: "Dismissed",
  needs_more_info: "Needs more information",
  reopened: "Reopened",
};

const PHASE_LABEL: Record<string, string> = {
  unknown: "Phase not stated",
  schematic: "Schematic Design",
  design_development: "Design Development",
  construction_documents: "Construction Documents",
  permit: "Permit",
  bidding: "Bidding",
  construction_administration: "Construction Administration",
};

const STATUS_LABEL: Record<string, string> = {
  received: "Received",
  preprocessing: "Pre-processing",
  questions_ready: "Awaiting reviewer input",
  in_review: "Under review",
  revisions_requested: "Revisions requested",
  approved: "Approved",
  closed: "Closed",
};

const SPRINKLER_LABEL: Record<string, string> = {
  unknown: "Not stated",
  none: "Unsprinklered",
  partial: "Partially sprinklered",
  full: "Fully sprinklered (NFPA 13)",
};

const MIXED_LABEL: Record<string, string> = {
  unknown: "Not stated",
  single: "Single occupancy",
  non_separated: "Mixed — non-separated",
  separated: "Mixed — separated",
};

function formatBytes(n: number | null | undefined): string {
  if (!n && n !== 0) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, {
    year: "numeric",
    month: "long",
    day: "numeric",
  });
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function ReportPage() {
  const params = useParams<{ id: string }>();
  const submissionId = params.id;

  const [submission, setSubmission] = useState<Submission | null>(null);
  const [project, setProject] = useState<Project | null>(null);
  const [par, setPar] = useState<ApplicabilityRecord | null>(null);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [files, setFiles] = useState<SubmissionFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Generation timestamp baked into the report so reprints always show
  // when the document was produced, not when the data was last refetched.
  const generatedAt = useMemo(() => new Date(), []);

  useEffect(() => {
    if (!submissionId) return;
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError(null);
      try {
        const sub = await api.submission(submissionId);
        if (cancelled) return;
        setSubmission(sub);

        // The rest can fan out in parallel now that we know the project id.
        const [proj, parRec, fl, sf] = await Promise.all([
          api.project(sub.project_id),
          api.getPar(submissionId).catch(() => null),
          api.submissionFindings(submissionId).catch(() => []),
          api.submissionFiles(submissionId).catch(() => []),
        ]);
        if (cancelled) return;
        setProject(proj);
        setPar(parRec);
        setFindings(fl);
        setFiles(sf);
      } catch (err) {
        if (!cancelled) {
          setError(
            err instanceof Error ? err.message : "Failed to load report data",
          );
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [submissionId]);

  // Derived counts — keep all in one memo so re-renders don't reshuffle.
  const stats = useMemo(() => {
    const total = findings.length;
    const bySeverity: Record<string, number> = {
      critical: 0,
      high: 0,
      medium: 0,
      low: 0,
      advisory: 0,
    };
    const byDiscipline: Record<string, Finding[]> = {};
    let accepted = 0;
    let dismissed = 0;
    let open = 0;
    let needsInfo = 0;
    let avgConfidence = 0;
    // Verification vs. Documentation Gap split. Findings tagged
    // verification_mode = "verification" carry an actual verdict
    // (compliant / non_compliant / borderline). Gap-mode findings
    // are the legacy "needs documentation" shape. The split is the
    // headline metric we surface in the executive summary.
    let verifications = 0;
    let compliant = 0;
    let nonCompliant = 0;
    let borderline = 0;
    let documentationGaps = 0;
    findings.forEach((f) => {
      bySeverity[f.severity] = (bySeverity[f.severity] ?? 0) + 1;
      byDiscipline[f.discipline] = byDiscipline[f.discipline] ?? [];
      byDiscipline[f.discipline].push(f);
      if (f.decision === "accepted") accepted++;
      else if (f.decision === "dismissed") dismissed++;
      else if (f.decision === "needs_more_info") needsInfo++;
      else open++;
      avgConfidence += f.confidence ?? 0;
      // Mode + verdict counts. Older findings (pre-split, no
      // verification_mode) fall through to documentationGaps so
      // they render with the same semantics they had before.
      const mode = (f as Finding & { verification_mode?: string })
        .verification_mode || "documentation_gap";
      const verdict = (f as Finding & { verdict?: string | null }).verdict;
      if (mode === "verification") {
        verifications++;
        if (verdict === "compliant") compliant++;
        else if (verdict === "non_compliant") nonCompliant++;
        else borderline++;
      } else {
        documentationGaps++;
      }
    });
    avgConfidence = total ? avgConfidence / total : 0;
    const decided = accepted + dismissed + needsInfo;
    const designFiles = files.filter((f) => f.role === "design");
    const contextFiles = files.filter((f) => f.role === "context");
    const totalDesignPages = designFiles.reduce(
      (acc, f) => acc + (f.page_count ?? 0),
      0,
    );
    return {
      total,
      bySeverity,
      byDiscipline,
      accepted,
      dismissed,
      open,
      needsInfo,
      decided,
      avgConfidence,
      designFiles,
      contextFiles,
      totalDesignPages,
      verifications,
      compliant,
      nonCompliant,
      borderline,
      documentationGaps,
    };
  }, [findings, files]);

  const criticalAndHigh = useMemo(
    () =>
      [...findings]
        .filter((f) => f.severity === "critical" || f.severity === "high")
        .sort((a, b) => {
          const sevDelta =
            (SEVERITY_RANK[a.severity] ?? 99) -
            (SEVERITY_RANK[b.severity] ?? 99);
          if (sevDelta !== 0) return sevDelta;
          return (b.confidence ?? 0) - (a.confidence ?? 0);
        }),
    [findings],
  );

  const allByDiscipline = useMemo<Array<[string, Finding[]]>>(() => {
    const entries = Object.entries(stats.byDiscipline).sort(([a], [b]) =>
      a.localeCompare(b),
    );
    // Sort each discipline's findings by severity then issue code.
    const out: Array<[string, Finding[]]> = entries.map(([disc, list]) => [
      disc,
      [...list].sort((a, b) => {
        const sd =
          (SEVERITY_RANK[a.severity] ?? 99) -
          (SEVERITY_RANK[b.severity] ?? 99);
        if (sd !== 0) return sd;
        return a.issue_code.localeCompare(b.issue_code);
      }),
    ]);
    return out;
  }, [stats.byDiscipline]);

  const reportNumber = useMemo(() => {
    // Stable, human-friendly id derived from the submission id — no
    // backend round-trip needed and the same submission always produces
    // the same document number across reprints.
    if (!submissionId) return "—";
    const tail = submissionId.replaceAll("-", "").slice(-8).toUpperCase();
    const yr = generatedAt.getFullYear();
    return `WH-${yr}-${tail}`;
  }, [submissionId, generatedAt]);

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-panel/60 text-subtle">
        <Loader2 size={18} className="mr-2 animate-spin" />
        Preparing report…
      </div>
    );
  }

  if (error || !submission) {
    return (
      <div className="mx-auto max-w-2xl px-6 py-12">
        <div className="rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error || "Submission not found."}
        </div>
        <Link
          href={`/submissions/${submissionId}`}
          className="mt-4 inline-flex items-center gap-1 text-[13px] text-secondary hover:underline"
        >
          <ArrowLeft size={12} /> Back to submission
        </Link>
      </div>
    );
  }

  return (
    <div className="report-root min-h-screen bg-panel/60">
      {/* ────────────────────────────────────────────────────────────── */}
      {/* Toolbar — hidden when printing */}
      <div className="report-toolbar sticky top-0 z-20 border-b border-line bg-surface/95 px-6 py-3 shadow-soft backdrop-blur">
        <div className="mx-auto flex max-w-[900px] items-center gap-3">
          <Link
            href={`/submissions/${submissionId}/register`}
            className="focus-ring inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12.5px] font-medium text-ink hover:bg-panel"
          >
            <ArrowLeft size={12} />
            Register
          </Link>
          <div className="ml-2 flex flex-col">
            <span className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
              Compliance Review Report
            </span>
            <span className="text-[12.5px] font-medium text-ink">
              {project?.name || "Project"} · {submission.label}
            </span>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <button
              type="button"
              onClick={() => window.print()}
              className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12.5px] font-medium text-ink hover:bg-panel"
            >
              <Printer size={12} />
              Print
            </button>
            <button
              type="button"
              onClick={() => window.print()}
              className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[12.5px] font-semibold text-white shadow-soft hover:bg-secondary/90"
            >
              <Download size={12} />
              Download PDF
            </button>
          </div>
        </div>
      </div>

      {/* ────────────────────────────────────────────────────────────── */}
      {/* Document */}
      <article className="report-doc mx-auto my-6 max-w-[900px] bg-white text-[#0C0C0E] shadow-raised print:my-0 print:shadow-none">
        {/* Cover */}
        <header className="report-cover relative overflow-hidden border-b-4 border-secondary px-12 pb-10 pt-12">
          <div className="absolute inset-x-0 top-0 h-1 bg-gradient-to-r from-secondary via-accent to-secondary" />
          <div className="flex items-start justify-between gap-6">
            <div>
              <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-secondary">
                <span className="grid h-6 w-6 place-items-center rounded-sm bg-secondary text-white">
                  <ShieldCheck size={12} />
                </span>
                WhiteHelmet AI · Compliance Review
              </div>
              <h1 className="mt-5 text-[28px] font-semibold leading-[1.15] tracking-tight text-ink">
                Compliance Review Report
              </h1>
              <p className="mt-1 text-[14px] text-subtle">
                Saudi Building Code — Design Submission Audit
              </p>
            </div>
            <div className="rounded-md border border-line bg-panel/40 px-4 py-3 text-right">
              <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-subtle">
                Document
              </div>
              <div className="mt-1 font-mono text-[13px] font-semibold text-ink">
                {reportNumber}
              </div>
              <div className="mt-3 text-[10px] font-semibold uppercase tracking-[0.14em] text-subtle">
                Issued
              </div>
              <div className="mt-1 text-[12px] text-ink">
                {formatDateTime(generatedAt.toISOString())}
              </div>
            </div>
          </div>

          <div className="mt-10 grid grid-cols-2 gap-x-10 gap-y-5">
            <CoverField label="Project" value={project?.name || "—"} />
            <CoverField
              label="Project number"
              value={project?.project_number || "—"}
            />
            <CoverField
              label="Submission"
              value={submission.label || "—"}
              hint={
                submission.description
                  ? submission.description
                  : undefined
              }
            />
            <CoverField
              label="Phase"
              value={PHASE_LABEL[project?.phase || "unknown"] || "—"}
            />
            <CoverField
              label="Site address"
              value={project?.address || "—"}
              wide
            />
            <CoverField
              label="Owner / Client"
              value={project?.owner_name || "—"}
            />
            <CoverField
              label="Design team"
              value={project?.design_team || "—"}
            />
            <CoverField
              label="Submission status"
              value={STATUS_LABEL[submission.status] || submission.status}
            />
            <CoverField
              label="Received"
              value={formatDate(submission.received_at)}
            />
          </div>

          <div className="mt-10 rounded-md border border-secondary/20 bg-secondary-soft/30 px-5 py-4 text-[12px] leading-5 text-ink/90">
            This report consolidates the AI-assisted compliance review
            performed by WhiteHelmet for the design submission above.
            Every finding is supported by a direct citation back to the
            applicable code clause and the design sheet that triggered
            it. The reviewer&rsquo;s decisions captured at issue time
            are reflected in the &ldquo;Status&rdquo; column.
          </div>
        </header>

        {/* §1 — Executive summary */}
        <section className="report-section px-12 py-10">
          <SectionHead number="1" title="Executive Summary" />
          <ExecutiveSummary
            stats={stats}
            project={project}
            submission={submission}
            par={par}
          />
        </section>

        {/* §2 — Findings at a glance */}
        <section className="report-section border-t border-hairline px-12 py-10">
          <SectionHead number="2" title="Findings at a Glance" />
          <p className="mb-5 text-[12.5px] leading-6 text-ink/85">
            The agent produced{" "}
            <strong className="text-ink">{stats.total}</strong>{" "}
            {stats.total === 1 ? "finding" : "findings"} for this
            submission. The breakdown below reflects severity at the
            time of generation, alongside the reviewer&rsquo;s current
            decision for each item.
          </p>

          <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
            <SeverityTile
              label="Critical"
              count={stats.bySeverity.critical}
              tone="critical"
            />
            <SeverityTile
              label="High"
              count={stats.bySeverity.high}
              tone="high"
            />
            <SeverityTile
              label="Medium"
              count={stats.bySeverity.medium}
              tone="medium"
            />
            <SeverityTile
              label="Low"
              count={stats.bySeverity.low}
              tone="low"
            />
            <SeverityTile
              label="Advisory"
              count={stats.bySeverity.advisory}
              tone="advisory"
            />
          </div>

          <div className="mt-6 grid grid-cols-2 gap-4 md:grid-cols-4">
            <MetricBox
              label="Decided"
              value={`${stats.decided} of ${stats.total}`}
              hint={
                stats.total
                  ? `${Math.round((stats.decided / stats.total) * 100)}% triaged`
                  : undefined
              }
            />
            <MetricBox
              label="Accepted"
              value={String(stats.accepted)}
              hint="Confirmed compliance gaps"
            />
            <MetricBox
              label="Dismissed"
              value={String(stats.dismissed)}
              hint="Not applicable / cleared by reviewer"
            />
            <MetricBox
              label="Avg. confidence"
              value={`${Math.round(stats.avgConfidence * 100)}%`}
              hint="Across all findings"
            />
          </div>
        </section>

        {/* §3 — Design submission inventory */}
        <section className="report-section border-t border-hairline px-12 py-10">
          <SectionHead number="3" title="Design Submission Reviewed" />
          <p className="mb-5 text-[12.5px] leading-6 text-ink/85">
            The following documents formed the design package under
            review. First-page previews are included for the design
            drawings; all pages were ingested and analysed.
          </p>

          {stats.designFiles.length === 0 ? (
            <div className="rounded-md border border-dashed border-line bg-panel/30 px-5 py-6 text-center text-[12px] text-subtle">
              No design files of role &ldquo;design&rdquo; were attached
              to this submission.
            </div>
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              {stats.designFiles.map((f) => (
                <DesignFileCard
                  key={f.id}
                  file={f}
                  submissionId={submissionId}
                />
              ))}
            </div>
          )}

          {stats.contextFiles.length > 0 ? (
            <div className="mt-7">
              <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-[0.12em] text-subtle">
                Supporting Context
              </h3>
              <div className="overflow-hidden rounded-md border border-line">
                <table className="min-w-full text-[12px]">
                  <thead className="bg-panel/50 text-left text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
                    <tr>
                      <th className="px-3 py-2">Filename</th>
                      <th className="px-3 py-2">Type</th>
                      <th className="px-3 py-2 text-right">Size</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line/60">
                    {stats.contextFiles.map((f) => (
                      <tr key={f.id}>
                        <td className="px-3 py-2 text-ink">{f.filename}</td>
                        <td className="px-3 py-2 text-subtle">
                          {f.content_type || "—"}
                        </td>
                        <td className="px-3 py-2 text-right tabular-nums text-subtle">
                          {formatBytes(f.size_bytes)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}
        </section>

        {/* §4 — Project Applicability Record */}
        {par ? (
          <section className="report-section border-t border-hairline px-12 py-10">
            <SectionHead number="4" title="Project Applicability Record (PAR)" />
            <p className="mb-5 text-[12.5px] leading-6 text-ink/85">
              The PAR captures the structural facts that drive which
              code clauses are applicable. Reviews are scoped to the
              clauses these facts make relevant.
            </p>
            <ParTable par={par} />
          </section>
        ) : null}

        {/* §5 — Critical & high findings */}
        {criticalAndHigh.length > 0 ? (
          <section className="report-section border-t border-hairline px-12 py-10">
            <SectionHead
              number={par ? "5" : "4"}
              title="Critical & High-Priority Findings"
            />
            <p className="mb-5 text-[12.5px] leading-6 text-ink/85">
              Findings below were flagged as either{" "}
              <SeverityInline tone="critical">critical</SeverityInline>{" "}
              or <SeverityInline tone="high">high</SeverityInline>. They
              should be addressed before submitting the design package
              to the Authority Having Jurisdiction.
            </p>
            <div className="space-y-4">
              {criticalAndHigh.map((f, i) => (
                <FindingDetailCard key={f.id} finding={f} index={i + 1} />
              ))}
            </div>
          </section>
        ) : (
          <section className="report-section border-t border-hairline px-12 py-10">
            <SectionHead
              number={par ? "5" : "4"}
              title="Critical & High-Priority Findings"
            />
            <div className="rounded-md border border-good/30 bg-good/10 px-4 py-3 text-[12.5px] leading-6 text-ink/85">
              No critical or high-severity findings were produced for
              this submission. Lower-severity items (medium, low,
              advisory) are listed in the next section.
            </div>
          </section>
        )}

        {/* §6 — All findings by discipline */}
        {allByDiscipline.length > 0 ? (
          <section className="report-section border-t border-hairline px-12 py-10">
            <SectionHead
              number={par ? "6" : "5"}
              title="Findings by Discipline"
            />
            <p className="mb-5 text-[12.5px] leading-6 text-ink/85">
              Compact register of every finding, organised by
              discipline and ordered by severity. Use the issue code to
              cross-reference back to the live reviewer workspace.
            </p>
            <div className="space-y-6">
              {allByDiscipline.map(([disc, list]) => (
                <DisciplineBlock
                  key={disc}
                  discipline={disc}
                  findings={list}
                />
              ))}
            </div>
          </section>
        ) : null}

        {/* §7 — Methodology */}
        <section className="report-section border-t border-hairline px-12 py-10">
          <SectionHead
            number={par ? "7" : "6"}
            title="Methodology & Disclaimer"
          />
          <div className="space-y-3 text-[12px] leading-6 text-ink/85">
            <p>
              <strong className="text-ink">Methodology.</strong> This
              report is produced by WhiteHelmet&rsquo;s AI compliance
              review agent. The agent ingests the submitted design
              package and the regulatory corpus selected by the
              reviewer, retrieves applicable clauses for each
              discipline, and proposes findings where the design
              departs from a normative requirement. Each finding
              includes a clause-level citation and a sheet-level
              citation back into the design package.
            </p>
            <p>
              <strong className="text-ink">Reviewer oversight.</strong>{" "}
              Findings are advisory until a qualified human reviewer
              accepts, dismisses, or requests more information. The
              decisions captured in this report reflect the reviewer
              state at the time of issue. This document is not a
              substitute for stamped review by a licensed engineer.
            </p>
            <p>
              <strong className="text-ink">Limitations.</strong> The
              agent reviews only the documents and code editions made
              available to it. Findings can be missed where the design
              intent is not legible in the supplied drawings, or where
              applicable clauses fall outside the corpus loaded for
              this review.
            </p>
          </div>
        </section>

        {/* Footer */}
        <footer className="report-footer border-t-2 border-secondary/20 px-12 py-6 text-[10.5px] text-subtle">
          <div className="flex items-center justify-between gap-4">
            <span>
              {reportNumber} · WhiteHelmet AI · Generated{" "}
              {formatDateTime(generatedAt.toISOString())}
            </span>
            <span className="font-mono">
              Submission {submission.id.slice(0, 8)}…
            </span>
          </div>
        </footer>
      </article>

      {/* Print + report-specific styles.
          The root layout uses `h-screen overflow-hidden` which by
          default would clip the printed output to the visible viewport
          — every print rule here exists to escape that envelope so
          the document can flow naturally across paginated pages. */}
      <style jsx global>{`
        .report-doc {
          font-family: "Geist", "Inter", system-ui, -apple-system, sans-serif;
          font-feature-settings: "ss01", "cv11";
        }
        .report-doc h1,
        .report-doc h2,
        .report-doc h3 {
          letter-spacing: -0.01em;
        }
        @media print {
          @page {
            size: Letter;
            margin: 14mm 12mm;
          }
          /* 1. Defeat the app shell's viewport-locked layout.
             The root layout is <body><div h-screen overflow-hidden>…<main overflow-y-auto>.
             Without these resets, the printer sees a single-viewport-tall
             frame and the rest of the document is cropped away. */
          html,
          body {
            background: #ffffff !important;
            height: auto !important;
            min-height: 0 !important;
            overflow: visible !important;
          }
          body > div,
          body > div > main {
            display: block !important;
            position: static !important;
            height: auto !important;
            min-height: 0 !important;
            max-height: none !important;
            flex: none !important;
            overflow: visible !important;
          }

          /* 2. Hide every screen-only element that isn't the document. */
          body > div > header,
          .report-toolbar,
          [role="banner"],
          nav[aria-label="Submission tabs"] {
            display: none !important;
          }

          /* 3. Document container fills the printable area. */
          .report-root {
            background: #ffffff !important;
            height: auto !important;
            min-height: 0 !important;
            overflow: visible !important;
          }
          .report-doc {
            box-shadow: none !important;
            margin: 0 !important;
            max-width: none !important;
            width: 100% !important;
          }

          /* 4. Page-break controls.
             Note: deliberately NOT putting page-break-inside: avoid
             on .report-section — some sections (critical findings,
             findings-by-discipline) are taller than one page and need
             to flow across breaks. We only protect atomic units. */
          .report-cover {
            page-break-after: always;
          }
          .report-section {
            page-break-before: auto;
            break-inside: auto;
          }
          .report-finding-card,
          .report-discipline-block {
            page-break-inside: avoid;
            break-inside: avoid;
          }
          /* Avoid orphan headings stranded at the bottom of a page. */
          h2,
          h3 {
            page-break-after: avoid;
            break-after: avoid;
          }

          /* 5. Force-print colours so severity badges remain readable. */
          * {
            -webkit-print-color-adjust: exact !important;
            print-color-adjust: exact !important;
          }
        }
      `}</style>
    </div>
  );
}

// ===========================================================================
// Subcomponents
// ===========================================================================

function CoverField({
  label,
  value,
  hint,
  wide,
}: {
  label: string;
  value: string;
  hint?: string;
  wide?: boolean;
}) {
  return (
    <div className={wide ? "col-span-2" : ""}>
      <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-subtle">
        {label}
      </div>
      <div className="mt-1 text-[13.5px] font-medium leading-snug text-ink">
        {value}
      </div>
      {hint ? (
        <div className="mt-0.5 text-[11.5px] italic leading-snug text-subtle">
          {hint}
        </div>
      ) : null}
    </div>
  );
}

function SectionHead({
  number,
  title,
}: {
  number: string;
  title: string;
}) {
  return (
    <div className="mb-6 flex items-baseline gap-3">
      <div className="font-mono text-[11px] font-semibold tracking-wider text-secondary">
        §{number}
      </div>
      <h2 className="text-[18px] font-semibold tracking-tight text-ink">
        {title}
      </h2>
      <div className="flex-1 border-b border-hairline" />
    </div>
  );
}

function SeverityTile({
  label,
  count,
  tone,
}: {
  label: string;
  count: number;
  tone: keyof typeof SEVERITY_PRINT;
}) {
  const t = SEVERITY_PRINT[tone];
  return (
    <div
      className="rounded-md border px-3 py-2.5"
      style={{ borderColor: t.border, backgroundColor: t.bg }}
    >
      <div
        className="text-[10px] font-semibold uppercase tracking-[0.12em]"
        style={{ color: t.text }}
      >
        {label}
      </div>
      <div
        className="mt-1 text-[22px] font-semibold tabular-nums leading-none"
        style={{ color: t.text }}
      >
        {count}
      </div>
    </div>
  );
}

function MetricBox({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <div className="rounded-md border border-line bg-panel/30 px-3 py-2.5">
      <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
        {label}
      </div>
      <div className="mt-1 text-[18px] font-semibold tabular-nums text-ink">
        {value}
      </div>
      {hint ? (
        <div className="mt-0.5 text-[10.5px] leading-snug text-subtle">
          {hint}
        </div>
      ) : null}
    </div>
  );
}

function ExecutiveSummary({
  stats,
  project,
  submission,
  par,
}: {
  stats: {
    total: number;
    bySeverity: Record<string, number>;
    accepted: number;
    dismissed: number;
    open: number;
    needsInfo: number;
    decided: number;
    avgConfidence: number;
    designFiles: SubmissionFile[];
    totalDesignPages: number;
    byDiscipline: Record<string, Finding[]>;
    verifications: number;
    compliant: number;
    nonCompliant: number;
    borderline: number;
    documentationGaps: number;
  };
  project: Project | null;
  submission: Submission;
  par: ApplicabilityRecord | null;
}) {
  const cr = stats.bySeverity.critical || 0;
  const hi = stats.bySeverity.high || 0;
  const med = stats.bySeverity.medium || 0;
  const blockers = cr + hi;
  const disciplineCount = Object.keys(stats.byDiscipline).length;

  // Tone is a shorthand for the overall posture: red if blockers exist,
  // amber if there are mediums but no blockers, green otherwise.
  const posture: "blocked" | "watch" | "clear" =
    blockers > 0 ? "blocked" : med > 0 ? "watch" : "clear";

  const postureCopy: Record<typeof posture, string> = {
    blocked:
      "The submission cannot be recommended for permit issuance until the critical / high items below are addressed. Resolution of these items is expected to clear the highest-risk compliance exposure on this design.",
    watch:
      "No critical or high-severity findings were raised, but several medium-severity items warrant a focused designer response before final issue-for-permit. None of the items below are expected to require structural redesign.",
    clear:
      "No findings of concern were raised. The submission is consistent with the regulatory corpus loaded for this review. A licensed engineer should still confirm with a stamped review.",
  };

  const postureColor: Record<typeof posture, { bg: string; border: string; text: string; label: string }> = {
    blocked: {
      bg: "#FBE6E9",
      border: "#D13545",
      text: "#8C1F2A",
      label: "Action required",
    },
    watch: {
      bg: "#FCF1D9",
      border: "#B7860B",
      text: "#7A5A06",
      label: "Watch items",
    },
    clear: {
      bg: "#E1F0E5",
      border: "#26923B",
      text: "#155827",
      label: "No blockers identified",
    },
  };

  const tone = postureColor[posture];

  return (
    <div className="space-y-5">
      <div
        className="rounded-md border-l-4 px-5 py-4"
        style={{
          backgroundColor: tone.bg,
          borderLeftColor: tone.border,
        }}
      >
        <div
          className="text-[10px] font-semibold uppercase tracking-[0.14em]"
          style={{ color: tone.text }}
        >
          {tone.label}
        </div>
        <p
          className="mt-1.5 text-[13px] leading-6"
          style={{ color: tone.text }}
        >
          {postureCopy[posture]}
        </p>
      </div>

      <div className="grid gap-4 text-[12.5px] leading-6 text-ink/85 md:grid-cols-2">
        <div>
          <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-subtle">
            Scope of review
          </h3>
          <p>
            {stats.designFiles.length} design{" "}
            {stats.designFiles.length === 1 ? "document" : "documents"}
            {stats.totalDesignPages
              ? ` (${stats.totalDesignPages} pages)`
              : ""}{" "}
            were ingested for{" "}
            <strong className="text-ink">
              {project?.name || "this project"}
            </strong>
            , submission &ldquo;{submission.label}&rdquo;
            {project?.phase && project.phase !== "unknown"
              ? ` at ${PHASE_LABEL[project.phase].toLowerCase()} stage`
              : ""}
            . The agent applied{" "}
            {disciplineCount > 0
              ? `${disciplineCount} discipline${disciplineCount === 1 ? "" : "s"}`
              : "every discipline available"}{" "}
            of the Saudi Building Code corpus loaded for this review.
          </p>
        </div>

        <div>
          <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-subtle">
            Headline numbers
          </h3>
          <ul className="space-y-1">
            <li>
              <strong className="text-ink">{stats.total}</strong> total
              findings
              {blockers > 0 ? (
                <>
                  , including{" "}
                  <strong className="text-ink">{blockers}</strong>{" "}
                  critical/high
                </>
              ) : null}
              .
            </li>
            {stats.verifications > 0 || stats.documentationGaps > 0 ? (
              <li>
                Of those:{" "}
                <strong className="text-emerald-700">
                  {stats.verifications}
                </strong>{" "}
                verified
                {stats.verifications > 0 ? (
                  <>
                    {" "}
                    (
                    <strong className="text-ink">{stats.compliant}</strong>{" "}
                    compliant,{" "}
                    <strong className="text-ink">{stats.nonCompliant}</strong>{" "}
                    non-compliant
                    {stats.borderline > 0 ? (
                      <>
                        ,{" "}
                        <strong className="text-ink">
                          {stats.borderline}
                        </strong>{" "}
                        borderline
                      </>
                    ) : null}
                    )
                  </>
                ) : null}{" "}
                +{" "}
                <strong className="text-amber-700">
                  {stats.documentationGaps}
                </strong>{" "}
                documentation gap
                {stats.documentationGaps === 1 ? "" : "s"}.
              </li>
            ) : null}
            <li>
              <strong className="text-ink">{stats.decided}</strong>{" "}
              {stats.decided === 1 ? "finding has" : "findings have"}{" "}
              been triaged ({stats.accepted} accepted,{" "}
              {stats.dismissed} dismissed, {stats.needsInfo} need more
              info).
            </li>
            <li>
              <strong className="text-ink">{stats.open}</strong>{" "}
              {stats.open === 1 ? "finding remains" : "findings remain"}{" "}
              open for review.
            </li>
            <li>
              Average agent confidence:{" "}
              <strong className="text-ink">
                {Math.round(stats.avgConfidence * 100)}%
              </strong>
              .
            </li>
          </ul>
        </div>

        {par ? (
          <div className="md:col-span-2">
            <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-subtle">
              Project applicability snapshot
            </h3>
            <p>
              {par.occupancy ? (
                <>
                  Occupancy{" "}
                  <strong className="text-ink">{par.occupancy}</strong>
                  {par.mixed_occupancy_method &&
                  par.mixed_occupancy_method !== "unknown" &&
                  par.mixed_occupancy_method !== "single"
                    ? ` (${MIXED_LABEL[par.mixed_occupancy_method]})`
                    : ""}
                  .{" "}
                </>
              ) : null}
              {par.construction_type ? (
                <>
                  Construction type{" "}
                  <strong className="text-ink">
                    {par.construction_type}
                  </strong>
                  .{" "}
                </>
              ) : null}
              {par.sprinklered && par.sprinklered !== "unknown"
                ? `${SPRINKLER_LABEL[par.sprinklered]}. `
                : ""}
              {par.height_ft || par.stories
                ? `Height: ${par.height_ft ?? "—"} ft / ${par.stories ?? "—"} ${par.stories === 1 ? "story" : "stories"}. `
                : ""}
              {par.area_sqft
                ? `Footprint area: ${par.area_sqft.toLocaleString()} ft². `
                : ""}
              PAR completeness:{" "}
              <strong className="text-ink">
                {Math.round((par.completeness_score ?? 0) * 100)}%
              </strong>
              .
            </p>
          </div>
        ) : null}
      </div>
    </div>
  );
}

function ParTable({ par }: { par: ApplicabilityRecord }) {
  const rows: Array<{ label: string; value: string }> = [
    { label: "Occupancy classification", value: par.occupancy || "—" },
    {
      label: "Mixed occupancy method",
      value: MIXED_LABEL[par.mixed_occupancy_method] || "—",
    },
    {
      label: "Construction type",
      value: par.construction_type || "—",
    },
    {
      label: "Sprinkler protection",
      value: SPRINKLER_LABEL[par.sprinklered] || "—",
    },
    {
      label: "Height",
      value: par.height_ft != null ? `${par.height_ft} ft` : "—",
    },
    {
      label: "Stories",
      value: par.stories != null ? String(par.stories) : "—",
    },
    {
      label: "Floor area",
      value:
        par.area_sqft != null
          ? `${par.area_sqft.toLocaleString()} ft²`
          : "—",
    },
    {
      label: "Fire separation distance",
      value:
        par.fire_separation_ft != null
          ? `${par.fire_separation_ft} ft`
          : "—",
    },
    {
      label: "Hazardous materials present",
      value: par.hazardous_materials ? "Yes" : "No",
    },
    {
      label: "PAR status",
      value:
        par.status === "confirmed"
          ? "Confirmed by reviewer"
          : par.status === "stale"
            ? "Stale — needs refresh"
            : "Draft",
    },
    {
      label: "Completeness",
      value: `${Math.round((par.completeness_score ?? 0) * 100)}%`,
    },
  ];

  return (
    <div className="overflow-hidden rounded-md border border-line">
      <table className="min-w-full text-[12px]">
        <tbody className="divide-y divide-line/60">
          {rows.map((r) => (
            <tr key={r.label}>
              <td className="w-[42%] bg-panel/40 px-3 py-2 text-[11.5px] font-semibold uppercase tracking-[0.06em] text-subtle">
                {r.label}
              </td>
              <td className="px-3 py-2 text-ink">{r.value}</td>
            </tr>
          ))}
          {par.notes ? (
            <tr>
              <td className="w-[42%] bg-panel/40 px-3 py-2 align-top text-[11.5px] font-semibold uppercase tracking-[0.06em] text-subtle">
                Reviewer notes
              </td>
              <td className="whitespace-pre-wrap px-3 py-2 text-[12px] italic leading-5 text-ink/90">
                {par.notes}
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
    </div>
  );
}

function DesignFileCard({
  file,
  submissionId,
}: {
  file: SubmissionFile;
  submissionId: string;
}) {
  const isPdf = (file.content_type || "").includes("pdf");
  const isImage = (file.content_type || "").startsWith("image/");
  const previewUrl = isPdf
    ? submissionFilePageImageUrl(submissionId, file.id, 1, 1.4)
    : null;
  const [previewFailed, setPreviewFailed] = useState(false);

  return (
    <div className="overflow-hidden rounded-md border border-line bg-white shadow-soft">
      <div className="aspect-[4/3] w-full overflow-hidden bg-panel/60">
        {previewUrl && !previewFailed ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={previewUrl}
            alt={`First page of ${file.filename}`}
            className="h-full w-full object-contain"
            onError={() => setPreviewFailed(true)}
            loading="lazy"
          />
        ) : isImage ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={`/api/submissions/${submissionId}/files/${file.id}/content`}
            alt={file.filename}
            className="h-full w-full object-contain"
            loading="lazy"
          />
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-2 text-subtle">
            <FileText size={24} />
            <span className="text-[11px] uppercase tracking-wide">
              {file.content_type || "document"}
            </span>
          </div>
        )}
      </div>
      <div className="border-t border-line px-3 py-2.5">
        <div className="line-clamp-2 text-[12.5px] font-medium leading-snug text-ink">
          {file.filename}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-subtle">
          <span>{formatBytes(file.size_bytes)}</span>
          {file.page_count != null ? (
            <span>
              {file.page_count}{" "}
              {file.page_count === 1 ? "page" : "pages"}
            </span>
          ) : null}
          <span className="font-mono uppercase tracking-wide">
            {file.role}
          </span>
        </div>
      </div>
    </div>
  );
}

function SeverityInline({
  tone,
  children,
}: {
  tone: keyof typeof SEVERITY_PRINT;
  children: React.ReactNode;
}) {
  const t = SEVERITY_PRINT[tone];
  return (
    <span
      className="rounded px-1 py-px text-[11px] font-semibold uppercase tracking-wide"
      style={{ backgroundColor: t.bg, color: t.text }}
    >
      {children}
    </span>
  );
}

function FindingDetailCard({
  finding,
  index,
}: {
  finding: Finding;
  index: number;
}) {
  const t = SEVERITY_PRINT[finding.severity] ?? SEVERITY_PRINT.advisory;
  const decision = DECISION_LABEL[finding.decision] ?? "Open";
  const codeCitation = finding.evidence.find(
    (e) => e.evidence_type === "regulation",
  );
  const designCitation = finding.evidence.find(
    (e) => e.evidence_type === "design",
  );

  return (
    <article
      className="report-finding-card rounded-md border bg-white"
      style={{ borderColor: t.border }}
    >
      <header
        className="flex items-start gap-3 border-b px-5 py-3"
        style={{ borderColor: t.border, backgroundColor: t.bg }}
      >
        <div
          className="grid h-7 w-7 shrink-0 place-items-center rounded font-mono text-[11px] font-semibold text-white"
          style={{ backgroundColor: t.border }}
        >
          {index}
        </div>
        <div className="flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span
              className="font-mono text-[11px] font-semibold tracking-wide"
              style={{ color: t.text }}
            >
              {finding.issue_code}
            </span>
            <span
              className="text-[10px] font-semibold uppercase tracking-[0.1em]"
              style={{ color: t.text }}
            >
              {SEVERITY_LABEL[finding.severity]} ·{" "}
              {finding.discipline}
            </span>
          </div>
          <h3
            className="mt-0.5 text-[14px] font-semibold leading-snug"
            style={{ color: t.text }}
          >
            {finding.title}
          </h3>
        </div>
        <div className="text-right">
          <div
            className="text-[10px] font-semibold uppercase tracking-[0.1em]"
            style={{ color: t.text }}
          >
            Status
          </div>
          <div className="text-[12px] font-semibold text-ink">
            {decision}
          </div>
          <div className="text-[10px] text-ink/70">
            {Math.round((finding.confidence ?? 0) * 100)}% confidence
          </div>
        </div>
      </header>

      <div className="grid gap-4 px-5 py-4 md:grid-cols-2">
        <FindingField label="Why it applies" body={finding.applies_because} />
        <FindingField
          label="Requirement"
          body={finding.requirement_summary}
        />
        <FindingField label="Gap analysis" body={finding.gap_analysis} />
        <FindingField label="Recommendation" body={finding.recommendation} />
      </div>

      {(codeCitation || designCitation) && (
        <div className="border-t border-line bg-panel/30 px-5 py-3 text-[11.5px] leading-5 text-ink/85">
          {codeCitation ? (
            <div>
              <span className="font-semibold text-subtle">
                Code citation:{" "}
              </span>
              {codeCitation.source_title}
              {codeCitation.section_number
                ? ` § ${codeCitation.section_number}`
                : ""}
              {codeCitation.page_number
                ? `, p. ${codeCitation.page_number}`
                : ""}
              {codeCitation.snippet ? (
                <span className="mt-1 block italic text-subtle">
                  &ldquo;{codeCitation.snippet}&rdquo;
                </span>
              ) : null}
            </div>
          ) : null}
          {designCitation ? (
            <div className={codeCitation ? "mt-2" : ""}>
              <span className="font-semibold text-subtle">
                Design citation:{" "}
              </span>
              {designCitation.source_title}
              {designCitation.page_number
                ? `, sheet p. ${designCitation.page_number}`
                : ""}
            </div>
          ) : null}
        </div>
      )}

      {finding.decision_reason ? (
        <div className="border-t border-line px-5 py-2 text-[11.5px] italic leading-5 text-subtle">
          Reviewer note: &ldquo;{finding.decision_reason}&rdquo;
        </div>
      ) : null}
    </article>
  );
}

function FindingField({
  label,
  body,
}: {
  label: string;
  body: string;
}) {
  return (
    <div>
      <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
        {label}
      </div>
      <p className="mt-1 whitespace-pre-wrap text-[12.5px] leading-6 text-ink/90">
        {body}
      </p>
    </div>
  );
}

function DisciplineBlock({
  discipline,
  findings,
}: {
  discipline: string;
  findings: Finding[];
}) {
  return (
    <div className="report-discipline-block overflow-hidden rounded-md border border-line">
      <div className="flex items-center justify-between border-b border-line bg-panel/40 px-3 py-2">
        <h3 className="text-[12.5px] font-semibold uppercase tracking-[0.08em] text-ink">
          {discipline}
        </h3>
        <span className="text-[11px] text-subtle">
          {findings.length}{" "}
          {findings.length === 1 ? "finding" : "findings"}
        </span>
      </div>
      <table className="min-w-full text-[11.5px]">
        <thead className="bg-panel/20 text-left text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
          <tr>
            <th className="px-3 py-1.5 w-[110px] align-top">Code</th>
            <th className="px-3 py-1.5 w-[80px] align-top">Severity</th>
            <th className="px-3 py-1.5 align-top">Title &amp; Requirement</th>
            <th className="px-3 py-1.5 w-[200px] align-top">Citations</th>
            <th className="px-3 py-1.5 w-[110px] align-top">Status</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line/60">
          {findings.map((f) => {
            const t = SEVERITY_PRINT[f.severity] ?? SEVERITY_PRINT.advisory;
            const reg = f.evidence.find(
              (e) => e.evidence_type === "regulation",
            );
            const dsg = f.evidence.find(
              (e) => e.evidence_type === "design",
            );
            return (
              <tr key={f.id} className="align-top">
                <td className="px-3 py-2 font-mono text-secondary">
                  {f.issue_code}
                </td>
                <td className="px-3 py-2">
                  <span
                    className="inline-block rounded px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide"
                    style={{
                      backgroundColor: t.bg,
                      color: t.text,
                      border: `1px solid ${t.border}33`,
                    }}
                  >
                    {SEVERITY_LABEL[f.severity]}
                  </span>
                </td>
                <td className="px-3 py-2 text-ink">
                  <div className="font-medium leading-snug">{f.title}</div>
                  <div className="mt-1 whitespace-pre-wrap text-[10.5px] leading-snug text-subtle">
                    {f.requirement_summary}
                  </div>
                </td>
                <td className="px-3 py-2 text-[10.5px] leading-snug">
                  {reg ? (
                    <div>
                      <div className="text-[9.5px] font-semibold uppercase tracking-wide text-muted">
                        Code
                      </div>
                      <div className="text-ink/90">
                        <span className="font-medium">{reg.source_title}</span>
                        {reg.section_number ? (
                          <span className="ml-1 font-mono text-secondary">
                            §{reg.section_number}
                          </span>
                        ) : null}
                        {reg.page_number != null ? (
                          <span className="ml-1 text-subtle">
                            p.{reg.page_number}
                          </span>
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                  {dsg ? (
                    <div className={reg ? "mt-1.5" : ""}>
                      <div className="text-[9.5px] font-semibold uppercase tracking-wide text-muted">
                        Design
                      </div>
                      <div className="text-ink/90">
                        <span className="font-medium">{dsg.source_title}</span>
                        {dsg.page_number != null ? (
                          <span className="ml-1 text-subtle">
                            p.{dsg.page_number}
                          </span>
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                  {!reg && !dsg ? (
                    <span className="text-muted">—</span>
                  ) : null}
                </td>
                <td className="px-3 py-2 text-[10.5px] text-subtle">
                  {DECISION_LABEL[f.decision] ?? "Open"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
