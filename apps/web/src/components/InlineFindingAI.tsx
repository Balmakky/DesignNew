"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Bot, Loader2, Send, Sparkles, Trash2 } from "lucide-react";
import { api } from "@/src/lib/api";
import { AssistantText } from "./AssistantPanel";

/**
 * Per-finding inline AI — answer questions scoped to one finding
 * without flipping to the Chat tab.
 *
 * The reviewer types a question in the box, the agent gets the
 * finding pre-injected into its system context (title, requirement,
 * gap, recommendation, status) plus the full assistant tool set,
 * and the answer renders directly under the finding's recommendation
 * — no tab switch, no losing place.
 *
 * Persistence is intentionally client-side only. Each finding's Q&A
 * is stored in ``localStorage`` keyed by ``submissionId:issueCode``,
 * so it survives page reloads but doesn't bloat the DB. Cap at 20
 * Q&As per finding so the cache doesn't grow unbounded.
 *
 * Quick-prompt chips kick the user past blank-page paralysis with the
 * questions reviewers actually ask: "explain in plain English",
 * "is this really a problem", "draft a response to the design team".
 */

const CACHE_VERSION = "v1";
const MAX_QA_PER_FINDING = 20;

const QUICK_PROMPTS: Array<{ label: string; prompt: string }> = [
  { label: "Explain in plain English", prompt: "Explain this finding in plain English to someone who isn't a code reviewer." },
  { label: "Is this really a problem?", prompt: "Is this really a problem, or is the agent being overly cautious? Be honest about how serious this is in practice." },
  { label: "Draft an RFI to design team", prompt: "Draft a short, formal RFI message I can send to the design team about this. Keep it under 150 words." },
  { label: "What evidence would close this?", prompt: "What specific drawing, calculation, or document would the design team need to submit to close this finding?" },
];

type QA = {
  id: string;
  question: string;
  answer: string;
  toolCount: number;
  ts: number;
};

function storageKey(submissionId: string, issueCode: string): string {
  return `wh.findingQA.${CACHE_VERSION}.${submissionId}.${issueCode}`;
}

function loadCache(submissionId: string, issueCode: string): QA[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(storageKey(submissionId, issueCode));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (q): q is QA =>
        q && typeof q.question === "string" && typeof q.answer === "string",
    );
  } catch {
    return [];
  }
}

function saveCache(submissionId: string, issueCode: string, qas: QA[]) {
  if (typeof window === "undefined") return;
  try {
    const trimmed = qas.slice(-MAX_QA_PER_FINDING);
    window.localStorage.setItem(
      storageKey(submissionId, issueCode),
      JSON.stringify(trimmed),
    );
  } catch {
    /* localStorage may be disabled / quota — silently no-op */
  }
}

