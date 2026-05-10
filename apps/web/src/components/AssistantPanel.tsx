"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUp,
  Bot,
  ChevronDown,
  ChevronRight,
  Clock,
  FileText,
  History,
  Layers,
  Loader2,
  Plus,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { api, submissionFilePageImageUrl } from "@/src/lib/api";
import { parseServerTime } from "@/src/lib/time";

type ThreadSummary = {
  id: string;
  title: string;
  message_count: number;
  created_at: string | null;
  updated_at: string | null;
};

/**
 * Reviewer AI assistant — a Claude tool-use chat scoped to one
 * submission. Slides in from the right edge of the review page.
 *
 * Behaviour:
 *   - Persisted history per submission (loaded on open, saved on reply).
 *   - User types → POST /assistant → Claude runs tool-use loop server-side
 *     → server returns final text + tool_calls payload → UI renders.
 *   - Tool results render as rich cards (finding cards, design pages,
 *     KB hits, summary charts) instead of raw JSON.
 *   - Suggestion chips on the empty state get the user started.
 *
 * Not in v1:
 *   - Streaming (we do one round-trip, wait, render). Adding SSE later
 *     is a separate iteration.
 *   - Multi-submission cross-context (tools are submission-scoped).
 */

type ToolCall = {
  name: string;
  input: Record<string, unknown>;
  result: string;
  error?: boolean;
};

type Message = {
  id: string;
  role: "user" | "assistant" | string;
  content: string;
  tool_calls: ToolCall[];
  created_at: string | null;
};

const SUGGESTIONS = [
  "Summarize the open findings by severity",
  "Show me the most critical fire-life-safety issue",
  "What's in the PAR right now?",
  "Pull up sheet 1 of the design",
];

/**
 * `variant` controls how the panel chrome renders:
 *   - "overlay" (default): slide-over from the right edge with a
 *     Close button. Used by the floating "Ask AI" launcher.
 *   - "inline": fills its parent container with no fixed positioning,
 *     no Close button, no border-left. Used as a tab content area
 *     in the review workspace.
 *
 * Inline mode treats `open` as always true once mounted — the parent
 * controls visibility by mounting/unmounting the component. This
 * makes "switch back to Chat tab and your draft is still there" work
 * because we can hide-via-CSS in the parent rather than unmount.
 */
