"use client";

/**
 * Tiny purpose-built markdown renderer + source aggregator for the
 * GlobalAssistant panel. We don't pull in a full markdown library
 * because we only need a small dialect:
 *
 *   - **bold**, *italic*, `inline code`
 *   - Bullet lists (lines starting with "- " or "* ")
 *   - Section references like §1005.1 auto-link to a corresponding
 *     code_section_lookup tool result if one is present in the same
 *     turn — clicking opens the Sources card focused on that section.
 *   - Numbered citation chips ([1], [2]) → Sources card with that index.
 *
 * Why custom: react-markdown adds ~40KB and renders too aggressively
 * (we don't want headings or tables in chat). Twenty lines of regex
 * give us exactly what we need.
 */

import { Fragment, useMemo, useState } from "react";
import { ExternalLink, FileText } from "lucide-react";
import { kbDocumentRawUrl } from "@/src/lib/api";
import type { ToolCall } from "@/src/components/AssistantToolResults";

// ---------------------------------------------------------------------------
// Aggregated source — one card per unique doc/section/page
// ---------------------------------------------------------------------------

export type AssistantSource = {
  // Stable key used to de-dupe + look up by section ref.
  key: string;
  kind: "code_section" | "kb_hit";
  // Document/source title — "SBC 201 The Saudi General Building Code".
  title: string;
  // Section label, e.g. "1005.1" — present for code_section, optional for kb_hit.
  section?: string;
  // Page number in the source PDF (1-indexed).
  page?: number;
  // Excerpt / verbatim clause text.
  snippet: string;
  // The source document id, used to build the deep-link URL.
  documentId?: string;
};

/**
 * Pull search_kb hits and lookup_code_section results out of an
 * assistant turn's tool_calls and merge into a unified, de-duped
 * list of source cards.
 */
export function collectSources(toolCalls: ToolCall[]): AssistantSource[] {
  const out: AssistantSource[] = [];
  const seen = new Set<string>();

  for (const call of toolCalls) {
    if (call.error) continue;
    let parsed: Record<string, unknown> | null = null;
    try {
      parsed = JSON.parse(call.result);
    } catch {
      continue;
    }
    if (!parsed) continue;
    const uiKind = parsed.ui_kind as string | undefined;

    // ---- Code section lookups
    if (uiKind === "code_section_lookup" && parsed.found === true) {
      const section = String(parsed.section_number ?? "");
      const code = String(parsed.code ?? "");
      const documentId =
        (parsed.document_id as string | undefined) ?? undefined;
      const key = `code:${code}:${section}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({
        key,
        kind: "code_section",
        title: String(parsed.source_title ?? code),
        section,
        page: typeof parsed.page === "number" ? parsed.page : undefined,
        snippet: String(parsed.text ?? "").trim(),
        documentId,
      });
      continue;
    }

    // ---- KB search hits
    if (uiKind === "kb_results") {
      const results =
        (parsed.results as Array<Record<string, unknown>>) || [];
      for (const r of results) {
        const sectionNum = r.section_number
          ? String(r.section_number)
          : undefined;
        const documentId =
          (r.source_id as string | undefined) ??
          (r.document_id as string | undefined) ??
          undefined;
        const page =
          typeof r.page_number === "number"
            ? (r.page_number as number)
            : undefined;
        const key = `kb:${documentId ?? r.title}:${sectionNum ?? ""}:${page ?? ""}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({
          key,
          kind: "kb_hit",
          title: String(r.title ?? "Knowledge base document"),
          section: sectionNum,
          page,
          snippet: String(r.snippet ?? "").trim(),
          documentId,
        });
      }
    }
  }
  return out;
}

// ---------------------------------------------------------------------------
// Markdown — minimal inline + list rendering
// ---------------------------------------------------------------------------

/**
 * Render a small markdown subset to React. Supports **bold**,
 * *italic*, `inline code`, bullet lists. Section references like
 * §1005.1 inside the prose render as clickable chips that scroll the
 * matching Sources card into view.
 *
 * `sectionToSourceKey` maps a section number to a Source key so we
 * can wire the chip to onSourceClick.
 */
