"use client";

import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, FileText, Layers, ListTree } from "lucide-react";
import { api } from "@/src/lib/api";
import type { KbChunk, KbDocument, KbRequirement } from "@/src/lib/types";
import {
  Badge,
  ButtonLink,
  EmptyState,
  PageShell,
  Panel,
  ScoreBar,
  SectionHeading,
  StatusPill,
  Tabs,
  type TabDef,
} from "@/src/components/ui";

type Tab = "chunks" | "requirements";

export default function KbDocumentPage({
  params,
}: {
  params: { id: string };
}) {
  const [document, setDocument] = useState<KbDocument | null>(null);
  const [chunks, setChunks] = useState<KbChunk[]>([]);
  const [requirements, setRequirements] = useState<KbRequirement[]>([]);
  const [tab, setTab] = useState<Tab>("chunks");
  const [chunkFilter, setChunkFilter] = useState("");

  useEffect(() => {
    async function load() {
      const doc = await api.document(params.id);
      setDocument(doc);
      const versionId = doc.current_version_id ?? doc.versions[0]?.id;
      if (versionId) {
        const [chunkData, reqData] = await Promise.all([
          api.chunks(versionId),
          api.requirements(versionId),
        ]);
        setChunks(chunkData);
        setRequirements(reqData);
      }
    }
    load();
  }, [params.id]);

  const filteredChunks = useMemo(() => {
    if (!chunkFilter.trim()) return chunks;
    const needle = chunkFilter.toLowerCase();
    return chunks.filter(
      (c) =>
        c.text.toLowerCase().includes(needle) ||
        c.section_number?.toLowerCase().includes(needle) ||
        c.section_title?.toLowerCase().includes(needle),
    );
  }, [chunks, chunkFilter]);

  if (!document) {
    return (
      <PageShell title="KB document" eyebrow="Loading">
        <Panel padded>
          <div className="text-sm text-subtle">Loading…</div>
        </Panel>
      </PageShell>
    );
  }

  const currentVersion =
    document.versions.find((v) => v.id === document.current_version_id) ??
    document.versions[0] ??
    null;

  const tabs: TabDef<Tab>[] = [
    { key: "chunks", label: "Parsed chunks", count: chunks.length },
    {
      key: "requirements",
      label: "Requirements",
      count: requirements.length,
    },
  ];

  return (
    <PageShell
      title={document.title}
      eyebrow="Knowledge base document"
      crumbs={[
        { href: "/kb", label: "Knowledge base" },
        { label: document.title },
      ]}
      width="wide"
      actions={
        <ButtonLink href="/kb" tone="neutral" size="sm">
          <ArrowLeft size={14} />
          Back to KB
        </ButtonLink>
      }
    >
      <div className="grid gap-5 lg:grid-cols-[340px_minmax(0,1fr)]">
        {/* Left rail — versions and metadata */}
        <div className="grid gap-4">
          <Panel padded tone="raised">
            <div className="flex items-start gap-3">
              <span className="grid h-9 w-9 place-items-center rounded-md bg-brand-soft text-brand">
                <FileText size={16} />
              </span>
              <div className="min-w-0 flex-1">
                <div className="text-[11px] font-semibold uppercase tracking-[0.12em] text-subtle">
                  Document
                </div>
                <div className="mt-0.5 truncate text-sm font-semibold text-ink">
                  {document.title}
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1.5">
                  {document.code_family ? (
                    <Badge tone="brand" mono>
                      {document.code_family}
                    </Badge>
                  ) : null}
                  {currentVersion ? (
                    <Badge tone="neutral" mono>
                      {currentVersion.version_label}
                    </Badge>
                  ) : null}
                </div>
              </div>
            </div>

            {currentVersion?.metadata_json ? (
              <>
                <div className="mt-4 grid grid-cols-2 gap-2">
                  <MetaTile
                    label="Chunks"
                    value={
                      typeof (
                        currentVersion.metadata_json as {
                          chunk_count?: unknown;
                        }
                      ).chunk_count === "number"
                        ? (
                            currentVersion.metadata_json as {
                              chunk_count: number;
                            }
                          ).chunk_count
                        : chunks.length
                    }
                  />
                  <MetaTile
                    label="Requirements"
                    value={
                      typeof (
                        currentVersion.metadata_json as {
                          requirement_count?: unknown;
                        }
                      ).requirement_count === "number"
                        ? (
                            currentVersion.metadata_json as {
                              requirement_count: number;
                            }
                          ).requirement_count
                        : requirements.length
                    }
                  />
                </div>
                <IngestHealth
                  metadata={currentVersion.metadata_json}
                  versionStatus={currentVersion.status}
                />
              </>
            ) : null}
          </Panel>

          <Panel padded>
            <SectionHeading
              title="Versions"
              caption="Each upload creates a new version."
              dense
            />
            <div className="grid gap-2">
              {document.versions.map((version) => (
                <div
                  key={version.id}
                  className={`rounded-md border px-3 py-2.5 text-sm ${
                    version.id === document.current_version_id
                      ? "border-brand/30 bg-brand-soft/50"
                      : "border-hairline bg-surface"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-ink">
                      {version.version_label}
                    </span>
                    <StatusPill value={version.status} dot />
                  </div>
                  <div className="mt-1 truncate text-[11px] text-subtle">
                    {version.source_filename}
                  </div>
                </div>
              ))}
            </div>
          </Panel>
        </div>

        {/* Right pane — tabbed content */}
        <Panel padded>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <Tabs tabs={tabs} active={tab} onChange={(k) => setTab(k)} />
            {tab === "chunks" ? (
              <input
                type="search"
                placeholder="Filter chunks…"
                value={chunkFilter}
                onChange={(e) => setChunkFilter(e.target.value)}
                className="w-56 rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12px] text-ink placeholder:text-muted focus:outline-none"
              />
            ) : null}
          </div>

          {tab === "chunks" ? (
            <div className="thin-scroll grid max-h-[72vh] gap-2 overflow-y-auto pr-1">
              {filteredChunks.map((chunk) => (
                <article
                  key={chunk.id}
                  className="rounded-md border border-hairline bg-surface px-4 py-3 shadow-soft"
                >
                  <div className="mb-1.5 flex items-center justify-between text-[11px] text-subtle">
                    <span className="inline-flex items-center gap-1.5 font-mono">
                      <Layers size={11} className="text-faint" />
                      {chunk.section_number || `Chunk ${chunk.chunk_index + 1}`}
                      {chunk.section_title ? (
                        <span className="text-muted">· {chunk.section_title}</span>
                      ) : null}
                    </span>
                    <span className="tabular-nums">
                      {chunk.page_number ? `p.${chunk.page_number}` : "—"}
                    </span>
                  </div>
                  <p className="whitespace-pre-wrap text-[13px] leading-6 text-ink">
                    {chunk.text}
                  </p>
                </article>
              ))}
              {filteredChunks.length === 0 ? (
                <EmptyState
                  tone="compact"
                  title={chunkFilter ? "No chunks match that filter" : "No chunks yet"}
                  body={
                    chunkFilter
                      ? "Try a different phrase or section number."
                      : "Chunks will appear here once ingestion completes."
                  }
                  icon={<Layers size={16} />}
                />
              ) : null}
            </div>
          ) : (
            <div className="thin-scroll grid max-h-[72vh] gap-2 overflow-y-auto pr-1">
              {requirements.map((req) => (
                <article
                  key={req.id}
                  className="rounded-md border border-hairline bg-surface px-4 py-3 shadow-soft"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <Badge tone="accent" mono>
                          {req.requirement_key}
                        </Badge>
                      </div>
                      <p className="mt-2 text-[13px] leading-6 text-ink">
                        {req.summary}
                      </p>
                    </div>
                    <div className="shrink-0">
                      <ScoreBar score={req.confidence} label="conf" />
                    </div>
                  </div>
                </article>
              ))}
              {requirements.length === 0 ? (
                <EmptyState
                  tone="compact"
                  title="No requirements extracted"
                  body="Requirement candidates are extracted during ingestion. Re-ingest the pack if this list stays empty."
                  icon={<ListTree size={16} />}
                />
              ) : null}
            </div>
          )}
        </Panel>
      </div>
    </PageShell>
  );
}

function MetaTile({
  label,
  value,
}: {
  label: string;
  value: number | string;
}) {
  return (
    <div className="rounded-md border border-hairline bg-panel/50 px-3 py-2">
      <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
        {label}
      </div>
      <div className="mt-0.5 text-lg font-semibold tabular-nums text-ink">
        {typeof value === "number" ? value.toLocaleString() : value}
      </div>
    </div>
  );
}

/**
 * Surface ingest health from the version metadata so a glance at a
 * document tells the user whether it's safe to rely on for review.
 *
 * Three visible signals:
 *   - HEALTHY pill: ingestion completed, LLM was on, real embeddings
 *     were used, no batch errors recorded.
 *   - WARNING pill: ingest finished but with caveats (LLM was off,
 *     hashed embeddings, or partial batch failures). Document still
 *     loads but retrieval / requirement-extraction quality is degraded.
 *   - The underlying metadata fields are listed below the pill so
 *     anyone debugging can see exactly what went wrong without grepping
 *     postgres.
 */
function IngestHealth({
  metadata,
  versionStatus,
}: {
  metadata: Record<string, unknown>;
  versionStatus?: string;
}) {
  // While the version is mid-ingest, metadata isn't populated yet —
  // fields like `llm_enabled`, `embedding_provider`, `extractor` are
  // missing because they're written at the end of the run. Showing
  // "LLM disabled" / "Needs re-ingest" in that state is misleading.
  // Render a calm "Ingestion in progress" state instead.
  const isInProgress =
    versionStatus === "running" || versionStatus === "queued";
  if (isInProgress) {
    return <IngestInProgressCard status={versionStatus as "running" | "queued"} />;
  }
  if (versionStatus === "failed") {
    return <IngestFailedCard metadata={metadata} />;
  }

  const healthy = metadata.ingest_healthy === true;
  const llmEnabled = metadata.llm_enabled === true;
  const provider =
    typeof metadata.embedding_provider === "string"
      ? metadata.embedding_provider
      : "unknown";
  const usedHashedEmbeddings = provider.startsWith("hashed");
  const errorCount =
    typeof metadata.batch_error_count === "number"
      ? metadata.batch_error_count
      : 0;
  const llmProvider =
    typeof metadata.llm_provider === "string" ? metadata.llm_provider : "—";
  const extractor =
    typeof metadata.extractor === "string" ? metadata.extractor : "—";

  // The pill summarises the document's trustworthiness at a glance —
  // anything that would degrade review accuracy flips it amber.
  const showWarning =
    !healthy || !llmEnabled || usedHashedEmbeddings || errorCount > 0;

  const modelCounts =
    typeof metadata.extractor_model_counts === "object" &&
    metadata.extractor_model_counts !== null
      ? (metadata.extractor_model_counts as Record<string, number>)
      : null;
  const escalationCount =
    typeof metadata.extractor_escalation_count === "number"
      ? metadata.extractor_escalation_count
      : 0;

  return (
    <div className="mt-3 rounded-md border border-hairline bg-panel/50 px-3 py-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
          Ingest health
        </div>
        <span
          className={`rounded-full px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] ${
            showWarning
              ? "bg-caution-soft text-caution"
              : "bg-good-soft text-good"
          }`}
        >
          {showWarning ? "Needs re-ingest" : "Healthy"}
        </span>
      </div>
      <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-[11.5px]">
        <dt className="text-subtle">Extractor</dt>
        <dd className="truncate font-mono text-[11px] text-ink">{extractor}</dd>
        <dt className="text-subtle">LLM</dt>
        <dd className="truncate font-mono text-[11px] text-ink">
          {llmEnabled ? llmProvider : "disabled"}
        </dd>
        <dt className="text-subtle">Embeddings</dt>
        <dd
          className={`truncate font-mono text-[11px] ${
            usedHashedEmbeddings ? "text-risk" : "text-ink"
          }`}
        >
          {provider}
          {usedHashedEmbeddings ? " (fake)" : ""}
        </dd>
        {errorCount > 0 ? (
          <>
            <dt className="text-subtle">Batch errors</dt>
            <dd className="font-mono text-[11px] text-risk">{errorCount}</dd>
          </>
        ) : null}
        {modelCounts && Object.keys(modelCounts).length > 0 ? (
          <>
            <dt className="text-subtle">Page routing</dt>
            <dd className="font-mono text-[11px] text-ink">
              {Object.entries(modelCounts)
                .map(([model, count]) => {
                  // Trim long model strings like
                  // "claude-haiku-4-5-20251001" → "haiku-4-5".
                  const short = model
                    .replace(/^claude-/, "")
                    .replace(/-\d{8}$/, "");
                  return `${count} on ${short}`;
                })
                .join(", ")}
              {escalationCount > 0 ? (
                <span className="ml-1 text-caution">
                  ({escalationCount} escalated)
                </span>
              ) : null}
            </dd>
          </>
        ) : null}
      </dl>
      {showWarning ? (
        <p className="mt-2 text-[11.5px] leading-5 text-subtle">
          {usedHashedEmbeddings
            ? "Hashed embeddings are deterministic placeholders — retrieval against this document is essentially random. Re-ingest to regenerate with the configured embedding provider."
            : !llmEnabled
              ? "LLM extraction was disabled at ingest time, so no normative requirements were extracted. Re-ingest with the API key configured."
              : "One or more extraction batches failed silently during ingest. Re-ingest the document to recover missing requirements."}
        </p>
      ) : null}
    </div>
  );
}

/**
 * Calm "ingestion in progress" card. The metadata fields aren't
 * populated until the run completes, so showing the regular health
 * panel mid-run reads as "LLM disabled, embeddings unknown" — which is
 * just wrong. This card replaces it while status is queued/running.
 *
 * If the worker has clearly stalled (laptop slept, container died) the
 * task-claim sweep on the worker side recovers it after 20 min — we
 * don't need to surface that here, because either the run completes
 * (panel switches to the real health view) or the user re-ingests.
 */
function IngestInProgressCard({ status }: { status: "running" | "queued" }) {
  return (
    <div className="mt-3 rounded-md border border-secondary/30 bg-secondary-soft/40 px-3 py-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
          Ingest health
        </div>
        <span className="inline-flex items-center gap-1.5 rounded-full bg-secondary px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-white">
          <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-white" />
          {status === "running" ? "Ingesting" : "Queued"}
        </span>
      </div>
      <p className="mt-2 text-[11.5px] leading-5 text-subtle">
        {status === "running"
          ? "The worker is currently extracting chunks and requirements. The full health breakdown (extractor, LLM, embeddings) will appear here once the run finishes."
          : "Waiting in the worker queue. Pages render and chunks appear once a worker picks this version up."}
      </p>
    </div>
  );
}

function IngestFailedCard({
  metadata,
}: {
  metadata: Record<string, unknown>;
}) {
  const errorCount =
    typeof metadata.batch_error_count === "number"
      ? metadata.batch_error_count
      : 0;
  return (
    <div className="mt-3 rounded-md border border-risk/30 bg-risk-soft/60 px-3 py-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
          Ingest health
        </div>
        <span className="rounded-full bg-risk px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-white">
          Failed
        </span>
      </div>
      <p className="mt-2 text-[11.5px] leading-5 text-risk">
        Ingestion failed before it finished. Check worker logs for the full
        traceback, then re-ingest this version once the underlying issue is
        fixed.
        {errorCount > 0
          ? ` ${errorCount} extraction batch error(s) recorded.`
          : ""}
      </p>
    </div>
  );
}