export function AssistantPanel({
  submissionId,
  open,
  onClose,
  variant = "overlay",
}: {
  submissionId: string;
  open: boolean;
  onClose?: () => void;
  variant?: "overlay" | "inline";
}) {
  const isInline = variant === "inline";
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Multi-thread state: list of threads for the sidebar, plus the
  // currently-active thread id. ``null`` means "no thread yet — the
  // next message will create a new one server-side".
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // Reload the threads list whenever the panel becomes active.
  const refreshThreads = useCallback(async () => {
    try {
      const res = await api.assistantListThreads(submissionId);
      setThreads(res.threads || []);
    } catch (err) {
      // Threads-list failure is non-fatal — the chat still works.
      console.warn("threads list failed", err);
    }
  }, [submissionId]);

  // Load persisted history when the panel becomes active. In overlay
  // mode that means each time the user opens the slide-over; in inline
  // mode that means once when first mounted.
  useEffect(() => {
    if (!isInline && !open) return;
    let cancelled = false;
    setLoading(true);
    Promise.all([
      api.assistantHistory(submissionId),
      api.assistantListThreads(submissionId),
    ])
      .then(([histRes, threadRes]) => {
        if (cancelled) return;
        setMessages((histRes.messages || []) as Message[]);
        setActiveThreadId(histRes.thread_id);
        setThreads(threadRes.threads || []);
        setError(null);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Failed to load history");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, submissionId, isInline]);

  // Autoscroll to the bottom whenever new content lands.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages.length, sending]);

  // Focus the input on open so the user can just start typing.
  useEffect(() => {
    if (isInline || open) {
      const t = setTimeout(() => inputRef.current?.focus(), 120);
      return () => clearTimeout(t);
    }
  }, [open, isInline]);

  async function loadThread(threadId: string | null) {
    setHistoryOpen(false);
    setLoading(true);
    setError(null);
    try {
      if (threadId === null) {
        // "New conversation" — clear the message list locally; the
        // server will create the thread on the next send.
        setMessages([]);
        setActiveThreadId(null);
      } else {
        const res = await api.assistantHistory(submissionId, threadId);
        setMessages((res.messages || []) as Message[]);
        setActiveThreadId(res.thread_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load thread");
    } finally {
      setLoading(false);
      setTimeout(() => inputRef.current?.focus(), 80);
    }
  }

  async function deleteThread(threadId: string) {
    if (!window.confirm("Delete this conversation? This can't be undone.")) {
      return;
    }
    try {
      await api.assistantDeleteThread(submissionId, threadId);
      // If we deleted the active thread, snap to "new conversation".
      if (threadId === activeThreadId) {
        setMessages([]);
        setActiveThreadId(null);
      }
      await refreshThreads();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete thread");
    }
  }

  async function send(text: string) {
    if (!text.trim() || sending) return;
    setSending(true);
    setError(null);
    const optimistic: Message = {
      id: `optimistic-${Date.now()}`,
      role: "user",
      content: text,
      tool_calls: [],
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimistic]);
    setInput("");
    try {
      const res = await api.assistantSend(submissionId, text, activeThreadId);
      const assistantMsg: Message = {
        id: res.assistant_message_id,
        role: "assistant",
        content: res.text,
        tool_calls: res.tool_calls,
        created_at: new Date().toISOString(),
      };
      setMessages((prev) =>
        prev
          .map((m) =>
            m.id === optimistic.id ? { ...m, id: res.user_message_id } : m,
          )
          .concat(assistantMsg),
      );
      // First message in a new thread — adopt the server-issued id
      // and refresh the threads list so the sidebar reflects the
      // newly-created conversation.
      if (!activeThreadId) {
        setActiveThreadId(res.thread_id);
      }
      await refreshThreads();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Assistant request failed");
    } finally {
      setSending(false);
      setTimeout(() => inputRef.current?.focus(), 80);
    }
  }

  async function clearThread() {
    if (!window.confirm("Clear this conversation? This can't be undone.")) {
      return;
    }
    try {
      await api.assistantClear(submissionId);
      setMessages([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to clear thread");
    }
  }

  if (!isInline && !open) return null;

  // Wrapper styling differs by variant. Overlay = floating slide-over
  // pinned to the right edge. Inline = fills the parent column. The
  // inner header + body + composer are identical.
  const wrapperClass = isInline
    ? "flex h-full flex-col bg-surface"
    : "fixed inset-y-0 right-0 z-40 flex w-full max-w-[520px] flex-col border-l border-line bg-surface shadow-raised";

  return (
    <div className={`relative ${wrapperClass}`}>
      <header className="flex shrink-0 items-center gap-2 border-b border-line bg-panel/50 px-4 py-3">
        <span className="grid h-9 w-9 place-items-center rounded-md bg-secondary-soft text-secondary">
          <Sparkles size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 text-[14px] font-semibold text-ink">
            Review assistant
            {threads.length > 1 ? (
              <span className="rounded-full bg-panel px-1.5 py-0.5 text-[10px] font-mono text-subtle">
                {threads.length}
              </span>
            ) : null}
          </div>
          <div className="text-[11.5px] text-subtle truncate">
            {threads.find((t) => t.id === activeThreadId)?.title ||
              "New conversation"}
          </div>
        </div>
        <button
          type="button"
          onClick={() => setHistoryOpen((v) => !v)}
          className={`focus-ring grid h-8 w-8 place-items-center rounded-md transition-colors ${
            historyOpen
              ? "bg-secondary text-white"
              : "text-subtle hover:bg-panel hover:text-ink"
          }`}
          title="Conversation history"
          aria-label="Conversation history"
          aria-pressed={historyOpen}
        >
          <History size={13} />
        </button>
        <button
          type="button"
          onClick={() => loadThread(null)}
          className="focus-ring grid h-8 w-8 place-items-center rounded-md text-subtle transition-colors hover:bg-panel hover:text-ink"
          title="New conversation"
          aria-label="New conversation"
        >
          <Plus size={14} />
        </button>
        {!isInline && onClose ? (
          <button
            type="button"
            onClick={onClose}
            className="focus-ring grid h-8 w-8 place-items-center rounded-md text-subtle transition-colors hover:bg-panel hover:text-ink"
            aria-label="Close assistant"
          >
            <X size={14} />
          </button>
        ) : null}
      </header>

      {historyOpen ? (
        <ThreadHistorySidebar
          threads={threads}
          activeThreadId={activeThreadId}
          onSelect={(id) => loadThread(id)}
          onNew={() => loadThread(null)}
          onDelete={deleteThread}
          onClose={() => setHistoryOpen(false)}
        />
      ) : null}

      <div
        ref={scrollRef}
        className="thin-scroll flex-1 overflow-y-auto px-4 py-4"
      >
        {loading ? (
          <div className="flex h-full items-center justify-center text-subtle">
            <Loader2 size={16} className="animate-spin" />
          </div>
        ) : messages.length === 0 ? (
          <EmptyState
            onPick={(text) => {
              setInput(text);
              setTimeout(() => send(text), 0);
            }}
          />
        ) : (
          <ul className="flex flex-col gap-4">
            {messages.map((m) => (
              <MessageRow key={m.id} message={m} submissionId={submissionId} />
            ))}
            {sending ? (
              <li className="flex items-center gap-2 text-[12.5px] text-subtle">
                <Loader2 size={13} className="animate-spin" />
                Thinking — running tools…
              </li>
            ) : null}
          </ul>
        )}
      </div>

      {error ? (
        <div className="border-t border-risk/20 bg-risk-soft px-4 py-2 text-[12px] text-risk">
          {error}
        </div>
      ) : null}

      <Composer
        ref={inputRef}
        value={input}
        onChange={setInput}
        sending={sending}
        onSend={() => send(input)}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Message row — handles user vs assistant rendering + tool-call cards
// ---------------------------------------------------------------------------

function MessageRow({
  message,
  submissionId,
}: {
  message: Message;
  submissionId: string;
}) {
  const isUser = message.role === "user";
  // The user bubble keeps the rounded "chat bubble" look. The assistant
  // turn renders without a coloured background so the inline markdown
  // (headers, tables, lists) reads like a document instead of being
  // shoved into a balloon.
  return (
    <li className={`flex flex-col gap-2 ${isUser ? "items-end" : "items-start"}`}>
      {isUser ? (
        <div className="max-w-[88%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-secondary px-3.5 py-2.5 text-[13px] leading-6 text-white shadow-soft">
          {message.content}
        </div>
      ) : (
        <div className="max-w-[88%] rounded-2xl rounded-bl-sm bg-panel/60 px-4 py-3 text-[13px] leading-6 text-ink shadow-soft">
          <AssistantText text={message.content} />
        </div>
      )}
      {!isUser && message.tool_calls.length > 0 ? (
        <ToolCallStrip
          calls={message.tool_calls}
          submissionId={submissionId}
        />
      ) : null}
    </li>
  );
}

/**
 * Hand-rolled Markdown renderer for the assistant text. Handles the
 * subset of GitHub-flavoured Markdown that Claude actually emits in
 * chat — headers (h2/h3/h4), bold + italic, inline + fenced code,
 * bullet/numbered lists, tables, blockquotes, and links.
 *
 * Why not ``react-markdown``? Two reasons. First, this is small
 * (~150 lines) and we control every output class so the chat panel
 * stays visually consistent with the rest of the app. Second, it
 * avoids a docker-container ``npm install`` step on the bind-mounted
 * web service. We can swap to a library later if requirements grow.
 */
export function AssistantText({ text }: { text: string }) {
  const blocks = useMemo(() => parseMarkdownBlocks(text), [text]);
  return (
    <div className="prose-tight space-y-2">
      {blocks.map((b, i) => (
        <RenderBlock key={i} block={b} />
      ))}
    </div>
  );
}

type MdBlock =
  | { type: "heading"; level: 2 | 3 | 4; text: string }
  | { type: "paragraph"; text: string }
  | { type: "ul"; items: string[] }
  | { type: "ol"; items: string[] }
  | { type: "code"; language: string; body: string }
  | { type: "blockquote"; text: string }
  | { type: "table"; header: string[]; rows: string[][] }
  | { type: "hr" };

function parseMarkdownBlocks(src: string): MdBlock[] {
  const lines = src.replace(/\r\n/g, "\n").split("\n");
  const out: MdBlock[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];

    // Skip blank lines.
    if (line.trim() === "") {
      i += 1;
      continue;
    }

    // Fenced code block ```lang ... ```
    const fence = line.match(/^```\s*([a-zA-Z0-9_-]*)\s*$/);
    if (fence) {
      const lang = fence[1] || "";
      i += 1;
      const body: string[] = [];
      while (i < lines.length && !lines[i].startsWith("```")) {
        body.push(lines[i]);
        i += 1;
      }
      i += 1; // skip closing fence
      out.push({ type: "code", language: lang, body: body.join("\n") });
      continue;
    }

    // Headings
    const heading = line.match(/^(#{2,4})\s+(.*)$/);
    if (heading) {
      const level = Math.min(heading[1].length, 4) as 2 | 3 | 4;
      out.push({ type: "heading", level, text: heading[2].trim() });
      i += 1;
      continue;
    }

    // Horizontal rule
    if (/^\s*(-{3,}|_{3,}|\*{3,})\s*$/.test(line)) {
      out.push({ type: "hr" });
      i += 1;
      continue;
    }

    // Table — header row + |---|---| separator + body rows.
    const isPipeRow = (s: string) => s.trim().startsWith("|") && s.includes("|");
    if (
      isPipeRow(line) &&
      i + 1 < lines.length &&
      /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(lines[i + 1])
    ) {
      const splitRow = (s: string) =>
        s
          .replace(/^\|/, "")
          .replace(/\|\s*$/, "")
          .split("|")
          .map((c) => c.trim());
      const header = splitRow(line);
      i += 2; // skip header + separator
      const rows: string[][] = [];
      while (i < lines.length && isPipeRow(lines[i])) {
        rows.push(splitRow(lines[i]));
        i += 1;
      }
      out.push({ type: "table", header, rows });
      continue;
    }

    // Unordered list
    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ""));
        i += 1;
      }
      out.push({ type: "ul", items });
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
        i += 1;
      }
      out.push({ type: "ol", items });
      continue;
    }

    // Blockquote
    if (line.startsWith("> ")) {
      const buf: string[] = [];
      while (i < lines.length && lines[i].startsWith("> ")) {
        buf.push(lines[i].slice(2));
        i += 1;
      }
      out.push({ type: "blockquote", text: buf.join("\n") });
      continue;
    }

    // Paragraph — gather consecutive non-blank, non-special lines.
    const buf: string[] = [line];
    i += 1;
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !lines[i].match(/^(#{2,4}\s|```|\s*[-*]\s|\s*\d+\.\s|>\s|\|)/) &&
      !/^\s*(-{3,}|_{3,}|\*{3,})\s*$/.test(lines[i])
    ) {
      buf.push(lines[i]);
      i += 1;
    }
    out.push({ type: "paragraph", text: buf.join(" ") });
  }
  return out;
}

function RenderBlock({ block }: { block: MdBlock }) {
  switch (block.type) {
    case "heading":
      if (block.level === 2)
        return (
          <h3 className="mt-1 text-[14px] font-semibold leading-tight text-ink">
            <Inline text={block.text} />
          </h3>
        );
      if (block.level === 3)
        return (
          <h4 className="mt-1 text-[13px] font-semibold leading-tight text-ink">
            <Inline text={block.text} />
          </h4>
        );
      return (
        <h5 className="mt-1 text-[12.5px] font-semibold uppercase tracking-[0.06em] text-subtle">
          <Inline text={block.text} />
        </h5>
      );
    case "paragraph":
      return (
        <p className="text-[13px] leading-6 text-ink">
          <Inline text={block.text} />
        </p>
      );
    case "ul":
      return (
        <ul className="list-disc space-y-0.5 pl-5 text-[13px] leading-6 text-ink marker:text-secondary">
          {block.items.map((it, i) => (
            <li key={i}>
              <Inline text={it} />
            </li>
          ))}
        </ul>
      );
    case "ol":
      return (
        <ol className="list-decimal space-y-0.5 pl-5 text-[13px] leading-6 text-ink marker:text-secondary">
          {block.items.map((it, i) => (
            <li key={i}>
              <Inline text={it} />
            </li>
          ))}
        </ol>
      );
    case "code":
      return (
        <pre className="thin-scroll overflow-auto rounded-md border border-line bg-surface p-2.5 font-[Geist_Mono,monospace] text-[11.5px] leading-snug text-ink">
          <code>{block.body}</code>
        </pre>
      );
    case "blockquote":
      return (
        <blockquote className="rounded-r border-l-2 border-secondary bg-secondary-soft/30 px-3 py-1.5 text-[12.5px] italic leading-6 text-ink/85">
          <Inline text={block.text} />
        </blockquote>
      );
    case "hr":
      return <hr className="border-line/70" />;
    case "table":
      return (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-[12px]">
            <thead>
              <tr className="border-b border-line bg-panel/40">
                {block.header.map((h, i) => (
                  <th
                    key={i}
                    className="px-2.5 py-1.5 text-left text-[10.5px] font-semibold uppercase tracking-[0.06em] text-subtle"
                  >
                    <Inline text={h} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, r) => (
                <tr key={r} className="border-b border-line/60 last:border-0">
                  {row.map((c, ci) => (
                    <td
                      key={ci}
                      className="px-2.5 py-1.5 align-top text-ink"
                    >
                      <Inline text={c} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
  }
}

/** Inline-level Markdown: bold, italic, inline code, links. */
function Inline({ text }: { text: string }) {
  const html = useMemo(() => renderInline(text), [text]);
  return <span dangerouslySetInnerHTML={{ __html: html }} />;
}

function renderInline(raw: string): string {
  // Escape HTML first, then layer in inline markdown one pass at a
  // time. Order matters — code first so we don't bold inside code.
  let s = raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
  // Inline code
  s = s.replace(
    /`([^`]+)`/g,
    '<code class="rounded bg-surface px-1 py-0.5 font-mono text-[11.5px] text-ink">$1</code>',
  );
  // Bold + italic combined ***x***
  s = s.replace(/\*\*\*([^*]+)\*\*\*/g, "<strong><em>$1</em></strong>");
  // Bold **x**
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  // Italic *x* — careful not to eat lone asterisks
  s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  // Underscore italic _x_
  s = s.replace(/(^|\W)_([^_\n]+)_(?=\W|$)/g, "$1<em>$2</em>");
  // Links [text](url)
  s = s.replace(
    /\[([^\]]+)\]\(([^)]+)\)/g,
    '<a href="$2" class="text-secondary underline underline-offset-2 hover:text-secondary/80" target="_blank" rel="noopener noreferrer">$1</a>',
  );
  return s;
}

// ---------------------------------------------------------------------------
// Tool-call strip — collapsible chips that expand into rich result cards
// ---------------------------------------------------------------------------

function ToolCallStrip({
  calls,
  submissionId,
}: {
  calls: ToolCall[];
  submissionId: string;
}) {
  return (
    <div className="flex w-full max-w-[88%] flex-col gap-2">
      {calls.map((call, i) => (
        <ToolCallCard key={i} call={call} submissionId={submissionId} />
      ))}
    </div>
  );
}

function ToolCallCard({
  call,
  submissionId,
}: {
  call: ToolCall;
  submissionId: string;
}) {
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

  return (
    <div className="overflow-hidden rounded-lg border border-line bg-surface shadow-soft">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="focus-ring flex w-full items-center gap-2 border-b border-line bg-panel/40 px-3 py-2 text-left text-[11.5px] font-semibold text-ink hover:bg-panel/60"
      >
        <Bot size={11} className="text-secondary" />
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
            <ToolResultRenderer
              uiKind={uiKind}
              data={parsed!}
              submissionId={submissionId}
            />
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

// ---------------------------------------------------------------------------
// Custom renderers for tool results (the "rich content" the user asked for)
// ---------------------------------------------------------------------------

function ToolResultRenderer({
  uiKind,
  data,
  submissionId,
}: {
  uiKind: string;
  data: Record<string, unknown>;
  submissionId: string;
}) {
  switch (uiKind) {
    case "finding_list":
      return <FindingListResult data={data} submissionId={submissionId} />;
    case "finding_detail":
      return <FindingDetailResult data={data} submissionId={submissionId} />;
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
    // Phase-1 blind-spot tool result renderers.
    case "spec_search_results":
      return <SpecSearchResultsCard data={data} submissionId={submissionId} />;
    case "project_observations":
      return <ProjectObservationsCard data={data} />;
    case "code_section_lookup":
      return <CodeSectionLookupCard data={data} />;
    case "page_text":
      return <PageTextCard data={data} submissionId={submissionId} />;
    case "sheet_inventory":
      return <SheetInventoryCard data={data} />;
    case "missing_references":
      return <MissingReferencesCard data={data} />;
    case "project_list":
      return <ProjectListCard data={data} />;
    case "submission_list":
      return <SubmissionListCard data={data} />;
    case "kb_folder_list":
      return <KbFolderListCard data={data} />;
    case "review_run_list":
      return <ReviewRunListCard data={data} />;
    case "action_result":
      return <ActionResultCard data={data} />;
    default:
      // Last-resort renderer — show a friendly key/value summary
      // instead of raw JSON. Adds the ui_kind as a hint so we know
      // which renderer needs to be added if this ever shows up.
      return <GenericResultCard data={data} />;
  }
}

// ---------------------------------------------------------------------------
// Phase-1 blind-spot renderers
// ---------------------------------------------------------------------------

function SpecSearchResultsCard({
  data,
  submissionId,
}: {
  data: Record<string, unknown>;
  submissionId: string;
}) {
  const results = (data.results as Array<Record<string, unknown>>) || [];
  const query = String(data.query || "");
  if (results.length === 0) {
    return (
      <div className="rounded border border-line bg-panel/30 px-3 py-2 text-[12px] text-subtle">
        No matches for <span className="font-mono text-ink">{query}</span> in
        the uploaded files.
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      <div className="text-[11.5px] text-subtle">
        {results.length} hit(s) for{" "}
        <span className="font-mono text-ink">{query}</span>
      </div>
      {results.map((r, i) => (
        <div
          key={String(r.file_id ?? i)}
          className="rounded border border-line bg-surface px-3 py-2 shadow-soft"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] text-secondary">
              {String(r.filename || "(file)")}
            </span>
            {r.role ? (
              <span className="rounded bg-panel px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-subtle">
                {String(r.role)}
              </span>
            ) : null}
            {r.discipline ? (
              <span className="rounded bg-secondary-soft px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-secondary">
                {String(r.discipline)}
              </span>
            ) : null}
            <span className="ml-auto text-[10.5px] tabular-nums text-muted">
              score {Number(r.score ?? 0).toFixed(2)}
            </span>
          </div>
          {r.snippet ? (
            <div className="mt-1.5 whitespace-pre-wrap text-[11.5px] leading-snug text-ink/85">
              {String(r.snippet)}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}

function ProjectObservationsCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  if (!data.available) {
    return (
      <div className="rounded border border-caution/30 bg-caution-soft px-3 py-2 text-[12px] text-caution">
        {String(data.summary || "No project observations on this submission yet.")}
      </div>
    );
  }
  const facts = (data.project_facts as Record<string, unknown>) || {};
  const choices =
    (data.notable_design_choices as Array<Record<string, unknown>>) || [];
  const risks =
    (data.identified_risks as Array<Record<string, unknown>>) || [];
  const refs =
    (data.cross_references as Array<Record<string, unknown>>) || [];
  const summary = String(data.project_summary || "");
  return (
    <div className="flex flex-col gap-2.5">
      {summary ? (
        <div className="rounded border border-secondary/30 bg-secondary-soft/40 px-3 py-2 text-[12px] leading-snug text-ink/90 whitespace-pre-wrap">
          {summary}
        </div>
      ) : null}
      {Object.keys(facts).length > 0 ? (
        <div>
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
            Project facts
          </div>
          <div className="grid grid-cols-2 gap-1.5">
            {Object.entries(facts).map(([k, v]) => (
              <div
                key={k}
                className="rounded border border-line bg-surface px-2 py-1 text-[11px]"
              >
                <div className="font-semibold text-ink">{k}</div>
                <div className="text-subtle">{String(v ?? "—")}</div>
              </div>
            ))}
          </div>
        </div>
      ) : null}
      {choices.length > 0 ? (
        <div>
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
            Notable design choices ({choices.length})
          </div>
          <ul className="space-y-1">
            {choices.map((c, i) => (
              <li
                key={i}
                className="rounded border border-line bg-surface px-2.5 py-1.5 text-[11.5px] text-ink/90"
              >
                {String(c.description || "")}
                {c.source_filename ? (
                  <span className="ml-1.5 font-mono text-[10px] text-secondary">
                    ({String(c.source_filename)})
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {risks.length > 0 ? (
        <div>
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-[0.1em] text-risk">
            Identified risks ({risks.length})
          </div>
          <ul className="space-y-1">
            {risks.map((r, i) => (
              <li
                key={i}
                className="rounded border border-risk/20 bg-risk-soft/40 px-2.5 py-1.5 text-[11.5px] text-ink/90"
              >
                {String(r.description || "")}
                {r.source_filename ? (
                  <span className="ml-1.5 font-mono text-[10px] text-risk">
                    ({String(r.source_filename)})
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {refs.length > 0 ? (
        <div>
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
            Cross-references ({refs.length})
          </div>
          <ul className="space-y-1 text-[11.5px] text-ink/85">
            {refs.map((r, i) => {
              // The observer schema is ``{ referenced_doc, context,
              // page }``. We also accept legacy ``title``/``filename``
              // /``description`` keys as fallbacks so older cached
              // observations still render.
              const target = String(
                r.referenced_doc ||
                  r.title ||
                  r.filename ||
                  r.description ||
                  "",
              ).trim();
              const ctx = String(r.context || "").trim();
              const page = r.page;
              if (!target && !ctx) return null;
              return (
                <li
                  key={i}
                  className="rounded border border-line bg-surface px-2 py-1"
                >
                  <div className="flex flex-wrap items-baseline gap-x-2">
                    <span className="font-mono text-[11px] text-secondary">
                      {target || "(unnamed)"}
                    </span>
                    {page != null ? (
                      <span className="text-[10.5px] tabular-nums text-muted">
                        p.{String(page)}
                      </span>
                    ) : null}
                  </div>
                  {ctx ? (
                    <div className="mt-0.5 text-[11px] text-subtle">
                      {ctx}
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function CodeSectionLookupCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const found = data.found === true;
  const code = String(data.code || "");
  const section = String(data.section || "");
  const text = String(data.text || data.normative_text || "");
  const sourceTitle = String(data.source_title || "");
  const page = data.page as number | null | undefined;
  const sectionTitle = String(data.section_title || "");

  if (!found) {
    return (
      <div className="rounded border border-caution/30 bg-caution-soft px-3 py-2 text-[12px] text-caution">
        <div className="font-semibold">
          §{section} of {code}: not in the loaded KB
        </div>
        <div className="mt-1 text-[11.5px] leading-snug text-ink/80">
          {String(data.reason || "Section not found in the Knowledge Hub for this scope.")}
        </div>
      </div>
    );
  }
  return (
    <div className="rounded border border-secondary/30 bg-secondary-soft/30 px-3 py-2.5">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className="font-mono text-[11px] font-semibold text-secondary">
          {sourceTitle || code} §{section}
        </span>
        {sectionTitle ? (
          <span className="text-[11px] text-subtle">{sectionTitle}</span>
        ) : null}
        {page != null ? (
          <span className="ml-auto text-[10.5px] tabular-nums text-muted">
            p.{page}
          </span>
        ) : null}
      </div>
      {text ? (
        <div className="mt-1.5 whitespace-pre-wrap font-[Geist_Mono,monospace] text-[11.5px] leading-snug text-ink/90">
          {text}
        </div>
      ) : null}
    </div>
  );
}

function PageTextCard({
  data,
  submissionId,
}: {
  data: Record<string, unknown>;
  submissionId: string;
}) {
  const pageText = String(data.page_text || "");
  const filename = String(data.filename || "");
  const page = data.page as number;
  const total = data.total_pages as number | undefined;
  const fileId = String(data.file_id || "");
  return (
    <div className="rounded border border-line bg-surface px-3 py-2.5">
      <div className="flex flex-wrap items-baseline gap-x-2 text-[11px]">
        <span className="font-mono text-secondary">{filename}</span>
        <span className="text-subtle">
          page {page}
          {total ? ` / ${total}` : ""}
        </span>
        <span className="ml-auto rounded bg-caution-soft px-1.5 py-0.5 text-[9.5px] uppercase tracking-wide text-caution">
          approximate
        </span>
      </div>
      {pageText ? (
        <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap rounded bg-panel/30 p-2 font-[Geist_Mono,monospace] text-[11px] leading-snug text-ink/90">
          {pageText}
        </pre>
      ) : (
        <div className="mt-1.5 text-[11px] text-subtle">
          No extracted text available for this page.
        </div>
      )}
      {fileId ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={submissionFilePageImageUrl(submissionId, fileId, page)}
          alt={`${filename} page ${page}`}
          className="mt-2 w-full max-h-80 rounded border border-line object-contain"
          loading="lazy"
        />
      ) : null}
    </div>
  );
}

function SheetInventoryCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  if (!data.available) {
    return (
      <div className="rounded border border-caution/30 bg-caution-soft px-3 py-2 text-[12px] text-caution">
        {String(data.summary || "No sheet inventory yet.")}
      </div>
    );
  }
  const pages = (data.pages as Array<Record<string, unknown>>) || [];
  const disciplines = (data.disciplines_present as string[]) || [];
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-subtle">
        <span className="font-semibold text-ink">
          {pages.length} page(s)
        </span>
        {disciplines.map((d) => (
          <span
            key={d}
            className="rounded bg-secondary-soft px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-secondary"
          >
            {d}
          </span>
        ))}
      </div>
      <ul className="max-h-72 overflow-auto divide-y divide-line/60 rounded border border-line bg-surface">
        {pages.map((p, i) => (
          <li key={i} className="px-2.5 py-1.5 text-[11.5px]">
            <div className="flex flex-wrap items-baseline gap-2">
              {p.sheet_id ? (
                <span className="font-mono text-[10.5px] font-semibold text-secondary">
                  {String(p.sheet_id)}
                </span>
              ) : null}
              {p.page_number != null ? (
                <span className="text-[10.5px] text-muted">
                  p.{String(p.page_number)}
                </span>
              ) : null}
              {p.discipline ? (
                <span className="rounded bg-panel px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-subtle">
                  {String(p.discipline)}
                </span>
              ) : null}
              {p.role ? (
                <span className="text-[10.5px] text-ink/80">
                  {String(p.role)}
                </span>
              ) : null}
            </div>
            {p.summary || p.title ? (
              <div className="mt-0.5 text-[11px] text-ink/85">
                {String(p.summary || p.title)}
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function MissingReferencesCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  if (!data.available) {
    return (
      <div className="rounded border border-caution/30 bg-caution-soft px-3 py-2 text-[12px] text-caution">
        {String(data.summary || "No cross-references on this submission yet.")}
      </div>
    );
  }
  const missing = (data.missing as Array<Record<string, unknown>>) || [];
  if (missing.length === 0) {
    return (
      <div className="rounded border border-good/30 bg-good/10 px-3 py-2 text-[12px] text-good">
        Every referenced document appears to be present in the package.
      </div>
    );
  }
  return (
    <div>
      <div className="mb-1 text-[11px] font-semibold text-risk">
        {missing.length} referenced document(s) appear to be missing
      </div>
      <ul className="divide-y divide-line/60 rounded border border-risk/20 bg-risk-soft/30">
        {missing.map((m, i) => (
          <li key={i} className="px-2.5 py-1.5 text-[11.5px]">
            <div className="text-ink/90">{String(m.reference || "")}</div>
            {m.from_filename ? (
              <div className="mt-0.5 text-[10.5px] text-subtle">
                referenced by{" "}
                <span className="font-mono text-secondary">
                  {String(m.from_filename)}
                </span>
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

const SEVERITY_TONE: Record<string, string> = {
  critical: "bg-alert/10 text-alert border-alert/30",
  high: "bg-risk-soft text-risk border-risk/30",
  medium: "bg-caution-soft text-caution border-caution/30",
  low: "bg-accent-blue/10 text-accent-blue border-accent-blue/30",
  advisory: "bg-panel text-subtle border-line",
};

function FindingListResult({
  data,
  submissionId,
}: {
  data: Record<string, unknown>;
  submissionId: string;
}) {
  const findings = (data.findings as Array<Record<string, unknown>>) || [];
  return (
    <div className="flex flex-col gap-2">
      <div className="text-[11.5px] text-subtle">
        {findings.length} finding(s) · scoped to this submission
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

function FindingDetailResult({
  data,
  submissionId,
}: {
  data: Record<string, unknown>;
  submissionId: string;
}) {
  const issue = (data.issue as Record<string, unknown>) || {};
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
      <a
        href={`/submissions/${submissionId}/review#${issue.issue_code}`}
        className="focus-ring inline-flex w-fit items-center gap-1 rounded-md border border-line bg-surface px-2 py-1 text-[11px] font-semibold text-ink hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
      >
        Open in reviewer →
      </a>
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
    return <p className="text-[12px] text-subtle">{String(data.message)}</p>;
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

// ---------------------------------------------------------------------------
// Empty state + composer
// ---------------------------------------------------------------------------

function EmptyState({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
      <span className="grid h-14 w-14 place-items-center rounded-full bg-secondary-soft text-secondary">
        <Sparkles size={20} />
      </span>
      <div>
        <div className="text-[14px] font-semibold text-ink">
          Ask anything about this review
        </div>
        <p className="mt-1 max-w-xs text-[12.5px] leading-5 text-subtle">
          The assistant has tools to read findings, the PAR, design pages,
          and the regulation knowledge base. Ground every answer in what
          it pulls.
        </p>
      </div>
      <div className="flex flex-wrap justify-center gap-1.5">
        {SUGGESTIONS.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => onPick(s)}
            className="focus-ring rounded-full border border-line bg-surface px-2.5 py-1 text-[11.5px] text-ink transition-colors hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
          >
            {s}
          </button>
        ))}
      </div>
    </div>
  );
}

import { forwardRef, Fragment } from "react";

const Composer = forwardRef<
  HTMLTextAreaElement,
  {
    value: string;
    onChange: (v: string) => void;
    sending: boolean;
    onSend: () => void;
  }
>(function Composer({ value, onChange, sending, onSend }, ref) {
  return (
    <div className="shrink-0 border-t border-line bg-panel/30 px-3 py-3">
      <div className="flex items-end gap-2 rounded-xl border border-line bg-surface px-3 py-2 shadow-soft">
        <textarea
          ref={ref}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              onSend();
            }
          }}
          placeholder="Ask about findings, the design, the code…"
          rows={1}
          className="thin-scroll max-h-32 min-h-[28px] flex-1 resize-none bg-transparent text-[13px] text-ink placeholder:text-muted focus:outline-none"
        />
        <button
          type="button"
          onClick={onSend}
          disabled={!value.trim() || sending}
          className="focus-ring grid h-8 w-8 place-items-center rounded-md bg-secondary text-white transition-colors hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-40"
          aria-label="Send"
        >
          {sending ? (
            <Loader2 size={13} className="animate-spin" />
          ) : (
            <ArrowUp size={13} />
          )}
        </button>
      </div>
      <div className="mt-1.5 text-center text-[10.5px] text-muted">
        Enter to send · Shift+Enter for newline
      </div>
    </div>
  );
});

// ---------------------------------------------------------------------------
// Phase-2 polish: add proper renderers for the ui_kinds that previously
// fell through to a raw <pre>{JSON.stringify}</pre> dump. The chat now
// gracefully handles every tool result shape — missing one gets a
// friendly key/value summary instead of a wall of JSON.
// ---------------------------------------------------------------------------

function ProjectListCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const projects = (data.projects as Array<Record<string, unknown>>) || [];
  if (projects.length === 0) {
    return (
      <div className="rounded border border-line bg-panel/30 px-3 py-2 text-[12px] text-subtle">
        No projects in this organization yet.
      </div>
    );
  }
  return (
    <div>
      <div className="mb-1 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {projects.length} project{projects.length === 1 ? "" : "s"}
      </div>
      <ul className="divide-y divide-line/60 rounded border border-line bg-surface">
        {projects.map((p, i) => (
          <li key={String(p.id ?? i)} className="px-3 py-2 text-[12px]">
            <div className="font-semibold text-ink">{String(p.name || "(untitled)")}</div>
            {p.description ? (
              <div className="mt-0.5 text-[11px] text-subtle">{String(p.description)}</div>
            ) : null}
            {p.submission_count != null ? (
              <div className="mt-0.5 text-[10.5px] text-muted">
                {String(p.submission_count)} submission(s)
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function SubmissionListCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const subs = (data.submissions as Array<Record<string, unknown>>) || [];
  if (subs.length === 0) {
    return (
      <div className="rounded border border-line bg-panel/30 px-3 py-2 text-[12px] text-subtle">
        No submissions matched.
      </div>
    );
  }
  return (
    <div>
      <div className="mb-1 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {subs.length} submission{subs.length === 1 ? "" : "s"}
      </div>
      <ul className="divide-y divide-line/60 rounded border border-line bg-surface">
        {subs.map((s, i) => (
          <li
            key={String(s.id ?? i)}
            className="flex items-center gap-2 px-3 py-2 text-[12px]"
          >
            <span className="font-mono text-[10.5px] text-secondary">
              {String(s.label || s.id || "(?)")}
            </span>
            <span className="truncate text-ink">{String(s.title || "")}</span>
            {s.status ? (
              <span className="ml-auto rounded bg-panel px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-subtle">
                {String(s.status)}
              </span>
            ) : null}
            {s.finding_count != null ? (
              <span className="text-[10.5px] tabular-nums text-muted">
                {String(s.finding_count)} findings
              </span>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function KbFolderListCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const folders = (data.folders as Array<Record<string, unknown>>) || [];
  if (folders.length === 0) {
    return (
      <div className="rounded border border-line bg-panel/30 px-3 py-2 text-[12px] text-subtle">
        No KB folders configured.
      </div>
    );
  }
  return (
    <div>
      <div className="mb-1 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {folders.length} regulation pack{folders.length === 1 ? "" : "s"}
      </div>
      <ul className="grid grid-cols-1 gap-1 sm:grid-cols-2">
        {folders.map((f, i) => (
          <li
            key={String(f.id ?? i)}
            className="rounded border border-line bg-surface px-2.5 py-1.5 text-[11.5px]"
          >
            <div className="font-semibold text-ink">{String(f.name || "(untitled)")}</div>
            {f.document_count != null ? (
              <div className="mt-0.5 text-[10.5px] text-muted tabular-nums">
                {String(f.document_count)} document(s)
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ReviewRunListCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const runs = (data.review_runs as Array<Record<string, unknown>>) || [];
  if (runs.length === 0) {
    return (
      <div className="rounded border border-line bg-panel/30 px-3 py-2 text-[12px] text-subtle">
        No review runs yet for this submission.
      </div>
    );
  }
  return (
    <div>
      <div className="mb-1 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {runs.length} run{runs.length === 1 ? "" : "s"}
      </div>
      <ul className="divide-y divide-line/60 rounded border border-line bg-surface">
        {runs.map((r, i) => (
          <li
            key={String(r.id ?? i)}
            className="flex items-center gap-2 px-3 py-2 text-[11.5px]"
          >
            <span className="font-mono text-[10px] text-secondary">
              {String((r.id ?? "").toString().slice(0, 8))}
            </span>
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
                r.status === "completed"
                  ? "bg-good/15 text-good"
                  : r.status === "failed"
                    ? "bg-risk-soft text-risk"
                    : "bg-panel text-subtle"
              }`}
            >
              {String(r.status || "?")}
            </span>
            {r.finding_count != null ? (
              <span className="text-ink/85">
                {String(r.finding_count)} finding(s)
              </span>
            ) : null}
            {r.created_at ? (
              <span className="ml-auto text-[10.5px] text-muted">
                {new Date(String(r.created_at)).toLocaleString()}
              </span>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ActionResultCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const ok = data.ok !== false;
  const summary = String(data.summary || (ok ? "Action completed." : "Action failed."));
  const error = data.error ? String(data.error) : null;
  return (
    <div
      className={`rounded border px-3 py-2 text-[12px] ${
        ok && !error
          ? "border-good/30 bg-good/10 text-good"
          : "border-risk/30 bg-risk-soft text-risk"
      }`}
    >
      <div className="flex items-center gap-1.5">
        {ok && !error ? (
          <span className="grid h-4 w-4 place-items-center rounded-full bg-good text-white">
            ✓
          </span>
        ) : (
          <AlertTriangle size={12} />
        )}
        <span className="font-semibold">{summary}</span>
      </div>
      {error ? (
        <div className="mt-1 text-[11px]">{error}</div>
      ) : null}
    </div>
  );
}

/**
 * Last-resort renderer used when a tool result lacks a known
 * ``ui_kind``. Renders top-level scalar fields as a key/value list
 * and lists of objects as compact bullets — much friendlier than a
 * raw ``JSON.stringify`` dump.
 */
function GenericResultCard({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const kind = String(data.ui_kind || "result");
  // Split top-level entries: scalars rendered as key/value rows,
  // arrays/objects rendered as expandable JSON drawers.
  const scalars: Array<[string, unknown]> = [];
  const complex: Array<[string, unknown]> = [];
  for (const [k, v] of Object.entries(data)) {
    if (k === "ui_kind") continue;
    if (
      typeof v === "string" ||
      typeof v === "number" ||
      typeof v === "boolean" ||
      v == null
    ) {
      scalars.push([k, v]);
    } else {
      complex.push([k, v]);
    }
  }
  return (
    <div className="rounded border border-line bg-surface">
      <div className="border-b border-line/70 bg-panel/30 px-3 py-1.5 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {kind}
      </div>
      {scalars.length > 0 ? (
        <dl className="divide-y divide-line/60">
          {scalars.map(([k, v]) => (
            <div
              key={k}
              className="flex items-baseline gap-3 px-3 py-1.5 text-[11.5px]"
            >
              <dt className="w-32 shrink-0 font-mono text-[10.5px] text-muted">
                {k}
              </dt>
              <dd className="min-w-0 flex-1 break-words text-ink">
                {v == null ? (
                  <span className="text-muted">—</span>
                ) : typeof v === "boolean" ? (
                  <span className="font-semibold">{v ? "true" : "false"}</span>
                ) : (
                  String(v)
                )}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
      {complex.map(([k, v]) => (
        <details
          key={k}
          className="border-t border-line/60 bg-panel/20 px-3 py-1.5 text-[11px]"
        >
          <summary className="cursor-pointer select-none font-mono text-[10.5px] text-muted">
            {k} <span className="text-subtle">({Array.isArray(v) ? `array, ${v.length}` : "object"})</span>
          </summary>
          <pre className="thin-scroll mt-1.5 max-h-48 overflow-auto rounded bg-surface p-2 text-[10.5px] leading-snug text-ink/90">
            {JSON.stringify(v, null, 2)}
          </pre>
        </details>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Thread history sidebar — slide-over from the LEFT edge of the chat
// panel. Lets the reviewer browse every prior conversation for this
// submission, switch to one, start a new one, or delete an old one.
// ---------------------------------------------------------------------------

function ThreadHistorySidebar({
  threads,
  activeThreadId,
  onSelect,
  onNew,
  onDelete,
  onClose,
}: {
  threads: ThreadSummary[];
  activeThreadId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDelete: (id: string) => void;
  onClose: () => void;
}) {
  // Close the slide-over on Escape so keyboard users have an easy out.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <>
      {/* Soft backdrop dims the messages so focus is on the list */}
      <div
        className="absolute inset-0 z-30 bg-ink/15 animate-fade-in"
        onClick={onClose}
        aria-hidden
      />
      <aside
        className="absolute inset-y-0 left-0 z-40 flex w-[280px] flex-col border-r border-line bg-surface shadow-raised animate-fade-in-up"
        role="dialog"
        aria-label="Conversation history"
      >
        <div className="flex shrink-0 items-center gap-2 border-b border-line bg-panel/50 px-3 py-2.5">
          <History size={13} className="text-secondary" />
          <span className="text-[12.5px] font-semibold text-ink">
            Conversations
          </span>
          <span className="text-[10.5px] tabular-nums text-muted">
            {threads.length}
          </span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close history"
            className="focus-ring ml-auto grid h-6 w-6 place-items-center rounded text-subtle hover:bg-panel hover:text-ink"
          >
            <X size={11} />
          </button>
        </div>

        <button
          type="button"
          onClick={onNew}
          className="focus-ring flex shrink-0 items-center gap-1.5 border-b border-line bg-secondary-soft/30 px-3 py-2 text-[12px] font-semibold text-secondary hover:bg-secondary-soft/60"
        >
          <Plus size={12} />
          New conversation
        </button>

        <div className="thin-scroll flex-1 overflow-y-auto">
          {threads.length === 0 ? (
            <div className="px-3 py-4 text-center text-[11.5px] text-subtle">
              No saved conversations yet. Start chatting and your turns
              will be saved here.
            </div>
          ) : (
            <ul className="divide-y divide-line/60">
              {threads.map((t) => (
                <ThreadRow
                  key={t.id}
                  thread={t}
                  active={t.id === activeThreadId}
                  onSelect={() => onSelect(t.id)}
                  onDelete={() => onDelete(t.id)}
                />
              ))}
            </ul>
          )}
        </div>
      </aside>
    </>
  );
}

function ThreadRow({
  thread,
  active,
  onSelect,
  onDelete,
}: {
  thread: ThreadSummary;
  active: boolean;
  onSelect: () => void;
  onDelete: () => void;
}) {
  const updated = thread.updated_at ? formatRelative(thread.updated_at) : "";
  return (
    <li
      className={`group relative cursor-pointer transition-colors ${
        active ? "bg-secondary-soft/40" : "hover:bg-panel/40"
      }`}
      onClick={onSelect}
    >
      <div className="flex items-start gap-2 px-3 py-2.5">
        <div className="min-w-0 flex-1">
          <div
            className={`line-clamp-2 text-[12.5px] font-medium leading-snug ${
              active ? "text-ink" : "text-ink/90"
            }`}
          >
            {thread.title || "Untitled"}
          </div>
          <div className="mt-1 flex items-center gap-2 text-[10.5px] text-muted">
            {updated ? (
              <span className="flex items-center gap-0.5">
                <Clock size={9} />
                {updated}
              </span>
            ) : null}
            <span className="tabular-nums">
              {thread.message_count} message
              {thread.message_count === 1 ? "" : "s"}
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onDelete();
          }}
          className="focus-ring opacity-0 group-hover:opacity-100 grid h-6 w-6 shrink-0 place-items-center rounded text-muted transition-all hover:bg-risk-soft hover:text-risk"
          title="Delete conversation"
          aria-label="Delete conversation"
        >
          <Trash2 size={10} />
        </button>
      </div>
      {active ? (
        <span
          aria-hidden
          className="absolute inset-y-0 left-0 w-0.5 bg-secondary"
        />
      ) : null}
    </li>
  );
}

function formatRelative(iso: string): string {
  // Backend uses naive UTC strings; reuse the same parser as the
  // review-progress timeline to avoid the local-time inflation bug.
  const d = parseServerTime(iso);
  if (!d) return "";
  const diff = Date.now() - d.getTime();
  if (diff < 60_000) return "just now";
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)}m ago`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)}h ago`;
  if (diff < 604_800_000) return `${Math.floor(diff / 86_400_000)}d ago`;
  return d.toLocaleDateString();
}
