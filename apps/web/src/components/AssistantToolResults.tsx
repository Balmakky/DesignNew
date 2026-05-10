"use client";

import { Fragment, useMemo, useState } from "react";
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileText,
  FolderOpen,
  Layers,
  PlayCircle,
  Sparkles,
} from "lucide-react";
import { submissionFilePageImageUrl } from "@/src/lib/api";

/**
 * Shared rich-content renderers for assistant tool results.
 *
 * Both the per-submission floating panel and the global /assistant
 * page use these — keeping them in one place means a new tool added
 * to the backend lands in both surfaces simultaneously.
 *
 * Each tool result has a ``ui_kind`` discriminator. Unknown kinds
 * fall back to a JSON dump so the tool surface degrades gracefully.
 */

export type ToolCall = {
  name: string;
  input: Record<string, unknown>;
  result: string;
  error?: boolean;
};

export function ToolCallCard({ call }: { call: ToolCall }) {
  const [open, setOpen] = useState(true);
  const parsed = useMemo<Record<string, unknown> | null>(() => {
    if (call.error) return null;
    try {
      return JSON.parse(call.result);
    } catch {
      return null;
    }
  }, [call.result, call.error]);

  const uiKind = (parsed?.ui_kind as string | undefined) ?? null;
  const isAction = uiKind === "action_result";

  return (
    <div
      className={`overflow-hidden rounded-lg border shadow-soft ${
        isAction
          ? "border-good/30 bg-good-soft/30"
          : "border-line bg-surface"
      }`}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="focus-ring flex w-full items-center gap-2 border-b border-line bg-panel/40 px-3 py-2 text-left text-[11.5px] font-semibold text-ink hover:bg-panel/60"
      >
        {isAction ? (
          <CheckCircle2 size={11} className="text-good" />
        ) : (
          <Bot size={11} className="text-secondary" />
        )}
        <span className="font-mono text-[10.5px] uppercase tracking-wide text-subtle">
          {call.name}
        </span>
        {call.error ? (
          <span className="ml-auto inline-flex items-center gap-1 text-[10.5px] text-risk">
            <AlertTriangle size={10} /> failed
          </span>
        ) : (
          <span className="ml-auto text-[10.5px] text-subtle">
            {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
          </span>
        )}
      </button>
      {open ? (
        <div className="px-3 py-3">
          {call.error ? (
            <p className="text-[12px] text-risk">{call.result}</p>
          ) : uiKind ? (
            <ToolResultRenderer uiKind={uiKind} data={parsed!} />
          ) : (
            <pre className="max-h-64 overflow-auto rounded bg-panel/40 p-2 text-[11px] text-ink">
              {call.result}
            </pre>
          )}
        </div>
      ) : null}
    </div>
  );
}

function ToolResultRenderer({
  uiKind,
  data,
}: {
  uiKind: string;
  data: Record<string, unknown>;
}) {
  switch (uiKind) {
    case "project_list":
      return <ProjectListResult data={data} />;
    case "submission_list":
      return <SubmissionListResult data={data} />;
    case "kb_folder_list":
      return <KbFolderListResult data={data} />;
    case "finding_list":
      return <FindingListResult data={data} />;
    case "finding_detail":
      return <FindingDetailResult data={data} />;
    case "findings_chart":
      return <FindingsChartResult data={data} />;
    case "par_summary":
      return <ParSummaryResult data={data} />;
    case "kb_results":
      return <KbResultsResult data={data} />;
    case "design_files":
      return <DesignFilesResult data={data} />;
    case "design_page":
      return <DesignPageResult data={data} />;
    case "review_run_list":
      return <ReviewRunListResult data={data} />;
    case "code_section_lookup":
      return <CodeSectionLookupResult data={data} />;
    case "action_result":
      return <ActionResultCard data={data} />;
    default:
      return (
        <pre className="max-h-64 overflow-auto rounded bg-panel/40 p-2 text-[11px] text-ink">
          {JSON.stringify(data, null, 2)}
        </pre>
      );
  }
}

const SEVERITY_TONE: Record<string, string> = {
  critical: "bg-alert/10 text-alert border-alert/30",
  high: "bg-risk-soft text-risk border-risk/30",
  medium: "bg-caution-soft text-caution border-caution/30",
  low: "bg-accent-blue/10 text-accent-blue border-accent-blue/30",
  advisory: "bg-panel text-subtle border-line",
};

// ---------------------------------------------------------------------------
// Cross-platform read renderers
// ---------------------------------------------------------------------------

function ProjectListResult({ data }: { data: Record<string, unknown> }) {
  const projects = (data.projects as Array<Record<string, unknown>>) || [];
  return (
    <div className="flex flex-col gap-1.5">
      <div className="text-[11.5px] text-subtle">{projects.length} project(s)</div>
      <ul className="flex flex-col gap-1.5">
        {projects.map((p) => (
          <li
            key={String(p.id)}
            className="flex items-center gap-2 rounded-md border border-hairline bg-surface px-2.5 py-2 text-[12px] text-ink"
          >
            <FolderOpen size={11} className="text-secondary" />
            <span className="truncate font-semibold">{String(p.name)}</span>
            {p.project_number ? (
              <span className="text-[10.5px] tabular-nums text-subtle">
                {String(p.project_number)}
              </span>
            ) : null}
            <span className="ml-auto rounded-full bg-panel px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-subtle">
              {String(p.phase)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function SubmissionListResult({ data }: { data: Record<string, unknown> }) {
  const submissions = (data.submissions as Array<Record<string, unknown>>) || [];
  return (
    <div className="flex flex-col gap-1.5">
      <div className="text-[11.5px] text-subtle">
        {submissions.length} submission(s)
      </div>
      <ul className="flex flex-col gap-1.5">
        {submissions.map((s) => (
          <li
            key={String(s.id)}
            className="rounded-md border border-hairline bg-surface px-2.5 py-2 text-[12px] text-ink"
          >
            <a
              href={`/submissions/${s.id}/review`}
              className="flex items-center gap-2 hover:text-secondary"
            >
              <Layers size={11} className="text-accent-blue" />
              <span className="truncate font-semibold">{String(s.label)}</span>
              {s.project_name ? (
                <span className="text-[10.5px] text-subtle">· {String(s.project_name)}</span>
              ) : null}
              <span className="ml-auto rounded-full bg-panel px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-subtle">
                {String(s.status)}
              </span>
            </a>
          </li>
        ))}
      </ul>
    </div>
  );
}

function KbFolderListResult({ data }: { data: Record<string, unknown> }) {
  const folders = (data.folders as Array<Record<string, unknown>>) || [];
  return (
    <ul className="flex flex-col gap-1.5">
      {folders.map((f) => (
        <li
          key={String(f.id)}
          className="flex items-center gap-2 rounded-md border border-hairline bg-surface px-2.5 py-2 text-[12px] text-ink"
        >
          <FolderOpen size={11} className="text-good" />
          <span className="truncate font-semibold">{String(f.name)}</span>
          {f.code_family ? (
            <span className="ml-auto rounded-full bg-good-soft px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-good">
              {String(f.code_family)}
            </span>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------------------
// Submission-scoped read renderers
// ---------------------------------------------------------------------------

function FindingListResult({ data }: { data: Record<string, unknown> }) {
  const findings = (data.findings as Array<Record<string, unknown>>) || [];
  const submissionId = String(data.submission_id || "");
  return (
    <div className="flex flex-col gap-2">
      <div className="text-[11.5px] text-subtle">
        {findings.length} finding(s)
        {data.submission_label ? ` · ${String(data.submission_label)}` : ""}
        {data.section_number ? ` · §${String(data.section_number)}` : ""}
      </div>
      <ul className="flex flex-col gap-1.5">
        {findings.map((f) => (
          <li key={String(f.id)}>
            <a
              href={`/submissions/${submissionId}/review#${f.issue_code}`}
              className="focus-ring flex items-center gap-2 rounded-md border border-hairline bg-surface px-2.5 py-2 text-[12px] text-ink transition-colors hover:border-secondary hover:bg-panel/40"
            >
              <span className="font-mono text-[10.5px] text-subtle">
                {String(f.issue_code)}
              </span>
              <span
                className={`rounded-full border px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide ${
                  SEVERITY_TONE[String(f.severity)] || SEVERITY_TONE.advisory
                }`}
              >
                {String(f.severity)}
              </span>
              <span className="truncate">{String(f.title)}</span>
              <span className="ml-auto shrink-0 text-[10.5px] tabular-nums text-subtle">
                {Math.round(Number(f.confidence) * 100)}%
              </span>
            </a>
          </li>
        ))}
      </ul>
    </div>
  );
}

function FindingDetailResult({ data }: { data: Record<string, unknown> }) {
  const issue = (data.issue as Record<string, unknown>) || {};
  const submissionId = String(data.submission_id || issue.submission_id || "");
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-[10.5px] text-subtle">
          {String(issue.issue_code)}
        </span>
        <span
          className={`rounded-full border px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide ${
            SEVERITY_TONE[String(issue.severity)] || SEVERITY_TONE.advisory
          }`}
        >
          {String(issue.severity)}
        </span>
        <span className="text-[10.5px] text-subtle">
          {String(issue.discipline)}
        </span>
      </div>
      <div className="text-[13px] font-semibold text-ink">
        {String(issue.title)}
      </div>
      <Section label="Requirement" body={String(issue.requirement_summary || "")} />
      <Section label="Gap" body={String(issue.gap_analysis || "")} />
      <Section label="Recommendation" body={String(issue.recommendation || "")} />
      {submissionId ? (
        <a
          href={`/submissions/${submissionId}/review#${issue.issue_code}`}
          className="focus-ring inline-flex w-fit items-center gap-1 rounded-md border border-line bg-surface px-2 py-1 text-[11px] font-semibold text-ink hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
        >
          Open in reviewer →
        </a>
      ) : null}
    </div>
  );
}

function Section({ label, body }: { label: string; body: string }) {
  if (!body) return null;
  return (
    <div>
      <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {label}
      </div>
      <p className="mt-0.5 text-[12.5px] leading-5 text-ink/90">{body}</p>
    </div>
  );
}

function FindingsChartResult({ data }: { data: Record<string, unknown> }) {
  const total = Number(data.total ?? 0);
  const bySeverity = (data.by_severity as Record<string, number>) || {};
  const order = ["critical", "high", "medium", "low", "advisory"];
  const max = Math.max(1, ...Object.values(bySeverity));
  return (
    <div className="flex flex-col gap-2">
      <div className="text-[11.5px] text-subtle">
        {total} total finding(s)
        {data.submission_label ? ` · ${String(data.submission_label)}` : ""}
      </div>
      <div className="flex flex-col gap-1.5">
        {order.map((sev) => {
          const v = bySeverity[sev] || 0;
          const pct = (v / max) * 100;
          return (
            <div key={sev} className="flex items-center gap-2">
              <span
                className={`w-16 shrink-0 rounded-full border px-1.5 py-0.5 text-center text-[9.5px] font-semibold uppercase tracking-wide ${
                  SEVERITY_TONE[sev] || SEVERITY_TONE.advisory
                }`}
              >
                {sev}
              </span>
              <div className="relative h-4 flex-1 overflow-hidden rounded-full bg-panel">
                <div
                  className={`h-full ${
                    sev === "critical"
                      ? "bg-alert"
                      : sev === "high"
                        ? "bg-risk"
                        : sev === "medium"
                          ? "bg-caution"
                          : sev === "low"
                            ? "bg-accent-blue"
                            : "bg-subtle"
                  }`}
                  style={{ width: `${pct}%` }}
                />
              </div>
              <span className="w-8 shrink-0 text-right text-[11px] tabular-nums text-subtle">
                {v}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function ParSummaryResult({ data }: { data: Record<string, unknown> }) {
  if (data.exists === false) {
    return (
      <p className="text-[12px] text-subtle">
        No PAR has been filled in for this submission yet.
      </p>
    );
  }
  const fields: Array<[string, unknown]> = [
    ["Occupancy", data.occupancy],
    ["Construction", data.construction_type],
    ["Sprinklered", data.sprinklered],
    ["Stories", data.stories],
    ["Height (ft)", data.height_ft],
    ["Area (sq ft)", data.area_sqft],
    ["Fire separation (ft)", data.fire_separation_ft],
    ["Hazmat", data.hazardous_materials ? "yes" : "no"],
    ["Status", data.status],
  ];
  return (
    <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-[12px]">
      {fields.map(([k, v]) => (
        <Fragment key={k}>
          <dt className="text-subtle">{k}</dt>
          <dd className="font-semibold text-ink">
            {v == null || v === "" ? "—" : String(v)}
          </dd>
        </Fragment>
      ))}
    </dl>
  );
}

function KbResultsResult({ data }: { data: Record<string, unknown> }) {
  const results = (data.results as Array<Record<string, unknown>>) || [];
  return (
    <div className="flex flex-col gap-2">
      <div className="text-[11.5px] text-subtle">
        {results.length} hit(s) for &ldquo;{String(data.query)}&rdquo;
      </div>
      <ul className="flex flex-col gap-1.5">
        {results.map((r, i) => (
          <li
            key={i}
            className="rounded-md border border-hairline bg-surface px-2.5 py-2 text-[12px] text-ink"
          >
            <div className="flex flex-wrap items-center gap-2">
              <FileText size={11} className="text-muted" />
              <span className="font-semibold">{String(r.title)}</span>
              {r.section_number ? (
                <span className="text-[10.5px] tabular-nums text-subtle">
                  § {String(r.section_number)}
                </span>
              ) : null}
              {r.page_number ? (
                <span className="text-[10.5px] tabular-nums text-subtle">
                  p.{String(r.page_number)}
                </span>
              ) : null}
            </div>
            <p className="mt-1 line-clamp-3 text-[11.5px] leading-5 text-subtle">
              {String(r.snippet)}
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
}

function DesignFilesResult({ data }: { data: Record<string, unknown> }) {
  const files = (data.files as Array<Record<string, unknown>>) || [];
  return (
    <ul className="flex flex-col gap-1.5">
      {files.map((f) => (
        <li
          key={String(f.id)}
          className="flex items-center gap-2 rounded-md border border-hairline bg-surface px-2.5 py-2 text-[12px] text-ink"
        >
          <Layers size={11} className="text-accent-blue" />
          <span className="truncate font-semibold">{String(f.filename)}</span>
          <span className="ml-auto shrink-0 text-[10.5px] text-subtle">
            {String(f.role)} · {String(f.page_count)} page(s)
          </span>
        </li>
      ))}
    </ul>
  );
}

function DesignPageResult({ data }: { data: Record<string, unknown> }) {
  const fileId = String(data.file_id);
  const submissionId = String(data.submission_id);
  const page = Number(data.page_number) || 1;
  const src = submissionFilePageImageUrl(submissionId, fileId, page);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2 text-[11.5px] text-subtle">
        <FileText size={11} className="text-accent-blue" />
        <span className="truncate font-semibold text-ink">
          {String(data.filename)}
        </span>
        <span className="tabular-nums">page {page}</span>
      </div>
      <div className="overflow-hidden rounded-md border border-line bg-panel/40">
        <img
          src={src}
          alt={`${data.filename} page ${page}`}
          className="block w-full"
        />
      </div>
    </div>
  );
}

function ReviewRunListResult({ data }: { data: Record<string, unknown> }) {
  const runs = (data.runs as Array<Record<string, unknown>>) || [];
  return (
    <ul className="flex flex-col gap-1.5">
      {runs.map((r) => (
        <li
          key={String(r.id)}
          className="rounded-md border border-hairline bg-surface px-2.5 py-2 text-[12px] text-ink"
        >
          <div className="flex flex-wrap items-center gap-2">
            <PlayCircle size={11} className="text-secondary" />
            <span className="font-mono text-[10.5px] text-subtle">
              {String(r.id).slice(0, 8)}
            </span>
            <span
              className={`rounded-full px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide ${
                r.status === "completed"
                  ? "bg-good-soft text-good"
                  : r.status === "failed"
                    ? "bg-risk-soft text-risk"
                    : "bg-caution-soft text-caution"
              }`}
            >
              {String(r.status)}
            </span>
            <span className="text-[10.5px] text-subtle">
              {String(r.issue_count)} finding(s)
            </span>
          </div>
          {r.error_message ? (
            <p className="mt-1 text-[11px] text-risk">
              {String(r.error_message)}
            </p>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------------------
// Code section lookup — verbatim KB clause fetch
// ---------------------------------------------------------------------------

function CodeSectionLookupResult({ data }: { data: Record<string, unknown> }) {
  const found = data.found === true;
  if (!found) {
    return (
      <p className="text-[12px] text-subtle">
        Section{" "}
        <span className="font-mono">{String(data.section ?? "?")}</span> not
        found in {String(data.code ?? "the requested code")}.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
        <span className="rounded-md bg-secondary/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-secondary">
          {String(data.code ?? "")} § {String(data.section_number ?? "")}
        </span>
        {data.section_title ? (
          <span className="font-semibold text-ink">
            {String(data.section_title)}
          </span>
        ) : null}
        {data.page ? (
          <span className="ml-auto tabular-nums text-subtle">
            p.{String(data.page)}
          </span>
        ) : null}
      </div>
      <div className="rounded-md border border-hairline bg-panel/30 px-3 py-2 text-[12.5px] leading-6 text-ink whitespace-pre-wrap">
        {String(data.text ?? "").trim()}
      </div>
      {data.source_title ? (
        <div className="flex items-center gap-1.5 text-[11px] text-subtle">
          <FileText size={10} className="text-muted" />
          {String(data.source_title)}
        </div>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Action result card — green border + ✓ to make state-changing ops obvious
// ---------------------------------------------------------------------------

function ActionResultCard({ data }: { data: Record<string, unknown> }) {
  const ok = data.ok === true;
  return (
    <div className="flex items-start gap-2">
      <span
        className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full ${
          ok ? "bg-good text-white" : "bg-risk text-white"
        }`}
      >
        {ok ? <CheckCircle2 size={11} /> : <AlertTriangle size={11} />}
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[12.5px] font-semibold text-ink">
          {ok ? "Action completed" : "Action failed"}
        </div>
        <p className="mt-0.5 text-[12px] leading-5 text-ink/85">
          {String(data.summary || "")}
        </p>
      </div>
    </div>
  );
}
