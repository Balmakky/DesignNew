"use client";

import {
  ChangeEvent,
  DragEvent,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useParams, useRouter } from "next/navigation";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  FileUp,
  FolderOpen,
  Layers,
  Loader2,
  Rocket,
  Sparkles,
  Wand2,
} from "lucide-react";
import { api, ApiError } from "@/src/lib/api";
import {
  flattenDirectoryDrop,
  parallelUpload,
  type FileSlot,
} from "@/src/lib/folderUpload";
import type {
  ApplicabilityRecordUpsert,
  KbFolder,
  Submission,
  SubmissionFile,
} from "@/src/lib/types";
import { PageShell } from "@/src/components/ui";
import { AgentThinkingDots } from "@/src/components/AgentActivity";
import {
  type ParFormState,
  PAR_FIELDS,
  fieldValue,
  isFieldFilled,
  withDynamicFields,
} from "@/src/lib/parSchema";

/**
 * Session-creation wizard.
 *
 * Replaces the old "PAR form + manual launch" flow with a single
 * guided sequence:
 *
 *   1. Upload  — drop design + context files (skipped if already
 *      uploaded).
 *   2. Extract — Claude vision scans the uploads and proposes
 *      project facts (occupancy, construction, sprinkler, etc.) plus
 *      suggested regulation packs. Animated "AI working" state.
 *   3. Confirm — user reviews the suggestions in a compact form,
 *      edits any field that looks wrong. Saved as the PAR.
 *   4. Launch  — pick the regulation packs (pre-selected from the
 *      extraction suggestions), drop in an optional review prompt,
 *      kick off the analysis.
 *
 * After launch, navigates to the review workspace where the user
 * watches progress and reads findings.
 */

type Step = "upload" | "extract" | "confirm" | "launch" | "complete";

type Suggestions = Awaited<
  ReturnType<typeof api.extractSubmissionContext>
>["suggestions"];

