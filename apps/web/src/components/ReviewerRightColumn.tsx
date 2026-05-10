"use client";

import { useEffect } from "react";
import {
  ArrowUpRight,
  Clock,
  Lock,
  MessageSquare,
  Send,
  Sparkles,
} from "lucide-react";
import type { Finding } from "@/src/lib/types";
import { useAssistant } from "./GlobalAssistant";

/**
 * Right column — Comments (stub) + AI Chat (launcher into the global
 * assistant).
 *
 * Tab selection and the optional "seedPrompt" are controlled by the
 * page so the FindingDetail buttons (Ask AI / Challenge this finding)
 * can flip the column to chat and pre-load a question.
 *
 * When `seedPrompt` is set the chat tab surfaces a "Ready to ask"
 * card at the top with the prompt body and a one-click Send button
 * that pops the global assistant pre-seeded with the text.
 */

type Tab = "comments" | "chat";

export function ReviewerRightColumn({
  finding,
  totalFindings,
  tab,
  onTabChange,
  seedPrompt,
  onSeedConsumed,
}: {
  finding: Finding | null;
  totalFindings: number;
  tab: Tab;
  onTabChange: (t: Tab) => void;
  seedPrompt?: string | null;
  onSeedConsumed?: () => void;
}) {
  return (
    <div className="flex h-full flex-col">
      <div className="shrink-0 flex items-center gap-0 border-b border-line bg-surface px-1.5 py-1">
        <TabButton
          active={tab === "comments"}
          onClick={() => onTabChange("comments")}
          icon={<MessageSquare size={11} />}
          label="Comments"
        />
        <TabButton
          active={tab === "chat"}
          onClick={() => onTabChange("chat")}
          icon={<Sparkles size={11} />}
          label="AI Chat"
        />
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">
        {tab === "comments" ? (
          <CommentsTab finding={finding} />
        ) : (
          <ChatTab
            finding={finding}
            totalFindings={totalFindings}
            seedPrompt={seedPrompt ?? null}
            onSeedConsumed={onSeedConsumed}
          />
        )}
      </div>
    </div>
  );
}

function TabButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`focus-ring inline-flex flex-1 items-center justify-center gap-1.5 rounded px-2 py-1 text-[11.5px] font-semibold transition-colors ${
        active
          ? "bg-panel text-ink"
          : "text-subtle hover:text-ink"
      }`}
    >
      {icon}
      {label}
    </button>
  );
}

// ---------------------------------------------------------------------------
// Anchor strip — what the column is "talking about"
// ---------------------------------------------------------------------------

