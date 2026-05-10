"use client";

import { useState } from "react";
import {
  ArrowRight,
  FileText,
  Layers,
  Loader2,
  SearchIcon,
  Sparkles,
} from "lucide-react";
import { api } from "@/src/lib/api";

/**
 * Test-retrieval playground.
 *
 * Lets an operator type a query against a single folder's content and
 * see what the retriever returns. The fastest gut-check that ingestion
 * + embeddings + retrieval are actually working — every other diagnostic
 * (chunk counts, model routing, health pills) tells you the *pipeline*
 * ran; this is the only one that tells you the *output is useful*.
 *
 * Hits the existing ``/kb/search`` endpoint, which runs the same hybrid
 * retriever the review engine uses. Scoped to the folder so an operator
 * can test "does my SBC 801 folder return the right egress clauses for
 * 'minimum corridor width'?" without their query bleeding into the
 * whole org's KB.
 */

type SearchResult = {
  source_type: "kb_chunk" | "kb_requirement" | "submission_file";
  source_id: string;
  title: string;
  score: number;
  snippet: string;
  metadata: Record<string, unknown>;
};

const SAMPLE_QUERIES: Record<string, string[]> = {
  // Picked to gently demo the playground without prescribing a domain.
  // The user can ignore the suggestions and type their own.
  default: [
    "Minimum corridor width for accessible egress",
    "Fire-resistance rating required for 2-hour assemblies",
    "Smoke compartment maximum area",
  ],
};

export function FolderRetrievalPlayground({
  folderId,
}: {
  folderId: string;
}) {
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<SearchResult[] | null>(null);

  async function runSearch(input: string) {
    const q = input.trim();
    if (!q) return;
    setBusy(true);
    setError(null);
    try {
      const hits = await api.searchKb(q, folderId);
      setResults(hits);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Search failed");
      setResults(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rounded-lg border border-line bg-surface shadow-soft">
      <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
        <div>
          <div className="text-[10.5px] font-semibold uppercase tracking-[0.12em] text-subtle">
            Test retrieval
          </div>
          <div className="mt-0.5 text-[12.5px] text-ink">
            Ask anything — see what this folder retrieves.
          </div>
        </div>
        <span className="rounded-full border border-line bg-panel/60 px-2 py-0.5 text-[10.5px] font-mono text-subtle">
          /kb/search
        </span>
      </header>

      <div className="px-4 py-3">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void runSearch(query);
          }}
          className="flex items-center gap-2"
        >
          <div className="relative flex-1">
            <SearchIcon
              size={13}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted"
            />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Type a query — e.g. 'minimum egress width for occupant load > 50'"
              className="focus-ring w-full rounded-md border border-line bg-surface py-1.5 pl-7 pr-3 text-[13px] text-ink placeholder:text-muted"
            />
          </div>
          <button
            type="submit"
            disabled={busy || !query.trim()}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3.5 py-1.5 text-[12.5px] font-semibold text-white shadow-soft transition-colors hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <ArrowRight size={12} />}
            Search
          </button>
        </form>

        {!results && !busy && !error ? (
          <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
            <span className="text-[10.5px] uppercase tracking-[0.1em] text-subtle">
              Try
            </span>
            {SAMPLE_QUERIES.default.map((sample) => (
              <button
                key={sample}
                type="button"
                onClick={() => {
                  setQuery(sample);
                  void runSearch(sample);
                }}
                disabled={busy}
                className="focus-ring rounded-full border border-line bg-panel/40 px-2 py-0.5 text-[11px] text-subtle hover:border-secondary/40 hover:bg-secondary-soft hover:text-secondary"
              >
                {sample}
              </button>
            ))}
          </div>
        ) : null}

        {error ? (
          <div className="mt-3 rounded-md border border-risk/30 bg-risk-soft px-3 py-2 text-[12px] text-risk">
            {error}
          </div>
        ) : null}

        {results ? (
          <ResultsList results={results} />
        ) : null}
      </div>
    </section>
  );
}

function ResultsList({ results }: { results: SearchResult[] }) {
  if (results.length === 0) {
    return (
      <div className="mt-3 rounded-md border border-dashed border-line bg-panel/30 px-3 py-4 text-center">
        <div className="text-[12.5px] font-semibold text-ink">
          No matches
        </div>
        <p className="mt-1 text-[11.5px] leading-5 text-subtle">
          Either no chunk in this folder is similar enough, or retrieval
          isn&rsquo;t indexed yet. Check the coverage panel above —
          hashed embeddings or zero chunks will both produce empty
          results.
        </p>
      </div>
    );
  }
  return (
    <ul className="mt-3 flex flex-col gap-2">
      {results.map((hit, i) => (
        <ResultRow key={`${hit.source_id}-${i}`} hit={hit} index={i + 1} />
      ))}
    </ul>
  );
}

function ResultRow({
  hit,
  index,
}: {
  hit: SearchResult;
  index: number;
}) {
  const isRequirement = hit.source_type === "kb_requirement";
  const Icon = isRequirement ? Sparkles : FileText;
  const sectionNumber =
    typeof hit.metadata.section_number === "string"
      ? hit.metadata.section_number
      : null;
  const pageNumber =
    typeof hit.metadata.page_number === "number"
      ? hit.metadata.page_number
      : null;
  const scorePct = Math.round(Math.min(1, Math.max(0, hit.score)) * 100);
  // Score colouring — higher is better. Above 70% = strong match,
  // 40-70% = ok, below = weak.
  const scoreTone =
    scorePct >= 70
      ? "bg-good-soft text-good"
      : scorePct >= 40
        ? "bg-caution-soft text-caution"
        : "bg-panel text-subtle";
  return (
    <li className="rounded-md border border-line bg-surface">
      <div className="flex items-start gap-3 px-3 py-2.5">
        <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded bg-panel text-[10.5px] font-mono tabular-nums text-subtle">
          {index}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-subtle">
            <Icon size={11} className={isRequirement ? "text-secondary" : "text-accent-blue"} />
            <span className="font-semibold uppercase tracking-[0.06em] text-[10px]">
              {isRequirement ? "Requirement" : "Chunk"}
            </span>
            {sectionNumber ? (
              <>
                <span className="h-0.5 w-0.5 rounded-full bg-hairline" />
                <span className="font-mono">§ {sectionNumber}</span>
              </>
            ) : null}
            {pageNumber ? (
              <>
                <span className="h-0.5 w-0.5 rounded-full bg-hairline" />
                <span className="tabular-nums">page {pageNumber}</span>
              </>
            ) : null}
            <span className="ml-auto inline-flex items-center gap-1">
              <Layers size={10} />
              <span
                className={`rounded-full px-1.5 py-px text-[10px] font-semibold tabular-nums ${scoreTone}`}
              >
                {scorePct}%
              </span>
            </span>
          </div>
          <div className="mt-1 line-clamp-1 text-[12px] font-medium text-ink/90">
            {hit.title}
          </div>
          <p className="mt-1 line-clamp-3 text-[11.5px] leading-5 text-subtle">
            {hit.snippet}
          </p>
        </div>
      </div>
    </li>
  );
}
