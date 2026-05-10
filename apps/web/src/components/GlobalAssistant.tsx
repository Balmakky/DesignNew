"use client";

/**
 * Platform-wide AI assistant — a slide-in side panel triggered by the
 * sparkles button in the top nav.
 *
 * Single source of truth: replaces the standalone /assistant page, the
 * KB Copilot panel, and the per-submission chat tab in the review
 * workspace. One conversation thread that follows the user around the
 * platform.
 *
 * Context awareness — when the user is on a submission/review page the
 * panel reads the URL via usePathname() and passes
 * `focus_submission_id` to the assistant API so tool calls default to
 * the right submission. The user can clear the focus to ask
 * cross-cutting questions.
 *
 * Not in v1:
 *   - Streaming. We do one round-trip per message, wait, render. SSE
 *     can be a follow-up iteration without changing the panel chrome.
 *   - Cross-device sync of in-flight drafts (we'd need a WebSocket).
 *
 * Layout note: the panel is a fixed-position overlay rendered once at
 * the root layout level. Open/close state lives in React context so
 * any component (top nav button, page-level CTAs) can toggle it.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { usePathname } from "next/navigation";
import {
  ArrowUp,
  Bot,
  Loader2,
  Plus,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { ApiError, api } from "@/src/lib/api";
import {
  ToolCallCard,
  type ToolCall,
} from "@/src/components/AssistantToolResults";
import {
  AssistantMarkdown,
  SourcesStrip,
  buildSectionIndex,
  collectSources,
} from "@/src/components/AssistantMarkdown";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type Message = {
  id: string;
  role: "user" | "assistant" | string;
  content: string;
  tool_calls: ToolCall[];
  created_at: string | null;
};

type RouteFocus = {
  submissionId: string | null;
  // Free-text label used in the chip — "this submission", "current
  // project", etc. Derived from the URL pattern.
  label: string | null;
};

type AssistantContextShape = {
  isOpen: boolean;
  open: () => void;
  close: () => void;
  toggle: () => void;
  // Convenience: open the panel and seed the input with a question.
  openWith: (seedInput: string) => void;
};

const noop = () => {};

const AssistantCtx = createContext<AssistantContextShape>({
  isOpen: false,
  open: noop,
  close: noop,
  toggle: noop,
  openWith: noop,
});

export function useAssistant() {
  return useContext(AssistantCtx);
}

// ---------------------------------------------------------------------------
// URL → focus mapping
// ---------------------------------------------------------------------------

/**
 * Inspect the current pathname and decide what context the assistant
 * should default to. Submission/review pages give us a submission_id;
 * project / KB / home leave it null and let the user steer.
 */
function focusFromPath(pathname: string | null): RouteFocus {
  if (!pathname) return { submissionId: null, label: null };
  // /submissions/{id}/...  or  /sessions/{id}  — both surface the
  // same submission context to the assistant.
  const submissionMatch = pathname.match(/^\/submissions\/([^/]+)/);
  if (submissionMatch) {
    return {
      submissionId: submissionMatch[1],
      label: "this submission",
    };
  }
  // Review workspace lives under /submissions/.../review — already
  // covered above. /projects/{id} doesn't bind to a submission.
  return { submissionId: null, label: null };
}

// ---------------------------------------------------------------------------
// Provider
// ---------------------------------------------------------------------------

export function GlobalAssistantProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const [seedInput, setSeedInput] = useState<string | null>(null);

  const open = useCallback(() => setIsOpen(true), []);
  const close = useCallback(() => setIsOpen(false), []);
  const toggle = useCallback(() => setIsOpen((v) => !v), []);
  const openWith = useCallback((seed: string) => {
    setSeedInput(seed);
    setIsOpen(true);
  }, []);

  // Esc closes.
  useEffect(() => {
    if (!isOpen) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setIsOpen(false);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isOpen]);

  const value = useMemo<AssistantContextShape>(
    () => ({ isOpen, open, close, toggle, openWith }),
    [isOpen, open, close, toggle, openWith],
  );

  return (
    <AssistantCtx.Provider value={value}>
      {children}
      <GlobalAssistantPanel
        isOpen={isOpen}
        onClose={close}
        seedInput={seedInput}
        onSeedConsumed={() => setSeedInput(null)}
      />
    </AssistantCtx.Provider>
  );
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------

const SUGGESTIONS_GENERAL = [
  "What does SBC 201 say about means of egress widths?",
  "List all my submissions with critical findings",
  "Summarize the most recent review I ran",
];

const SUGGESTIONS_SUBMISSION = [
  "Summarize the critical findings in this submission",
  "Show me CIQ-0001 and the page it cites",
  "What clauses from SBC 201 chapter 10 are relevant here?",
];

