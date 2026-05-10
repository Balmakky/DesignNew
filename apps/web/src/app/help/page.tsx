"use client";

import Link from "next/link";
import {
  ArrowRight,
  BookOpen,
  Building2,
  FileSearch,
  FileSpreadsheet,
  Library,
  MessageCircle,
  Sparkles,
} from "lucide-react";
import { PageShell, Panel } from "@/src/components/ui";

/**
 * Help / quick-start page. Lives at /help.
 *
 * Designed to be read in 60 seconds. Three sections:
 *   1. The end-to-end workflow (one diagram + bullets)
 *   2. The Knowledge Hub — Regulation vs Reference distinction
 *   3. The Review workspace — the 3-pane reviewer + chat tab
 *
 * Linked from the help icon in the top nav. Public (no auth needed
 * even when auth is enabled) so users can read it before signing up.
 */
export default function HelpPage() {
  return (
    <PageShell
      title="Quick start"
      eyebrow="WhiteHelmet AI Design Analysis"
      crumbs={[
        { label: "Home", href: "/" },
        { label: "Help" },
      ]}
    >
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_320px]">
        {/* Main column */}
        <div className="flex flex-col gap-5">
          {/* The mental model */}
          <Panel padded>
            <div className="flex items-start gap-3">
              <span className="grid h-10 w-10 shrink-0 place-items-center rounded-md bg-secondary text-white shadow-soft">
                <Sparkles size={18} />
              </span>
              <div>
                <h2 className="text-[15px] font-semibold text-ink">
                  How a review works
                </h2>
                <p className="mt-1 max-w-xl text-[12.5px] leading-5 text-ink/85">
                  WhiteHelmet AI compares your design against the
                  regulations you choose. For each potential
                  non-compliance it produces a finding with a citation
                  back to the exact clause. You confirm, dismiss, or
                  comment on each one — and end with an audit trail.
                </p>
              </div>
            </div>
            <ol className="mt-5 grid gap-3 md:grid-cols-2">
              <Step
                n={1}
                icon={<Library size={14} />}
                title="Stock the Knowledge Hub"
                body="Upload the regulations you'll review against — SBC, IBC, ASHRAE, ASCE, ICC. Each goes in its own code pack."
              />
              <Step
                n={2}
                icon={<Building2 size={14} />}
                title="Create a project + submission"
                body="A project groups submissions for one building or scope. Each submission is one review cycle."
              />
              <Step
                n={3}
                icon={<Sparkles size={14} />}
                title="Upload + AI extracts context"
                body="Drop in design PDFs and supporting docs. The wizard's AI extraction reads the cover sheets and proposes the project facts."
              />
              <Step
                n={4}
                icon={<FileSearch size={14} />}
                title="Launch the review"
                body="Pick the regulation packs to check against. The agent classifies, retrieves, drafts findings, and verifies citations."
              />
              <Step
                n={5}
                icon={<MessageCircle size={14} />}
                title="Triage findings + chat"
                body="Three-pane workspace: list, evidence viewer, finding details. Switch to Chat for an AI assistant with full context."
              />
              <Step
                n={6}
                icon={<FileSpreadsheet size={14} />}
                title="Export the register"
                body="Sortable + filterable findings table with CSV export — what you send back to the design team."
              />
            </ol>
          </Panel>

          {/* Regulation vs Reference */}
          <Panel padded>
            <div className="flex items-start gap-3">
              <span className="grid h-10 w-10 shrink-0 place-items-center rounded-md bg-good text-white shadow-soft">
                <BookOpen size={18} />
              </span>
              <div className="flex-1">
                <h2 className="text-[15px] font-semibold text-ink">
                  Regulation vs Reference
                </h2>
                <p className="mt-1 text-[12.5px] leading-5 text-ink/85">
                  When you upload a document to the Knowledge Hub, you
                  pick a type. This determines whether the AI extracts
                  individual requirements from it.
                </p>
              </div>
            </div>
            <div className="mt-4 grid gap-3 md:grid-cols-2">
              <KindCard
                tone="brand"
                label="Regulation"
                examples="SBC 201/801, IBC, ICC, ASCE 7, NFPA codes"
                description="Code documents with mandatory shall/must/required clauses. The AI extracts each clause as a structured requirement, which the review engine compares against your design."
              />
              <KindCard
                tone="good"
                label="Reference"
                examples="ASHRAE Handbook, design guides, manufacturer data, manuals"
                description="Informative documents — design guidance, property tables, worked examples. The AI doesn't extract requirements (these aren't normative). They're chunked and embedded so the review engine can cite them as supporting evidence."
              />
            </div>
            <p className="mt-3 text-[11.5px] leading-5 text-subtle">
              <strong className="text-ink">Why this matters:</strong> if
              you upload a handbook as &ldquo;Regulation,&rdquo; the AI
              hallucinates fake requirements out of property tables and
              equations. If you upload a code as &ldquo;Reference,&rdquo;
              it never produces compliance findings. Pick correctly on
              upload — you can also re-ingest with the right type later.
            </p>
          </Panel>

          {/* Review workspace */}
          <Panel padded>
            <div className="flex items-start gap-3">
              <span className="grid h-10 w-10 shrink-0 place-items-center rounded-md bg-accent-blue/10 text-accent-blue shadow-soft">
                <FileSearch size={18} />
              </span>
              <div>
                <h2 className="text-[15px] font-semibold text-ink">
                  The review workspace
                </h2>
                <p className="mt-1 max-w-xl text-[12.5px] leading-5 text-ink/85">
                  Three panes built for fast triage. Keyboard shortcuts
                  drive everything — press{" "}
                  <kbd className="rounded border border-line bg-panel px-1 py-0.5 font-mono text-[10px]">
                    ?
                  </kbd>{" "}
                  in the workspace to see them.
                </p>
              </div>
            </div>
            <div className="mt-4 grid gap-3 md:grid-cols-3">
              <Pane title="Findings list" body="Compact left rail. Click to focus. j/k or arrow keys move." />
              <Pane title="Evidence viewer" body="Cited PDF page + the regulation clause, side-by-side. Always visible while you decide." />
              <Pane title="Details / Chat" body="Right pane has two tabs. Details: requirement, gap, recommendation, decision controls. Chat: AI assistant scoped to this submission." />
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-2 text-[12px] text-subtle">
              Shortcuts:{" "}
              {[
                ["A", "Accept"],
                ["D", "Dismiss"],
                ["N", "Needs more info"],
                ["1–5", "Filter by severity"],
                ["?", "All shortcuts"],
              ].map(([k, label]) => (
                <span
                  key={k}
                  className="inline-flex items-center gap-1.5 rounded-md border border-hairline bg-surface px-2 py-0.5"
                >
                  <kbd className="rounded border border-line bg-panel px-1 py-0.5 font-mono text-[10px] text-ink">
                    {k}
                  </kbd>
                  <span>{label}</span>
                </span>
              ))}
            </div>
          </Panel>
        </div>

        {/* Sidebar */}
        <aside className="flex flex-col gap-3">
          <Panel padded tone="brand">
            <div className="text-[11px] font-semibold uppercase tracking-[0.1em] text-brand">
              Get started
            </div>
            <p className="mt-1 text-[12.5px] leading-5 text-ink/85">
              Already have a project? Open it from{" "}
              <strong>Home</strong>. Otherwise, create one to begin.
            </p>
            <Link
              href="/"
              className="focus-ring mt-3 inline-flex items-center gap-1.5 rounded-md bg-brand-600 px-3 py-1.5 text-[12.5px] font-semibold text-white hover:bg-brand-700"
            >
              Go to projects <ArrowRight size={12} />
            </Link>
          </Panel>
          <Panel padded>
            <div className="text-[11px] font-semibold uppercase tracking-[0.1em] text-subtle">
              Common questions
            </div>
            <div className="mt-2 flex flex-col gap-3 text-[12px] leading-5">
              <div>
                <div className="font-semibold text-ink">
                  Which file types upload?
                </div>
                <div className="text-subtle">
                  PDFs (digital + scanned), PNG / JPG drawings, plain
                  text, Markdown. Designs are best as PDF — the agent
                  reads them with vision when needed.
                </div>
              </div>
              <div>
                <div className="font-semibold text-ink">
                  How long do reviews take?
                </div>
                <div className="text-subtle">
                  Typically 5–15 minutes. Depends on design size and
                  number of regulation packs selected.
                </div>
              </div>
              <div>
                <div className="font-semibold text-ink">
                  Can I delete an uploaded file?
                </div>
                <div className="text-subtle">
                  Yes — Documents tab → trash icon next to the file.
                </div>
              </div>
              <div>
                <div className="font-semibold text-ink">
                  Stuck mid-review?
                </div>
                <div className="text-subtle">
                  Use the Chat tab in the review workspace. Ask "what's
                  blocking finding F-007" or "summarize the open
                  critical issues."
                </div>
              </div>
            </div>
          </Panel>
        </aside>
      </div>
    </PageShell>
  );
}