function AnchorStrip({
  label,
  finding,
  fallback,
}: {
  label: string;
  finding: Finding | null;
  fallback: string;
}) {
  return (
    <div className="shrink-0 border-b border-line bg-panel/30 px-3 py-1.5">
      <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
        {label}
      </div>
      <div className="mt-0.5 flex items-center gap-1.5 text-[12px] text-ink">
        {finding ? (
          <>
            <span className="rounded border border-line bg-surface px-1 py-px font-mono text-[10px] uppercase tracking-[0.04em] text-subtle">
              {finding.issue_code}
            </span>
            <span className="line-clamp-1 font-medium">{finding.title}</span>
          </>
        ) : (
          <span className="text-muted italic">{fallback}</span>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Comments tab — stub
// ---------------------------------------------------------------------------

function CommentsTab({ finding }: { finding: Finding | null }) {
  return (
    <div className="flex h-full flex-col">
      <AnchorStrip
        label="Thread on"
        finding={finding}
        fallback="Select a finding to start a thread"
      />

      <div className="thin-scroll flex-1 overflow-y-auto px-4 py-5">
        <div className="rounded-md border border-dashed border-line bg-panel/30 p-4 text-center">
          <span className="mx-auto grid h-8 w-8 place-items-center rounded-full bg-secondary-soft text-secondary">
            <MessageSquare size={14} />
          </span>
          <div className="mt-2 inline-flex items-center gap-1 rounded-full bg-caution-soft px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-[0.08em] text-caution">
            <Clock size={9} />
            Coming soon
          </div>
          <h3 className="mt-2 text-[12.5px] font-semibold text-ink">
            Comments are on the way
          </h3>
          <p className="mx-auto mt-1 max-w-[240px] text-[11.5px] leading-5 text-subtle">
            Per-finding threads with @mentions ship with the next backend
            drop. For now, use AI Chat.
          </p>
        </div>
      </div>

      <div className="shrink-0 border-t border-line bg-surface px-3 py-2">
        <div
          aria-disabled
          className="flex items-center gap-1.5 rounded border border-dashed border-line bg-panel/40 px-2 py-1.5 text-[11px] text-muted"
        >
          <Lock size={10} />
          <span className="flex-1">Comments aren&rsquo;t available yet</span>
          <span className="text-[9.5px] uppercase tracking-[0.08em]">
            soon
          </span>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// AI Chat tab — launcher into GlobalAssistant
// ---------------------------------------------------------------------------

function ChatTab({
  finding,
  totalFindings,
  seedPrompt,
  onSeedConsumed,
}: {
  finding: Finding | null;
  totalFindings: number;
  seedPrompt: string | null;
  onSeedConsumed?: () => void;
}) {
  const assistant = useAssistant();

  // Quick prompts. Finding-specific when one is selected, otherwise
  // submission-level.
  const chips: string[] = finding
    ? [
        `Explain ${finding.issue_code} in plain English`,
        `Is ${finding.issue_code} really a problem?`,
        `Draft an RFI to the design team for ${finding.issue_code}`,
        `What evidence would close ${finding.issue_code}?`,
      ]
    : [
        "Summarise the critical findings",
        "Which findings should I review first?",
        "Most-cited regulation across these findings",
      ];

  // When a seed prompt is set, scroll/focus that card.
  // (Just an effect to keep the panel pristine if it's already open.)
  useEffect(() => {
    if (seedPrompt) {
      // No-op — render takes care of the highlight.
    }
  }, [seedPrompt]);

  const sendSeed = () => {
    if (!seedPrompt) return;
    assistant.openWith(seedPrompt);
    onSeedConsumed?.();
  };

  return (
    <div className="flex h-full flex-col">
      <AnchorStrip
        label="Talking about"
        finding={finding}
        fallback={`The full submission (${totalFindings} ${
          totalFindings === 1 ? "finding" : "findings"
        })`}
      />

      <div className="thin-scroll flex-1 overflow-y-auto px-3 py-3">
        {/* Seed prompt card — appears when the user clicked "Challenge
            this finding" or "Ask AI about this" with a seed. One click
            sends it to the assistant. */}
        {seedPrompt ? (
          <div className="mb-3 overflow-hidden rounded-md border border-secondary/40 bg-secondary-soft/40">
            <div className="flex items-center gap-1.5 border-b border-secondary/20 bg-secondary-soft/50 px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.1em] text-secondary">
              <Sparkles size={10} />
              Ready to ask
            </div>
            <div className="px-2.5 py-2 text-[12px] leading-[1.5] text-ink">
              {seedPrompt}
            </div>
            <div className="flex items-center justify-end gap-1.5 border-t border-secondary/20 bg-secondary-soft/30 px-2.5 py-1.5">
              <button
                type="button"
                onClick={() => onSeedConsumed?.()}
                className="focus-ring rounded px-1.5 py-0.5 text-[11px] text-subtle hover:text-ink"
              >
                Dismiss
              </button>
              <button
                type="button"
                onClick={sendSeed}
                className="focus-ring inline-flex items-center gap-1 rounded bg-secondary px-2 py-1 text-[11px] font-semibold text-white shadow-soft hover:bg-secondary/90"
              >
                <Send size={10} />
                Send to assistant
              </button>
            </div>
          </div>
        ) : null}

        <button
          type="button"
          onClick={assistant.open}
          className="focus-ring inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[12.5px] font-semibold text-white shadow-soft transition-colors hover:bg-secondary/90"
        >
          <Sparkles size={12} />
          Open AI assistant
          <ArrowUpRight size={11} />
        </button>

        <div className="mt-4">
          <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-subtle">
            Quick prompts
          </div>
          <ul className="mt-1.5 flex flex-col gap-1">
            {chips.map((chip) => (
              <li key={chip}>
                <button
                  type="button"
                  onClick={() => assistant.openWith(chip)}
                  className="focus-ring group flex w-full items-start gap-1.5 rounded border border-line bg-surface px-2 py-1.5 text-left text-[11.5px] leading-[1.5] text-ink transition-colors hover:border-secondary/40 hover:bg-secondary-soft/40"
                >
                  <Sparkles
                    size={9}
                    className="mt-0.5 shrink-0 text-secondary"
                    aria-hidden
                  />
                  <span className="flex-1">{chip}</span>
                  <ArrowUpRight
                    size={10}
                    className="mt-0.5 shrink-0 text-muted transition-colors group-hover:text-secondary"
                  />
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}
