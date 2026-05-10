"use client";

import {
  AlertTriangle,
  CheckCircle2,
  Database,
  Layers,
  Loader2,
  Sparkles,
  XCircle,
} from "lucide-react";
import type { KbDocument } from "@/src/lib/types";

/**
 * Per-folder coverage rollup.
 *
 * The single most useful question a KB operator asks: "is everything
 * in this folder actually ingested cleanly?". Before this card, the
 * answer required clicking into every document and reading its
 * Ingest health panel. Now it's at the top of the folder view as a
 * single-glance summary.
 *
 * All numbers are derived client-side from the documents already in
 * state — no extra fetches. The aggregation walks the latest version
 * of each document and counts:
 *
 *   - documents healthy / needs-reingest / failed / in-flight
 *   - hashed-embedding fallbacks (a silent failure that breaks RAG)
 *   - vision-extractor model usage (Gemini Flash vs Pro, Anthropic
 *     fallbacks, PyMuPDF-only) so the operator can spot when
 *     escalations spike or when a doc stayed fully on the cheap path
 *   - batch errors aggregated across all versions
 *
 * Mode-aware: regulation folders also surface requirement coverage
 * (chunks vs requirements), since "chunks but no requirements"
 * usually means the LLM extraction step skipped the document.
 */

type CoverageStats = {
  total: number;
  healthy: number;
  needsReingest: number;
  failed: number;
  inFlight: number;
  noRequirements: number;
  hashedEmbeddings: number;
  llmDisabled: number;
  batchErrors: number;
  modelCounts: Record<string, number>;
  escalations: number;
  totalChunks: number;
  totalRequirements: number;
};

function aggregate(documents: KbDocument[]): CoverageStats {
  const stats: CoverageStats = {
    total: documents.length,
    healthy: 0,
    needsReingest: 0,
    failed: 0,
    inFlight: 0,
    noRequirements: 0,
    hashedEmbeddings: 0,
    llmDisabled: 0,
    batchErrors: 0,
    modelCounts: {},
    escalations: 0,
    totalChunks: 0,
    totalRequirements: 0,
  };

  for (const doc of documents) {
    // Latest version is what the user sees in the doc-row health pill;
    // we use the same as the source of truth here.
    const v = doc.versions[0];
    if (!v) continue;

    switch (v.ingest_health) {
      case "healthy":
        stats.healthy += 1;
        break;
      case "needs_re_ingest":
        stats.needsReingest += 1;
        break;
      case "failed":
        stats.failed += 1;
        break;
      case "queued":
      case "running":
        stats.inFlight += 1;
        break;
      case "no_requirements":
        stats.noRequirements += 1;
        break;
    }

    stats.totalChunks += v.chunk_count ?? 0;
    stats.totalRequirements += v.requirement_count ?? 0;

    const meta = (v.metadata_json ?? {}) as Record<string, unknown>;
    const provider =
      typeof meta.embedding_provider === "string" ? meta.embedding_provider : "";
    if (provider.startsWith("hashed")) stats.hashedEmbeddings += 1;
    if (meta.llm_enabled === false) stats.llmDisabled += 1;
    if (typeof meta.batch_error_count === "number") {
      stats.batchErrors += meta.batch_error_count as number;
    }
    if (typeof meta.extractor_escalation_count === "number") {
      stats.escalations += meta.extractor_escalation_count as number;
    }
    const modelCounts = meta.extractor_model_counts;
    if (modelCounts && typeof modelCounts === "object") {
      for (const [model, count] of Object.entries(modelCounts as Record<string, number>)) {
        stats.modelCounts[model] = (stats.modelCounts[model] ?? 0) + count;
      }
    }
  }

  return stats;
}

const SHORT_MODEL: (m: string) => string = (m) =>
  m
    .replace(/^claude-/, "")
    .replace(/-\d{8}$/, "")
    .replace(/^gemini-/, "gemini ");

