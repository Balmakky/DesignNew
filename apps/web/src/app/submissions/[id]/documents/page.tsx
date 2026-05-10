"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  CheckCircle2,
  CloudUpload,
  FileText,
  Folder,
  Loader2,
  Sparkles,
  Trash2,
} from "lucide-react";
import { api } from "@/src/lib/api";
import type {
  KbFolder,
  Project,
  Submission,
  SubmissionFile,
} from "@/src/lib/types";
import {
  Badge,
  Button,
  ButtonLink,
  EmptyState,
  LoadingRow,
  PageShell,
  Panel,
  SectionHeading,
} from "@/src/components/ui";
import { SubmissionTabs } from "@/src/components/SubmissionTabs";

/**
 * Documents tab — upload design + context files to a submission, then
 * launch a review against selected KB folders.
 *
 * Guided stepper flow:
 *   1. Upload files (role = "design" or "context")
 *   2. Pick at least one KB folder
 *   3. Run review — engine runs synchronously, then we navigate
 *      to the reviewer workspace with findings waiting.
 */
export default function SubmissionDocumentsPage({
  params,
}: {
  params: { id: string };
}) {
  const submissionId = params.id;
  const router = useRouter();

  const [submission, setSubmission] = useState<Submission | null>(null);
  const [project, setProject] = useState<Project | null>(null);
  const [files, setFiles] = useState<SubmissionFile[]>([]);
  const [folders, setFolders] = useState<KbFolder[]>([]);
  const [selectedFolders, setSelectedFolders] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(null);

  // Tracks any failed load so we can show a useful inline message
  // instead of throwing an unhandled error overlay. The page needs to
  // be robust to deleted submissions and transient 500s — the user
  // shouldn't see Next.js's red error box.
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      // Each call wrapped independently so a single failure (e.g. a
      // 404 on the submission lookup) doesn't take down the whole
      // page. Folders + files load even if the submission lookup
      // 404s, and we surface a friendly message in that case.
      const safe = async <T,>(
        fn: () => Promise<T>,
        label: string,
      ): Promise<T | null> => {
        try {
          return await fn();
        } catch (err) {
          if (!cancelled) {
            const msg = err instanceof Error ? err.message : String(err);
            setLoadError((prev) => prev ?? `${label}: ${msg}`);
          }
          return null;
        }
      };

      const [sub, folderList, fileList] = await Promise.all([
        safe(() => api.submission(submissionId), "Submission"),
        safe(() => api.folders(), "Folders"),
        safe(() => api.submissionFiles(submissionId), "Files"),
      ]);
      if (cancelled) return;
      if (sub) setSubmission(sub);
      if (folderList) setFolders(folderList);
      if (fileList) setFiles(fileList);

      // Only fetch the project if we got a submission back — otherwise
      // we'd crash trying to read sub.project_id.
      if (sub) {
        const proj = await safe(
          () => api.project(sub.project_id),
          "Project",
        );
        if (cancelled) return;
        if (proj) setProject(proj);
      }

      if (!cancelled) setLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [submissionId]);

  async function handleUpload(
    event: React.ChangeEvent<HTMLInputElement>,
    role: "design" | "context",
  ) {
    const picked = event.target.files;
    if (!picked || picked.length === 0) return;
    setUploadError(null);
    setUploading(role);
    try {
      // Sequential uploads — these are multipart, and we want to report
      // partial progress rather than fan out and fail together.
      for (const file of Array.from(picked)) {
        const saved = await api.uploadSubmissionFile(submissionId, role, file);
        setFiles((prev) => [saved, ...prev]);
      }
    } catch (err) {
      setUploadError((err as Error).message || "Upload failed");
    } finally {
      setUploading(null);
      event.target.value = "";
    }
  }

  function toggleFolder(id: string) {
    setSelectedFolders((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function launchReview() {
    if (selectedFolders.size === 0) {
      setLaunchError("Pick at least one KB folder to run against.");
      return;
    }
    if (files.length === 0) {
      setLaunchError("Upload at least one document first.");
      return;
    }
    setLaunchError(null);
    setLaunching(true);
    try {
      await api.launchSubmissionReview(
        submissionId,
        Array.from(selectedFolders),
      );
      router.push(`/submissions/${submissionId}/review`);
    } catch (err) {
      setLaunchError((err as Error).message || "Review failed to launch");
      setLaunching(false);
    }
  }

  if (loading) {
    return (
      <PageShell title="Documents" crumbs={[{ href: "/", label: "Home" }]}>
        <LoadingRow />
      </PageShell>
    );
  }

  if (!submission || !project) {
    return (
      <PageShell title="Documents" crumbs={[{ href: "/", label: "Home" }]}>
        <div className="rounded border border-risk/30 bg-risk-soft px-3 py-2 text-[13px] text-risk">
          {loadError
            ? `Couldn't load this submission — ${loadError}`
            : "Submission not found"}
        </div>
        <div className="mt-3">
          <ButtonLink href="/" tone="neutral" size="sm">
            ← Back to Home
          </ButtonLink>
        </div>
      </PageShell>
    );
  }

  const designFiles = files.filter((f) => f.role === "design");
  const contextFiles = files.filter((f) => f.role === "context");
  const readyToLaunch = files.length > 0 && selectedFolders.size > 0;

  return (
    <PageShell
      title={`${project.name} · ${submission.label}`}
      crumbs={[
        { href: "/", label: "Home" },
        { href: "/projects", label: "Projects" },
        { href: `/projects/${project.id}`, label: project.name },
        { href: `/submissions/${submissionId}`, label: submission.label },
        { label: "Documents" },
      ]}
      actions={
        <>
          <ButtonLink
            href={`/submissions/${submissionId}`}
            tone="neutral"
            size="sm"
          >
            ← Overview
          </ButtonLink>
          <Button
            onClick={launchReview}
            disabled={!readyToLaunch || launching}
            size="sm"
            tone="brand"
            title={
              files.length === 0
                ? "Upload at least one document first"
                : selectedFolders.size === 0
                  ? "Pick at least one KB folder"
                  : undefined
            }
          >
            {launching ? (
              <>
                <Loader2 size={14} className="animate-spin" /> Running review…
              </>
            ) : (
              <>
                Run review <ArrowRight size={12} />
              </>
            )}
          </Button>
        </>
      }
      width="wide"
    >
      <SubmissionTabs submissionId={submissionId} />

      <GuidedStepper
        steps={[
          {
            label: "Upload",
            hint: `${files.length} file${files.length === 1 ? "" : "s"}`,
            done: files.length > 0,
            active: files.length === 0,
          },
          {
            label: "Select codes",
            hint: `${selectedFolders.size} folder${selectedFolders.size === 1 ? "" : "s"}`,
            done: selectedFolders.size > 0,
            active: files.length > 0 && selectedFolders.size === 0,
          },
          {
            label: "Run review",
            hint: readyToLaunch ? "Ready" : "Pending",
            done: false,
            active: readyToLaunch,
          },
        ]}
      />

      {launchError ? (
        <div className="mb-4 rounded border border-risk/30 bg-risk-soft px-3 py-2 text-[13px] text-risk">
          {launchError}
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <div className="flex flex-col gap-4">
          <Panel padded stripe="blue">
            <SectionHeading
              title="Upload documents"
              caption="Drawings and plans go under Design. Narratives, specs, and prior-approval memos go under Context."
            />
            <div className="mt-2 grid gap-3 sm:grid-cols-2">
              <UploadZone
                role="design"
                count={designFiles.length}
                uploading={uploading === "design"}
                onChange={(e) => handleUpload(e, "design")}
              />
              <UploadZone
                role="context"
                count={contextFiles.length}
                uploading={uploading === "context"}
                onChange={(e) => handleUpload(e, "context")}
              />
            </div>
            {uploadError ? (
              <div className="mt-3 rounded border border-risk/30 bg-risk-soft px-3 py-2 text-[12px] text-risk">
                {uploadError}
              </div>
            ) : null}
          </Panel>

          <Panel padded stripe="teal">
            <SectionHeading
              title={`Attached files (${files.length})`}
              caption="The review engine retrieves against these when evaluating clauses."
              action={
                files.length > 0 ? (
                  <span className="text-[11px] text-subtle">
                    {designFiles.length} design · {contextFiles.length} context
                  </span>
                ) : null
              }
            />
            {files.length === 0 ? (
              <EmptyState
                icon={<FileText size={22} />}
                title="No documents yet"
                body="Drag in drawings (PDF, DWG-converted, images) and supporting narratives. PDFs read best — the engine extracts their text directly."
              />
            ) : (
              <ul className="mt-2 divide-y divide-line rounded border border-line bg-surface">
                {files.map((f) => (
                  <li
                    key={f.id}
                    className="flex items-center gap-3 px-4 py-3 text-[13px]"
                  >
                    <FileText size={16} className="shrink-0 text-subtle" />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13px] font-semibold text-ink">
                        {f.filename}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-subtle">
                        <Badge
                          tone={f.role === "design" ? "brand" : "neutral"}
                        >
                          {f.role}
                        </Badge>
                        <span className="tabular-nums">
                          {formatSize(f.size_bytes)}
                        </span>
                        {f.page_count ? (
                          <>
                            <span>·</span>
                            <span>
                              {f.page_count} page
                              {f.page_count === 1 ? "" : "s"}
                            </span>
                          </>
                        ) : null}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={async () => {
                        if (
                          !window.confirm(
                            `Delete "${f.filename}"? This removes the file and any extraction work — undo isn't supported.`,
                          )
                        ) {
                          return;
                        }
                        try {
                          await api.deleteSubmissionFile(submissionId, f.id);
                          setFiles((prev) =>
                            prev.filter((x) => x.id !== f.id),
                          );
                        } catch (err) {
                          setUploadError(
                            err instanceof Error
                              ? err.message
                              : "Delete failed",
                          );
                        }
                      }}
                      className="focus-ring inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11.5px] text-subtle transition-colors hover:bg-risk-soft hover:text-risk"
                      title="Delete this file"
                    >
                      <Trash2 size={12} />
                      Delete
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>

        <aside className="flex flex-col gap-4">
          <Panel padded stripe="purple">
            <SectionHeading
              title="Knowledge-base folders"
              caption="Pick which codes / standards to review against."
              action={
                <span className="rounded border border-line bg-panel px-2 py-0.5 text-[11px] font-medium tabular-nums text-subtle">
                  {selectedFolders.size} selected
                </span>
              }
            />
            {folders.length === 0 ? (
              <EmptyState
                icon={<Folder size={20} />}
                title="No KB folders"
                body="Create a knowledge-base folder and ingest code documents before launching a review."
                action={
                  <ButtonLink href="/kb" size="sm" tone="neutral">
                    Open Knowledge Hub
                  </ButtonLink>
                }
              />
            ) : (
              <ul className="mt-2 flex flex-col gap-1.5">
                {folders.map((folder) => {
                  const checked = selectedFolders.has(folder.id);
                  return (
                    <li key={folder.id}>
                      <label
                        className={`flex cursor-pointer items-center gap-3 rounded border px-3 py-2 transition-colors focus-within:ring-2 focus-within:ring-secondary/40 ${
                          checked
                            ? "border-secondary/40 bg-secondary-soft"
                            : "border-line bg-surface hover:border-secondary/30"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleFolder(folder.id)}
                          className="h-3.5 w-3.5 rounded border-line accent-secondary"
                        />
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-[13px] font-semibold text-ink">
                            {folder.name}
                          </span>
                          {folder.code_family || folder.version ? (
                            <span className="mt-0.5 block text-[11px] text-subtle">
                              {[folder.code_family, folder.version]
                                .filter(Boolean)
                                .join(" · ")}
                            </span>
                          ) : null}
                        </span>
                        {checked ? (
                          <CheckCircle2
                            size={15}
                            className="shrink-0 text-secondary"
                          />
                        ) : null}
                      </label>
                    </li>
                  );
                })}
              </ul>
            )}
          </Panel>

          <Panel padded stripe="black">
            <SectionHeading title="Launch review" />
            <p className="mt-1 text-[12px] leading-5 text-subtle">
              The engine will evaluate every retrieved requirement against this
              submission&rsquo;s PAR. Findings land in the reviewer workspace.
            </p>
            <div className="mt-3 rounded border border-line bg-panel px-3 py-2.5 text-[12px]">
              <div className="flex items-center justify-between">
                <span className="text-subtle">Documents</span>
                <span className="font-semibold tabular-nums text-ink">
                  {files.length}
                </span>
              </div>
              <div className="mt-1 flex items-center justify-between">
                <span className="text-subtle">KB folders</span>
                <span className="font-semibold tabular-nums text-ink">
                  {selectedFolders.size}
                </span>
              </div>
            </div>
            <Button
              onClick={launchReview}
              disabled={!readyToLaunch || launching}
              tone="brand"
              size="md"
              className="mt-3 w-full justify-center"
            >
              {launching ? (
                <>
                  <Loader2 size={14} className="animate-spin" /> Running…
                </>
              ) : (
                <>
                  <Sparkles size={13} /> Run review
                </>
              )}
            </Button>
          </Panel>
        </aside>
      </div>
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Guided stepper
// ---------------------------------------------------------------------------

type Step = {
  label: string;
  hint: string;
  done: boolean;
  active: boolean;
};

function GuidedStepper({ steps }: { steps: Step[] }) {
  return (
    <ol className="mb-4 flex items-stretch gap-1 overflow-x-auto rounded border border-line bg-surface p-1">
      {steps.map((step, idx) => {
        const isDone = step.done;
        const isActive = step.active && !isDone;
        const dotClass = isDone
          ? "bg-good text-white"
          : isActive
            ? "bg-secondary text-white"
            : "bg-panel text-subtle";
        const labelClass = isDone
          ? "text-ink"
          : isActive
            ? "text-ink"
            : "text-subtle";
        const hintClass = isActive
          ? "text-secondary"
          : isDone
            ? "text-good"
            : "text-muted";
        return (
          <li
            key={step.label}
            className={`flex flex-1 items-center gap-2.5 rounded px-3 py-2 ${
              isActive ? "bg-secondary-soft/60" : ""
            }`}
          >
            <span
              className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-[11px] font-semibold tabular-nums ${dotClass}`}
            >
              {isDone ? "✓" : idx + 1}
            </span>
            <span className="flex min-w-0 flex-col leading-tight">
              <span className={`text-[12px] font-semibold ${labelClass}`}>
                {step.label}
              </span>
              <span className={`text-[11px] ${hintClass}`}>{step.hint}</span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

// ---------------------------------------------------------------------------
// Upload zone
// ---------------------------------------------------------------------------

function UploadZone({
  role,
  count,
  uploading,
  onChange,
}: {
  role: "design" | "context";
  count: number;
  uploading: boolean;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
}) {
  const label = role === "design" ? "Design drawings" : "Context documents";
  const hint =
    role === "design"
      ? "Plans, elevations, sections"
      : "Narratives, specs, prior approvals";
  return (
    <label
      className={`flex cursor-pointer flex-col items-start gap-2 rounded border-2 border-dashed px-4 py-4 transition-colors focus-within:ring-2 focus-within:ring-secondary/40 ${
        uploading
          ? "border-secondary/50 bg-secondary-soft/60"
          : "border-line bg-panel/60 hover:border-secondary/40 hover:bg-secondary-soft/40"
      }`}
    >
      <div className="flex items-center gap-2">
        {uploading ? (
          <Loader2 size={16} className="animate-spin text-secondary" />
        ) : (
          <CloudUpload size={16} className="text-secondary" />
        )}
        <span className="text-[13px] font-semibold text-ink">{label}</span>
        <Badge tone={count > 0 ? "brand" : "neutral"}>{count}</Badge>
      </div>
      <span className="text-[11px] leading-4 text-subtle">
        {uploading ? "Uploading…" : hint}
      </span>
      <span className="text-[11px] leading-4 text-muted">
        PDF, PNG, or TXT · click to add
      </span>
      <input
        type="file"
        multiple
        disabled={uploading}
        onChange={onChange}
        className="sr-only"
      />
    </label>
  );
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
