"use client";

import { useEffect, useState } from "react";
import {
  CheckCircle2,
  HelpCircle,
  Loader2,
  MessageCircleQuestion,
  Send,
  Shield,
  Sparkles,
  XCircle,
} from "lucide-react";
import { api } from "@/src/lib/api";
import type {
  ChallengeAiAction,
  Finding,
  IssueChallengeMessage,
} from "@/src/lib/types";

/**
 * Reviewer talkback panel — challenge a finding, AI responds inline.
 *
 * Mounts under the standard finding detail panel. Empty state shows a
 * single CTA ("Challenge this finding") so reviewers who don't push
 * back don't see an extra noisy chat box. As soon as one message is
 * posted, the thread expands into a normal back-and-forth.
 *
 * AI responses come back as one of three actions (concede / counter /
 * clarify) and each one renders with a different visual treatment so
 * the reviewer can instantly see whether the AI agreed or pushed back:
 *
 *   - concede  — green check, quick "dismiss" CTA below the message.
 *   - counter  — purple shield, citations rendered as quoted blockquotes.
 *   - clarify  — amber question mark, prompt for the reviewer to add
 *                more info.
 *
 * Network behaviour: every post round-trips to `/findings/{id}/challenge`
 * and the response carries the WHOLE updated thread so we don't need
 * to mutate state piecewise. The endpoint also returns the post-action
 * issue state (status / severity / confidence) and we surface that to
 * the parent via the `onIssueUpdated` callback so the rest of the
 * detail panel can re-render the demotion badges.
 */

const ACTION_TONE: Record<
  ChallengeAiAction,
  { label: string; bg: string; border: string; text: string; Icon: typeof Shield }
> = {
  concede: {
    label: "AI concedes",
    bg: "bg-good/10",
    border: "border-good/30",
    text: "text-good",
    Icon: CheckCircle2,
  },
  counter: {
    label: "AI defends finding",
    bg: "bg-secondary-soft/40",
    border: "border-secondary/40",
    text: "text-secondary",
    Icon: Shield,
  },
  clarify: {
    label: "AI needs clarification",
    bg: "bg-caution-soft/50",
    border: "border-caution/30",
    text: "text-caution",
    Icon: HelpCircle,
  },
};

export function FindingChallenge({
  finding,
  onIssueUpdated,
}: {
  finding: Finding;
  onIssueUpdated?: (next: Partial<Finding>) => void;
}) {
  const [thread, setThread] = useState<IssueChallengeMessage[]>([]);
  const [loading, setLoading] = useState(true);
  const [posting, setPosting] = useState(false);
  const [draft, setDraft] = useState("");
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Load existing thread on mount + every time the finding changes
  // (the reviewer flips through findings via the keyboard shortcuts
  // — the panel below shouldn't show stale conversation from the
  // prior issue).
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setDraft("");
    api
      .challengeThread(finding.id)
      .then((rows) => {
        if (cancelled) return;
        setThread(rows);
        // Auto-open if there's already a conversation; otherwise
        // collapse to the CTA so the panel doesn't dominate the
        // detail view for findings the reviewer doesn't challenge.
        setOpen(rows.length > 0);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Failed to load thread");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [finding.id]);

  async function submit() {
    const trimmed = draft.trim();
    if (!trimmed || posting) return;
    setPosting(true);
    setError(null);
    try {
      const result = await api.postChallenge(finding.id, trimmed);
      setThread(result.thread);
      setDraft("");
      // Tell the parent panel the issue may have been demoted (concede).
      onIssueUpdated?.({
        status: result.issue.status,
        severity: result.issue.severity,
        confidence: result.issue.confidence,
      });
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Couldn't send the challenge — please try again.",
      );
    } finally {
      setPosting(false);
    }
  }

  // Empty + collapsed → single CTA. Once a message exists, always show.
  if (!open && thread.length === 0 && !loading) {
    return (
      <section className="overflow-hidden rounded-lg border border-line bg-surface">
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="focus-ring flex w-full items-center gap-2 bg-panel/40 px-4 py-2.5 text-left text-[12px] font-semibold text-subtle hover:text-secondary"
        >
          <MessageCircleQuestion size={13} className="text-secondary" />
          Challenge this finding
          <span className="ml-auto text-[11px] font-normal text-muted">
            Push back if it doesn&rsquo;t apply — the AI will concede,
            counter, or ask a question.
          </span>
        </button>
      </section>
    );
  }

  return (
    <section className="overflow-hidden rounded-lg border border-line bg-surface">
      <header className="flex items-center gap-2 border-b border-line bg-panel/40 px-4 py-2.5">
        <MessageCircleQuestion size={13} className="text-secondary" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-subtle">
          Challenge thread
        </span>
        {thread.length > 0 ? (
          <span className="ml-2 rounded-full bg-secondary-soft px-2 py-0.5 text-[10px] font-semibold text-secondary">
            {thread.length} message
            {thread.length === 1 ? "" : "s"}
          </span>
        ) : null}
      </header>

      {loading ? (
        <div className="flex items-center gap-2 px-4 py-3 text-[12px] text-subtle">
          <Loader2 size={12} className="animate-spin" />
          Loading thread…
        </div>
      ) : (
        <ul className="divide-y divide-line/60">
          {thread.map((msg) => (
            <ThreadRow key={msg.id} msg={msg} />
          ))}
        </ul>
      )}

      {error ? (
        <div className="border-t border-risk/30 bg-risk-soft px-4 py-2 text-[12px] text-risk">
          {error}
        </div>
      ) : null}

      <div className="border-t border-line bg-panel/20 p-3">
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              submit();
            }
          }}
          placeholder={
            thread.length === 0
              ? "Why doesn't this apply? Cite the exception or alternate compliance path."
              : "Push back further, ask a follow-up, or accept the AI's response."
          }
          rows={3}
          disabled={posting}
          className="focus-ring w-full resize-none rounded-md border border-line bg-surface px-3 py-2 text-[13px] text-ink placeholder:text-muted disabled:opacity-60"
        />
        <div className="mt-2 flex items-center gap-2">
          <span className="text-[10.5px] text-muted">
            ⌘/Ctrl + Enter to send
          </span>
          <button
            type="button"
            onClick={submit}
            disabled={posting || !draft.trim()}
            className="focus-ring ml-auto inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {posting ? (
              <Loader2 size={12} className="animate-spin" />
            ) : (
              <Send size={12} />
            )}
            Send to AI
          </button>
        </div>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Single message row