export function AssistantMarkdown({
  text,
  sectionToSourceKey,
  onSourceClick,
}: {
  text: string;
  sectionToSourceKey: Map<string, string>;
  onSourceClick?: (key: string) => void;
}) {
  // Split into blocks separated by blank lines. Each block is either a
  // paragraph or a bullet list (depending on whether lines start
  // with "- " / "* ").
  const blocks = useMemo(() => {
    const trimmed = text.replace(/\r\n/g, "\n").trim();
    return trimmed.split(/\n\s*\n/).filter(Boolean);
  }, [text]);

  return (
    <div className="flex flex-col gap-2.5 text-[13px] leading-relaxed text-ink">
      {blocks.map((block, i) => {
        const lines = block.split("\n");
        const isList =
          lines.length > 0 &&
          lines.every((l) => /^[-*]\s+/.test(l.trim()) || l.trim() === "");
        if (isList) {
          const items = lines
            .map((l) => l.trim().replace(/^[-*]\s+/, ""))
            .filter(Boolean);
          return (
            <ul key={i} className="flex flex-col gap-1.5 pl-4">
              {items.map((it, j) => (
                <li key={j} className="relative">
                  <span className="absolute -left-3 top-[7px] inline-block h-1.5 w-1.5 rounded-full bg-secondary/60" />
                  <InlineMarkdown
                    text={it}
                    sectionToSourceKey={sectionToSourceKey}
                    onSourceClick={onSourceClick}
                  />
                </li>
              ))}
            </ul>
          );
        }
        return (
          <p key={i}>
            <InlineMarkdown
              text={block}
              sectionToSourceKey={sectionToSourceKey}
              onSourceClick={onSourceClick}
            />
          </p>
        );
      })}
    </div>
  );
}

/**
 * Inline markdown: tokenize a single line/paragraph and render the
 * tokens with appropriate React elements. We match (in priority
 * order): inline code, bold, italic, section refs.
 */