function GlobalAssistantPanel({
  isOpen,
  onClose,
  seedInput,
  onSeedConsumed,
}: {
  isOpen: boolean;
  onClose: () => void;
  seedInput: string | null;
  onSeedConsumed: () => void;
}) {
  const pathname = usePathname();
  const routeFocus = useMemo(() => focusFromPath(pathname), [pathname]);

  // Conversation state — persisted across navigation (lives at the
  // provider level, not per-page).
  const [messages, setMessages] = useState<Message[]>([]);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);

  // User can override the auto-detected focus. `null` = use route
  // focus; explicit `null` from button click = clear focus entirely.
  const [overrideFocus, setOverrideFocus] = useState<RouteFocus | "auto">(
    "auto",
  );
  const activeFocus: RouteFocus =
    overrideFocus === "auto" ? routeFocus : overrideFocus;

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // Load history once when the panel first opens. Subsequent opens
  // don't reload — the in-memory state is the source of truth.
  useEffect(() => {
    if (!isOpen || historyLoaded) return;
    let cancelled = false;
    api
      .globalAssistantHistory()
      .then((res) => {
        if (cancelled) return;
        setMessages(
          (res.messages ?? []).map((m) => ({
            id: m.id,
            role: m.role,
            content: m.content,
            tool_calls: (m.tool_calls ?? []) as ToolCall[],
            created_at: m.created_at,
          })),
        );
      })
      .catch((err) => {
        if (cancelled) return;
        // 401 just means the panel was opened before login — silent
        // skip, the user will see the empty state.
        if (err instanceof ApiError && err.status === 401) {
          return;
        }
        setHistoryError(
          err instanceof Error ? err.message : "Couldn't load history",
        );
      })
      .finally(() => {
        if (!cancelled) setHistoryLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen, historyLoaded]);

  // Seed the input when openWith() is called (e.g. from a "Try asking"
  // chip on a page).
  useEffect(() => {
    if (seedInput == null) return;
    setInput(seedInput);
    onSeedConsumed();
    // Focus the textarea after the panel transition settles.
    const t = window.setTimeout(() => inputRef.current?.focus(), 240);
    return () => window.clearTimeout(t);
  }, [seedInput, onSeedConsumed]);

  // Autofocus textarea on every open.
  useEffect(() => {
    if (!isOpen) return;
    const t = window.setTimeout(() => inputRef.current?.focus(), 240);
    return () => window.clearTimeout(t);
  }, [isOpen]);

  // Auto-scroll to bottom on new message.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [messages, sending]);

  async function handleSend() {
    const text = input.trim();
    if (!text || sending) return;
    setSending(true);
    setSendError(null);

    // Optimistically render the user's message.
    const optimisticUserId = `local-${Date.now()}`;
    const optimisticUser: Message = {
      id: optimisticUserId,
      role: "user",
      content: text,
      tool_calls: [],
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUser]);
    setInput("");

    try {
      const res = await api.globalAssistantSend(
        text,
        activeFocus.submissionId,
      );
      // Replace the optimistic user message with the server's row
      // (real id) and append the assistant reply.
      setMessages((prev) => {
        const replaced = prev.map((m) =>
          m.id === optimisticUserId
            ? { ...m, id: res.user_message_id }
            : m,
        );
        return [
          ...replaced,
          {
            id: res.assistant_message_id,
            role: "assistant",
            content: res.text,
            tool_calls: (res.tool_calls ?? []) as ToolCall[],
            created_at: new Date().toISOString(),
          },
        ];
      });
    } catch (err) {
      // Roll the optimistic message back into the input so the user
      // can retry without retyping.
      setMessages((prev) => prev.filter((m) => m.id !== optimisticUserId));
      setInput(text);
      setSendError(
        err instanceof Error ? err.message : "Something went wrong",
      );
    } finally {
      setSending(false);
    }
  }

  async function handleNewChat() {
    if (sending) return;
    if (
      messages.length > 0 &&
      !window.confirm("Start a new chat? Current conversation will be cleared.")
    ) {
      return;
    }
    try {
      await api.globalAssistantClear();
    } catch {
      /* non-fatal — just reset the local view either way */
    }
    setMessages([]);
    setSendError(null);
    setInput("");
    inputRef.current?.focus();
  }

  function onTextareaKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Cmd/Ctrl+Enter or Enter (without shift) → send.
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  const suggestions = activeFocus.submissionId
    ? SUGGESTIONS_SUBMISSION
    : SUGGESTIONS_GENERAL;
  const empty = historyLoaded && messages.length === 0 && !sending;

  return (
    <>
      {/* Backdrop */}
      <div
        aria-hidden={!isOpen}
        onClick={onClose}
        className={`fixed inset-0 z-40 bg-ink/30 backdrop-blur-[1px] transition-opacity duration-200 ${
          isOpen ? "opacity-100" : "pointer-events-none opacity-0"
        }`}
      />

      {/* Panel */}
      <aside
        role="dialog"
        aria-label="AI assistant"
        aria-hidden={!isOpen}
        className={`fixed inset-y-0 right-0 z-50 flex h-full w-full max-w-[460px] flex-col border-l border-line bg-surface shadow-raised transition-transform duration-250 ease-out ${
          isOpen ? "translate-x-0" : "translate-x-full"
        }`}
      >
        {/* Header */}
        <header className="flex items-center gap-2 border-b border-line bg-surface px-4 py-3">
          <span className="grid h-8 w-8 place-items-center rounded-md bg-secondary/10 text-secondary">
            <Sparkles size={16} />
          </span>
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-[14px] font-semibold tracking-tight text-ink">
              AI Assistant
            </h2>
            <p className="truncate text-[11.5px] text-subtle">
              Grounded in your knowledge base, projects, and reviews.
            </p>
          </div>
          <button
            type="button"
            onClick={handleNewChat}
            disabled={sending}
            title="New chat"
            className="focus-ring grid h-8 w-8 place-items-center rounded-md text-subtle transition-colors hover:bg-panel hover:text-ink disabled:opacity-50"
          >
            <Plus size={15} />
          </button>
          <button
            type="button"
            onClick={onClose}
            title="Close (Esc)"
            className="focus-ring grid h-8 w-8 place-items-center rounded-md text-subtle transition-colors hover:bg-panel hover:text-ink"
          >
            <X size={15} />
          </button>
        </header>

        {/* Context chip */}
        <div className="flex items-center gap-2 border-b border-hairline bg-panel/40 px-4 py-2 text-[11.5px]">
          <span className="text-subtle">Context:</span>
          {activeFocus.submissionId ? (
            <>
              <span className="inline-flex items-center gap-1 rounded-full bg-secondary/10 px-2 py-0.5 font-medium text-secondary">
                <Bot size={11} />
                {activeFocus.label}
              </span>
              <button
                type="button"
                onClick={() => setOverrideFocus({ submissionId: null, label: null })}
                className="ml-auto text-[11px] font-semibold text-subtle hover:text-ink"
              >
                Clear focus
              </button>
            </>
          ) : (
            <>
              <span className="inline-flex items-center gap-1 rounded-full bg-panel px-2 py-0.5 font-medium text-subtle">
                Whole platform
              </span>
              {routeFocus.submissionId ? (
                <button
                  type="button"
                  onClick={() => setOverrideFocus("auto")}
                  className="ml-auto text-[11px] font-semibold text-secondary hover:underline"
                >
                  Use this submission
                </button>
              ) : null}
            </>
          )}
        </div>

        {/* Messages */}
        <div
          ref={scrollRef}
          className="flex-1 overflow-y-auto px-4 py-4"
        >
          {!historyLoaded ? (
            <div className="grid h-full place-items-center text-[12.5px] text-subtle">
              <span className="inline-flex items-center gap-2">
                <Loader2 size={13} className="animate-spin" /> Loading…
              </span>
            </div>
          ) : empty ? (
            <EmptyState
              suggestions={suggestions}
              onPick={(s) => {
                setInput(s);
                inputRef.current?.focus();
              }}
            />
          ) : (
            <div className="flex flex-col gap-4">
              {messages.map((m) => (
                <MessageRow key={m.id} message={m} />
              ))}
              {sending ? (
                <div className="flex items-center gap-2 text-[12.5px] text-subtle">
                  <Loader2 size={13} className="animate-spin text-secondary" />
                  Thinking…
                </div>
              ) : null}
              {sendError ? (
                <div className="rounded-md border border-risk/30 bg-risk-soft px-3 py-2 text-[12.5px] text-risk">
                  {sendError}
                </div>
              ) : null}
              {historyError ? (
                <div className="rounded-md border border-caution/30 bg-caution-soft px-3 py-2 text-[12px] text-caution">
                  {historyError}
                </div>
              ) : null}
            </div>
          )}
        </div>

        {/* Composer */}
        <footer className="border-t border-line bg-surface px-3 py-3">
          <div className="flex items-end gap-2 rounded-lg border border-line bg-surface px-2 py-1.5 focus-within:border-secondary">
            <textarea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onTextareaKeyDown}
              placeholder={
                activeFocus.submissionId
                  ? "Ask about this submission, the KB, or the platform…"
                  : "Ask about the regulations, your projects, or anything else…"
              }
              rows={1}
              className="max-h-40 min-h-[28px] flex-1 resize-none bg-transparent px-1 py-1 text-[13px] text-ink placeholder:text-subtle focus:outline-none"
            />
            <button
              type="button"
              onClick={handleSend}
              disabled={sending || !input.trim()}
              title="Send (Enter)"
              className="focus-ring grid h-8 w-8 shrink-0 place-items-center rounded-md bg-secondary text-white transition-colors hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {sending ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <ArrowUp size={14} />
              )}
            </button>
          </div>
          <p className="mt-1.5 text-center text-[10.5px] text-subtle">
            Enter to send · Shift+Enter for newline · Esc to close
          </p>
        </footer>
      </aside>
    </>
  );
}

