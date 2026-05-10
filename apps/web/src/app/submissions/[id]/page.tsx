"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  CircleCheck,
  CircleDashed,
  ClipboardList,
  FileSearch,
  FileSpreadsheet,
  FileText,
  PackageOpen,
  ShieldAlert,
} from "lucide-react";
import { api } from "@/src/lib/api";
import type {
  ApplicabilityRecord,
  Finding,
  Project,
  Submission,
} from "@/src/lib/types";
import {
  Badge,
  ButtonLink,
  EmptyState,
  LoadingRow,
  PageShell,
  Panel,
  SectionHeading,
  Stat,
  StatusPill,
} from "@/src/components/ui";
import { SubmissionTabs } from "@/src/components/SubmissionTabs";
import { CompletenessPill } from "@/src/components/CompletenessPill";

/**
 * Submission overview — single-pane summary of the submission.
 */
export default function SubmissionOverviewPage({
  params,
}: {
  params: { id: string };
}) {
  const submissionId = params.id;

  const [submission, setSubmission] = useState<Submission | null>(null);
  const [project, setProject] = useState<Project | null>(null);
  const [par, setPar] = useState<ApplicabilityRecord | null>(null);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const sub = await api.submission(submissionId);
        if (cancelled) return;
        setSubmission(sub);
        const proj = await api.project(sub.project_id);
        if (cancelled) return;
        setProject(proj);

        const [parRes, findRes] = await Promise.allSettled([
          api.getPar(submissionId),
          api.submissionFindings(submissionId),
        ]);
        if (cancelled) return;
        if (parRes.status === "fulfilled") setPar(parRes.value);
        if (findRes.status === "fulfilled") setFindings(findRes.value);
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [submissionId]);

  const stats = useMemo(() => {
    const open = findings.filter((f) => f.decision === "open").length;
    const accepted = findings.filter((f) => f.decision === "accepted").length;
    const dismissed = findings.filter(
      (f) => f.decision === "dismissed",
    ).length;
    const needsInfo = findings.filter(
      (f) => f.decision === "needs_more_info",
    ).length;
    const ungrounded = findings.filter((f) => !f.verifier_passed).length;
    const critical = findings.filter((f) => f.severity === "critical").length;
    return { open, accepted, dismissed, needsInfo, ungrounded, critical };
  }, [findings]);

  if (loading) {
    return (
      <PageShell
        title="Submission"
        crumbs={[{ href: "/projects", label: "Projects" }]}
      >
        <LoadingRow />
      </PageShell>
    );
  }

  if (error || !submission || !project) {
    return (
      <PageShell
        title="Submission"
        crumbs={[{ href: "/projects", label: "Projects" }]}
      >
        <div className="rounded border border-risk/30 bg-risk-soft px-3 py-2 text-[13px] text-risk">
          {error ?? "Submission not found"}
        </div>
      </PageShell>
    );
  }

  const completeness = par?.completeness_score ?? 0;
  const parReady = par && par.status === "confirmed";

  return (
    <PageShell
      title={`${project.name} · ${submission.label}`}
      crumbs={[
        { href: "/", label: "Home" },
        { href: "/projects", label: "Projects" },
        { href: `/projects/${project.id}`, label: project.name },
        { label: submission.label },
      ]}
      actions={
        <>
          <StatusPill value={submission.status} />
          {findings.length === 0 ? (
            <ButtonLink
              href={`/submissions/${submission.id}/documents`}
              size="sm"
            >
              <PackageOpen size={14} /> Upload &amp; run review{" "}
              <ArrowRight size={12} />
            </ButtonLink>
          ) : (
            <ButtonLink
              href={`/submissions/${submission.id}/review`}
              size="sm"
            >
              <FileSearch size={14} /> Open reviewer <ArrowRight size={12} />
            </ButtonLink>
          )}
        </>
      }
      width="wide"
    >
      <SubmissionTabs submissionId={submissionId} />

      {/* KPI strip */}
      <div className="grid gap-3 md:grid-cols-4">
        <Stat label="Findings" value={findings.length} />
        <Stat label="Open" value={stats.open} tone="caution" />
        <Stat
          label="Critical"
          value={stats.critical}
          tone={stats.critical > 0 ? "risk" : "neutral"}
        />
        <Stat
          label="Ungrounded"
          value={stats.ungrounded}
          delta="flagged by citation verifier"
          tone={stats.ungrounded > 0 ? "risk" : "good"}
        />
      </div>

      <div className="mt-5 grid gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <div className="flex flex-col gap-5">
          <Panel padded stripe="blue">
            <SectionHeading
              title="Submission"
              caption="What came in from the design team."
            />
            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-[13px]">
              <Field label="Label" value={submission.label} mono />
              <Field
                label="Received"
                value={new Date(submission.received_at).toLocaleString()}
              />
              <Field
                label="Status"
                valueNode={<StatusPill value={submission.status} />}
              />
              <Field
                label="Project"
                valueNode={
                  <Link
                    href={`/projects/${project.id}`}
                    className="text-[13px] text-secondary hover:text-secondary-ink"
                  >
                    {project.name}
                  </Link>
                }
              />
            </dl>
            {submission.description ? (
              <p className="mt-4 rounded border border-hairline bg-panel/60 px-3 py-2 text-[13px] leading-6 text-ink">
                {submission.description}
              </p>
            ) : null}
          </Panel>

          <Panel padded stripe="teal">
            <SectionHeading
              title="Findings breakdown"
              caption="What the review run produced and what state each finding is in."
              action={
                <ButtonLink
                  href={`/submissions/${submission.id}/review`}
                  size="sm"
                  tone="neutral"
                >
                  Triage <ArrowRight size={12} />
                </ButtonLink>
              }
            />
            {findings.length === 0 ? (
              <EmptyState
                icon={<FileSearch size={20} />}
                title="No findings yet"
                body="Upload the design package and run a review from the Documents tab — findings will appear here once the engine returns."
                action={
                  <ButtonLink
                    href={`/submissions/${submission.id}/documents`}
                    size="sm"
                  >
                    <PackageOpen size={13} /> Go to Documents
                  </ButtonLink>
                }
              />
            ) : (
              <div className="grid gap-3 text-[13px]">
                <BreakdownRow
                  label="Open"
                  count={stats.open}
                  total={findings.length}
                  tone="caution"
                />
                <BreakdownRow
                  label="Accepted"
                  count={stats.accepted}
                  total={findings.length}
                  tone="good"
                />
                <BreakdownRow
                  label="Needs more info"
                  count={stats.needsInfo}
                  total={findings.length}
                  tone="caution"
                />
                <BreakdownRow
                  label="Dismissed"
                  count={stats.dismissed}
                  total={findings.length}
                  tone="neutral"
                />
              </div>
            )}
          </Panel>
        </div>

        <aside className="flex flex-col gap-5">
          <Panel padded stripe="purple">
            <SectionHeading
              title="Project Applicability Record"
              action={
                par ? (
                  <CompletenessPill score={completeness} />
                ) : (
                  <Badge tone="caution">Not started</Badge>
                )
              }
            />
            {par ? (
              <div className="flex flex-col gap-2 text-[13px]">
                <StatusRow
                  ok={parReady ?? false}
                  label={parReady ? "PAR confirmed" : "PAR is still a draft"}
                  hint={
                    parReady
                      ? "Applicability-gated retrieval will use these values."
                      : "Mark confirmed when facts are final — unconfirmed PARs still work but cap confidence."
                  }
                />
                <StatusRow
                  ok={!!par.occupancy}
                  label={
                    par.occupancy
                      ? `Occupancy: ${par.occupancy}`
                      : "Occupancy missing"
                  }
                />
                <StatusRow
                  ok={par.sprinklered !== "unknown"}
                  label={`Sprinklered: ${par.sprinklered}`}
                />
                <StatusRow
                  ok={!!par.construction_type}
                  label={
                    par.construction_type
                      ? `Construction type ${par.construction_type}`
                      : "Construction type missing"
                  }
                />
                <div className="mt-3">
                  <ButtonLink
                    href={`/submissions/${submission.id}/par`}
                    tone="neutral"
                    size="sm"
                  >
                    <ClipboardList size={13} /> Edit PAR
                  </ButtonLink>
                </div>
              </div>
            ) : (
              <EmptyState
                icon={<ClipboardList size={20} />}
                title="No PAR yet"
                body="Fill out the Project Applicability Record so the review engine knows which requirements apply."
                action={
                  <ButtonLink
                    href={`/submissions/${submission.id}/par`}
                    size="sm"
                  >
                    Start PAR
                  </ButtonLink>
                }
              />
            )}
          </Panel>

          <Panel padded stripe="red">
            <SectionHeading title="Grounding health" />
            <div className="flex items-start gap-2 text-[13px]">
              {stats.ungrounded === 0 ? (
                <CircleCheck
                  size={16}
                  className="mt-0.5 shrink-0 text-good"
                />
              ) : (
                <ShieldAlert
                  size={16}
                  className="mt-0.5 shrink-0 text-risk"
                />
              )}
              <div>
                <div className="font-semibold text-ink">
                  {stats.ungrounded === 0
                    ? "All findings are grounded"
                    : `${stats.ungrounded} finding${stats.ungrounded === 1 ? "" : "s"} not fully grounded`}
                </div>
                <p className="mt-0.5 text-[12px] leading-5 text-subtle">
                  Findings whose specific claims don't appear in the cited
                  passage are demoted and flagged — never silently dropped.
                </p>
              </div>
            </div>
          </Panel>

          <Panel padded>
            <SectionHeading title="Findings register" />
            <div className="flex items-start gap-2 text-[13px] text-subtle">
              <FileSpreadsheet
                size={16}
                className="mt-0.5 shrink-0 text-secondary"
              />
              <div>
                <div className="font-semibold text-ink">
                  Sortable table + CSV export
                </div>
                <p className="mt-0.5 text-[12px] leading-5">
                  Every finding with severity, decision, citation, and the
                  recommendation — sortable, filterable, and exportable as
                  CSV for the design team.
                </p>
                <Link
                  href={`/submissions/${submissionId}/register`}
                  className="focus-ring mt-2 inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[12px] font-semibold text-ink hover:border-secondary hover:text-secondary"
                >
                  Open Register →
                </Link>
              </div>
            </div>
          </Panel>

          <Panel padded>
            <SectionHeading title="Compliance report" />
            <div className="flex items-start gap-2 text-[13px] text-subtle">
              <FileText
                size={16}
                className="mt-0.5 shrink-0 text-secondary"
              />
              <div>
                <div className="font-semibold text-ink">
                  Enterprise-grade summary
                </div>
                <p className="mt-0.5 text-[12px] leading-5">
                  Executive summary, severity breakdown, design package
                  inventory, PAR, and full finding cards — formatted as a
                  printable report you can share with the design team or
                  AHJ. Save as PDF directly from the browser print dialog.
                </p>
                <Link
                  href={`/submissions/${submissionId}/report`}
                  className="focus-ring mt-2 inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[12px] font-semibold text-ink hover:border-secondary hover:text-secondary"
                >
                  Generate report →
                </Link>
              </div>
            </div>
          </Panel>
        </aside>
      </div>
    </PageShell>
  );
}

