"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Building2,
  ClipboardList,
  FileSearch,
  FolderKanban,
  LayoutGrid,
  List,
  Search,
} from "lucide-react";
import { api } from "@/src/lib/api";
import type { Project, Submission } from "@/src/lib/types";
import {
  ButtonLink,
  EmptyState,
  LoadingRow,
  PageShell,
  Panel,
  Segmented,
  StatusPill,
} from "@/src/components/ui";

const PHASE_LABEL: Record<string, string> = {
  unknown: "Unspecified",
  schematic: "Schematic",
  design_development: "Design development",
  construction_documents: "Construction docs",
  permit: "Permit",
  bidding: "Bidding",
  construction_administration: "CA",
};

// Cycle through 5 card-stripe colors so the grid feels lively but stable.
const STRIPE_CYCLE: Array<"blue" | "teal" | "purple" | "red" | "black"> = [
  "blue",
  "teal",
  "purple",
  "red",
  "black",
];

type LayoutMode = "grid" | "list";

export default function ProjectsPage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [subsByProject, setSubsByProject] = useState<
    Record<string, Submission[]>
  >({});
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<LayoutMode>("grid");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await api.projects();
        if (cancelled) return;
        setProjects(list);
        const entries = await Promise.all(
          list.map(async (p) => [p.id, await api.submissions(p.id)] as const),
        );
        if (cancelled) return;
        setSubsByProject(Object.fromEntries(entries));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return projects;
    return projects.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        (p.project_number ?? "").toLowerCase().includes(q) ||
        (p.address ?? "").toLowerCase().includes(q),
    );
  }, [projects, query]);

  return (
    <PageShell
      title="Projects"
      crumbs={[{ href: "/", label: "Home" }, { label: "Projects" }]}
      actions={
        <ButtonLink href="/projects/new" size="sm">
          <FolderKanban size={14} /> New project
        </ButtonLink>
      }
    >
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <div className="relative min-w-[260px] max-w-md flex-1">
          <Search
            size={14}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted"
          />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search by name, number, or address…"
            className="w-full rounded border border-line bg-surface py-2 pl-9 pr-3 text-[14px] outline-none placeholder:text-muted"
          />
        </div>
        <div className="ml-auto flex items-center gap-3">
          <Segmented<LayoutMode>
            options={[
              { key: "grid", label: "Grid" },
              { key: "list", label: "List" },
            ]}
            value={mode}
            onChange={setMode}
            size="sm"
          />
          <div className="text-[12px] text-subtle">
            {filtered.length} of {projects.length}
          </div>
        </div>
      </div>

      {loading ? (
        <LoadingRow />
      ) : projects.length === 0 ? (
        <EmptyState
          icon={<Building2 size={24} />}
          title="No projects yet"
          body="A project groups all submissions and PAR inputs for one physical building or renovation. Start by creating one."
          action={
            <ButtonLink href="/projects/new" size="sm">
              <FolderKanban size={14} /> Create project
            </ButtonLink>
          }
        />
      ) : mode === "grid" ? (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {filtered.map((p, i) => (
            <ProjectCard
              key={p.id}
              project={p}
              submissions={subsByProject[p.id] ?? []}
              stripe={STRIPE_CYCLE[i % STRIPE_CYCLE.length]}
            />
          ))}
        </div>
      ) : (
        <Panel>
          <ul className="divide-y divide-hairline">
            {filtered.map((p) => {
              const subs = subsByProject[p.id] ?? [];
              return (
                <li
                  key={p.id}
                  className="flex flex-wrap items-center gap-3 px-5 py-4"
                >
                  <Building2 size={18} className="shrink-0 text-accent-blue" />
                  <div className="min-w-0 flex-1">
                    <Link
                      href={`/projects/${p.id}`}
                      className="text-[15px] font-semibold text-ink hover:text-secondary"
                    >
                      {p.name}
                    </Link>
                    <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-subtle">
                      <span>
                        {PHASE_LABEL[p.phase] ?? p.phase}
                      </span>
                      {p.project_number ? (
                        <>
                          <span>·</span>
                          <span>No. {p.project_number}</span>
                        </>
                      ) : null}
                      <span>·</span>
                      <span>
                        {subs.length} submission
                        {subs.length === 1 ? "" : "s"}
                      </span>
                    </div>
                  </div>
                  <Link
                    href={`/projects/${p.id}`}
                    className="focus-ring inline-flex items-center gap-1 rounded border border-line px-2.5 py-1 text-[12px] font-medium text-ink hover:border-brand hover:text-brand"
                  >
                    Open <ArrowRight size={12} />
                  </Link>
                </li>
              );
            })}
          </ul>
        </Panel>
      )}
    </PageShell>
  );
}

function ProjectCard({
  project,
  submissions,
  stripe,
}: {
  project: Project;
  submissions: Submission[];
  stripe: "blue" | "teal" | "purple" | "red" | "black";
}) {
  const latest = submissions[0];
  const stripeTextClass =
    stripe === "blue"
      ? "text-accent-blue"
      : stripe === "teal"
        ? "text-accent-teal"
        : stripe === "red"
          ? "text-accent-red"
          : stripe === "purple"
            ? "text-secondary"
            : "text-ink";
  return (
    <Panel stripe={stripe} className="flex flex-col gap-3 p-5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <Building2 size={16} className={`shrink-0 ${stripeTextClass}`} />
            <span className="rounded border border-line bg-panel px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-subtle">
              {PHASE_LABEL[project.phase] ?? project.phase}
            </span>
          </div>
          <Link
            href={`/projects/${project.id}`}
            className="mt-1.5 block truncate text-[16px] font-semibold text-ink hover:text-secondary"
          >
            {project.name}
          </Link>
          {project.description ? (
            <p className="mt-1 line-clamp-2 text-[12px] leading-5 text-subtle">
              {project.description}
            </p>
          ) : null}
        </div>
      </div>

      <dl className="grid grid-cols-2 gap-2 text-[11px]">
        <div>
          <dt className="text-muted">Project no.</dt>
          <dd className="font-mono text-ink">
            {project.project_number ?? "—"}
          </dd>
        </div>
        <div>
          <dt className="text-muted">Owner</dt>
          <dd className="truncate text-ink">{project.owner_name ?? "—"}</dd>
        </div>
        <div className="col-span-2">
          <dt className="text-muted">Address</dt>
          <dd className="truncate text-ink">{project.address ?? "—"}</dd>
        </div>
      </dl>

      <div className="mt-auto border-t border-hairline pt-3">
        {submissions.length === 0 ? (
          <div className="text-[11px] text-muted">No submissions yet.</div>
        ) : (
          <div className="flex items-center justify-between gap-2 text-[12px]">
            <div className="min-w-0">
              <div className="text-[11px] text-muted">Latest submission</div>
              <Link
                href={`/submissions/${latest.id}`}
                className="block truncate font-mono text-ink hover:text-secondary"
              >
                {latest.label}
              </Link>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <StatusPill value={latest.status} />
              <Link
                href={`/submissions/${latest.id}/par`}
                className="focus-ring rounded border border-line bg-surface px-1.5 py-1 text-subtle hover:border-brand hover:text-brand"
                title="Open PAR"
              >
                <ClipboardList size={12} />
              </Link>
              <Link
                href={`/submissions/${latest.id}/review`}
                className="focus-ring inline-flex items-center gap-1 rounded bg-brand px-2 py-1 text-[11px] font-semibold text-white hover:bg-brand-700"
                title="Open reviewer"
              >
                <FileSearch size={11} /> Review
              </Link>
            </div>
          </div>
        )}
      </div>
    </Panel>
  );
}