// ---------------------------------------------------------------------------
// Subcomponents
// ---------------------------------------------------------------------------

function EmptyState({
  suggestions,
  onPick,
}: {
  suggestions: string[];
  onPick: (s: string) => void;
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 text-center">
      <span className="grid h-12 w-12 place-items-center rounded-full bg-secondary/10 text-secondary">
        <Sparkles size={20} />
      </span>
      <div>
        <h3 className="text-[14px] font-semibold text-ink">
          How can I help?
        </h3>
        <p className="mt-1 max-w-[260px] text-[12px] text-subtle">
          I&rsquo;ve got tools to read your KB, projects, submissions, and
          findings. Ask me anything.
        </p>
      </div>
      <div className="flex w-full flex-col gap-1.5">
        {suggestions.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => onPick(s)}
            className="focus-ring rounded-md border border-line bg-surface px-3 py-2 text-left text-[12.5px] text-ink transition-colors hover:border-secondary/40 hover:bg-secondary/5"
          >
            {s}
          </button>
        ))}
      </div>
    </div>
  );
}

function MessageRow({ message }: { message: Message }) {
  const isUser = message.role === "user";

  // Assistant-only: aggregate KB hits + code lookups into one Sources
  // strip; build the section→source index so prose §X.Y refs become
  // clickable. Done inside a hook so it only runs when tool_calls
  // change.
  const sources = useMemo(
    () => (isUser ? [] : collectSources(message.tool_calls)),
    [isUser, message.tool_calls],
  );
  const sectionIndex = useMemo(
    () => buildSectionIndex(sources),
    [sources],
  );

  // Track the source the user last "jumped to" via a section-ref click
  // so we can highlight + scroll that card into view. Refs to each
  // card live in a Map so onSourceClick can look them up.
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const cardRefs = useRef<Map<string, HTMLElement | null>>(new Map());
  const [showRaw, setShowRaw] = useState(false);

  function handleSourceClick(key: string) {
    setFocusedKey(key);
    const el = cardRefs.current.get(key);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  if (isUser) {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-lg rounded-tr-sm bg-secondary px-3 py-2 text-[13px] leading-relaxed text-white">
          <div className="whitespace-pre-wrap">{message.content}</div>
        </div>
      </div>
    );
  }

  // Tool calls that aren't sources (action results, finding lookups,
  // design-page renders, etc.) still deserve their own cards — a
  // "decide_finding" success message shouldn't get hidden behind a
  // collapsed "raw" section. We split: source-bearing tools collapse
  // into the Sources strip, everything else shows as a card.
  const sourceToolNames = new Set(["search_kb", "lookup_code_section"]);
  const nonSourceCalls = message.tool_calls.filter(
    (c) => !sourceToolNames.has(c.name),
  );

  return (
    <div className="flex flex-col gap-2">
      {message.content ? (
        <div className="flex items-start gap-2">
          <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full bg-secondary/10 text-secondary">
            <Sparkles size={12} />
          </span>
          <div className="min-w-0 flex-1">
            <AssistantMarkdown
              text={message.content}
              sectionToSourceKey={sectionIndex}
              onSourceClick={handleSourceClick}
            />
          </div>
        </div>
      ) : null}
      {nonSourceCalls.length > 0 ? (
        <div className="ml-8 flex flex-col gap-2">
          {nonSourceCalls.map((call, i) => (
            <ToolCallCard key={i} call={call} />
          ))}
        </div>
      ) : null}
      {sources.length > 0 ? (
        <div className="ml-8">
          <SourcesStrip
            sources={sources}
            focusedKey={focusedKey}
            onCardRef={(key, el) => {
              if (el) cardRefs.current.set(key, el);
              else cardRefs.current.delete(key);
            }}
          />
          <button
            type="button"
            onClick={() => setShowRaw((v) => !v)}
            className="mt-2 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle hover:text-ink"
          >
            {showRaw ? "Hide raw tool calls" : "Show raw tool calls"}
          </button>
          {showRaw ? (
            <div className="mt-2 flex flex-col gap-2">
              {message.tool_calls
                .filter((c) => sourceToolNames.has(c.name))
                .map((call, i) => (
                  <ToolCallCard key={i} call={call} />
                ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