function InlineMarkdown({
  text,
  sectionToSourceKey,
  onSourceClick,
}: {
  text: string;
  sectionToSourceKey: Map<string, string>;
  onSourceClick?: (key: string) => void;
}) {
  // Order: inline code first (because backticks shouldn't get
  // double-processed), then bold, then italic, then section refs.
  // We do a single regex-alternation pass so each character is only
  // visited once.
  const tokenRegex =
    /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*]+\*)|(§\s*\d+(?:\.\d+)*)/g;
  const out: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = tokenRegex.exec(text)) !== null) {
    if (match.index > lastIndex) {
      out.push(text.slice(lastIndex, match.index));
    }
    const [token] = match;
    if (token.startsWith("`") && token.endsWith("`")) {
      out.push(
        <code
          key={key++}
          className="rounded bg-panel/70 px-1 py-[1px] font-mono text-[12px] text-ink"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith("**")) {
      out.push(
        <strong key={key++} className="font-semibold text-ink">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith("*")) {
      out.push(
        <em key={key++} className="italic">
          {token.slice(1, -1)}
        </em>,
      );
    } else if (token.startsWith("§")) {
      const sectionNum = token.replace(/^§\s*/, "");
      const sourceKey = lookupSectionKey(
        sectionNum,
        sectionToSourceKey,
      );
      if (sourceKey && onSourceClick) {
        out.push(
          <button
            key={key++}
            type="button"
            onClick={() => onSourceClick(sourceKey)}
            title="Show source"
            className="focus-ring inline-flex items-center gap-0.5 rounded bg-secondary/10 px-1 py-[1px] font-mono text-[12px] font-semibold text-secondary hover:bg-secondary/15"
          >
            §{sectionNum}
          </button>,
        );
      } else {
        out.push(
          <span
            key={key++}
            className="font-mono text-[12px] font-semibold text-secondary"
          >
            §{sectionNum}
          </span>,
        );
      }
    }
    lastIndex = match.index + token.length;
  }
  if (lastIndex < text.length) {
    out.push(text.slice(lastIndex));
  }
  return <>{out.map((node, i) => <Fragment key={i}>{node}</Fragment>)}</>;
}

/**
 * Best-effort match a section number from prose (e.g. "1005" or
 * "1005.3.1") to a code_section_lookup we have. Tries exact match
 * first, then falls back to a prefix match (e.g. prose says §1005,
 * we have §1005.1 — link to that).
 */
function lookupSectionKey(
  prose: string,
  map: Map<string, string>,
): string | null {
  if (map.has(prose)) return map.get(prose) ?? null;
  // Try the prose section as a prefix of one of our keys.
  for (const [k, v] of map) {
    if (k.startsWith(prose + ".") || prose.startsWith(k + ".")) {
      return v;
    }
  }
  return null;
}

// ---------------------------------------------------------------------------
// Sources strip — Perplexity-style cards at the end of an assistant message
// ---------------------------------------------------------------------------

/**
 * Render aggregated sources as a compact stack of cards. Each card is
 * clickable to open the source PDF at the cited page (browser PDF
 * viewer honours #page=N anchors). `focusedKey` highlights the card
 * the user just clicked a section ref for.
 */
export function SourcesStrip({
  sources,
  focusedKey,
  onCardRef,
}: {
  sources: AssistantSource[];
  focusedKey: string | null;
  // Lets the parent wire scrollIntoView when a section ref is clicked.
  onCardRef?: (key: string, el: HTMLElement | null) => void;
}) {
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  if (sources.length === 0) return null;
  return (
    <div className="mt-2 flex flex-col gap-1.5">
      <div className="text-[10.5px] font-semibold uppercase tracking-[0.12em] text-subtle">
        Sources ({sources.length})
      </div>
      <div className="grid gap-1.5">
        {sources.map((src) => {
          const expanded = expandedKey === src.key;
          const focused = focusedKey === src.key;
          const href = src.documentId
            ? `${kbDocumentRawUrl(src.documentId)}${
                src.page ? `#page=${src.page}` : ""
              }`
            : null;
          return (
            <div
              key={src.key}
              ref={(el) => onCardRef?.(src.key, el)}
              className={`rounded-md border bg-surface px-3 py-2 text-[12px] transition-colors ${
                focused
                  ? "border-secondary ring-2 ring-secondary/30"
                  : "border-line"
              }`}
            >
              <div className="flex items-start gap-2">
                <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-md bg-risk-soft text-risk">
                  <FileText size={13} />
                </span>
                <button
                  type="button"
                  onClick={() => setExpandedKey(expanded ? null : src.key)}
                  className="flex min-w-0 flex-1 flex-col items-start text-left"
                >
                  <div className="flex w-full items-baseline gap-2">
                    <span className="truncate text-[12.5px] font-semibold text-ink">
                      {src.title}
                    </span>
                    {src.section ? (
                      <span className="shrink-0 font-mono text-[11px] text-secondary">
                        §{src.section}
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-0.5 flex items-center gap-2 text-[10.5px] text-subtle">
                    {src.page ? (
                      <span className="tabular-nums">page {src.page}</span>
                    ) : null}
                    {src.kind === "code_section" ? (
                      <span className="rounded-full bg-secondary/10 px-1.5 py-0.5 font-semibold text-secondary">
                        verbatim clause
                      </span>
                    ) : null}
                  </div>
                </button>
                {href ? (
                  <a
                    href={href}
                    target="_blank"
                    rel="noopener noreferrer"
                    title="Open the source PDF at this page"
                    className="focus-ring grid h-7 w-7 shrink-0 place-items-center rounded-md text-subtle transition-colors hover:bg-panel hover:text-ink"
                  >
                    <ExternalLink size={12} />
                  </a>
                ) : null}
              </div>
              {expanded && src.snippet ? (
                <div className="mt-2 rounded-md border border-hairline bg-panel/40 px-3 py-2 text-[12px] leading-5 text-ink/90 whitespace-pre-wrap">
                  {src.snippet}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Section-key index — used by the panel to link prose section refs
// ---------------------------------------------------------------------------

/**
 * Build a map from section-number string → source key, so that a prose
 * mention like "§1005.1" can light up the right Sources card.
 */
export function buildSectionIndex(
  sources: AssistantSource[],
): Map<string, string> {
  const map = new Map<string, string>();
  for (const s of sources) {
    if (s.kind === "code_section" && s.section) {
      map.set(s.section, s.key);
    } else if (s.section) {
      // KB hits sometimes carry section_number; index them too as a
      // fallback target when no verbatim lookup exists.
      if (!map.has(s.section)) map.set(s.section, s.key);
    }
  }
  return map;
}