export default function WizardPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const submissionId = params.id;

  const [step, setStep] = useState<Step>("upload");
  const [submission, setSubmission] = useState<Submission | null>(null);
  const [files, setFiles] = useState<SubmissionFile[]>([]);
  const [folders, setFolders] = useState<KbFolder[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Extraction state
  const [extracting, setExtracting] = useState(false);
  const [extractError, setExtractError] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<Suggestions | null>(null);
  const [suggestedFolderIds, setSuggestedFolderIds] = useState<string[]>([]);
  const [filesInspected, setFilesInspected] = useState<string[]>([]);
  const [concerns, setConcerns] = useState<string[]>([]);
  const [llmUsed, setLlmUsed] = useState<string | null>(null);

  // Wizard form state — seeded from suggestions, edited by user
  const [form, setForm] = useState<ParFormState | null>(null);

  // Launch state
  const [selectedFolderIds, setSelectedFolderIds] = useState<string[]>([]);
  const [reviewPrompt, setReviewPrompt] = useState("");
  const [launching, setLaunching] = useState(false);
  // When the API reports "files still being extracted" (409), we flip
  // into a polling state instead of showing a hard error. The wizard
  // shows a friendly "waiting for AI" strip and auto-retries the
  // launch as soon as every uploaded file's extraction has completed.
  const [waitingExtraction, setWaitingExtraction] = useState<{
    pending: number;
    total: number;
  } | null>(null);

  // Per-tile upload progress so the user can see something is happening
  // when they pick a file. Keyed by role so the two upload tiles report
  // independently. Each entry tracks the filename being uploaded plus
  // a counter of completed-vs-total in the current batch.
  const [uploadProgress, setUploadProgress] = useState<
    Record<"design" | "context", { current: string; done: number; total: number } | null>
  >({ design: null, context: null });

  // Initial load — submission + existing files + KB folders
  useEffect(() => {
    if (!submissionId) return;
    let cancelled = false;
    (async () => {
      try {
        const [sub, fl, allFolders] = await Promise.all([
          api.submission(submissionId),
          api.submissionFiles(submissionId),
          api.folders(undefined, false),
        ]);
        if (cancelled) return;
        setSubmission(sub);
        setFiles(fl);
        setFolders(allFolders);
        // Auto-skip the upload step if files are already there.
        if (fl.length > 0) setStep("extract");
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load wizard");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [submissionId]);

  // --- Step 1: upload -----------------------------------------------------

  // Per-file slot list, keyed by role. Drives the per-file progress
  // cards rendered below the dropzone (queued / uploading / done /
  // failed) so the user can see exactly which files made it through
  // when uploading a 50-doc package. Reset to [] when a new batch
  // starts.
  const [uploadSlots, setUploadSlots] = useState<
    Record<"design" | "context", FileSlot[]>
  >({ design: [], context: [] });

  // Accepts a raw FileList (or array) so both the <input type=file>,
  // the folder-drag handler, and an explicit File[] caller (e.g.
  // tests) can feed the same code path. Uploads up to 4 files in
  // parallel and reports per-file status for the progress UI.
  async function handleUpload(
    fileList: FileList | File[] | null,
    role: "design" | "context",
  ) {
    if (!fileList || fileList.length === 0) return;
    const arr = Array.from(fileList);
    setExtractError(null);
    setError(null);
    setUploadProgress((prev) => ({
      ...prev,
      [role]: { current: arr[0].name, done: 0, total: arr.length },
    }));
    setUploadSlots((prev) => ({ ...prev, [role]: [] }));
    try {
      await parallelUpload(
        arr,
        async (file) => {
          const created = await api.uploadSubmissionFile(
            submissionId, role, file,
          );
          // Append immediately so the side panel updates as each
          // upload lands. parallelUpload runs uploadOne in workers,
          // so multiple of these may interleave — setFiles uses the
          // functional updater to stay correct under concurrency.
          setFiles((prev) => [...prev, created]);
          return created;
        },
        {
          concurrency: 4,
          onProgress: (slots) => {
            const done = slots.filter(
              (s) => s.status === "done" || s.status === "failed",
            ).length;
            const inFlight = slots.find((s) => s.status === "uploading");
            setUploadProgress((prev) => ({
              ...prev,
              [role]: {
                current: inFlight?.file.name ?? slots[0]?.file.name ?? "",
                done,
                total: slots.length,
              },
            }));
            setUploadSlots((prev) => ({ ...prev, [role]: slots }));
          },
        },
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploadProgress((prev) => ({ ...prev, [role]: null }));
    }
  }

  function continueToExtract() {
    if (files.length === 0) return;
    setStep("extract");
  }

  // --- Step 2: extraction -------------------------------------------------

  // Tracks how long the extract step has been running so the UI can
  // shift its messaging — "Reading the design…" → "Still working,
  // larger designs take longer…" → hard error after the timeout.
  const [extractElapsedSec, setExtractElapsedSec] = useState(0);
  const EXTRACT_TIMEOUT_SEC = 5 * 60; // 5 minutes — same as the LLM call cap

  async function runExtraction() {
    setExtracting(true);
    setExtractError(null);
    setExtractElapsedSec(0);

    // Tick the elapsed counter once a second while extraction is in
    // flight so the UI can promise "still working" instead of looking
    // hung. Both endpoints are local wall-clock — no server timestamp
    // is involved here, so this counter is immune to the timezone
    // offset bug that lib/time.ts exists to mitigate.
    const startedAt = Date.now();
    const ticker = window.setInterval(() => {
      setExtractElapsedSec(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);

    // Hard timeout — race the actual extraction against a sleep that
    // resolves at EXTRACT_TIMEOUT_SEC. If the sleep wins, surface a
    // useful error instead of letting the user stare at the spinner.
    const timeoutPromise = new Promise<never>((_, reject) =>
      window.setTimeout(
        () =>
          reject(
            new Error(
              `Extraction timed out after ${EXTRACT_TIMEOUT_SEC / 60} minutes. ` +
                "The AI may be overloaded — click Try again or proceed without AI suggestions.",
            ),
          ),
        EXTRACT_TIMEOUT_SEC * 1000,
      ),
    );

    try {
      const result = await Promise.race([
        api.extractSubmissionContext(submissionId),
        timeoutPromise,
      ]);
      if (result.error) {
        setExtractError(result.error);
      }
      setSuggestions(result.suggestions);
      setSuggestedFolderIds(result.suggested_folder_ids);
      setFilesInspected(result.files_inspected);
      setConcerns(result.concerns ?? []);
      setLlmUsed(result.llm_used);
      // Seed the form with the suggestions.
      setForm(suggestionsToForm(result.suggestions));
      setSelectedFolderIds(result.suggested_folder_ids);
      setStep("confirm");
    } catch (err) {
      setExtractError(err instanceof Error ? err.message : "Extraction failed");
    } finally {
      window.clearInterval(ticker);
      setExtracting(false);
    }
  }

  // Auto-trigger extraction the first time we land on this step
  useEffect(() => {
    if (step === "extract" && !extracting && !suggestions) {
      runExtraction();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step]);

  // --- Step 3 → 4: launch the review --------------------------------------

  async function saveAnswersAndContinue() {
    if (!form) return;
    try {
      await api.upsertPar(submissionId, formToPayload(form));
      setStep("launch");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save answers");
    }
  }

  // Helper: count uploaded files whose background extraction is still
  // pending. Reads metadata_json.extraction_status which the worker
  // sets to "completed" or "failed" when it's done. Anything else
  // (queued, missing) counts as pending.
  async function countPendingExtractions(): Promise<{ pending: number; total: number }> {
    const fl = await api.submissionFiles(submissionId);
    const pending = fl.filter((f) => {
      const meta = f.metadata_json as Record<string, unknown> | undefined;
      const status = meta?.extraction_status;
      return status !== "completed" && status !== "failed";
    }).length;
    return { pending, total: fl.length };
  }

  async function launch() {
    if (selectedFolderIds.length === 0) {
      setError("Pick at least one regulation pack to review against.");
      return;
    }
    setLaunching(true);
    setError(null);

    // Persist the optional reviewer prompt as a description note for
    // now — the review engine reads it via the submission. (A more
    // structured storage can come later.) Outside the retry loop so
    // we don't append it twice.
    try {
      if (reviewPrompt.trim()) {
        await api.updateSubmission(submissionId, {
          description:
            (submission?.description || "") +
            (submission?.description ? "\n\n" : "") +
            "Reviewer focus: " +
            reviewPrompt.trim(),
        });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save review focus");
      setLaunching(false);
      return;
    }

    // Try to launch. If the API says "files still extracting" (409),
    // poll every 4s until they're all done, then retry. Caps at ~10
    // minutes so a truly stuck extraction doesn't trap the user.
    const startedAt = Date.now();
    const MAX_WAIT_MS = 10 * 60 * 1000;

    const tryLaunch = async (): Promise<boolean> => {
      try {
        await api.launchSubmissionReview(submissionId, selectedFolderIds);
        return true;
      } catch (err) {
        if (
          err instanceof ApiError &&
          err.status === 409 &&
          /still being analyzed/i.test(err.detail)
        ) {
          // Show the live "waiting" strip with current file counts.
          const { pending, total } = await countPendingExtractions();
          setWaitingExtraction({ pending: Math.max(pending, 1), total });
          return false;
        }
        throw err;
      }
    };

    try {
      let ok = await tryLaunch();
      while (!ok) {
        if (Date.now() - startedAt > MAX_WAIT_MS) {
          throw new Error(
            "File extraction is still running after 10 minutes. " +
              "Something may be stuck — check the Documents tab and contact support if it doesn't recover.",
          );
        }
        await new Promise((r) => setTimeout(r, 4000));
        // Also refresh the counter so the strip updates as files finish.
        const status = await countPendingExtractions();
        setWaitingExtraction({ pending: Math.max(status.pending, 0), total: status.total });
        if (status.pending === 0) {
          ok = await tryLaunch();
        }
      }
      setWaitingExtraction(null);
      router.push(`/submissions/${submissionId}/review`);
    } catch (err) {
      setWaitingExtraction(null);
      setError(err instanceof Error ? err.message : "Failed to launch review");
      setLaunching(false);
    }
  }

  if (loading) {
    return (
      <PageShell title="Loading session…" eyebrow="Wizard" width="wide">
        <div className="flex items-center gap-2 text-subtle">
          <Loader2 size={14} className="animate-spin" /> Loading…
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      title={submission?.label || "Session wizard"}
      eyebrow="Wizard"
      width="wide"
      crumbs={[
        { label: "Home", href: "/" },
        ...(submission?.project_id
          ? [
              {
                label: "Project",
                href: `/projects/${submission.project_id}`,
              },
            ]
          : []),
        { label: submission?.label || "Session" },
      ]}
    >
      <StepIndicator step={step} hasFiles={files.length > 0} />

      {error ? (
        <div className="my-4 rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      {/* Friendly "AI is still reading your files" strip — shown when
          the launch is waiting on background extraction. Auto-dismisses
          itself when the launch finally fires. */}
      {waitingExtraction ? (
        <div className="my-4 flex items-start gap-3 rounded-xl border border-secondary/30 bg-secondary-soft/40 px-4 py-3 text-[13px] text-secondary animate-fade-in-up">
          <Loader2 size={14} className="mt-0.5 shrink-0 animate-spin" />
          <div className="flex-1">
            <div className="font-semibold">
              Waiting for the AI to finish reading your files…
            </div>
            <div className="mt-0.5 text-[12px] text-secondary/85">
              {waitingExtraction.pending} of {waitingExtraction.total} file
              {waitingExtraction.total === 1 ? "" : "s"} still being analyzed.
              The review will launch automatically as soon as it&rsquo;s done —
              you can stay on this page or come back later.
            </div>
          </div>
        </div>
      ) : null}

      <div className="mt-6">
        {step === "upload" ? (
          <UploadStep
            files={files}
            progress={uploadProgress}
            slots={uploadSlots}
            onUpload={handleUpload}
            onContinue={continueToExtract}
          />
        ) : null}
        {step === "extract" ? (
          <ExtractingStep
            extracting={extracting}
            elapsedSec={extractElapsedSec}
            error={extractError}
            files={filesInspected}
            llmUsed={llmUsed}
            onRetry={runExtraction}
            onSkip={() => {
              // Skip the AI extraction entirely and go to the manual
              // confirm step with empty suggestions. Useful when
              // extraction times out or the user wants to fill in the
              // PAR by hand.
              setSuggestions(null);
              setSuggestedFolderIds([]);
              setFilesInspected([]);
              setLlmUsed(null);
              setForm(suggestionsToForm(null));
              setStep("confirm");
            }}
          />
        ) : null}
        {step === "confirm" && form ? (
          <ConfirmStep
            form={form}
            onChange={setForm}
            suggestions={suggestions}
            llmUsed={llmUsed}
            concerns={concerns}
            filesInspected={filesInspected}
            onBack={() => setStep("extract")}
            onContinue={saveAnswersAndContinue}
          />
        ) : null}
        {step === "launch" ? (
          <LaunchStep
            folders={folders}
            selected={selectedFolderIds}
            suggested={suggestedFolderIds}
            onToggle={(id) =>
              setSelectedFolderIds((prev) =>
                prev.includes(id)
                  ? prev.filter((f) => f !== id)
                  : [...prev, id],
              )
            }
            reviewPrompt={reviewPrompt}
            onPromptChange={setReviewPrompt}
            launching={launching}
            onBack={() => setStep("confirm")}
            onLaunch={launch}
          />
        ) : null}
      </div>
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Step indicator
// ---------------------------------------------------------------------------

function StepIndicator({
  step,
  hasFiles,
}: {
  step: Step;
  hasFiles: boolean;
}) {
  const items = [
    { id: "upload" as const, label: "Upload", icon: FileUp },
    { id: "extract" as const, label: "AI extraction", icon: Wand2 },
    { id: "confirm" as const, label: "Confirm answers", icon: CheckCircle2 },
    { id: "launch" as const, label: "Launch review", icon: Rocket },
  ];
  const order: Step[] = ["upload", "extract", "confirm", "launch"];
  const idx = order.indexOf(step);

  return (
    <div className="flex items-center gap-2 overflow-x-auto rounded-lg border border-hairline bg-surface px-3 py-2 shadow-soft">
      {items.map((item, i) => {
        const Icon = item.icon;
        const isActive = item.id === step;
        const isDone =
          i < idx || (item.id === "upload" && hasFiles && step !== "upload");
        return (
          <div key={item.id} className="flex shrink-0 items-center gap-2">
            <span
              className={`grid h-8 w-8 place-items-center rounded-full transition-colors ${
                isDone
                  ? "bg-good text-white"
                  : isActive
                    ? "bg-secondary text-white"
                    : "bg-panel text-subtle"
              }`}
            >
              {isDone ? <Check size={14} /> : <Icon size={14} />}
            </span>
            <div className="flex flex-col">
              <span
                className={`text-[12.5px] font-semibold ${
                  isActive ? "text-ink" : isDone ? "text-good" : "text-subtle"
                }`}
              >
                {item.label}
              </span>
              <span className="text-[10px] uppercase tracking-wide text-muted">
                Step {i + 1}
              </span>
            </div>
            {i < items.length - 1 ? (
              <div className="mx-1 h-px w-8 bg-line sm:w-12" />
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 1 — Upload
// ---------------------------------------------------------------------------

function UploadStep({
  files,
  progress,
  slots,
  onUpload,
  onContinue,
}: {
  files: SubmissionFile[];
  progress: Record<"design" | "context", { current: string; done: number; total: number } | null>;
  slots: Record<"design" | "context", FileSlot[]>;
  onUpload: (files: FileList | File[] | null, role: "design" | "context") => void;
  onContinue: () => void;
}) {
  const anyUploading = Boolean(progress.design || progress.context);
  // Combine slots from both roles into one rendered list. Active
  // batches sit at the top; cleared between batches via setUploadSlots.
  const allSlots = [
    ...slots.design.map((s) => ({ ...s, role: "design" as const })),
    ...slots.context.map((s) => ({ ...s, role: "context" as const })),
  ];
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_360px]">
      <section className="rounded-xl border border-hairline bg-surface p-6 shadow-soft">
        <h2 className="text-[16px] font-semibold text-ink">
          Upload the design package
        </h2>
        <p className="mt-1 text-[12.5px] leading-5 text-subtle">
          Drop in the architectural drawings, life-safety plan, MEP sheets,
          and any narrative or RFI responses. The AI will scan the design
          on the next step and propose the review context.
        </p>
        {(() => {
          // Count CAD-native files already uploaded to this submission
          // OR queued in the active batch. Surfaces a banner so the
          // user sees the AI can't analyze DWG/DXF and knows to add
          // PDF exports of the same drawings.
          const cadInSubmission = files.filter((f) =>
            /\.(dwg|dxf)$/i.test(f.filename) ||
            (f.metadata_json &&
              (f.metadata_json as Record<string, unknown>).not_analyzable === true)
          ).length;
          const cadInBatch = allSlots.filter((s) =>
            /\.(dwg|dxf)$/i.test(s.file.name)
          ).length;
          const total = cadInSubmission + cadInBatch;
          if (total === 0) return null;
          return (
            <div className="mt-3 flex items-start gap-2.5 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2.5 text-[12.5px] leading-5 text-amber-900">
              <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full bg-amber-200 text-amber-900 text-[11px] font-bold">
                !
              </span>
              <div className="flex-1">
                <div className="font-semibold">
                  {total} CAD-native file{total === 1 ? "" : "s"} (DWG/DXF) — the AI can&rsquo;t analyze these directly.
                </div>
                <div className="mt-0.5">
                  CAD source files are stored with the submission so you can
                  reference them, but compliance review requires PDF exports
                  of the same drawings. Add the PDF versions to the
                  &ldquo;Design files&rdquo; drop zone above.
                </div>
              </div>
            </div>
          );
        })()}
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          <UploadDrop
            label="Design files"
            description="Architectural, structural, MEP, life-safety drawings"
            accept=".pdf,.png,.jpg,.jpeg,.dwg,.dxf"
            progress={progress.design}
            onFiles={(f) => onUpload(f, "design")}
          />
          <UploadDrop
            label="Context files"
            description="Narratives, RFIs, prior reviews, supporting docs"
            accept=".pdf,.txt,.docx,.md"
            progress={progress.context}
            onFiles={(f) => onUpload(f, "context")}
          />
        </div>
        {allSlots.length > 0 ? (
          <div className="mt-4 max-h-72 overflow-y-auto rounded-lg border border-hairline bg-panel/20">
            <div className="sticky top-0 z-10 flex items-center justify-between border-b border-hairline bg-surface px-3 py-2 text-[11px] font-semibold uppercase tracking-wide text-subtle">
              <span>This batch — {allSlots.length} file{allSlots.length === 1 ? "" : "s"}</span>
              <span className="flex gap-2 normal-case tracking-normal">
                <span className="text-emerald-700">
                  {allSlots.filter((s) => s.status === "done").length} done
                </span>
                {allSlots.filter((s) => s.status === "uploading").length > 0 ? (
                  <span className="text-secondary">
                    {allSlots.filter((s) => s.status === "uploading").length} uploading
                  </span>
                ) : null}
                {allSlots.filter((s) => s.status === "failed").length > 0 ? (
                  <span className="text-rose-600">
                    {allSlots.filter((s) => s.status === "failed").length} failed
                  </span>
                ) : null}
                {allSlots.filter((s) => s.status === "queued").length > 0 ? (
                  <span className="text-muted">
                    {allSlots.filter((s) => s.status === "queued").length} queued
                  </span>
                ) : null}
              </span>
            </div>
            <ul className="divide-y divide-hairline/60">
              {allSlots.map((s) => {
                const dot =
                  s.status === "done"
                    ? "bg-emerald-500"
                    : s.status === "uploading"
                      ? "bg-secondary animate-pulse"
                      : s.status === "failed"
                        ? "bg-rose-500"
                        : "bg-muted/60";
                const isCadNative = /\.(dwg|dxf)$/i.test(s.file.name);
                return (
                  <li
                    key={`${s.role}-${s.key}`}
                    className="flex items-center gap-2.5 px-3 py-1.5 text-[12px]"
                    title={s.error ?? (isCadNative ? "DWG/DXF — please also upload a PDF export so the AI can analyze this drawing" : "")}
                  >
                    <span className={`h-2 w-2 shrink-0 rounded-full ${dot}`} />
                    <span className="flex-1 truncate text-ink">{s.file.name}</span>
                    {isCadNative ? (
                      <span className="rounded-full bg-amber-100 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-amber-800">
                        DWG · needs PDF
                      </span>
                    ) : null}
                    <span className="rounded-full bg-panel px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-subtle">
                      {s.role}
                    </span>
                    <span className="w-16 text-right text-[11px] text-subtle">
                      {s.status === "done"
                        ? "done"
                        : s.status === "uploading"
                          ? "…"
                          : s.status === "failed"
                            ? "failed"
                            : "queued"}
                    </span>
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}
      </section>

      <aside className="rounded-xl border border-hairline bg-surface p-5 shadow-soft">
        <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
          Files in this session
        </div>
        <div className="mt-3 flex flex-col gap-2">
          {files.length === 0 && !anyUploading ? (
            <p className="text-[12.5px] text-subtle">
              No files yet — drop something on the left to get started.
            </p>
          ) : (
            <>
              {files.map((f) => (
                <div
                  key={f.id}
                  className="flex items-center gap-2 rounded-md border border-hairline bg-panel/30 px-2.5 py-2 text-[12px] text-ink"
                >
                  <Layers size={11} className="text-accent-blue" />
                  <span className="truncate">{f.filename}</span>
                  <span className="ml-auto rounded-full bg-panel px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-subtle">
                    {f.role}
                  </span>
                </div>
              ))}
              {(["design", "context"] as const).map((role) => {
                const p = progress[role];
                if (!p) return null;
                return (
                  <div
                    key={`uploading-${role}`}
                    className="flex items-center gap-2 rounded-md border border-secondary/40 bg-secondary-soft/30 px-2.5 py-2 text-[12px] text-secondary"
                  >
                    <Loader2 size={11} className="animate-spin" />
                    <span className="truncate">{p.current}</span>
                    <span className="ml-auto rounded-full bg-secondary/15 px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide">
                      {p.done + 1}/{p.total}
                    </span>
                  </div>
                );
              })}
            </>
          )}
        </div>
        <button
          type="button"
          onClick={onContinue}
          disabled={files.length === 0 || anyUploading}
          className="focus-ring mt-4 inline-flex w-full items-center justify-center gap-2 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {anyUploading ? (
            <>
              <Loader2 size={13} className="animate-spin" />
              Uploading…
            </>
          ) : (
            <>
              Continue to AI extraction
              <ArrowRight size={13} />
            </>
          )}
        </button>
      </aside>
    </div>
  );
}

/**
 * Click-to-pick + drag-to-drop tile.
 *
 * The previous implementation used `<label>` wrapping a hidden
 * `<input>` plus transform animations on inner spans. That pattern is
 * fragile in React (transforms can swallow click events on some
 * browsers, and the hidden input never fires a usable change event if
 * the same file is picked twice). This version drives the file picker
 * directly from a button click and adds drag-and-drop so users can
 * just drop PDFs onto the tile.
 */
function UploadDrop({
  label,
  description,
  accept,
  progress,
  onFiles,
}: {
  label: string;
  description: string;
  accept: string;
  progress: { current: string; done: number; total: number } | null;
  onFiles: (files: FileList | File[]) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragActive, setDragActive] = useState(false);
  const isUploading = progress != null;

  function openPicker() {
    if (isUploading) return;
    // Reset value so re-picking the same file still fires onChange.
    if (inputRef.current) inputRef.current.value = "";
    inputRef.current?.click();
  }

  function onChange(e: ChangeEvent<HTMLInputElement>) {
    const fl = e.target.files;
    if (fl && fl.length > 0) {
      onFiles(fl);
    }
    e.target.value = "";
  }

  function onDragOver(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    if (!isUploading) setDragActive(true);
  }
  function onDragLeave(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
  }
  async function onDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
    if (isUploading) return;
    // Try the directory-aware path first. flattenDirectoryDrop
    // recurses any folders that were dropped and returns every file
    // inside them as a flat File[] — which is the only way users
    // can drop a 100-doc submission package without selecting each
    // file individually. On older browsers (or plain file drops)
    // this returns []  and we fall through to dataTransfer.files.
    const items = e.dataTransfer?.items;
    if (items && items.length > 0) {
      try {
        const flattened = await flattenDirectoryDrop(items);
        if (flattened.length > 0) {
          onFiles(flattened);
          return;
        }
      } catch {
        // fall through to the plain-files path
      }
    }
    const dropped = e.dataTransfer?.files;
    if (dropped && dropped.length > 0) onFiles(dropped);
  }

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={openPicker}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          openPicker();
        }
      }}
      onDragOver={onDragOver}
      onDragEnter={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
      aria-disabled={isUploading}
      className={`focus-ring relative flex flex-col items-center gap-2 rounded-lg border-2 border-dashed p-6 text-center transition-colors ${
        isUploading
          ? "cursor-progress border-secondary/60 bg-secondary-soft/40"
          : dragActive
            ? "cursor-copy border-secondary bg-secondary-soft/60"
            : "cursor-pointer border-line bg-panel/30 hover:border-secondary/60 hover:bg-secondary-soft/30"
      }`}
    >
      <span
        className={`grid h-10 w-10 place-items-center rounded-full text-white shadow-soft ${
          isUploading ? "bg-secondary/80" : "bg-secondary"
        }`}
      >
        {isUploading ? (
          <Loader2 size={16} className="animate-spin" />
        ) : (
          <FileUp size={16} />
        )}
      </span>
      <div className="text-[13px] font-semibold text-ink">
        {isUploading ? `Uploading ${progress!.done + 1}/${progress!.total}…` : label}
      </div>
      <div className="max-w-[220px] text-[11px] leading-4 text-subtle">
        {isUploading ? progress!.current : description}
      </div>
      {!isUploading ? (
        <div className="text-[10px] text-muted">
          Click to browse, or drop files <strong>or a whole folder</strong> here
        </div>
      ) : null}
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        multiple
        onChange={onChange}
        // Use hidden + tab-out so the wrapper owns focus; this still
        // lets us trigger the picker via inputRef.current.click().
        className="pointer-events-none absolute h-0 w-0 opacity-0"
        tabIndex={-1}
        aria-hidden="true"
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 2 — Extract
// ---------------------------------------------------------------------------

function ExtractingStep({
  extracting,
  elapsedSec,
  error,
  files,
  llmUsed,
  onRetry,
  onSkip,
}: {
  extracting: boolean;
  elapsedSec: number;
  error: string | null;
  files: string[];
  llmUsed: string | null;
  onRetry: () => void;
  onSkip: () => void;
}) {
  // Adapt the messaging based on how long extraction has been running.
  const isSlow = extracting && elapsedSec >= 90;
  const isVerySlow = extracting && elapsedSec >= 180;

  // Rotating stage messages — visible during extraction so the user
  // sees what Asif is doing instead of staring at a single spinner.
  // Each stage corresponds to a real step the backend takes; the
  // frontend doesn't get live progress so we cycle these on a
  // wall-clock timer keyed off ``elapsedSec``. Strings only — the
  // icon comes from the same Sparkles glyph the rest of the platform
  // uses for agent voice (active-reviews strips, live rows, etc.) so
  // the wizard feels continuous with home / project / review pages.
  const stages = [
    "Asif is opening your design package",
    "Asif is reading the cover sheet",
    "Asif is identifying the project type and jurisdiction",
    "Asif is checking drawings and plans",
    "Asif is scanning the specs and narratives",
    "Asif is connecting facts across documents",
    "Asif is drafting the review context",
  ];
  const stageIndex = Math.min(stages.length - 1, Math.floor(elapsedSec / 4));
  const currentStage = stages[stageIndex];

  return (
    <section className="flex min-h-[40vh] flex-col items-center justify-center rounded-xl border border-hairline bg-surface px-6 py-12 text-center shadow-soft">
      {/* Agent icon — wraps the Sparkles glyph in two staggered halos
          using the same `halo-pulse` keyframe as <AgentPulse>. The
          static `bg-secondary-soft` plate sits on top so the icon
          stays legible while the halos breathe. */}
      <div className="relative inline-flex h-20 w-20 items-center justify-center">
        {extracting ? (
          <>
            <span
              aria-hidden
              className="absolute inset-0 rounded-full bg-secondary/30 animate-halo-pulse"
            />
            <span
              aria-hidden
              className="absolute inset-0 rounded-full bg-secondary/30 animate-halo-pulse"
              style={{ animationDelay: "0.9s" }}
            />
          </>
        ) : null}
        <span className="relative grid h-20 w-20 place-items-center rounded-full bg-secondary-soft text-secondary">
          <Sparkles size={28} />
        </span>
      </div>
      <h2 className="mt-5 text-[18px] font-semibold text-ink">
        {extracting
          ? isVerySlow
            ? "Asif is still working…"
            : isSlow
              ? "Asif is working through your design…"
              : "Asif is reading your design…"
          : error
            ? "Asif couldn't extract context"
            : "Extraction complete"}
      </h2>
      {extracting ? (
        <>
          {/* Stage chip — same shape and motion as the active-reviews
              strip on home / project pages. Sparkles + label +
              AgentThinkingDots, fade-in keyed off the stage so each
              rotation feels like the agent moving on. */}
          <div
            key={currentStage}
            className="mt-3 inline-flex items-center gap-2 rounded-full border border-secondary/30 bg-secondary-soft/40 px-3 py-1.5 text-[12.5px] font-medium text-secondary animate-fade-in"
          >
            <Sparkles size={11} className="text-secondary" />
            <span>{currentStage}</span>
            <AgentThinkingDots />
          </div>
          <p className="mt-3 max-w-md text-[12px] leading-5 text-subtle">
            {isVerySlow
              ? `It's been ${Math.floor(elapsedSec / 60)}m ${elapsedSec % 60}s. Larger or scanned packages take longer. You can skip Asif's suggestions and fill the context manually if you'd rather not wait.`
              : isSlow
                ? `About ${elapsedSec}s in. Most packages finish in 10–30s; complex submissions with many drawings or specs take a couple of minutes.`
                : "Asif is opening every uploaded document end-to-end — cover sheets, plans, specs — and pulling project facts, code references, and design choices out of them. Usually 10–30 seconds."}
          </p>
        </>
      ) : (
        <p className="mt-2 max-w-md text-[13px] leading-6 text-subtle">
          {error
            ? error
            : "Asif read the package and proposed values for the review context. You'll confirm them next."}
        </p>
      )}
      {extracting && files.length > 0 ? (
        <div className="mt-3 flex flex-wrap justify-center gap-1.5">
          {files.map((f) => (
            <span
              key={f}
              className="inline-flex items-center gap-1 rounded-full bg-panel px-2 py-0.5 text-[10.5px] text-subtle"
            >
              <Loader2 size={10} className="animate-spin" /> {f}
            </span>
          ))}
        </div>
      ) : null}
      {/* Action row — different actions in different states */}
      <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
        {!extracting && error ? (
          <>
            <button
              type="button"
              onClick={onRetry}
              className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-secondary/90"
            >
              Try again
            </button>
            <button
              type="button"
              onClick={onSkip}
              className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-3 py-1.5 text-[13px] font-semibold text-ink hover:border-secondary hover:bg-secondary-soft hover:text-secondary"
            >
              Skip — fill manually
            </button>
          </>
        ) : null}
        {/* Skip button while still in flight, but only once it's been
            a while — we don't want to encourage skipping the AI
            suggestions in the normal happy path. */}
        {extracting && isVerySlow ? (
          <button
            type="button"
            onClick={onSkip}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-3 py-1.5 text-[12.5px] text-subtle hover:border-secondary hover:text-secondary"
          >
            Skip — fill manually
          </button>
        ) : null}
      </div>
      {!extracting && llmUsed ? (
        <div className="mt-3 text-[11px] text-muted">Suggested by {llmUsed}</div>
      ) : null}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Step 3 — Confirm answers
// ---------------------------------------------------------------------------

function ConfirmStep({
  form,
  onChange,
  suggestions,
  llmUsed,
  concerns,
  filesInspected,
  onBack,
  onContinue,
}: {
  form: ParFormState;
  onChange: (next: ParFormState) => void;
  suggestions: Suggestions | null;
  llmUsed: string | null;
  concerns: string[];
  filesInspected: string[];
  onBack: () => void;
  onContinue: () => void;
}) {
  // Static + AI-proposed fields, with the AI's per-project additions
  // appearing in their own dedicated section below the curated ones.
  const visibleFields = useMemo(
    () =>
      withDynamicFields(PAR_FIELDS, form.dynamicSpecs).filter((f) =>
        f.visible(form),
      ),
    [form],
  );

  // Bucket the visible fields by section so the AI-suggested set
  // doesn't get scrambled in with the static ones.
  const staticVisible = visibleFields.filter(
    (f) => f.section !== "ai-suggested",
  );
  const aiVisible = visibleFields.filter((f) => f.section === "ai-suggested");
  const dynamicById = new Map(form.dynamicSpecs.map((s) => [s.id, s]));

  function setField(id: string, raw: unknown) {
    if (id.startsWith("fact_")) {
      onChange({
        ...form,
        facts: { ...form.facts, [id]: raw as string | number | boolean },
      });
    } else {
      onChange({ ...form, [id]: raw } as ParFormState);
    }
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
      <section className="rounded-xl border border-hairline bg-surface p-6 shadow-soft">
        <h2 className="text-[16px] font-semibold text-ink">
          Confirm the AI&rsquo;s suggestions
        </h2>
        <p className="mt-1 text-[12.5px] leading-5 text-subtle">
          The AI looked at your design and proposed values for the review
          context. Review each one — fix anything that looks wrong and
          fill in anything it couldn&rsquo;t see. These answers drive
          which code requirements actually apply to your project.
        </p>

        {suggestions?.project_summary ? (
          <div className="mt-4 rounded-md border border-secondary/30 bg-secondary-soft/40 px-3 py-2.5 text-[12.5px] leading-5 text-secondary">
            <div className="text-[10px] font-semibold uppercase tracking-[0.1em] opacity-80">
              AI summary
            </div>
            <div className="mt-0.5">{suggestions.project_summary}</div>
          </div>
        ) : null}

        <div className="mt-5 grid gap-4 md:grid-cols-2">
          {staticVisible.map((field) => (
            <ConfirmFieldRow
              key={field.id}
              field={field}
              form={form}
              suggestions={suggestions}
              setField={setField}
            />
          ))}
        </div>

        {aiVisible.length > 0 ? (
          <div className="mt-6 rounded-lg border border-secondary/30 bg-secondary-soft/20 p-4">
            <div className="flex items-center gap-2">
              <Sparkles size={13} className="text-secondary" />
              <h3 className="text-[12.5px] font-semibold text-ink">
                Project-specific facts the AI proposed
              </h3>
              <span className="rounded-full bg-secondary px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-white">
                {aiVisible.length} field{aiVisible.length === 1 ? "" : "s"}
              </span>
            </div>
            <p className="mt-1 text-[11.5px] leading-5 text-secondary/80">
              These questions aren&rsquo;t in the standard PAR — the AI
              flagged them after reading your design + context. Each one
              shows the page that triggered it.
            </p>
            <div className="mt-3 grid gap-4 md:grid-cols-2">
              {aiVisible.map((field) => (
                <ConfirmFieldRow
                  key={field.id}
                  field={field}
                  form={form}
                  suggestions={suggestions}
                  setField={setField}
                  spec={dynamicById.get(field.id)}
                />
              ))}
            </div>
          </div>
        ) : null}

        <div className="mt-6 flex items-center justify-between">
          <button
            type="button"
            onClick={onBack}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-3 py-2 text-[13px] font-semibold text-ink hover:bg-panel"
          >
            <ArrowLeft size={13} /> Back
          </button>
          <button
            type="button"
            onClick={onContinue}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90"
          >
            Continue <ArrowRight size={13} />
          </button>
        </div>
      </section>

      <aside className="space-y-3">
        <div className="rounded-xl border border-secondary/30 bg-secondary-soft/30 p-4">
          <div className="flex items-center gap-2 text-[12.5px] font-semibold text-secondary">
            <Sparkles size={13} /> AI extraction notes
          </div>
          <p className="mt-1 text-[11.5px] leading-5 text-secondary/80">
            {suggestions?.notes ||
              "The AI didn't have anything special to flag beyond the structured fields above."}
          </p>
          {llmUsed ? (
            <div className="mt-2 text-[10px] text-muted">{llmUsed}</div>
          ) : null}
        </div>

        {filesInspected.length > 0 ? (
          <div className="rounded-xl border border-hairline bg-surface p-4">
            <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
              Read by the AI
            </div>
            <ul className="mt-1.5 space-y-0.5 text-[11.5px] leading-5 text-ink/85">
              {filesInspected.map((name) => (
                <li
                  key={name}
                  className="line-clamp-1"
                  title={name}
                >
                  · {name}
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {concerns.length > 0 ? (
          <div className="rounded-xl border border-caution/30 bg-caution-soft/40 p-4">
            <div className="text-[12px] font-semibold text-caution">
              Things to double-check
            </div>
            <ul className="mt-1.5 space-y-1 text-[11.5px] leading-5 text-caution/90">
              {concerns.map((c, i) => (
                <li key={i}>· {c}</li>
              ))}
            </ul>
          </div>
        ) : null}

        <div className="rounded-xl border border-hairline bg-surface p-4 text-[11.5px] leading-5 text-subtle">
          <strong className="text-ink">Tip:</strong> the conditional sections
          (occupant load, hazmat detail, high-rise systems) plus the
          AI-suggested ones appear automatically when relevant — you only
          see the fields that actually matter for your project.
        </div>
      </aside>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 4 — Launch
// ---------------------------------------------------------------------------

function LaunchStep({
  folders,
  selected,
  suggested,
  onToggle,
  reviewPrompt,
  onPromptChange,
  launching,
  onBack,
  onLaunch,
}: {
  folders: KbFolder[];
  selected: string[];
  suggested: string[];
  onToggle: (id: string) => void;
  reviewPrompt: string;
  onPromptChange: (v: string) => void;
  launching: boolean;
  onBack: () => void;
  onLaunch: () => void;
}) {
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_360px]">
      <section className="rounded-xl border border-hairline bg-surface p-6 shadow-soft">
        <h2 className="text-[16px] font-semibold text-ink">
          Pick the regulations to review against
        </h2>
        <p className="mt-1 text-[12.5px] leading-5 text-subtle">
          The AI suggested a starting set based on the design. Add or
          remove packs as needed — the review engine searches every
          selected folder.
        </p>

        <div className="mt-4 grid gap-2 sm:grid-cols-2">
          {folders.map((f) => {
            const isSelected = selected.includes(f.id);
            const wasSuggested = suggested.includes(f.id);
            return (
              <button
                key={f.id}
                type="button"
                onClick={() => onToggle(f.id)}
                className={`focus-ring flex items-start gap-3 rounded-md border px-3 py-2.5 text-left transition-colors ${
                  isSelected
                    ? "border-secondary bg-secondary-soft/40"
                    : "border-hairline bg-surface hover:border-secondary/50"
                }`}
              >
                <span
                  className={`grid h-5 w-5 shrink-0 place-items-center rounded ${
                    isSelected
                      ? "bg-secondary text-white"
                      : "border border-line bg-surface"
                  }`}
                >
                  {isSelected ? <Check size={11} /> : null}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <FolderOpen size={11} className="text-good" />
                    <span className="truncate text-[13px] font-semibold text-ink">
                      {f.name}
                    </span>
                    {wasSuggested ? (
                      <span className="inline-flex items-center gap-0.5 rounded-full bg-secondary-soft px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-secondary">
                        <Sparkles size={9} /> AI pick
                      </span>
                    ) : null}
                  </div>
                  {f.description ? (
                    <p className="mt-0.5 text-[11px] leading-4 text-subtle">
                      {f.description}
                    </p>
                  ) : null}
                </div>
              </button>
            );
          })}
        </div>

        <div className="mt-6">
          <label className="text-[12.5px] font-semibold text-ink">
            Optional review focus
          </label>
          <p className="mt-0.5 text-[11.5px] leading-5 text-subtle">
            Anything specific you want the reviewer to focus on? E.g.
            &ldquo;Verify all egress doors have panic hardware&rdquo; or
            &ldquo;Focus on hazmat rooms&rdquo;. Leave blank for a
            comprehensive review.
          </p>
          <textarea
            value={reviewPrompt}
            onChange={(e) => onPromptChange(e.target.value)}
            rows={3}
            placeholder="e.g. Verify accessibility throughout, with extra attention on the assembly spaces."
            className="focus-ring mt-2 w-full rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] text-ink"
          />
        </div>

        <div className="mt-6 flex items-center justify-between">
          <button
            type="button"
            onClick={onBack}
            disabled={launching}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-3 py-2 text-[13px] font-semibold text-ink hover:bg-panel disabled:opacity-50"
          >
            <ArrowLeft size={13} /> Back
          </button>
          <button
            type="button"
            onClick={onLaunch}
            disabled={launching || selected.length === 0}
            className="focus-ring inline-flex items-center gap-2 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {launching ? (
              <Loader2 size={13} className="animate-spin" />
            ) : (
              <Rocket size={13} />
            )}
            {launching ? "Launching review…" : "Launch review"}
          </button>
        </div>
      </section>

      <aside className="rounded-xl border border-hairline bg-surface p-5 shadow-soft">
        <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-subtle">
          What happens next
        </div>
        <ol className="mt-3 flex flex-col gap-2.5 text-[12.5px] leading-5 text-ink/85">
          <li className="flex gap-2">
            <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-secondary text-[10px] font-semibold text-white">
              1
            </span>
            The worker queues the review and starts running through the
            stages — classification, applicability, retrieval, synthesis,
            verification.
          </li>
          <li className="flex gap-2">
            <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-secondary text-[10px] font-semibold text-white">
              2
            </span>
            You&rsquo;ll be taken straight to the review workspace where
            you can watch progress live.
          </li>
          <li className="flex gap-2">
            <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-secondary text-[10px] font-semibold text-white">
              3
            </span>
            When findings start landing you can confirm/dismiss/comment
            on each one. The Register tab opens once you&rsquo;ve
            decided every finding.
          </li>
        </ol>
      </aside>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Confirm step — single-field row, shared between the static grid and
// the AI-suggested sub-grid. Surfaces the AI badge, the source page
// the suggestion came from, and the why-it-matters justification.
// ---------------------------------------------------------------------------

function ConfirmFieldRow({
  field,
  form,
  suggestions,
  setField,
  spec,
}: {
  field: import("@/src/lib/parSchema").ParField;
  form: ParFormState;
  suggestions: Suggestions | null;
  setField: (id: string, raw: unknown) => void;
  spec?: import("@/src/lib/types").DynamicParField;
}) {
  const value = fieldValue(form, field);
  const filled = isFieldFilled(form, field);
  const isAi = field.section === "ai-suggested";
  const wasSuggested =
    !isAi &&
    field.id in (suggestions || {}) &&
    (suggestions as Record<string, unknown> | null)?.[field.id] != null &&
    (suggestions as Record<string, unknown> | null)?.[field.id] !== "";
  const evidence = form.fieldEvidence[field.id];
  const sourcePages =
    spec?.evidence_pages?.filter(Boolean) ??
    (evidence?.source ? [evidence.source] : []);

  return (
    <div className="flex flex-col">
      <div className="flex items-center gap-1.5">
        <label className="text-[12.5px] font-semibold text-ink">
          {field.label}
          {spec?.unit ? (
            <span className="ml-1 text-[11px] font-normal text-subtle">
              ({spec.unit})
            </span>
          ) : null}
        </label>
        {isAi ? (
          <span
            title="AI-proposed for this project."
            className="inline-flex items-center gap-0.5 rounded-full bg-secondary px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-white"
          >
            <Sparkles size={9} /> AI
          </span>
        ) : wasSuggested ? (
          <span
            title="Pre-filled by the AI from your design"
            className="inline-flex items-center gap-0.5 rounded-full bg-secondary-soft px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-secondary"
          >
            <Sparkles size={9} /> AI
          </span>
        ) : null}
        {filled ? <Check size={11} className="text-good" /> : null}
      </div>

      {field.type === "select" ? (
        <select
          value={typeof value === "string" ? value : ""}
          onChange={(e) => setField(field.id, e.target.value)}
          className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] text-ink"
        >
          {(field.options || []).map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      ) : field.type === "number" ? (
        <input
          type="number"
          inputMode="decimal"
          value={
            typeof value === "string" || typeof value === "number"
              ? String(value)
              : ""
          }
          onChange={(e) => setField(field.id, e.target.value)}
          className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] tabular-nums text-ink"
        />
      ) : field.type === "boolean" ? (
        <label className="mt-1 flex cursor-pointer items-center gap-2 rounded-md border border-line bg-surface px-3 py-2.5 text-[13px] text-ink hover:border-secondary">
          <input
            type="checkbox"
            checked={Boolean(value)}
            onChange={(e) => setField(field.id, e.target.checked)}
            className="h-4 w-4 rounded border-line accent-secondary"
          />
          {value ? "Yes" : "No"}
        </label>
      ) : (
        <input
          type="text"
          value={typeof value === "string" ? value : ""}
          onChange={(e) => setField(field.id, e.target.value)}
          className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] text-ink"
        />
      )}

      {field.hint ? (
        <p className="mt-1 text-[11px] leading-4 text-subtle">{field.hint}</p>
      ) : null}

      {sourcePages.length > 0 ? (
        <p className="mt-1 text-[10.5px] leading-4 text-subtle">
          <span className="font-semibold text-ink/80">Source:</span>{" "}
          {sourcePages.join(" · ")}
          {evidence?.confidence && evidence.confidence > 0 ? (
            <span className="ml-1 tabular-nums text-muted">
              · {Math.round(evidence.confidence * 100)}%
            </span>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function suggestionsToForm(s: Suggestions | null): ParFormState {
  // Seed values for any AI-proposed dynamic field whose suggested_value
  // isn't null. The reviewer can still edit them — these are
  // suggestions, not commitments.
  const facts: Record<string, string | number | boolean> = {};
  if (s?.dynamic_fields) {
    for (const spec of s.dynamic_fields) {
      if (spec.suggested_value === null || spec.suggested_value === undefined) {
        continue;
      }
      if (spec.type === "number" && typeof spec.suggested_value === "number") {
        facts[spec.id] = spec.suggested_value;
      } else if (spec.type === "boolean" && typeof spec.suggested_value === "boolean") {
        facts[spec.id] = spec.suggested_value;
      } else if (typeof spec.suggested_value === "string") {
        facts[spec.id] = spec.suggested_value;
      }
    }
  }
  // §A Project Header — auto-extracted by project_observer +
  // _backfill_par_from_observations on the backend. These keys mirror
  // PAR_FACT_KEYS in parSchema.ts so the form's project-header fields
  // pick them up immediately.
  if (s?.header_facts) {
    for (const [key, value] of Object.entries(s.header_facts)) {
      if (value === null || value === undefined || value === "") continue;
      if (
        typeof value === "string" ||
        typeof value === "number" ||
        typeof value === "boolean"
      ) {
        facts[key] = value;
      }
    }
  }
  return {
    occupancy: s?.occupancy || "",
    mixed_occupancy_method:
      ((s?.mixed_occupancy_method as ParFormState["mixed_occupancy_method"]) ||
        "unknown") as ParFormState["mixed_occupancy_method"],
    construction_type: s?.construction_type || "",
    sprinklered:
      ((s?.sprinklered as ParFormState["sprinklered"]) ||
        "unknown") as ParFormState["sprinklered"],
    height_ft: s?.height_ft != null ? String(s.height_ft) : "",
    stories: s?.stories != null ? String(s.stories) : "",
    area_sqft: s?.area_sqft != null ? String(s.area_sqft) : "",
    fire_separation_ft:
      s?.fire_separation_ft != null ? String(s.fire_separation_ft) : "",
    hazardous_materials: Boolean(s?.hazardous_materials),
    notes: s?.notes || "",
    status: "draft",
    facts,
    dynamicSpecs: s?.dynamic_fields ?? [],
    fieldEvidence: s?.field_evidence ?? {},
  };
}

function formToPayload(state: ParFormState): ApplicabilityRecordUpsert {
  const num = (raw: string): number | null => {
    const v = raw.trim();
    if (!v) return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  };
  // Pack the AI's spec list + evidence into the JSON column so the
  // form remembers them across reloads — same shape ParForm.toPayload
  // produces, so Context-tab edits and wizard saves stay aligned.
  const additional_facts: Record<string, unknown> = { ...state.facts };
  if (state.dynamicSpecs && state.dynamicSpecs.length > 0) {
    additional_facts["_dynamic_fields"] = state.dynamicSpecs;
  }
  if (state.fieldEvidence && Object.keys(state.fieldEvidence).length > 0) {
    additional_facts["_field_evidence"] = state.fieldEvidence;
  }
  return {
    occupancy: state.occupancy.trim() || null,
    mixed_occupancy_method: state.mixed_occupancy_method,
    construction_type: state.construction_type.trim() || null,
    sprinklered: state.sprinklered,
    height_ft: num(state.height_ft),
    stories: num(state.stories),
    area_sqft: num(state.area_sqft),
    fire_separation_ft: num(state.fire_separation_ft),
    hazardous_materials: state.hazardous_materials,
    notes: state.notes.trim() || null,
    status: state.status,
    additional_facts,
  };
}
