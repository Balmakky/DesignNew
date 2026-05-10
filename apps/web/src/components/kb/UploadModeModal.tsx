"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileText,
  Sparkles,
  X,
} from "lucide-react";

/**
 * Upload-mode confirmation modal.
 *
 * The KB has two ingestion pipelines that look identical at the
 * upload step but produce wildly different downstream artifacts:
 *
 *   - Regulations → Rules: vision OCR + chunked + embedded + LLM
 *     extracts every shall/must/may clause into kb_requirements.
 *     The review engine cites these requirements when writing
 *     findings. ~3-5× the per-document cost of Smart RAG, ~5-10×
 *     the wall-clock time on big docs.
 *
 *   - Smart RAG: vision OCR + chunked + embedded. Retrievable from
 *     the assistant chat / context-fetch. No clause extraction.
 *
 * Picking the wrong one is expensive: a regulation ingested as
 * Smart RAG won't drive any findings; a narrative ingested as
 * Regulations runs the LLM clause extractor against text that
 * has no normative clauses, wastes tokens, and produces zero
 * useful requirements.
 *
 * The modal defaults to the active folder's mode (so the user can
 * just hit Enter when they're in the right tab) but makes the
 * choice explicit per upload so it's always a deliberate decision.
 */

export function UploadModeModal({
  files,
  folderKind,
  folderName,
  onConfirm,
  onCancel,
}: {
  files: File[];
  folderKind: "regulation" | "smart_rag";
  folderName: string;
  onConfirm: (kind: "regulation" | "reference") => void;
  onCancel: () => void;
}) {
  // Default selection follows the folder's mode. The user can flip
  // either way on a per-upload basis.
  const defaultKind: "regulation" | "reference" =
    folderKind === "smart_rag" ? "reference" : "regulation";
  const [pick, setPick] = useState<"regulation" | "reference">(defaultKind);

  // Esc cancels, Enter confirms — a zero-mouse keyboard path for
  // power users.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCancel();
      } else if (e.key === "Enter") {
        e.preventDefault();
        onConfirm(pick);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [pick, onConfirm, onCancel]);

  const mismatch =
    (folderKind === "regulation" && pick === "reference") ||
    (folderKind === "smart_rag" && pick === "regulation");

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Choose ingestion mode"
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 backdrop-blur-sm"
      onClick={onCancel}
    >
      <div
        className="w-[640px] max-w-[92vw] overflow-hidden rounded-xl border border-line bg-surface shadow-raised"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <header className="flex items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div>
            <div className="text-[10.5px] font-semibold uppercase tracking-[0.12em] text-subtle">
              Ingest into {folderName}
            </div>
            <h2 className="mt-1 text-[15px] font-semibold tracking-tight text-ink">
              How should we process {files.length === 1 ? "this document" : `these ${files.length} documents`}?
            </h2>
          </div>
          <button
            type="button"
            onClick={onCancel}
            aria-label="Cancel upload"
            className="focus-ring rounded-md border border-line bg-surface p-1 text-subtle hover:border-ink hover:text-ink"
          >
            <X size={13} />
          </button>
        </header>

        {/* File preview — shows what's about to be ingested. */}
        {files.length > 0 ? (
          <div className="border-b border-line/70 bg-panel/30 px-5 py-2.5">
            <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] text-subtle">
              <FileText size={11} />
              <span className="font-semibold text-ink">
                {files.length} file{files.length === 1 ? "" : "s"}:
              </span>
              <span className="line-clamp-1">
                {files.slice(0, 3).map((f) => f.name).join(", ")}
                {files.length > 3 ? `, +${files.length - 3} more` : ""}
              </span>
            </div>
          </div>
        ) : null}

        {/* Mode picker — two big choice cards. */}
        <div className="flex flex-col gap-2 p-5">
          <ModeCard
            title="Regulations → Rules"
            subtitle="Extract normative requirements"
            description="Run the full structured pipeline. Every shall / must / may clause gets pulled into kb_requirements with section number + applicability. Use for SBC, IBC, ASCE, ASHRAE, NFPA, etc."
            cost="Slower + 3-5× cost per page"
            tone="purple"
            icon={<Sparkles size={14} />}
            recommended={folderKind === "regulation"}
            selected={pick === "regulation"}
            onSelect={() => setPick("regulation")}
          />
          <ModeCard
            title="Smart RAG"
            subtitle="Retrieval only — no clause extraction"
            description="Chunk + embed. Retrievable by semantic similarity from chat / assistant. Use for project briefs, design narratives, internal handbooks, design guides — anything without shall / must clauses."
            cost="Faster + cheaper"
            tone="blue"
            icon={<FileText size={14} />}
            recommended={folderKind === "smart_rag"}
            selected={pick === "reference"}
            onSelect={() => setPick("reference")}
          />
        </div>

        {/* Mismatch warning — when the user picks a mode that doesn't
            match the folder's default. Soft warning, not blocking. */}
        {mismatch ? (
          <div className="border-t border-caution/30 bg-caution-soft/40 px-5 py-2.5 text-[11.5px] text-caution">
            <span className="inline-flex items-center gap-1.5 font-semibold">
              <AlertTriangle size={11} />
              Heads up
            </span>
            <span className="ml-1.5 text-ink/85">
              You're uploading to a{" "}
              <strong>
                {folderKind === "regulation" ? "Regulations → Rules" : "Smart RAG"}
              </strong>{" "}
              folder, but processing as{" "}
              <strong>
                {pick === "regulation" ? "Regulations → Rules" : "Smart RAG"}
              </strong>
              . That works — the doc just won't match the folder's
              default mode. Make sure that's what you want.
            </span>
          </div>
        ) : null}

        {/* Actions */}
        <footer className="flex items-center justify-end gap-2 border-t border-line bg-panel/30 px-5 py-3">
          <button
            type="button"
            onClick={onCancel}
            className="focus-ring rounded-md border border-line bg-surface px-3 py-1.5 text-[12.5px] font-semibold text-ink hover:border-ink"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => onConfirm(pick)}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3.5 py-1.5 text-[12.5px] font-semibold text-white shadow-soft hover:bg-secondary/90"
          >
            Start ingest
            <kbd className="ml-0.5 rounded bg-white/25 px-1 py-px font-mono text-[10px] text-white/85">
              ⏎
            </kbd>
          </button>
        </footer>
      </div>
    </div>
  );
}

