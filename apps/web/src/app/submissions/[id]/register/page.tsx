"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Download,
  FileText,
  Filter,
  FileSpreadsheet,
  Loader2,
  Search,
  XCircle,
} from "lucide-react";
import { api } from "@/src/lib/api";
import type {
  Finding,
  FindingDecisionKind,
  Submission,
} from "@/src/lib/types";
import { PageShell } from "@/src/components/ui";
import { SubmissionTabs } from "@/src/components/SubmissionTabs";

/**
 * Register view — Phase 4.
 *
 * Excel-like table of every finding the agent produced for this
 * submission, with sortable columns, severity / decision filters, a
 * search box, and CSV export. This is what the user reaches for when
 * they're done triaging and need a clean record they can hand to the
 * design team or paste into a report.
 *
 * The page is intentionally read-mostly — decisions are made in the
 * Review tab. Clicking a row deep-links back to the reviewer with that
 * finding active, so corrections are one click away.
 */

type SortKey =
  | "issue_code"
  | "title"
  | "discipline"
  | "severity"
  | "decision"
  | "confidence";

const SEVERITY_RANK: Record<string, number> = {
  critical: 0,
  high: 1,
  medium: 2,
  low: 3,
  advisory: 4,
};

const DECISION_RANK: Record<string, number> = {
  open: 0,
  needs_more_info: 1,
  accepted: 2,
  dismissed: 3,
  reopened: 4,
};

const SEVERITY_TONE: Record<string, string> = {
  critical: "bg-risk text-white",
  high: "bg-risk-soft text-risk",
  medium: "bg-caution-soft text-caution",
  low: "bg-accent-blue/15 text-accent-blue",
  advisory: "bg-panel text-subtle",
};

const DECISION_TONE: Record<string, { label: string; cls: string }> = {
  open: { label: "Open", cls: "bg-panel text-subtle" },
  accepted: { label: "Accepted", cls: "bg-good/15 text-good" },
  dismissed: { label: "Dismissed", cls: "bg-muted/20 text-muted" },
  needs_more_info: { label: "Needs info", cls: "bg-caution-soft text-caution" },
  reopened: { label: "Reopened", cls: "bg-secondary-soft text-secondary" },
};