export function InlineFindingAI({
  submissionId,
  issueCode,
}: {
  submissionId: string;
  issueCode: string;
}) {
  const [qas, setQas] = useState<QA[]>([]);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hydrated, setHydrated] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // Load cached conversation for this finding on mount + whenever
  // the user navigates to a different finding.
  useEffect(() => {
    setQas(loadCache(submissionId, issueCode));
    setError(null);
    setDraft("");
    setHydrated(true);
  }, [submissionId, issueCode]);

  const persistAndUpdate = (next: QA[]) => {
    setQas(next);
    saveCache(submissionId, issueCode, next);
  };

  const submit = async (questionText: string) => {
    const q = questionText.trim();
    if (!q || loading) return;
    setLoading(true);
    setError(null);
    setDraft("");
    try {
      const res = await api.askAboutFinding(submissionId, issueCode, q);
      const qa: QA = {
        id: `qa-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        question: q,
        answer: res.answer,
        toolCount: (res.tool_calls || []).length,
        ts: Date.now(),
      };
      persistAndUpdate([...qas, qa]);
      // Refocus so the reviewer can keep typing without clicking.
      inputRef.current?.focus();
    } catch (e) {
      setError((e as Error).message || "Failed to ask the assistant");
    } finally {
      setLoading(false);
    }
  };

  const clear = () => {
    if (qas.length === 0) return;
    if (!window.confirm("Clear this finding's AI conversation?")) return;
    persistAndUpdate([]);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // Cmd/Ctrl+Enter sends; plain Enter inserts a newline (so the
    // reviewer can write multi-line questions without surprise).
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      void submit(draft);
    }
  };

  const showPrompts = qas.length === 0 && !loading;

  return (
    <div className="rounded-lg border border-secondary/30 bg-secondary-soft/20 p-3">
      <div className="mb-2 flex items-center gap-1.5">
        <Sparkles size={13} className="text-secondary" />
        <span className="text-[11.5px] font-semibold uppercase tracking-[0.1em] text-secondary">
          Ask the AI about this finding
        </span>
        {qas.length > 0 ? (
          <button
            type="button"
            onClick={clear}
            title="Clear this finding's conversation"
            className="focus-ring ml-auto inline-flex items-center gap-1 rounded p-1 text-muted hover:text-risk"
            aria-label="Clear conversation"
          >
            <Trash2 size={11} />
          </button>
        ) : null}
      </div>

      {showPrompts && hydrated ? (
        <div className="mb-2 flex flex-wrap gap-1.5">
          {QUICK_PROMPTS.map((qp) => (
            <button
              key={qp.label}
              type="button"
              onClick={() => void submit(qp.prompt)}
              disabled={loading}
              className="focus-ring inline-flex items-center gap-1 rounded-full border border-secondary/20 bg-surface px-2 py-1 text-[11px] text-secondary hover:bg-secondary hover:text-white disabled:opacity-50"
            >
              {qp.label}
            </button>
          ))}
        </div>
      ) : null}

      {qas.length > 0 ? (
        <div className="mb-2 flex flex-col gap-2">
          {qas.map((qa) => (
            <QACard key={qa.id} qa={qa} />
          ))}
        </div>
      ) : null}

      {loading ? (
        <div className="mb-2 flex items-center gap-1.5 rounded-md border border-secondary/30 bg-surface px-2.5 py-1.5 text-[11.5px] text-secondary">
          <Loader2 size={11} className="animate-spin" />
          Thinking…
        </div>
      ) : null}

      {error ? (
        <div className="mb-2 rounded-md border border-risk/30 bg-risk-soft px-2.5 py-1.5 text-[11.5px] text-risk">
          {error}
        </div>
      ) : null}

      <div className="flex items-end gap-2">
        <textarea
          ref={inputRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Ask anything — explain, challenge, draft a response, find related sheets…"
          rows={2}
          className="focus-ring min-h-[40px] flex-1 resize-y rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12.5px] leading-snug text-ink placeholder:text-muted"
          disabled={loading}
        />
        <button
          type="button"
          onClick={() => void submit(draft)}
          disabled={loading || !draft.trim()}
          title="Send (⌘↵)"
          className="focus-ring inline-flex h-9 shrink-0 items-center gap-1.5 rounded-md bg-secondary px-3 text-[12px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Send size={12} />
          Ask
        </button>
      </div>
    </div>
  );
}

function QACard({ qa }: { qa: QA }) {
  return (
    <div className="overflow-hidden rounded-md border border-line bg-surface shadow-soft">
      <div className="border-b border-line/70 bg-panel/30 px-2.5 py-1.5">
        <div className="flex items-center gap-1.5 text-[11px] font-semibold text-ink/85">
          <span className="text-muted">You asked</span>
        </div>
        <div className="mt-0.5 whitespace-pre-wrap text-[12px] leading-snug text-ink">
          {qa.question}
        </div>
      </div>
      <div className="px-2.5 py-2">
        <div className="mb-1 flex items-center gap-1.5 text-[10.5px] uppercase tracking-[0.1em] text-secondary">
          <Bot size={11} />
          AI
          {qa.toolCount > 0 ? (
            <span
              className="ml-1 rounded bg-secondary-soft px-1.5 py-0.5 text-[9.5px] tabular-nums text-secondary"
              title={`${qa.toolCount} tool call(s) used to ground this answer`}
            >
              {qa.toolCount} tool{qa.toolCount === 1 ? "" : "s"}
            </span>
          ) : null}
        </div>
        <div className="text-[12.5px] leading-snug text-ink/90">
          <AssistantText text={qa.answer} />
        </div>
      </div>
    </div>
  );
}