function ModeCard({
  title,
  subtitle,
  description,
  cost,
  tone,
  icon,
  recommended,
  selected,
  onSelect,
}: {
  title: string;
  subtitle: string;
  description: string;
  cost: string;
  tone: "purple" | "blue";
  icon: React.ReactNode;
  recommended: boolean;
  selected: boolean;
  onSelect: () => void;
}) {
  const accent =
    tone === "purple"
      ? "bg-secondary-soft text-secondary"
      : "bg-accent-blue/10 text-accent-blue";
  return (
    <button
      type="button"
      onClick={onSelect}
      className={`focus-ring relative flex w-full items-start gap-3 rounded-lg border p-3.5 text-left transition-colors ${
        selected
          ? "border-secondary bg-secondary-soft/30 shadow-soft"
          : "border-line bg-surface hover:border-secondary/40 hover:bg-panel/40"
      }`}
    >
      <span
        className={`mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-md ${accent}`}
      >
        {icon}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="text-[13px] font-semibold text-ink">{title}</span>
          {recommended ? (
            <span className="rounded-full bg-good-soft px-1.5 py-px text-[9.5px] font-semibold uppercase tracking-[0.08em] text-good">
              Folder default
            </span>
          ) : null}
        </div>
        <div className="text-[11px] text-subtle">{subtitle}</div>
        <p className="mt-1.5 text-[11.5px] leading-5 text-ink/85">
          {description}
        </p>
        <div className="mt-1.5 text-[10.5px] text-muted">{cost}</div>
      </div>
      <span
        aria-hidden
        className={`mt-1 grid h-4 w-4 shrink-0 place-items-center rounded-full border ${
          selected
            ? "border-secondary bg-secondary text-white"
            : "border-line bg-surface text-transparent"
        }`}
      >
        <CheckCircle2 size={11} />
      </span>
    </button>
  );
}
