"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Activity,
  Clock,
  Edit2,
  FileText,
  FolderKanban,
  Loader2,
  MapPin,
  MoreHorizontal,
  Plus,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import { api, auth, type CurrentUser } from "@/src/lib/api";
import type { Project, Submission, SubmissionStatus } from "@/src/lib/types";
import { PageShell, Stat } from "@/src/components/ui";
import { useCurrentUser } from "@/src/components/AuthGate";
import { AgentLiveRow } from "@/src/components/AgentActivity";

/**
 * Home — the user's dashboard + project library.
 *
 * Layout:
 *   - Welcome hero (date · greeting · dynamic digest line).
 *   - Stats row — 4 metric cards (projects, active reviews, sessions,
 *     last activity).
 *   - Active reviews strip — submissions with status = in_review or
 *     preprocessing, surfaced so the user always knows what Asif is
 *     working on without drilling into each project.
 *   - All projects — richer card grid with phase pill, session count,
 *     in-review badge, last activity. In-review projects get a soft
 *     accent stripe down the left edge so they pop in the grid.
 */

const ACTIVE_STATUSES: SubmissionStatus[] = ["in_review", "preprocessing"];

export default function HomePage() {
  const router = useRouter();
  const cachedUser = useCurrentUser();
  // Direct /me fetch — see MembersPage rationale. The shared
  // AuthGate cache doesn't refresh between Next.js soft navigations,
  // and we need the up-to-date role to gate the "+ New project"
  // button correctly even after the API gained the role field
  // mid-session.
  const [user, setUser] = useState<CurrentUser | null>(cachedUser);
  useEffect(() => {
    let cancelled = false;
    auth
      .meSoft()
      .then((u) => {
        if (!cancelled) setUser(u);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);
  const isOwner = user?.role === "owner";
  const [projects, setProjects] = useState<Project[]>([]);
  const [subsByProject, setSubsByProject] = useState<
    Record<string, Submission[]>
  >({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Project | null>(null);
  const [busy, setBusy] = useState(false);

  async function refresh() {
    setLoading(true);
    setError(null);
    try {
      const list = await api.projects();
      setProjects(list);
      const subEntries = await Promise.all(
        list.map(async (p) => {
          try {
            return [p.id, await api.submissions(p.id)] as const;
          } catch {
            return [p.id, [] as Submission[]] as const;
          }
        }),
      );
      setSubsByProject(Object.fromEntries(subEntries));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load projects");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
  }, []);

  // Aggregate stats across all submissions.
  const allSubs = useMemo(
    () => Object.values(subsByProject).flat(),
    [subsByProject],
  );
  const inReviewCount = useMemo(
    () => allSubs.filter((s) => s.status === "in_review").length,
    [allSubs],
  );
  const totalSessions = allSubs.length;
  const lastActivityIso = useMemo(() => {
    if (allSubs.length === 0) return null;
    const stamps = allSubs
      .map((s) => s.received_at || s.created_at)
      .filter(Boolean) as string[];
    if (stamps.length === 0) return null;
    return stamps.sort().reverse()[0];
  }, [allSubs]);

  // Active reviews — submissions Asif is currently working on.
  const activeReviews = useMemo(() => {
    const rows: { sub: Submission; project: Project }[] = [];
    for (const p of projects) {
      const subs = subsByProject[p.id] || [];
      for (const s of subs) {
        if (ACTIVE_STATUSES.includes(s.status)) {
          rows.push({ sub: s, project: p });
        }
      }
    }
    return rows
      .sort((a, b) =>
        (b.sub.received_at || "").localeCompare(a.sub.received_at || ""),
      )
      .slice(0, 4);
  }, [projects, subsByProject]);

  const filtered = useMemo(() => {
    if (!filter.trim()) return projects;
    const q = filter.toLowerCase();
    return projects.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        (p.project_number || "").toLowerCase().includes(q) ||
        (p.address || "").toLowerCase().includes(q) ||
        (p.owner_name || "").toLowerCase().includes(q),
    );
  }, [projects, filter]);

  async function handleDelete(project: Project) {
    const subCount = (subsByProject[project.id] || []).length;
    const lines = [
      `Delete project "${project.name}"?`,
      "",
      `This permanently destroys:`,
      `  • the project and its settings`,
      `  • ${subCount} submission(s) and all of their findings, files, chats, and history`,
      "",
      "This cannot be undone.",
    ];
    if (!window.confirm(lines.join("\n"))) return;
    try {
      await api.deleteProject(project.id);
      await refresh();
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to delete project");
    }
  }

  // Greeting + digest derived from the data above.
  const greeting = greetingFor(new Date());
  const firstName =
    user?.display_name?.split(" ")[0] ||
    (user?.email ? user.email.split("@")[0] : "");
  const today = new Date().toLocaleDateString(undefined, {
    weekday: "long",
    month: "long",
    day: "numeric",
  });
  const digest = buildDigest(projects.length, inReviewCount, totalSessions);

  return (
    <PageShell title="Home" width="wide">
      {/* WELCOME HERO -------------------------------------------------- */}
      <div className="mb-7">
        <p className="text-[11.5px] font-medium uppercase tracking-[0.08em] text-muted">
          {today}
        </p>
        <h1 className="mt-1 text-[28px] font-semibold leading-tight tracking-tight text-ink">
          {greeting}
          {firstName ? `, ${capitalize(firstName)}` : ""}
        </h1>
        <p className="mt-1.5 text-[14px] text-subtle">{digest}</p>
      </div>

      {/* STATS ROW ----------------------------------------------------- */}
      <div className="mb-6 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Stat
          label="Projects"
          value={loading ? "—" : projects.length}
          icon={<FolderKanban size={14} />}
        />
        <Stat
          label="Active reviews"
          value={loading ? "—" : inReviewCount}
          tone={inReviewCount > 0 ? "caution" : "neutral"}
          icon={<Activity size={14} />}
        />
        <Stat
          label="Total sessions"
          value={loading ? "—" : totalSessions}
          icon={<FileText size={14} />}
        />
        <Stat
          label="Last activity"
          value={lastActivityIso ? relativeDate(lastActivityIso) : "—"}
          icon={<Clock size={14} />}
        />
      </div>

      {/* ACTIVE REVIEWS STRIP ----------------------------------------- */}
      {activeReviews.length > 0 ? (
        <div className="mb-7">
          <div className="mb-2.5 flex items-end justify-between gap-3">
            <div>
              <h2 className="text-[14px] font-semibold tracking-tight text-ink">
                Active reviews
              </h2>
              <p className="mt-0.5 text-[12px] text-subtle">
                Asif is working on these now.
              </p>
            </div>
          </div>
          <div className="grid gap-2">
            {activeReviews.map(({ sub, project }) => (
              <AgentLiveRow
                key={sub.id}
                submission={sub}
                projectName={project.name}
                onClick={() =>
                  router.push(
                    sub.status === "in_review"
                      ? `/submissions/${sub.id}/review`
                      : `/submissions/${sub.id}`,
                  )
                }
              />
            ))}
          </div>
        </div>
      ) : null}

      {/* ALL PROJECTS HEADER ------------------------------------------ */}
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-[14px] font-semibold tracking-tight text-ink">
            All projects
          </h2>
          <p className="mt-0.5 text-[12px] text-subtle">
            {projects.length === 0
              ? "Create a project to get started."
              : `${projects.length} ${projects.length === 1 ? "project" : "projects"} in your library.`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <FilterInput value={filter} onChange={setFilter} />
          {isOwner ? (
            <button
              onClick={() => {
                setEditing(null);
                setModalOpen(true);
              }}
              className="focus-ring inline-flex shrink-0 items-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white shadow-soft hover:bg-secondary/90"
            >
              <Plus size={14} /> New project
            </button>
          ) : null}
        </div>
      </div>

      {error ? (
        <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      {/* GRID OR EMPTY STATE ------------------------------------------ */}
      {loading ? (
        <ProjectGridSkeleton />
      ) : projects.length === 0 ? (
        <FirstRunWelcome
          isOwner={isOwner}
          onCreate={() => {
            setEditing(null);
            setModalOpen(true);
          }}
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {filtered.map((p) => {
            const subs = subsByProject[p.id] || [];
            const inReview = subs.filter((s) => s.status === "in_review").length;
            const lastSub = subs[0];
            return (
              <ProjectCard
                key={p.id}
                project={p}
                sessionCount={subs.length}
                inReviewCount={inReview}
                lastActivity={lastSub?.received_at || lastSub?.created_at}
                onOpen={() => router.push(`/projects/${p.id}`)}
                onEdit={
                  isOwner
                    ? () => {
                        setEditing(p);
                        setModalOpen(true);
                      }
                    : undefined
                }
                onDelete={isOwner ? () => handleDelete(p) : undefined}
              />
            );
          })}
        </div>
      )}

      {!loading && projects.length > 0 && filtered.length === 0 && filter ? (
        <div className="mt-6 text-center text-[12.5px] text-subtle">
          No projects match &ldquo;{filter}&rdquo;.
        </div>
      ) : null}

      {modalOpen ? (
        <ProjectModal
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
                await api.updateProject(editing.id, payload);
              } else {
                const created = await api.createProject(payload);
                router.push(`/projects/${created.id}`);
                return;
              }
              await refresh();
              setModalOpen(false);
              setEditing(null);
            } catch (err) {
              alert(
                err instanceof Error ? err.message : "Failed to save project",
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
// Project card — richer than the generic EntityCard so the grid is more
// glanceable. Header row (name + project number + phase pill), stats
// row footer (sessions, in-review accent, last activity).
// ---------------------------------------------------------------------------

function ProjectCard({
  project,
  sessionCount,
  inReviewCount,
  lastActivity,
  onOpen,
  onEdit,
  onDelete,
}: {
  project: Project;
  sessionCount: number;
  inReviewCount: number;
  lastActivity?: string | null;
  onOpen: () => void;
  // Owner-only — when undefined the kebab hides entirely. See Phase C1.
  onEdit?: () => void;
  onDelete?: () => void;
}) {
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    if (!menuOpen) return;
    const onDocClick = () => setMenuOpen(false);
    document.addEventListener("click", onDocClick);
    return () => document.removeEventListener("click", onDocClick);
  }, [menuOpen]);

  const phaseTone = phaseToneFor(project.phase);
  const isActive = inReviewCount > 0;
  const hasMenu = Boolean(onEdit || onDelete);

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
      {/* In-review accent stripe — only renders when relevant, so dormant
          projects don't carry decorative noise. */}
      {isActive ? (
        <span aria-hidden className="absolute inset-y-0 left-0 w-1 bg-caution" />
      ) : null}

      <div className="flex items-start justify-between gap-2 p-4 pb-3">
        <div className="min-w-0 flex-1">
          <div className="truncate text-[15px] font-semibold leading-tight text-ink group-hover:text-brand-ink">
            {project.name}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-subtle">
            {project.project_number ? (
              <span className="font-mono">{project.project_number}</span>
            ) : null}
            {project.address ? (
              <span className="inline-flex items-center gap-1">
                <MapPin size={10} className="text-muted" />
                {shortAddress(project.address)}
              </span>
            ) : null}
            {!project.project_number && !project.address && project.owner_name ? (
              <span className="truncate">{project.owner_name}</span>
            ) : null}
          </div>
        </div>

        <div className="flex shrink-0 items-start gap-1">
          <span
            className={`shrink-0 rounded px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] ${phaseTone}`}
          >
            {phaseLabel(project.phase)}
          </span>
          {hasMenu ? (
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
                  {onEdit ? (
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
                  ) : null}
                  {onDelete ? (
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
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      <div className="mt-auto flex items-center gap-4 border-t border-hairline bg-panel/30 px-4 py-2.5">
        <CardStat label="Sessions" value={sessionCount} />
        {inReviewCount > 0 ? (
          <CardStat label="In review" value={inReviewCount} accent="caution" />
        ) : null}
        <div className="ml-auto text-right">
          <div className="text-[10px] uppercase tracking-[0.06em] text-muted">
            Last activity
          </div>
          <div className="text-[12px] text-subtle">
            {lastActivity ? relativeDate(lastActivity) : "—"}
          </div>
        </div>
      </div>
    </div>
  );
}

function CardStat({
  label,
  value,
  accent,
}: {
  label: string;
  value: number;
  accent?: "caution";
}) {
  return (
    <div className="min-w-0">
      <div className="text-[10px] uppercase tracking-[0.06em] text-muted">
        {label}
      </div>
      <div
        className={`text-[13px] font-semibold tabular-nums ${
          accent === "caution" ? "text-caution" : "text-ink"
        }`}
      >
        {value}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// First-run welcome — generous, friendly, replaces the thin alert banner.
// ---------------------------------------------------------------------------

function FirstRunWelcome({
  isOwner,
  onCreate,
}: {
  isOwner: boolean;
  onCreate: () => void;
}) {
  return (
    <div className="rounded-2xl border border-secondary/30 bg-gradient-to-br from-secondary-soft/40 via-surface to-surface p-8 text-center shadow-soft animate-fade-in-up">
      <div className="mx-auto mb-4 grid h-14 w-14 place-items-center rounded-2xl bg-secondary text-white shadow-raised">
        <Sparkles size={22} />
      </div>
      <h3 className="text-[18px] font-semibold tracking-tight text-ink">
        {isOwner ? "Welcome to WhiteHelmet AI" : "No projects yet"}
      </h3>
      <p className="mx-auto mt-2 max-w-xl text-[13.5px] leading-6 text-subtle">
        {isOwner ? (
          <>
            Start by creating a{" "}
            <strong className="text-ink">project</strong> — that&rsquo;s where
            your design submissions live. Each submission gets an AI-led code
            review against the regulations you pick from the Knowledge Hub.
            Findings come back with citations you can confirm, dismiss, or
            push back on.
          </>
        ) : (
          <>
            Your organization doesn&rsquo;t have any projects yet. Ask an
            Owner to create one — once they do, you&rsquo;ll be able to
            create your own sessions inside it and run reviews.
          </>
        )}
      </p>
      {isOwner ? (
        <button
          onClick={onCreate}
          className="focus-ring mt-5 inline-flex items-center gap-2 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white shadow-soft transition-all hover:-translate-y-0.5 hover:bg-secondary/90 hover:shadow-raised"
        >
          <Plus size={14} /> Create your first project
        </button>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Loading skeleton — matches the project-card grid silhouette.
// ---------------------------------------------------------------------------

function ProjectGridSkeleton() {
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
      {[0, 1, 2, 3, 4, 5].map((i) => (
        <div
          key={i}
          className="flex h-[124px] flex-col overflow-hidden rounded-xl border border-hairline bg-surface shadow-soft"
        >
          <div className="flex items-start justify-between gap-2 p-4 pb-3">
            <div className="min-w-0 flex-1 space-y-2">
              <div className="h-3.5 w-2/3 animate-pulse rounded bg-panel" />
              <div className="h-2.5 w-1/2 animate-pulse rounded bg-panel/70" />
            </div>
            <div className="h-4 w-16 animate-pulse rounded bg-panel" />
          </div>
          <div className="mt-auto flex items-center gap-4 border-t border-hairline bg-panel/30 px-4 py-3">
            <div className="h-2.5 w-12 animate-pulse rounded bg-panel" />
            <div className="ml-auto h-2.5 w-16 animate-pulse rounded bg-panel" />
          </div>
        </div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Filter input — search projects by name / number / address / owner.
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
        placeholder="Search projects…"
        className="focus-ring w-full rounded-md border border-line bg-surface pl-8 pr-3 py-2 text-[13px] text-ink placeholder:text-muted"
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Create / Edit project modal — unchanged behaviour from previous version.
// ---------------------------------------------------------------------------

function ProjectModal({
  editing,
  busy,
  onClose,
  onSubmit,
}: {
  editing: Project | null;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    name: string;
    project_number?: string | null;
    address?: string | null;
    owner_name?: string | null;
    design_team?: string | null;
    description?: string | null;
    phase?: string;
  }) => Promise<void>;
}) {
  const [name, setName] = useState(editing?.name || "");
  const [projectNumber, setProjectNumber] = useState(
    editing?.project_number || "",
  );
  const [address, setAddress] = useState(editing?.address || "");
  const [owner, setOwner] = useState(editing?.owner_name || "");
  const [team, setTeam] = useState(editing?.design_team || "");
  const [description, setDescription] = useState(editing?.description || "");
  const [phase, setPhase] = useState<string>(editing?.phase || "schematic");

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
          if (!name.trim()) return;
          await onSubmit({
            name: name.trim(),
            project_number: projectNumber.trim() || null,
            address: address.trim() || null,
            owner_name: owner.trim() || null,
            design_team: team.trim() || null,
            description: description.trim() || null,
            phase,
          });
        }}
        className="flex w-full max-w-lg flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-raised"
      >
        <header className="border-b border-line px-5 py-4">
          <h2 className="text-[16px] font-semibold text-ink">
            {editing ? "Edit project" : "New project"}
          </h2>
          <p className="mt-0.5 text-[12.5px] text-subtle">
            {editing
              ? "Update the project name and details."
              : "Project basics. You'll add sessions and uploads inside."}
          </p>
        </header>
        <div className="thin-scroll grid max-h-[60vh] gap-3 overflow-y-auto px-5 py-4">
          <Field label="Project name" required>
            <input
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
              placeholder="Acme Tower"
            />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Project number">
              <input
                value={projectNumber}
                onChange={(e) => setProjectNumber(e.target.value)}
                className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
                placeholder="PRJ-2026-001"
              />
            </Field>
            <Field label="Phase">
              <select
                value={phase}
                onChange={(e) => setPhase(e.target.value)}
                className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
              >
                <option value="unknown">Unknown</option>
                <option value="schematic">Schematic design</option>
                <option value="design_development">Design development</option>
                <option value="construction_documents">Construction docs</option>
                <option value="permit">Permit</option>
                <option value="bidding">Bidding</option>
                <option value="construction_administration">CA</option>
              </select>
            </Field>
          </div>
          <Field label="Address">
            <input
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
              placeholder="123 Main St, City"
            />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Owner">
              <input
                value={owner}
                onChange={(e) => setOwner(e.target.value)}
                className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
                placeholder="Owner name"
              />
            </Field>
            <Field label="Design team">
              <input
                value={team}
                onChange={(e) => setTeam(e.target.value)}
                className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
                placeholder="Architect / firm"
              />
            </Field>
          </div>
          <Field label="Description">
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={3}
              className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
              placeholder="Anything useful for the AI to know about this project."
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
            disabled={busy || !name.trim()}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : null}
            {editing ? "Save" : "Create"}
          </button>
        </footer>
      </form>
    </div>
  );
}

function Field({
  label,
  required,
  children,
}: {
  label: string;
  required?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col">
      <label className="mb-1 text-[12px] font-semibold text-ink">
        {label}
        {required ? <span className="ml-0.5 text-risk">*</span> : null}
      </label>
      {children}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function greetingFor(d: Date): string {
  const h = d.getHours();
  if (h < 12) return "Good morning";
  if (h < 18) return "Good afternoon";
  return "Good evening";
}

function buildDigest(
  projectCount: number,
  inReview: number,
  totalSessions: number,
): string {
  if (projectCount === 0) {
    return "Let's start your first project.";
  }
  if (inReview > 0) {
    return `${inReview} review${inReview === 1 ? "" : "s"} running across ${projectCount} project${projectCount === 1 ? "" : "s"}.`;
  }
  if (totalSessions === 0) {
    return `${projectCount} project${projectCount === 1 ? "" : "s"} ready for their first review.`;
  }
  return `Quiet today — ${projectCount} project${projectCount === 1 ? "" : "s"}, ${totalSessions} session${totalSessions === 1 ? "" : "s"} in your library.`;
}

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
  // Color-encode by maturity: early (purple) → mid (blue) → late (teal) → unset (gray).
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

function shortAddress(addr: string): string {
  return addr.length > 22 ? addr.slice(0, 20) + "…" : addr;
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

function capitalize(s: string): string {
  return s ? s[0].toUpperCase() + s.slice(1) : s;
}
