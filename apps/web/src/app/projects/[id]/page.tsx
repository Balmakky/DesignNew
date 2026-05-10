"use client";

import { useEffect, useMemo, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import {
  Activity,
  Building2,
  CheckCircle2,
  Clock,
  Edit2,
  FileText,
  Layers,
  Loader2,
  MapPin,
  MoreHorizontal,
  Plus,
  Search,
  Sparkles,
  Trash2,
  Users,
} from "lucide-react";
import { api } from "@/src/lib/api";
import type { Project, Submission, SubmissionStatus } from "@/src/lib/types";
import { PageShell, Stat } from "@/src/components/ui";
import { AgentLiveRow } from "@/src/components/AgentActivity";

/**
 * Project detail — sessions inside one project.
 *
 * Layout:
 *   - Identity hero — project name as a big H1, project number / phase
 *     pill / address / owner / design team / description below.
 *   - Stats row — sessions, in review, approved, last activity.
 *   - Active sessions strip (only when something's running).
 *   - Sessions grid — richer cards with status pill + last activity.
 */

const ACTIVE_STATUSES: SubmissionStatus[] = ["in_review", "preprocessing"];

export default function ProjectDetailPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const projectId = params.id;

  const [project, setProject] = useState<Project | null>(null);
  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Submission | null>(null);
  const [busy, setBusy] = useState(false);

  async function refresh() {
    if (!projectId) return;
    setLoading(true);
    setError(null);
    try {
      const [p, subs] = await Promise.all([
        api.project(projectId),
        api.submissions(projectId),
      ]);
      setProject(p);
      setSubmissions(subs);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load project");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  // Stats across this project's submissions.
  const inReviewCount = useMemo(
    () => submissions.filter((s) => s.status === "in_review").length,
    [submissions],
  );
  const approvedCount = useMemo(
    () => submissions.filter((s) => s.status === "approved").length,
    [submissions],
  );
  const lastActivityIso = useMemo(() => {
    if (submissions.length === 0) return null;
    const stamps = submissions
      .map((s) => s.received_at || s.created_at)
      .filter(Boolean) as string[];
    if (stamps.length === 0) return null;
    return stamps.sort().reverse()[0];
  }, [submissions]);

  const activeSessions = useMemo(
    () => submissions.filter((s) => ACTIVE_STATUSES.includes(s.status)),
    [submissions],
  );

  const filtered = useMemo(() => {
    if (!filter.trim()) return submissions;
    const q = filter.toLowerCase();
    return submissions.filter(
      (s) =>
        s.label.toLowerCase().includes(q) ||
        (s.description || "").toLowerCase().includes(q),
    );
  }, [submissions, filter]);

  async function handleDelete(sub: Submission) {
    const lines = [
      `Delete session "${sub.label}"?`,
      "",
      "This permanently destroys the session, its files, all findings,",
      "the PAR, the chat thread, and all review history.",
      "",
      "This cannot be undone.",
    ];
    if (!window.confirm(lines.join("\n"))) return;
    try {
      await api.deleteSubmission(sub.id);
      await refresh();
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to delete session");
    }
  }

  if (loading) {
    return (
      <PageShell title="Loading project…" eyebrow="Project" width="wide">
        <ProjectDetailSkeleton />
      </PageShell>
    );
  }

  if (!project) {
    return (
      <PageShell title="Project not found" eyebrow="Project" width="wide">
        <div className="rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error || "We couldn't load this project."}
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      title={project.name}
      width="wide"
      crumbs={[
        { label: "Home", href: "/" },
        { label: project.name },
      ]}
    >
      {/* IDENTITY HERO ------------------------------------------------- */}
      <div className="mb-6 overflow-hidden rounded-xl border border-hairline bg-surface shadow-soft">
        <div className="flex flex-wrap items-start gap-4 p-5">
          <span className="grid h-12 w-12 shrink-0 place-items-center rounded-xl bg-secondary text-white shadow-soft">
            <Building2 size={20} />
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <h1 className="text-[22px] font-semibold tracking-tight text-ink">
                {project.name}
              </h1>
              {project.project_number ? (
                <span className="rounded-full bg-panel px-2.5 py-0.5 font-mono text-[11px] text-subtle">
                  {project.project_number}
                </span>
              ) : null}
              <span
                className={`rounded-full px-2.5 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] ${phaseToneFor(project.phase)}`}
              >
                {phaseLabel(project.phase)}
              </span>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-subtle">
              {project.address ? (
                <span className="inline-flex items-center gap-1.5">
                  <MapPin size={12} className="text-muted" />
                  {project.address}
                </span>
              ) : null}
              {project.owner_name ? (
                <span className="inline-flex items-center gap-1.5">
                  <Users size={12} className="text-muted" />
                  {project.owner_name}
                </span>
              ) : null}
              {project.design_team ? (
                <span className="inline-flex items-center gap-1.5">
                  <Layers size={12} className="text-muted" />
                  {project.design_team}
                </span>
              ) : null}
            </div>
            {project.description ? (
              <p className="mt-2.5 max-w-3xl text-[13px] leading-6 text-ink/80">
                {project.description}
              </p>
            ) : null}
          </div>
        </div>
      </div>

      {/* STATS ROW ----------------------------------------------------- */}
      <div className="mb-6 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Stat
          label="Sessions"
          value={submissions.length}
          icon={<FileText size={14} />}
        />
        <Stat
          label="In review"
          value={inReviewCount}
          tone={inReviewCount > 0 ? "caution" : "neutral"}
          icon={<Activity size={14} />}
        />
        <Stat
          label="Approved"
          value={approvedCount}
          tone={approvedCount > 0 ? "good" : "neutral"}
          icon={<CheckCircle2 size={14} />}
        />
        <Stat
          label="Last activity"
          value={lastActivityIso ? relativeDate(lastActivityIso) : "—"}
          icon={<Clock size={14} />}
        />
      </div>

      {/* ACTIVE SESSIONS STRIP ---------------------------------------- */}
      {activeSessions.length > 0 ? (
        <div className="mb-7">
          <div className="mb-2.5">
            <h2 className="text-[14px] font-semibold tracking-tight text-ink">
              Active sessions
            </h2>
            <p className="mt-0.5 text-[12px] text-subtle">
              Asif is working on {activeSessions.length === 1 ? "this" : "these"} now.
            </p>
          </div>
          <div className="grid gap-2">
            {activeSessions.slice(0, 4).map((s) => (
              <AgentLiveRow
                key={s.id}
                submission={s}
                onClick={() =>
                  router.push(
                    s.status === "in_review"
                      ? `/submissions/${s.id}/review`
                      : `/submissions/${s.id}`,
                  )
                }
              />
            ))}
          </div>
        </div>
      ) : null}

      {/* SESSIONS HEADER ---------------------------------------------- */}
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-[14px] font-semibold tracking-tight text-ink">
            Sessions
          </h2>
          <p className="mt-0.5 text-[12px] text-subtle">
            {submissions.length === 0
              ? "Upload a design package and run a compliance review."
              : `${submissions.length} ${submissions.length === 1 ? "session" : "sessions"} in this project.`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <FilterInput value={filter} onChange={setFilter} />
          <button
            onClick={() => {
              setEditing(null);
              setModalOpen(true);
            }}
            className="focus-ring inline-flex shrink-0 items-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white shadow-soft hover:bg-secondary/90"
          >
            <Plus size={14} /> New session
          </button>
        </div>
      </div>

      {error ? (
        <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      {/* SESSIONS GRID OR EMPTY --------------------------------------- */}
      {submissions.length === 0 ? (
        <FirstSessionWelcome
          onCreate={() => {
            setEditing(null);
            setModalOpen(true);
          }}
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {filtered.map((s) => (
            <SessionCard
              key={s.id}
              submission={s}
              onOpen={() => router.push(`/submissions/${s.id}`)}
              onEdit={() => {
                setEditing(s);
                setModalOpen(true);
              }}
              onDelete={() => handleDelete(s)}
            />
          ))}
        </div>
      )}

      {!loading && submissions.length > 0 && filtered.length === 0 && filter ? (
        <div className="mt-6 text-center text-[12.5px] text-subtle">
          No sessions match &ldquo;{filter}&rdquo;.
        </div>
      ) : null}

      {modalOpen ? (
        <SessionModal
          editing={editing}
          busy={busy}
          onClose={() => {
            if (!busy) {
              setModalOpen(false);
              setEditing(null);
            }
          }}
          onSubmit={async (payload) => {
            setBusy(true);
            try {
              if (editing) {
                await api.updateSubmission(editing.id, payload);
                await refresh();
                setModalOpen(false);
                setEditing(null);
              } else {
                const created = await api.createSubmission({
                  project_id: project.id,
                  ...payload,
                });
                router.push(`/submissions/${created.id}/wizard`);
              }
            } catch (err) {
              alert(
                err instanceof Error ? err.message : "Failed to save session",
              );
            } finally {
              setBusy(false);
            }
          }}
        />
      ) : null}
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Session card — same visual language as the home page's project card.
// ---------------------------------------------------------------------------

function SessionCard({
  submission,
  onOpen,
  onEdit,
  onDelete,
}: {
  submission: Submission;
  onOpen: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    if (!menuOpen) return;
    const onDocClick = () => setMenuOpen(false);
    document.addEventListener("click", onDocClick);
    return () => document.removeEventListener("click", onDocClick);
  }, [menuOpen]);

  const statusTone = statusToneFor(submission.status);
  const isActive = ACTIVE_STATUSES.includes(submission.status);

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={onOpen}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onOpen();
        }
      }}
      className="group relative flex cursor-pointer flex-col overflow-hidden rounded-xl border border-hairline bg-surface shadow-soft transition-all duration-200 ease-soft-out hover:-translate-y-0.5 hover:border-secondary/40 hover:shadow-raised active:scale-[0.995] animate-fade-in-up"
    >
      {isActive ? (
        <span aria-hidden className="absolute inset-y-0 left-0 w-1 bg-caution" />
      ) : null}

      <div className="flex items-start justify-between gap-2 p-4 pb-3">
        <div className="min-w-0 flex-1">
          <div className="truncate text-[15px] font-semibold leading-tight text-ink group-hover:text-brand-ink">
            {submission.label}
          </div>
          {submission.description ? (
            <div className="mt-1 line-clamp-2 text-[12px] leading-5 text-subtle">
              {submission.description}
            </div>
          ) : null}
        </div>

        <div className="flex shrink-0 items-start gap-1">
          <span
            className={`shrink-0 rounded px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] ${statusTone}`}
          >
            {sessionStatusLabel(submission.status)}
          </span>
          <div className="relative">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setMenuOpen((v) => !v);
              }}
              className="focus-ring grid h-6 w-6 place-items-center rounded text-subtle opacity-0 transition-opacity hover:bg-panel hover:text-ink group-hover:opacity-100 data-[open=true]:opacity-100"
              data-open={menuOpen}
              aria-label="More actions"
            >
              <MoreHorizontal size={13} />
            </button>
            {menuOpen ? (
              <div
                onClick={(e) => e.stopPropagation()}
                className="absolute right-0 top-7 z-20 w-36 overflow-hidden rounded-md border border-hairline bg-surface shadow-raised"
              >
                <button
                  type="button"
                  onClick={() => {
                    setMenuOpen(false);
                    onEdit();
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-ink hover:bg-panel"
                >
                  <Edit2 size={12} /> Rename
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMenuOpen(false);
                    onDelete();
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-risk hover:bg-risk-soft/60"
                >
                  <Trash2 size={12} /> Delete
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </div>

      <div className="mt-auto flex items-center gap-3 border-t border-hairline bg-panel/30 px-4 py-2.5 text-[11.5px] text-subtle">
        <Clock size={11} className="text-muted" />
        <span>
          Received {relativeDate(submission.received_at || submission.created_at)}
        </span>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// First session welcome
// ---------------------------------------------------------------------------

function FirstSessionWelcome({ onCreate }: { onCreate: () => void }) {
  return (
    <div className="rounded-2xl border border-secondary/30 bg-gradient-to-br from-secondary-soft/40 via-surface to-surface p-8 text-center shadow-soft animate-fade-in-up">
      <div className="mx-auto mb-4 grid h-14 w-14 place-items-center rounded-2xl bg-secondary text-white shadow-raised">
        <Sparkles size={22} />
      </div>
      <h3 className="text-[18px] font-semibold tracking-tight text-ink">
        Run your first review
      </h3>
      <p className="mx-auto mt-2 max-w-xl text-[13.5px] leading-6 text-subtle">
        Upload a design package — drawings, specs, narratives — and Asif will
        read it cover to cover, propose a Project Applicability Record, then
        check the design against your selected code packs. Findings come back
        with citations.
      </p>
      <button
        onClick={onCreate}
        className="focus-ring mt-5 inline-flex items-center gap-2 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white shadow-soft transition-all hover:-translate-y-0.5 hover:bg-secondary/90 hover:shadow-raised"
      >
        <Plus size={14} /> Create your first session
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Loading skeleton
// ---------------------------------------------------------------------------

function ProjectDetailSkeleton() {
  return (
    <div>
      <div className="mb-6 h-[120px] animate-pulse rounded-xl border border-hairline bg-panel/40" />
      <div className="mb-6 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <div
            key={i}
            className="h-[78px] animate-pulse rounded border border-line bg-panel/40"
          />
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
        {[0, 1, 2].map((i) => (
          <div
            key={i}
            className="h-[120px] animate-pulse rounded-xl border border-hairline bg-panel/40"
          />
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Filter input
// ---------------------------------------------------------------------------

function FilterInput({
  value,
  onChange,
}: {
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <div className="relative w-full sm:w-72">
      <Search
        size={13}
        className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted"
      />
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="Search sessions…"
        className="focus-ring w-full rounded-md border border-line bg-surface pl-8 pr-3 py-2 text-[13px] text-ink placeholder:text-muted"
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Session modal — unchanged behaviour from previous version.
// ---------------------------------------------------------------------------

function SessionModal({
  editing,
  busy,
  onClose,
  onSubmit,
}: {
  editing: Submission | null;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    label?: string | null;
    description?: string | null;
  }) => Promise<void>;
}) {
  const [label, setLabel] = useState(editing?.label || "");
  const [description, setDescription] = useState(editing?.description || "");
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 px-6 py-8 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          await onSubmit({
            label: label.trim() || null,
            description: description.trim() || null,
          });
        }}
        className="flex w-full max-w-md flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-raised"
      >
        <header className="border-b border-line px-5 py-4">
          <h2 className="text-[16px] font-semibold text-ink">
            {editing ? "Edit session" : "New session"}
          </h2>
          <p className="mt-0.5 text-[12.5px] text-subtle">
            {editing
              ? "Rename the session or update the description."
              : "Sessions are review packages. After creating, you'll upload the design and start the analysis."}
          </p>
        </header>
        <div className="grid gap-3 px-5 py-4">
          <Field label="Label">
            <input
              autoFocus
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="S-001 (auto-generated if blank)"
              className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
            />
          </Field>
          <Field label="Description">
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={3}
              placeholder="What's in this submission? E.g. 50% DD, fire-life-safety review."
              className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
            />
          </Field>
        </div>
        <footer className="flex items-center justify-end gap-2 border-t border-line bg-panel/30 px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="focus-ring rounded-md border border-line bg-surface px-3 py-1.5 text-[13px] font-semibold text-ink hover:bg-panel disabled:cursor-not-allowed disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={busy}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : null}
            {editing ? "Save" : "Create & upload"}
          </button>
        </footer>
      </form>
    </div>
  );
}

function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col">
      <label className="mb-1 text-[12px] font-semibold text-ink">{label}</label>
      {children}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function phaseLabel(phase: string): string {
  return (
    {
      schematic: "Schematic",
      design_development: "Design dev",
      construction_documents: "CDs",
      permit: "Permit",
      bidding: "Bidding",
      construction_administration: "CA",
      unknown: "Unset",
    }[phase] || phase
  );
}

function phaseToneFor(phase: string): string {
  switch (phase) {
    case "schematic":
    case "design_development":
      return "bg-secondary-soft text-secondary";
    case "construction_documents":
    case "permit":
      return "bg-accent-soft text-accent";
    case "bidding":
    case "construction_administration":
      return "bg-good-soft text-good";
    default:
      return "bg-panel text-subtle";
  }
}

function sessionStatusLabel(status: string): string {
  return (
    {
      received: "Received",
      preprocessing: "Reading",
      questions_ready: "Ready",
      in_review: "In review",
      revisions_requested: "Revisions",
      approved: "Approved",
      closed: "Closed",
    }[status] || status
  );
}

function statusToneFor(status: string): string {
  switch (status) {
    case "approved":
      return "bg-good-soft text-good";
    case "in_review":
      return "bg-caution-soft text-caution";
    case "preprocessing":
      return "bg-accent-soft text-accent";
    case "questions_ready":
      return "bg-secondary-soft text-secondary";
    case "revisions_requested":
      return "bg-risk-soft text-risk";
    default:
      return "bg-panel text-subtle";
  }
}

function relativeDate(iso: string | undefined | null): string {
  if (!iso) return "—";
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return iso;
  const diff = Date.now() - ts;
  const min = 60_000;
  const hr = 60 * min;
  const day = 24 * hr;
  if (diff < hr) return "just now";
  if (diff < day) return `${Math.round(diff / hr)}h ago`;
  if (diff < 7 * day) return `${Math.round(diff / day)}d ago`;
  return new Date(ts).toLocaleDateString();
}