function Step({
  n,
  icon,
  title,
  body,
}: {
  n: number;
  icon: React.ReactNode;
  title: string;
  body: string;
}) {
  return (
    <li className="flex items-start gap-3 rounded-md border border-hairline bg-panel/30 px-3 py-2.5">
      <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-secondary text-[11.5px] font-semibold text-white">
        {n}
      </span>
      <div className="min-w-0">
        <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
          <span className="text-secondary">{icon}</span>
          {title}
        </div>
        <p className="mt-0.5 text-[11.5px] leading-5 text-subtle">{body}</p>
      </div>
    </li>
  );
}

function KindCard({
  tone,
  label,
  examples,
  description,
}: {
  tone: "brand" | "good";
  label: string;
  examples: string;
  description: string;
}) {
  const toneCls =
    tone === "good"
      ? "border-good/30 bg-good-soft/30"
      : "border-brand/20 bg-brand-soft/40";
  const labelCls = tone === "good" ? "text-good" : "text-brand";
  return (
    <div className={`rounded-md border ${toneCls} p-3`}>
      <div className={`text-[11px] font-semibold uppercase tracking-[0.1em] ${labelCls}`}>
        {label}
      </div>
      <div className="mt-0.5 text-[11px] text-subtle italic">{examples}</div>
      <p className="mt-2 text-[12px] leading-5 text-ink/85">{description}</p>
    </div>
  );
}

function Pane({ title, body }: { title: string; body: string }) {
  return (
    <div className="rounded-md border border-hairline bg-panel/40 px-3 py-2.5">
      <div className="text-[12.5px] font-semibold text-ink">{title}</div>
      <p className="mt-0.5 text-[11.5px] leading-5 text-subtle">{body}</p>
    </div>
  );
}
