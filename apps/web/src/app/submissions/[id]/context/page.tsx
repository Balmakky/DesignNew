"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  AlertCircle,
  ChevronRight,
  Loader2,
  RotateCcw,
  Sparkles,
  Wand2,
} from "lucide-react";
import { ParForm, clientMissingFields } from "@/src/components/ParForm";
import { SubmissionTabs } from "@/src/components/SubmissionTabs";
import { PageShell } from "@/src/components/ui";
import { api } from "@/src/lib/api";
import type {
  ApplicabilityRecord,
  ApplicabilityRecordUpsert,
  KbFolder,
  Submission,
} from "@/src/lib/types";

/**
 * Context view (replaces the old PAR tab).
 *
 * Frames the same data as "the AI's review context" — what the model
 * extracted from the design, what the user confirmed, what the review
 * engine uses to gate code requirements. Three things on this page:
 *
 *   1. Edit the answers (same conditional ParForm as the wizard).
 *   2. Save and re-launch the review against current inputs — the
 *      "regenerate analysis" button the user asked for.
 *   3. Re-run the AI extraction over the uploaded files (so the user
 *      can ask the model to take another look without nuking their
 *      manual edits).
 */

export default function ContextPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const submissionId = params.id;

  const [submission, setSubmission] = useState<Submission | null>(null);
  const [par, setPar] = useState<ApplicabilityRecord | null>(null);
  const [folders, setFolders] = useState<KbFolder[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [regen, setRegen] = useState(false);
  const [extracting, setExtracting] = useState(false);
  const [missing, setMissing] = useState<string[]>([]);

  async function refresh() {
    if (!submissionId) return;
    setLoading(true);
    try {
      const [sub, parData, fls] = await Promise.all([
        api.submission(submissionId),
        api.getPar(submissionId),
        api.folders(undefined, false),
      ]);
      setSubmission(sub);
      setPar(parData);
      setFolders(fls);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load context");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [submissionId]);

  async function save(payload: ApplicabilityRecordUpsert) {
    setSaving(true);
    try {
      const updated = await api.upsertPar(submissionId, payload);
      setPar(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save");
    } finally {
      setSaving(false);
    }
  }

  async function regenerateAnalysis() {
    if (!submission) return;
    const folderIds =
      submission.selected_kb_folder_ids && submission.selected_kb_folder_ids.length > 0
        ? submission.selected_kb_folder_ids
        : folders.slice(0, 3).map((f) => f.id);
    if (folderIds.length === 0) {
      setError("No regulation folders available to review against.");
      return;
    }
    if (
      !window.confirm(
        "Re-run the analysis using the current context? This launches a fresh review and supersedes the existing findings.",
      )
    ) {
      return;
    }
    setRegen(true);
    setError(null);
    try {
      await api.launchSubmissionReview(submissionId, folderIds);
      router.push(`/submissions/${submissionId}/review`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to launch review");
      setRegen(false);
    }
  }

  async function rerunExtraction() {
    if (
      !window.confirm(
        "Ask the AI to re-scan the uploaded design and propose new context values? Your current answers stay until you save the new ones.",
      )
    ) {
      return;
    }
    setExtracting(true);
    try {
      router.push(`/submissions/${submissionId}/wizard`);
    } finally {
      setExtracting(false);
    }
  }

  return (
    <PageShell
      title={submission?.label || "Context"}
      eyebrow="Session"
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
        {
          label: submission?.label || "Session",
          href: submissionId
            ? `/submissions/${submissionId}`
            : undefined,
        },
        { label: "Context" },
      ]}
    >
      <SubmissionTabs submissionId={submissionId} />

      {error ? (
        <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      {/* Hero strip — frames Context as AI extraction, gives the
          two big actions (rerun extraction, regenerate analysis). */}
      <div className="mb-5 grid gap-3 rounded-xl border border-secondary/30 bg-secondary-soft/30 p-5 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-start">
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-md bg-secondary text-white shadow-soft">
            <Sparkles size={16} />
          </span>
          <div>
            <h2 className="text-[15px] font-semibold text-ink">
              Review context
            </h2>
            <p className="mt-1 text-[12.5px] leading-5 text-ink/85">
              These answers drive which code requirements actually apply
              to your design. The AI proposed initial values from your
              uploaded files; edit anything that needs correcting, then
              regenerate the analysis to refresh the findings.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 lg:justify-end">
          <button
            type="button"
            onClick={rerunExtraction}
            disabled={extracting || regen}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-3 py-2 text-[12.5px] font-semibold text-ink hover:border-secondary hover:bg-secondary-soft hover:text-secondary disabled:cursor-not-allowed disabled:opacity-60"
          >
            <Wand2 size={12} />
            Re-run AI extraction
          </button>
          <button
            type="button"
            onClick={regenerateAnalysis}
            disabled={regen || saving}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[12.5px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {regen ? (
              <Loader2 size={12} className="animate-spin" />
            ) : (
              <RotateCcw size={12} />
            )}
            Regenerate analysis
          </button>
        </div>
      </div>

      {missing.length > 0 ? (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-caution/30 bg-caution-soft/40 px-3 py-2 text-[12px] text-caution">
          <AlertCircle size={12} />
          <span>
            <strong className="font-semibold">{missing.length}</strong>{" "}
            field{missing.length === 1 ? "" : "s"} still empty — findings
            that depend on them will be capped at low confidence.
          </span>
        </div>
      ) : null}

      {loading ? (
        <div className="flex items-center gap-2 text-subtle">
          <Loader2 size={14} className="animate-spin" /> Loading context…
        </div>
      ) : par ? (
        <ParForm
          initial={par}
          onSave={save}
          saving={saving}
          onFormChange={(state) => setMissing(clientMissingFields(state))}
        />
      ) : (
        <div className="rounded-md border border-hairline bg-surface p-6 text-center text-[12.5px] text-subtle">
          No context yet for this submission.{" "}
          <Link
            href={`/submissions/${submissionId}/wizard`}
            className="inline-flex items-center gap-1 text-secondary underline hover:text-secondary/80"
          >
            Run the wizard <ChevronRight size={12} />
          </Link>
        </div>
      )}
    </PageShell>
  );
}