export function FolderCoverageCard({
  documents,
  folderKind,
}: {
  documents: KbDocument[];
  folderKind: "regulation" | "smart_rag";
}) {
  const stats = aggregate(documents);
  const issuesPresent =
    stats.needsReingest +
      stats.failed +
      stats.hashedEmbeddings +
      stats.llmDisabled +
      stats.batchErrors >
    0;

  const modeLabel =
    folderKind === "regulation" ? "Regulations → Rules" : "Smart RAG";

  return (
    <section className="rounded-lg border border-line bg-surface shadow-soft">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
        <div>
          <div className="text-[10.5px] font-semibold uppercase tracking-[0.12em] text-subtle">
            Ingestion coverage
          </div>
          <div className="mt-0.5 text-[13px] text-ink">
            <span className="font-semibold">{modeLabel}</span>
            <span className="text-subtle"> · {stats.total} documents</span>
          </div>
        </div>
        <span
          className={`rounded-full px-2.5 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] ${
            issuesPresent
              ? "bg-caution-soft text-caution"
              : stats.inFlight > 0
                ? "bg-accent-blue/10 text-accent-blue"
                : "bg-good-soft text-good"
          }`}
        >
          {issuesPresent
            ? `${stats.needsReingest + stats.failed} need attention`
            : stats.inFlight > 0
              ? `${stats.inFlight} in flight`
              : "All clear"}
        </span>
      </header>

      <div className="grid grid-cols-2 gap-x-5 gap-y-3 px-4 py-3 md:grid-cols-4">
        <Stat
          icon={<CheckCircle2 size={12} />}
          tone="good"
          label="Healthy"
          value={stats.healthy}
          total={stats.total}
        />
        <Stat
          icon={<AlertTriangle size={12} />}
          tone={stats.needsReingest > 0 ? "caution" : "muted"}
          label="Needs re-ingest"
          value={stats.needsReingest}
          total={stats.total}
        />
        <Stat
          icon={<XCircle size={12} />}
          tone={stats.failed > 0 ? "risk" : "muted"}
          label="Failed"
          value={stats.failed}
          total={stats.total}
        />
        <Stat
          icon={<Loader2 size={12} className={stats.inFlight > 0 ? "animate-spin" : ""} />}
          tone={stats.inFlight > 0 ? "accent" : "muted"}
          label="In flight"
          value={stats.inFlight}
          total={stats.total}
        />
      </div>

      <div className="grid grid-cols-1 gap-x-5 gap-y-2 border-t border-line/70 px-4 py-3 md:grid-cols-2">
        {/* Embedding health */}
        <Row
          icon={<Database size={11} />}
          label="Embeddings"
          good={stats.hashedEmbeddings === 0}
          detail={
            stats.hashedEmbeddings === 0
              ? "All real (OpenAI text-embedding-3-large)"
              : `${stats.hashedEmbeddings} doc(s) on hashed placeholder — retrieval unreliable`
          }
        />
        <Row
          icon={<Sparkles size={11} />}
          label="Extractor LLM"
          good={stats.llmDisabled === 0}
          detail={
            stats.llmDisabled === 0
              ? folderKind === "regulation"
                ? "Active on every doc — clauses extracted"
                : "Vision OCR ran on every doc"
              : `${stats.llmDisabled} doc(s) ingested with LLM disabled`
          }
        />
        {folderKind === "regulation" ? (
          <Row
            icon={<Layers size={11} />}
            label="Requirements"
            good={stats.noRequirements === 0 && stats.totalRequirements > 0}
            detail={
              stats.totalRequirements === 0
                ? "0 extracted — re-ingest with LLM enabled"
                : `${stats.totalRequirements.toLocaleString()} extracted across ${stats.totalChunks.toLocaleString()} chunks`
            }
          />
        ) : (
          <Row
            icon={<Layers size={11} />}
            label="Chunks"
            good={stats.totalChunks > 0}
            detail={
              stats.totalChunks === 0
                ? "0 chunks indexed — ingestion likely failed"
                : `${stats.totalChunks.toLocaleString()} indexed for retrieval`
            }
          />
        )}
        <Row
          icon={<AlertTriangle size={11} />}
          label="Batch errors"
          good={stats.batchErrors === 0}
          detail={
            stats.batchErrors === 0
              ? "No silent failures during extraction"
              : `${stats.batchErrors} batch error(s) across the folder`
          }
        />
      </div>

      {Object.keys(stats.modelCounts).length > 0 ? (
        <div className="border-t border-line/70 px-4 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
            Vision routing
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[11.5px]">
            {Object.entries(stats.modelCounts)
              .sort((a, b) => b[1] - a[1])
              .map(([model, count]) => (
                <span
                  key={model}
                  className="inline-flex items-center gap-1 rounded-full border border-line bg-panel/50 px-2 py-0.5 text-ink"
                >
                  <span className="font-medium">{SHORT_MODEL(model)}</span>
                  <span className="tabular-nums text-subtle">{count} pages</span>
                </span>
              ))}
            {stats.escalations > 0 ? (
              <span className="rounded-full bg-caution-soft px-2 py-0.5 text-[11px] font-semibold text-caution">
                {stats.escalations} escalations
              </span>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}

function Stat({
  icon,
  tone,
  label,
  value,
  total,
}: {
  icon: React.ReactNode;
  tone: "good" | "caution" | "risk" | "accent" | "muted";
  label: string;
  value: number;
  total: number;
}) {
  const toneClass =
    tone === "good"
      ? "text-good"
      : tone === "caution"
        ? "text-caution"
        : tone === "risk"
          ? "text-risk"
          : tone === "accent"
            ? "text-accent-blue"
            : "text-muted";
  return (
    <div>
      <div className="flex items-center gap-1.5 text-[10.5px] uppercase tracking-[0.1em] text-subtle">
        <span className={toneClass}>{icon}</span>
        {label}
      </div>
      <div className="mt-0.5 flex items-baseline gap-1">
        <span className={`text-[20px] font-semibold tabular-nums ${toneClass}`}>
          {value}
        </span>
        <span className="text-[11px] text-subtle">/ {total}</span>
      </div>
    </div>
  );
}

function Row({
  icon,
  label,
  good,
  detail,
}: {
  icon: React.ReactNode;
  label: string;
  good: boolean;
  detail: string;
}) {
  return (
    <div className="flex items-start gap-2">
      <span
        className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded ${
          good ? "bg-good-soft text-good" : "bg-caution-soft text-caution"
        }`}
      >
        {icon}
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[11.5px] font-semibold text-ink">{label}</div>
        <div className="text-[11px] leading-5 text-subtle">{detail}</div>
      </div>
    </div>
  );
}