export default function RegisterPage() {
  const params = useParams<{ id: string }>();
  const submissionId = params.id;

  const [submission, setSubmission] = useState<Submission | null>(null);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // UI state
  const [search, setSearch] = useState("");
  const [severityFilter, setSeverityFilter] = useState<string>("all");
  const [decisionFilter, setDecisionFilter] = useState<string>("all");
  const [disciplineFilter, setDisciplineFilter] = useState<string>("all");
  const [sort, setSort] = useState<{ key: SortKey; dir: "asc" | "desc" }>({
    key: "severity",
    dir: "asc",
  });
  // Per-row expansion. Default-collapsed because long recommendations
  // would otherwise blow up the table; one click reveals the full
  // text for the selected finding.
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const toggleExpanded = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  useEffect(() => {
    if (!submissionId) return;
    let cancelled = false;
    (async () => {
      setLoading(true);
      try {
        const [sub, fl] = await Promise.all([
          api.submission(submissionId),
          api.submissionFindings(submissionId),
        ]);
        if (cancelled) return;
        setSubmission(sub);
        setFindings(fl);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load register");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [submissionId]);

  const disciplines = useMemo(() => {
    const set = new Set<string>();
    findings.forEach((f) => set.add(f.discipline));
    return ["all", ...Array.from(set).sort()];
  }, [findings]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return findings
      .filter((f) => {
        if (severityFilter !== "all" && f.severity !== severityFilter) return false;
        if (decisionFilter !== "all" && f.decision !== decisionFilter) return false;
        if (disciplineFilter !== "all" && f.discipline !== disciplineFilter) return false;
        if (!q) return true;
        return (
          f.title.toLowerCase().includes(q) ||
          f.issue_code.toLowerCase().includes(q) ||
          f.requirement_summary.toLowerCase().includes(q) ||
          f.recommendation.toLowerCase().includes(q)
        );
      })
      .sort((a, b) => {
        const dir = sort.dir === "asc" ? 1 : -1;
        switch (sort.key) {
          case "severity":
            return ((SEVERITY_RANK[a.severity] ?? 99) - (SEVERITY_RANK[b.severity] ?? 99)) * dir;
          case "decision":
            return ((DECISION_RANK[a.decision] ?? 99) - (DECISION_RANK[b.decision] ?? 99)) * dir;
          case "confidence":
            return ((a.confidence ?? 0) - (b.confidence ?? 0)) * dir;
          case "issue_code":
            return a.issue_code.localeCompare(b.issue_code) * dir;
          case "title":
            return a.title.localeCompare(b.title) * dir;
          case "discipline":
            return a.discipline.localeCompare(b.discipline) * dir;
        }
      });
  }, [findings, search, severityFilter, decisionFilter, disciplineFilter, sort]);

  const stats = useMemo(() => {
    const total = findings.length;
    const decided = findings.filter(
      (f) => f.decision === "accepted" || f.decision === "dismissed" || f.decision === "needs_more_info",
    ).length;
    const accepted = findings.filter((f) => f.decision === "accepted").length;
    const dismissed = findings.filter((f) => f.decision === "dismissed").length;
    const open = findings.filter((f) => f.decision === "open" || f.decision === "reopened").length;
    return { total, decided, accepted, dismissed, open };
  }, [findings]);

  function toggleSort(key: SortKey) {
    setSort((prev) =>
      prev.key === key
        ? { key, dir: prev.dir === "asc" ? "desc" : "asc" }
        : { key, dir: "asc" },
    );
  }

  function exportCsv() {
    const cols = [
      "Code",
      "Title",
      "Discipline",
      "Severity",
      "Decision",
      "Decision reason",
      "Confidence",
      "Requirement",
      "Gap analysis",
      "Recommendation",
      "Citations",
    ];
    const rows = filtered.map((f) => [
      f.issue_code,
      f.title,
      f.discipline,
      f.severity,
      f.decision,
      f.decision_reason ?? "",
      String(Math.round((f.confidence ?? 0) * 100) + "%"),
      f.requirement_summary,
      f.gap_analysis,
      f.recommendation,
      f.evidence
        .map((e) => `${e.source_title}${e.page_number ? ` p.${e.page_number}` : ""}`)
        .join(" | "),
    ]);
    const escape = (s: string) =>
      `"${(s || "").replaceAll('"', '""').replaceAll("\n", " ")}"`;
    const csv = [cols, ...rows].map((r) => r.map(escape).join(",")).join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `register-${submission?.label || submissionId}.csv`.replace(
      /\s+/g,
      "-",
    );
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  return (
    <PageShell
      title={submission?.label || "Register"}
      eyebrow="Findings register"
      width="wide"
      crumbs={[
        { label: "Home", href: "/" },
        ...(submission?.project_id
          ? [{ label: "Project", href: `/projects/${submission.project_id}` }]
          : []),
        {
          label: submission?.label || "Session",
          href: submissionId ? `/submissions/${submissionId}` : undefined,
        },
        { label: "Register" },
      ]}
    >
      <SubmissionTabs submissionId={submissionId} />

      {error ? (
        <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      {/* Hero strip — what this view is + export action */}
      <div className="mb-5 flex flex-wrap items-start justify-between gap-3 rounded-xl border border-secondary/30 bg-secondary-soft/30 p-5">
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-md bg-secondary text-white shadow-soft">
            <FileSpreadsheet size={16} />
          </span>
          <div>
            <h2 className="text-[15px] font-semibold text-ink">
              Findings register
            </h2>
            <p className="mt-1 max-w-xl text-[12.5px] leading-5 text-ink/85">
              The full audit list of issues the agent produced for this
              submission. Sort, filter, and export — or click any row to
              jump back to the reviewer for that finding.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href={`/submissions/${submissionId}/report`}
            aria-disabled={findings.length === 0}
            className={`focus-ring inline-flex items-center gap-1.5 rounded-md border px-3.5 py-2 text-[13px] font-semibold transition-colors ${
              findings.length === 0
                ? "pointer-events-none border-line bg-panel text-muted"
                : "border-secondary/30 bg-surface text-secondary hover:bg-secondary-soft/40"
            }`}
            title="Open the formal compliance review report — printable / PDF-downloadable."
          >
            <FileText size={13} />
            Generate report
          </Link>
          <button
            type="button"
            onClick={exportCsv}
            disabled={findings.length === 0}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3.5 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Download size={13} />
            Export CSV
          </button>
        </div>
      </div>

      {/* Stats strip */}
      <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <StatTile
          label="Total findings"
          value={stats.total}
          icon={<FileSpreadsheet size={13} />}
        />
        <StatTile
          label="Decided"
          value={`${stats.decided}/${stats.total || 0}`}
          icon={<CheckCircle2 size={13} className="text-good" />}
        />
        <StatTile
          label="Accepted"
          value={stats.accepted}
          icon={<CheckCircle2 size={13} className="text-good" />}
        />
        <StatTile
          label="Dismissed"
          value={stats.dismissed}
          icon={<XCircle size={13} className="text-muted" />}
        />
        <StatTile
          label="Open"
          value={stats.open}
          icon={<Clock size={13} className="text-caution" />}
        />
      </div>

      {/* Filters */}
      <div className="mb-3 flex flex-wrap items-center gap-2 rounded-md border border-hairline bg-surface p-2 shadow-soft">
        <div className="relative flex-1 min-w-[220px]">
          <Search
            size={13}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted"
          />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by code, title, recommendation…"
            className="focus-ring w-full rounded-md border border-line bg-surface py-1.5 pl-8 pr-3 text-[12.5px] text-ink placeholder:text-muted"
          />
        </div>
        <FilterSelect
          icon={<Filter size={11} />}
          label="Severity"
          value={severityFilter}
          onChange={setSeverityFilter}
          options={[
            { value: "all", label: "All severities" },
            { value: "critical", label: "Critical" },
            { value: "high", label: "High" },
            { value: "medium", label: "Medium" },
            { value: "low", label: "Low" },
            { value: "advisory", label: "Advisory" },
          ]}
        />
        <FilterSelect
          label="Decision"
          value={decisionFilter}
          onChange={setDecisionFilter}
          options={[
            { value: "all", label: "All decisions" },
            { value: "open", label: "Open" },
            { value: "accepted", label: "Accepted" },
            { value: "dismissed", label: "Dismissed" },
            { value: "needs_more_info", label: "Needs more info" },
            { value: "reopened", label: "Reopened" },
          ]}
        />
        <FilterSelect
          label="Discipline"
          value={disciplineFilter}
          onChange={setDisciplineFilter}
          options={disciplines.map((d) => ({
            value: d,
            label: d === "all" ? "All disciplines" : d,
          }))}
        />
        <button
          type="button"
          onClick={() =>
            expanded.size === filtered.length && filtered.length > 0
              ? setExpanded(new Set())
              : setExpanded(new Set(filtered.map((f) => f.id)))
          }
          disabled={filtered.length === 0}
          className="focus-ring inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2 py-1 text-[11.5px] font-semibold text-ink hover:border-secondary hover:text-secondary disabled:cursor-not-allowed disabled:opacity-50"
          title="Show or hide the full requirement / gap / recommendation text for every visible row."
        >
          {expanded.size > 0 ? (
            <>
              <ChevronDown size={11} /> Collapse all
            </>
          ) : (
            <>
              <ChevronRight size={11} /> Expand all
            </>
          )}
        </button>
        <span className="ml-auto text-[11px] text-subtle">
          {filtered.length} of {findings.length}
        </span>
      </div>

      {/* Table */}
      {loading ? (
        <div className="flex items-center gap-2 rounded-md border border-hairline bg-surface px-4 py-6 text-[13px] text-subtle shadow-soft">
          <Loader2 size={14} className="animate-spin" />
          Loading register…
        </div>
      ) : filtered.length === 0 ? (
        <div className="rounded-md border border-hairline bg-surface px-6 py-10 text-center text-[12.5px] text-subtle shadow-soft">
          {findings.length === 0
            ? "No findings yet — launch a review from the Context tab."
            : "No findings match the current filters."}
        </div>
      ) : (
        <div className="overflow-x-auto rounded-md border border-hairline bg-surface shadow-soft">
          <table className="min-w-full text-[12.5px]">
            <thead className="border-b border-line bg-panel/30 text-left text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
              <tr>
                <th className="px-3 py-2 w-[28px]" aria-label="Expand row" />
                <SortHeader
                  label="Code"
                  k="issue_code"
                  sort={sort}
                  onToggle={toggleSort}
                  className="w-[110px]"
                />
                <SortHeader
                  label="Title"
                  k="title"
                  sort={sort}
                  onToggle={toggleSort}
                />
                <SortHeader
                  label="Discipline"
                  k="discipline"
                  sort={sort}
                  onToggle={toggleSort}
                  className="w-[120px]"
                />
                <SortHeader
                  label="Severity"
                  k="severity"
                  sort={sort}
                  onToggle={toggleSort}
                  className="w-[110px]"
                />
                <SortHeader
                  label="Confidence"
                  k="confidence"
                  sort={sort}
                  onToggle={toggleSort}
                  className="w-[100px]"
                />
                <SortHeader
                  label="Decision"
                  k="decision"
                  sort={sort}
                  onToggle={toggleSort}
                  className="w-[130px]"
                />
                <th className="px-3 py-2 font-semibold w-[260px]">
                  Citations
                </th>
                <th className="px-3 py-2 font-semibold">Recommendation</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line/60">
              {filtered.map((f) => (
                <RegisterRow
                  key={f.id}
                  finding={f}
                  submissionId={submissionId}
                  isExpanded={expanded.has(f.id)}
                  onToggle={() => toggleExpanded(f.id)}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Subcomponents
// ---------------------------------------------------------------------------

function StatTile({
  label,
  value,
  icon,
}: {
  label: string;
  value: number | string;
  icon?: React.ReactNode;
}) {
  return (
    <div className="rounded-md border border-hairline bg-surface px-3 py-2.5 shadow-soft">
      <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {icon}
        {label}
      </div>
      <div className="mt-1 text-[18px] font-semibold tabular-nums text-ink">
        {value}
      </div>
    </div>
  );
}

function FilterSelect({
  icon,
  label,
  value,
  onChange,
  options,
}: {
  icon?: React.ReactNode;
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <label className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2 py-1 text-[11.5px] text-ink">
      {icon}
      <span className="text-subtle">{label}:</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="focus-ring bg-transparent text-[12px] font-semibold text-ink"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function SortHeader({
  label,
  k,
  sort,
  onToggle,
  className,
}: {
  label: string;
  k: SortKey;
  sort: { key: SortKey; dir: "asc" | "desc" };
  onToggle: (k: SortKey) => void;
  className?: string;
}) {
  const isActive = sort.key === k;
  const Icon = !isActive ? ArrowUpDown : sort.dir === "asc" ? ArrowUp : ArrowDown;
  return (
    <th className={`px-3 py-2 font-semibold ${className || ""}`}>
      <button
        type="button"
        onClick={() => onToggle(k)}
        className={`focus-ring inline-flex items-center gap-1 rounded transition-colors ${
          isActive ? "text-ink" : "text-subtle hover:text-ink"
        }`}
      >
        {label}
        <Icon size={11} className={isActive ? "" : "opacity-60"} />
      </button>
    </th>
  );
}

function RegisterRow({
  finding,
  submissionId,
  isExpanded,
  onToggle,
}: {
  finding: Finding;
  submissionId: string;
  isExpanded: boolean;
  onToggle: () => void;
}) {
  const decisionTone = DECISION_TONE[finding.decision] ?? DECISION_TONE.open;
  const sevTone = SEVERITY_TONE[finding.severity] ?? SEVERITY_TONE.advisory;
  // Split evidence by type so the citations column can show
  // Code (regulation) + Design (cited sheet) cleanly. Everything
  // else (project_observation, tool_lookup) is rolled into "Other".
  const regCitations = finding.evidence.filter(
    (e) => e.evidence_type === "regulation",
  );
  const designCitations = finding.evidence.filter(
    (e) => e.evidence_type === "design",
  );
  const otherCitations = finding.evidence.filter(
    (e) =>
      e.evidence_type !== "regulation" && e.evidence_type !== "design",
  );

  return (
    <>
      <tr
        className="group cursor-pointer hover:bg-secondary-soft/20"
        onClick={onToggle}
      >
        <td className="px-2 py-2.5 align-top text-muted">
          <button
            type="button"
            aria-label={isExpanded ? "Collapse row" : "Expand row"}
            onClick={(e) => {
              e.stopPropagation();
              onToggle();
            }}
            className="focus-ring rounded p-0.5 hover:text-ink"
          >
            {isExpanded ? (
              <ChevronDown size={13} />
            ) : (
              <ChevronRight size={13} />
            )}
          </button>
        </td>
        <td className="px-3 py-2.5 align-top font-mono text-[11.5px] text-secondary">
          <Link
            href={`/submissions/${submissionId}/review#finding-${finding.id}`}
            className="hover:underline"
            onClick={(e) => e.stopPropagation()}
          >
            {finding.issue_code}
          </Link>
        </td>
        <td className="px-3 py-2.5 align-top text-ink">
          <div className="font-medium leading-snug">{finding.title}</div>
          {!isExpanded ? (
            <div className="mt-0.5 line-clamp-2 text-[11.5px] leading-snug text-subtle">
              {finding.requirement_summary}
            </div>
          ) : null}
        </td>
        <td className="px-3 py-2.5 align-top text-[11.5px] text-subtle">
          {finding.discipline}
        </td>
        <td className="px-3 py-2.5 align-top">
          <span
            className={`inline-flex items-center rounded-full px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-wide ${sevTone}`}
          >
            {finding.severity}
          </span>
        </td>
        <td className="px-3 py-2.5 align-top text-[12px] tabular-nums text-ink">
          {Math.round((finding.confidence ?? 0) * 100)}%
        </td>
        <td className="px-3 py-2.5 align-top">
          <span
            className={`inline-flex items-center rounded-full px-2 py-0.5 text-[10.5px] font-semibold ${decisionTone.cls}`}
          >
            {decisionTone.label}
          </span>
          {finding.decision_reason && !isExpanded ? (
            <div className="mt-1 line-clamp-2 text-[11px] italic text-subtle">
              “{finding.decision_reason}”
            </div>
          ) : null}
        </td>
        <td className="px-3 py-2.5 align-top text-[11.5px] leading-snug">
          <CitationCell
            label="Code"
            items={regCitations}
            empty="—"
          />
          <div className="mt-1.5">
            <CitationCell
              label="Design"
              items={designCitations}
              empty="—"
            />
          </div>
        </td>
        <td className="px-3 py-2.5 align-top text-[12px] leading-5 text-ink/90">
          {!isExpanded ? (
            <div className="line-clamp-3">{finding.recommendation}</div>
          ) : (
            <div className="whitespace-pre-wrap">{finding.recommendation}</div>
          )}
        </td>
      </tr>
      {isExpanded ? (
        <tr className="bg-panel/20">
          <td className="px-2" />
          <td colSpan={8} className="px-3 py-3 text-[12.5px] leading-6">
            <ExpandedFindingDetail
              finding={finding}
              otherCitations={otherCitations}
            />
          </td>
        </tr>
      ) : null}
    </>
  );
}

function CitationCell({
  label,
  items,
  empty,
}: {
  label: string;
  items: Finding["evidence"];
  empty: string;
}) {
  if (items.length === 0) {
    return (
      <div className="text-[11px] text-muted">
        <span className="font-semibold uppercase tracking-wide text-muted">
          {label}:
        </span>{" "}
        {empty}
      </div>
    );
  }
  return (
    <div>
      <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">
        {label}
      </div>
      <ul className="mt-0.5 space-y-0.5">
        {items.slice(0, 3).map((e) => (
          <li key={e.id} className="text-[11.5px] text-ink/90">
            <span className="font-medium">{e.source_title}</span>
            {e.section_number ? (
              <span className="ml-1 font-mono text-[11px] text-secondary">
                §{e.section_number}
              </span>
            ) : null}
            {e.page_number != null ? (
              <span className="ml-1 text-[11px] text-subtle">
                p.{e.page_number}
              </span>
            ) : null}
          </li>
        ))}
        {items.length > 3 ? (
          <li className="text-[11px] italic text-muted">
            + {items.length - 3} more
          </li>
        ) : null}
      </ul>
    </div>
  );
}

/**
 * Full-detail panel rendered under an expanded row. Shows
 * applies_because, requirement_summary, gap_analysis, recommendation,
 * decision reason, plus any auxiliary citations (project observations,
 * tool lookups) that didn't fit in the inline citations cell.
 */
function ExpandedFindingDetail({
  finding,
  otherCitations,
}: {
  finding: Finding;
  otherCitations: Finding["evidence"];
}) {
  const sections: Array<[string, string | null | undefined]> = [
    ["Why this applies", finding.applies_because],
    ["Requirement", finding.requirement_summary],
    ["Gap analysis", finding.gap_analysis],
    ["Recommendation", finding.recommendation],
    ["Reasoning", finding.reasoning_summary],
    ["Decision reason", finding.decision_reason],
  ];
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      {sections.map(([label, body]) =>
        body && body.trim().length > 0 ? (
          <div
            key={label}
            className="rounded-md border border-line bg-surface px-3 py-2.5"
          >
            <div className="mb-1 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
              <BookOpen size={11} />
              {label}
            </div>
            <div className="whitespace-pre-wrap text-[12.5px] leading-6 text-ink/90">
              {body}
            </div>
          </div>
        ) : null,
      )}
      {otherCitations.length > 0 ? (
        <div className="rounded-md border border-line bg-surface px-3 py-2.5 lg:col-span-2">
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
            Other citations
          </div>
          <ul className="space-y-1 text-[11.5px] text-ink/90">
            {otherCitations.map((e) => (
              <li key={e.id}>
                <span className="rounded bg-panel px-1.5 py-0.5 font-mono text-[10.5px] text-secondary">
                  {e.evidence_type}
                </span>{" "}
                <span className="font-medium">{e.source_title}</span>
                {e.section_number ? (
                  <span className="ml-1 font-mono text-secondary">
                    §{e.section_number}
                  </span>
                ) : null}
                {e.page_number != null ? (
                  <span className="ml-1 text-subtle">p.{e.page_number}</span>
                ) : null}
                {e.snippet ? (
                  <div className="mt-0.5 whitespace-pre-wrap text-[11px] italic text-subtle">
                    {e.snippet}
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

// (eslint hint: keep the FindingDecisionKind import used somewhere so
// future additions can decision-by-decision render without re-importing.)
type _Used = FindingDecisionKind;