// ---------------------------------------------------------------------------

function ThreadRow({ msg }: { msg: IssueChallengeMessage }) {
  if (msg.role === "reviewer") {
    return (
      <li className="px-4 py-3">
        <div className="flex items-baseline gap-2 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
          Reviewer
          <span className="font-normal normal-case text-muted">
            {formatWhen(msg.created_at)}
          </span>
        </div>
        <p className="mt-1 whitespace-pre-line text-[13px] leading-6 text-ink">
          {msg.content}
        </p>
      </li>
    );
  }

  // Assistant row — colour-coded by action
  const action = (msg.ai_action ?? "clarify") as ChallengeAiAction;
  const tone = ACTION_TONE[action] ?? ACTION_TONE.clarify;
  const Icon = tone.Icon;
  const citations =
    Array.isArray(msg.metadata?.citations) ? msg.metadata.citations : [];

  return (
    <li className={`border-l-4 px-4 py-3 ${tone.border} ${tone.bg}`}>
      <div className={`flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-[0.1em] ${tone.text}`}>
        <Sparkles size={11} />
        AI Reviewer
        <Icon size={11} className="ml-1" />
        <span className="font-semibold">{tone.label}</span>
        <span className="ml-auto font-normal normal-case text-muted">
          {formatWhen(msg.created_at)}
        </span>
      </div>
      <p className="mt-1 whitespace-pre-line text-[13px] leading-6 text-ink">
        {msg.content}
      </p>
      {citations.length > 0 ? (
        <ul className="mt-2 space-y-1">
          {citations.map((c, i) => (
            <li
              key={`${c.ref}-${i}`}
              className="rounded border border-line bg-white/60 px-2 py-1.5 text-[11.5px] italic leading-5 text-subtle"
            >
              <span className="not-italic font-mono text-[10px] text-secondary">
                [{c.ref}]
              </span>{" "}
              &ldquo;{c.quote}&rdquo;
            </li>
          ))}
        </ul>
      ) : null}
      {action === "concede" ? (
        <div className="mt-2 flex items-center gap-2 text-[11.5px] text-good">
          <CheckCircle2 size={12} />
          <span>
            Finding has been demoted to <strong>needs more info</strong> —
            dismiss it explicitly above to finalise.
          </span>
        </div>
      ) : null}
    </li>
  );
}

function formatWhen(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diffMs = Date.now() - d.getTime();
  const minutes = Math.floor(diffMs / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