function Field({
  label,
  value,
  valueNode,
  mono,
}: {
  label: string;
  value?: string;
  valueNode?: React.ReactNode;
  mono?: boolean;
}) {
  return (
    <div>
      <dt className="text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {label}
      </dt>
      <dd className={`mt-0.5 text-[13px] text-ink ${mono ? "font-mono" : ""}`}>
        {valueNode ?? value}
      </dd>
    </div>
  );
}

function StatusRow({
  ok,
  label,
  hint,
}: {
  ok: boolean;
  label: string;
  hint?: string;
}) {
  return (
    <div className="flex items-start gap-2">
      {ok ? (
        <CircleCheck size={15} className="mt-0.5 shrink-0 text-good" />
      ) : (
        <CircleDashed size={15} className="mt-0.5 shrink-0 text-caution" />
      )}
      <div>
        <div className="text-[13px] text-ink">{label}</div>
        {hint ? (
          <div className="mt-0.5 text-[11px] leading-5 text-subtle">
            {hint}
          </div>
        ) : null}
      </div>
    </div>
  );
}

function BreakdownRow({
  label,
  count,
  total,
  tone,
}: {
  label: string;
  count: number;
  total: number;
  tone: "good" | "caution" | "neutral";
}) {
  const pct = total === 0 ? 0 : Math.round((count / total) * 100);
  const bar =
    tone === "good"
      ? "bg-good"
      : tone === "caution"
        ? "bg-caution"
        : "bg-muted";
  return (
    <div>
      <div className="flex items-baseline justify-between">
        <span className="text-[13px] font-medium text-ink">{label}</span>
        <span className="text-[11px] tabular-nums text-subtle">
          {count} · {pct}%
        </span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-panel">
        <div className={`h-full ${bar}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
