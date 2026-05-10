"use client";

import { useEffect, useMemo, useState } from "react";
import { useParams } from "next/navigation";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Clock,
  FileSpreadsheet,
  Loader2,
  Mail,
  MoreHorizontal,
  Pencil,
  Plus,
  Printer,
  Save,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { api } from "@/src/lib/api";
import type {
  Finding,
  Rfi,
  RfiStatus,
  Submission,
} from "@/src/lib/types";
import { PageShell, Tabs } from "@/src/components/ui";
import { SubmissionTabs } from "@/src/components/SubmissionTabs";
import { AgentThinkingDots } from "@/src/components/AgentActivity";

/**
 * RFI tab — table-first list, status-segmented tabs, side drawer for
 * the focused RFI's full question + lifecycle controls.
 *
 * Layout:
 *   - Header (title + tagline + Generate / Export buttons)
 *   - Status tabs with counts (All · Draft · Issued · Responded · Closed)
 *   - Toolbar (search + discipline filter)
 *   - Bulk action bar (slides in when rows are selected)
 *   - Compact table (~48px / row)
 *   - Side drawer (opens on row click — read + edit + lifecycle)
 *
 * The card-per-RFI layout we shipped first works fine for 1–3 RFIs
 * but doesn't scale; with 13+ rows the reviewer needs to scan them
 * in one viewport, sort by status / discipline, and bulk-action the
 * batch. This is what real RFI trackers (Procore, Autodesk Build,
 * Newforma) do, and it matches the platform's existing Register
 * pattern.
 */

const STATUS_TABS: { key: RfiStatus | "all"; label: string }[] = [
  { key: "all", label: "All" },
  { key: "draft", label: "Drafts" },
  { key: "issued", label: "Issued" },
  { key: "responded", label: "Responded" },
  { key: "closed", label: "Closed" },
  { key: "withdrawn", label: "Withdrawn" },
];

export default function RfisPage() {
  const params = useParams<{ id: string }>();
  const submissionId = params.id;

  const [submission, setSubmission] = useState<Submission | null>(null);
  const [rfis, setRfis] = useState<Rfi[]>([]);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // List UI state
  const [activeTab, setActiveTab] = useState<RfiStatus | "all">("draft");
  const [search, setSearch] = useState("");
  const [discipline, setDiscipline] = useState<string>("all");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [drawerId, setDrawerId] = useState<string | null>(null);
  const [generateOpen, setGenerateOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  async function refresh() {
    if (!submissionId) return;
    setLoading(true);
    try {
      const [sub, rfiList, findingList] = await Promise.all([
        api.submission(submissionId),
        api.listSubmissionRfis(submissionId),
        api.submissionFindings(submissionId),
      ]);
      setSubmission(sub);
      setRfis(rfiList);
      setFindings(findingList);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load RFIs");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [submissionId]);

  // Default the active tab to whatever bucket has rows. If the user
  // lands with 0 drafts and 13 issued, jumping straight to Issued is
  // less confusing than showing an empty Drafts pane.
  useEffect(() => {
    if (loading || rfis.length === 0) return;
    const counts = countByStatus(rfis);
    if (counts.draft === 0) {
      const fallback = (
        ["issued", "responded", "closed", "withdrawn", "all"] as const
      ).find((k) => (k === "all" ? rfis.length > 0 : counts[k] > 0));
      if (fallback) setActiveTab(fallback);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading]);

  // Counts per tab — drives the small badges next to each label.
  const counts = useMemo(() => countByStatus(rfis), [rfis]);

  // Findings eligible to promote — Documentation Gap mode + not yet
  // promoted on this project.
  const promotedIssueIds = useMemo(
    () => new Set(rfis.map((r) => r.issue_id).filter(Boolean) as string[]),
    [rfis],
  );
  const promotable = useMemo(
    () =>
      findings.filter(
        (f) =>
          f.verification_mode !== "verification" &&
          !promotedIssueIds.has(f.id),
      ),
    [findings, promotedIssueIds],
  );

  // Discipline filter options derived from actual data so we don't
  // show "structural" if there isn't a structural RFI in the list.
  const availableDisciplines = useMemo(() => {
    const set = new Set<string>();
    rfis.forEach((r) => set.add(r.discipline));
    return Array.from(set).sort();
  }, [rfis]);

  // Final filtered + sorted view that drives the table.
  const visible = useMemo(() => {
    const q = search.trim().toLowerCase();
    return rfis
      .filter((r) => activeTab === "all" || r.status === activeTab)
      .filter((r) => discipline === "all" || r.discipline === discipline)
      .filter((r) => {
        if (!q) return true;
        return (
          r.subject.toLowerCase().includes(q) ||
          r.question.toLowerCase().includes(q) ||
          r.display_number.toLowerCase().includes(q) ||
          (r.clause_reference || "").toLowerCase().includes(q) ||
          (r.drawing_reference || "").toLowerCase().includes(q)
        );
      })
      .sort((a, b) => a.rfi_number - b.rfi_number);
  }, [rfis, activeTab, discipline, search]);

  // Drop selections that fall outside the current filter so the bulk
  // action bar count never lies about what's actually visible.
  useEffect(() => {
    const visibleIds = new Set(visible.map((r) => r.id));
    setSelected((prev) => {
      const next = new Set<string>();
      prev.forEach((id) => {
        if (visibleIds.has(id)) next.add(id);
      });
      return next.size === prev.size ? prev : next;
    });
  }, [visible]);

  const drawerRfi = useMemo(
    () => rfis.find((r) => r.id === drawerId) ?? null,
    [rfis, drawerId],
  );

  // Esc closes the drawer.
  useEffect(() => {
    if (!drawerId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDrawerId(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawerId]);

  // ───────────────────── Mutations ─────────────────────

  async function patchRfi(rfi: Rfi, payload: Parameters<typeof api.updateRfi>[1]) {
    setBusy(true);
    try {
      const updated = await api.updateRfi(rfi.id, payload);
      setRfis((prev) => prev.map((r) => (r.id === rfi.id ? updated : r)));
      return updated;
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to update RFI");
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function deleteOne(rfi: Rfi) {
    if (
      !window.confirm(
        `Delete ${rfi.display_number}? Only allowed for drafts and withdrawn RFIs.`,
      )
    )
      return;
    setBusy(true);
    try {
      await api.deleteRfi(rfi.id);
      setRfis((prev) => prev.filter((r) => r.id !== rfi.id));
      setSelected((prev) => {
        const next = new Set(prev);
        next.delete(rfi.id);
        return next;
      });
      if (drawerId === rfi.id) setDrawerId(null);
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to delete RFI");
    } finally {
      setBusy(false);
    }
  }

  async function bulkSetStatus(status: RfiStatus) {
    const targets = rfis.filter((r) => selected.has(r.id));
    if (targets.length === 0) return;
    if (
      !window.confirm(
        `Mark ${targets.length} RFI${targets.length === 1 ? "" : "s"} as ${status}?`,
      )
    )
      return;
    setBusy(true);
    try {
      // Sequential — keeps the per-RFI lifecycle validation clean and
      // avoids racing the same project's rfi_number sequence.
      for (const r of targets) {
        try {
          const updated = await api.updateRfi(r.id, { status });
          setRfis((prev) => prev.map((x) => (x.id === r.id ? updated : x)));
        } catch {
          // Lifecycle transitions can legitimately reject — e.g. you
          // can't take a withdrawn RFI to "issued". Skip and continue.
        }
      }
      setSelected(new Set());
    } finally {
      setBusy(false);
    }
  }

  async function bulkDelete() {
    const targets = rfis.filter(
      (r) =>
        selected.has(r.id) &&
        (r.status === "draft" || r.status === "withdrawn"),
    );
    const blocked = selected.size - targets.length;
    if (targets.length === 0) {
      alert("Only draft / withdrawn RFIs can be deleted.");
      return;
    }
    const msg = blocked
      ? `Delete ${targets.length} RFI${targets.length === 1 ? "" : "s"}? (${blocked} issued/closed RFI${blocked === 1 ? "" : "s"} will be left as-is.)`
      : `Delete ${targets.length} RFI${targets.length === 1 ? "" : "s"}? This can't be undone.`;
    if (!window.confirm(msg)) return;
    setBusy(true);
    try {
      for (const r of targets) {
        try {
          await api.deleteRfi(r.id);
          setRfis((prev) => prev.filter((x) => x.id !== r.id));
        } catch {
          // ignore — keep going
        }
      }
      setSelected(new Set());
    } finally {
      setBusy(false);
    }
  }

  // ───────────────────── Render ─────────────────────

  if (!submissionId) return null;

  return (
    <PageShell
      title={submission?.label ?? "Submission"}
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
        { label: submission?.label ?? "Submission" },
        { label: "RFIs" },
      ]}
    >
      <SubmissionTabs submissionId={submissionId} className="mb-5" />

      <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[20px] font-semibold tracking-tight text-ink">
            Requests for Information
          </h1>
          <p className="mt-1 text-[13px] text-subtle">
            Promote accepted Documentation Gap findings into numbered, formal
            RFIs your design team can answer.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <a
            href={api.submissionRfisCsvUrl(submissionId)}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-3 py-2 text-[13px] font-semibold text-ink hover:border-secondary hover:text-secondary"
            title="Export this submission's RFIs as CSV"
          >
            <FileSpreadsheet size={14} /> Export CSV
          </a>
          <button
            type="button"
            onClick={() => setGenerateOpen(true)}
            disabled={promotable.length === 0}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white shadow-soft hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
            title={
              promotable.length === 0
                ? "No new findings to promote"
                : "Promote findings to RFIs"
            }
          >
            <Plus size={14} /> Generate RFIs
          </button>
        </div>
      </div>

      {/* Status tabs with counts */}
      <div className="mb-3">
        <Tabs
          tabs={STATUS_TABS.map((t) => ({
            key: t.key,
            label: t.label,
            count: t.key === "all" ? rfis.length : counts[t.key as RfiStatus],
          }))}
          active={activeTab}
          onChange={(k) => {
            setActiveTab(k);
            setSelected(new Set());
          }}
        />
      </div>

      {/* Toolbar — search + discipline filter */}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="relative w-full sm:w-72">
          <Search
            size={13}
            className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted"
          />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search RFIs…"
            className="focus-ring w-full rounded-md border border-line bg-surface pl-8 pr-3 py-1.5 text-[13px] text-ink placeholder:text-muted"
          />
        </div>
        {availableDisciplines.length > 1 ? (
          <select
            value={discipline}
            onChange={(e) => setDiscipline(e.target.value)}
            className="focus-ring rounded-md border border-line bg-surface px-3 py-1.5 text-[13px] text-ink"
          >
            <option value="all">All disciplines</option>
            {availableDisciplines.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        ) : null}
        <span className="ml-auto text-[12px] text-subtle">
          {visible.length} {visible.length === 1 ? "RFI" : "RFIs"}
        </span>
      </div>

      {/* Bulk action bar — only renders when something is selected */}
      {selected.size > 0 ? (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-md border border-secondary/40 bg-secondary-soft/60 px-3 py-2 animate-fade-in-up">
          <span className="text-[12.5px] font-semibold text-secondary">
            {selected.size} selected
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            <BulkButton
              icon={<Mail size={12} />}
              label="Mark issued"
              onClick={() => bulkSetStatus("issued")}
              disabled={busy}
            />
            <BulkButton
              icon={<CheckCircle2 size={12} />}
              label="Close"
              onClick={() => bulkSetStatus("closed")}
              disabled={busy}
            />
            <BulkButton
              icon={<X size={12} />}
              label="Withdraw"
              onClick={() => bulkSetStatus("withdrawn")}
              disabled={busy}
            />
            <BulkButton
              icon={<Trash2 size={12} />}
              label="Delete"
              onClick={bulkDelete}
              disabled={busy}
              danger
            />
            <button
              type="button"
              onClick={() => setSelected(new Set())}
              className="focus-ring rounded px-2 py-1 text-[11.5px] font-semibold text-secondary hover:bg-surface/60"
            >
              Clear
            </button>
          </div>
        </div>
      ) : null}

      {error ? (
        <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      {/* Table */}
      {loading ? (
        <div className="rounded-md border border-hairline bg-surface p-8 text-center text-[13px] text-subtle">
          <Loader2 size={16} className="mx-auto animate-spin" />
          <p className="mt-2">Loading RFIs…</p>
        </div>
      ) : rfis.length === 0 ? (
        <RfiEmptyState
          promotableCount={promotable.length}
          onGenerate={() => setGenerateOpen(true)}
        />
      ) : visible.length === 0 ? (
        <div className="rounded-md border border-dashed border-line bg-surface p-8 text-center text-[13px] text-subtle">
          No RFIs match the current filters.
        </div>
      ) : (
        <RfiTable
          rfis={visible}
          selected={selected}
          onToggleAll={() => {
            if (selected.size === visible.length) {
              setSelected(new Set());
            } else {
              setSelected(new Set(visible.map((r) => r.id)));
            }
          }}
          onToggle={(id) =>
            setSelected((prev) => {
              const next = new Set(prev);
              if (next.has(id)) next.delete(id);
              else next.add(id);
              return next;
            })
          }
          onOpen={(id) => setDrawerId(id)}
          activeId={drawerId}
        />
      )}

      {/* Side drawer */}
      {drawerRfi ? (
        <RfiDrawer
          rfi={drawerRfi}
          busy={busy}
          onClose={() => setDrawerId(null)}
          onPatch={(p) => patchRfi(drawerRfi, p)}
          onDelete={() => deleteOne(drawerRfi)}
        />
      ) : null}

      {generateOpen ? (
        <GenerateModal
          findings={promotable}
          submissionId={submissionId}
          onClose={() => setGenerateOpen(false)}
          onCompleted={async () => {
            setGenerateOpen(false);
            await refresh();
          }}
        />
      ) : null}
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Table
// ---------------------------------------------------------------------------

function RfiTable({
  rfis,
  selected,
  onToggle,
  onToggleAll,
  onOpen,
  activeId,
}: {
  rfis: Rfi[];
  selected: Set<string>;
  onToggle: (id: string) => void;
  onToggleAll: () => void;
  onOpen: (id: string) => void;
  activeId: string | null;
}) {
  const allChecked = selected.size > 0 && selected.size === rfis.length;
  const someChecked = selected.size > 0 && selected.size < rfis.length;
  return (
    <div className="overflow-hidden rounded-lg border border-line bg-surface">
      <table className="w-full border-collapse text-[13px]">
        <thead>
          <tr className="border-b border-line bg-panel/60 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-subtle">
            <th className="w-10 px-3 py-2.5 text-left">
              <input
                type="checkbox"
                aria-label="Select all visible RFIs"
                checked={allChecked}
                ref={(el) => {
                  if (el) el.indeterminate = someChecked;
                }}
                onChange={onToggleAll}
                className="h-3.5 w-3.5 accent-secondary"
              />
            </th>
            <th className="w-24 px-2 py-2.5 text-left">RFI</th>
            <th className="px-3 py-2.5 text-left">Subject</th>
            <th className="hidden w-32 px-3 py-2.5 text-left lg:table-cell">
              Discipline
            </th>
            <th className="w-24 px-3 py-2.5 text-left">Status</th>
            <th className="hidden w-28 px-3 py-2.5 text-left xl:table-cell">
              Reference
            </th>
            <th className="w-20 px-3 py-2.5 text-left">Age</th>
          </tr>
        </thead>
        <tbody>
          {rfis.map((r) => (
            <tr
              key={r.id}
              onClick={() => onOpen(r.id)}
              className={`group cursor-pointer border-b border-hairline last:border-b-0 transition-colors ${
                activeId === r.id ? "bg-secondary-soft/40" : "hover:bg-panel/50"
              }`}
            >
              <td
                className="px-3 py-2.5"
                onClick={(e) => e.stopPropagation()}
              >
                <input
                  type="checkbox"
                  aria-label={`Select ${r.display_number}`}
                  checked={selected.has(r.id)}
                  onChange={() => onToggle(r.id)}
                  className="h-3.5 w-3.5 accent-secondary"
                />
              </td>
              <td className="px-2 py-2.5">
                <span className="rounded bg-secondary-soft px-1.5 py-0.5 font-mono text-[10.5px] font-semibold tabular-nums text-secondary">
                  {r.display_number}
                </span>
              </td>
              <td className="min-w-0 px-3 py-2.5">
                <div className="truncate text-[13px] font-medium text-ink">
                  {r.subject}
                </div>
                <div className="truncate text-[11.5px] text-subtle lg:hidden">
                  {r.discipline}
                </div>
              </td>
              <td className="hidden truncate px-3 py-2.5 text-[12px] text-subtle lg:table-cell">
                {r.discipline}
              </td>
              <td className="px-3 py-2.5">
                <span
                  className={`inline-block rounded-full px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] ${rfiStatusTone(r.status)}`}
                >
                  {r.status}
                </span>
              </td>
              <td className="hidden truncate px-3 py-2.5 text-[11.5px] text-muted xl:table-cell">
                {r.clause_reference || r.drawing_reference || "—"}
              </td>
              <td className="px-3 py-2.5 text-[11.5px] text-muted">
                {relativeDate(r.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Side drawer — full RFI detail + edit + lifecycle
// ---------------------------------------------------------------------------

function RfiDrawer({
  rfi,
  busy,
  onClose,
  onPatch,
  onDelete,
}: {
  rfi: Rfi;
  busy: boolean;
  onClose: () => void;
  onPatch: (
    payload: Parameters<typeof api.updateRfi>[1],
  ) => Promise<Rfi | null>;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [responding, setResponding] = useState(false);
  const [draftSubject, setDraftSubject] = useState(rfi.subject);
  const [draftQuestion, setDraftQuestion] = useState(rfi.question);
  const [draftSuggested, setDraftSuggested] = useState(
    rfi.suggested_response ?? "",
  );
  const [draftResponse, setDraftResponse] = useState(rfi.response_text ?? "");

  // Re-sync drafts when the parent hands us a freshly persisted rfi
  // (after a successful save).
  useEffect(() => {
    setDraftSubject(rfi.subject);
    setDraftQuestion(rfi.question);
    setDraftSuggested(rfi.suggested_response ?? "");
    setDraftResponse(rfi.response_text ?? "");
  }, [rfi.id, rfi.subject, rfi.question, rfi.suggested_response, rfi.response_text]);

  // Reset transient edit state when switching between RFIs.
  useEffect(() => {
    setEditing(false);
    setResponding(false);
  }, [rfi.id]);

  const isDraft = rfi.status === "draft";
  const isIssued = rfi.status === "issued";
  const isResponded = rfi.status === "responded";
  const isClosed = rfi.status === "closed";
  const isWithdrawn = rfi.status === "withdrawn";

  return (
    <>
      {/* Backdrop — click outside the drawer to dismiss. Not a modal
          because the user might want to scroll the table behind it,
          but we still dim slightly so the drawer reads as foreground. */}
      <button
        type="button"
        aria-label="Close drawer"
        onClick={onClose}
        className="fixed inset-0 z-40 bg-ink/20 animate-fade-in"
      />
      <aside
        role="dialog"
        aria-modal="false"
        className="fixed inset-y-0 right-0 z-50 flex w-full max-w-[560px] flex-col border-l border-line bg-surface shadow-raised animate-slide-in-right"
      >
        {/* Header — number, status, close */}
        <header className="flex items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="rounded bg-secondary-soft px-1.5 py-0.5 font-mono text-[11px] font-semibold tabular-nums text-secondary">
                {rfi.display_number}
              </span>
              <span
                className={`rounded-full px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] ${rfiStatusTone(rfi.status)}`}
              >
                {rfi.status}
              </span>
              <span className="text-[11px] text-muted">{rfi.discipline}</span>
            </div>
            {!editing ? (
              <h2 className="mt-2 text-[16px] font-semibold leading-tight text-ink">
                {rfi.subject}
              </h2>
            ) : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="focus-ring shrink-0 rounded-md p-1.5 text-muted hover:bg-panel hover:text-ink"
            aria-label="Close"
          >
            <X size={16} />
          </button>
        </header>

        {/* Body — scrolls independently */}
        <div className="thin-scroll flex-1 overflow-y-auto px-5 py-4">
          {editing ? (
            <div className="space-y-3">
              <DrawerField label="Subject">
                <input
                  value={draftSubject}
                  onChange={(e) => setDraftSubject(e.target.value)}
                  className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
                />
              </DrawerField>
              <DrawerField label="Question">
                <textarea
                  value={draftQuestion}
                  onChange={(e) => setDraftQuestion(e.target.value)}
                  rows={6}
                  className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] leading-6 text-ink"
                />
              </DrawerField>
              <DrawerField label="Suggested response">
                <textarea
                  value={draftSuggested}
                  onChange={(e) => setDraftSuggested(e.target.value)}
                  rows={3}
                  className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] leading-6 text-ink"
                />
              </DrawerField>
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setEditing(false)}
                  className="focus-ring rounded-md border border-line bg-surface px-3 py-1.5 text-[13px] font-semibold text-ink hover:bg-panel"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={async () => {
                    const ok = await onPatch({
                      subject: draftSubject.trim(),
                      question: draftQuestion.trim(),
                      suggested_response: draftSuggested.trim() || null,
                    });
                    if (ok) setEditing(false);
                  }}
                  disabled={busy || !draftSubject.trim() || !draftQuestion.trim()}
                  className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {busy ? (
                    <Loader2 size={12} className="animate-spin" />
                  ) : (
                    <Save size={12} />
                  )}
                  Save
                </button>
              </div>
            </div>
          ) : (
            <div className="space-y-5">
              {/* Reference strip */}
              {(rfi.clause_reference || rfi.drawing_reference) ? (
                <div className="grid gap-2 rounded-md border border-hairline bg-panel/30 p-3 text-[12px]">
                  {rfi.clause_reference ? (
                    <div className="flex items-baseline gap-2">
                      <span className="w-24 shrink-0 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
                        Clause
                      </span>
                      <span className="text-ink">{rfi.clause_reference}</span>
                    </div>
                  ) : null}
                  {rfi.drawing_reference ? (
                    <div className="flex items-baseline gap-2">
                      <span className="w-24 shrink-0 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
                        Drawing
                      </span>
                      <span className="text-ink">{rfi.drawing_reference}</span>
                    </div>
                  ) : null}
                </div>
              ) : null}

              {/* Question */}
              <div>
                <div className="text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
                  Question
                </div>
                <p className="mt-1 whitespace-pre-line text-[13.5px] leading-6 text-ink">
                  {rfi.question}
                </p>
              </div>

              {/* Suggested response — visually distinct from the
                  question. Italicised + indented + left-rule so it
                  reads as "what the design team could write back",
                  not as another section. */}
              {rfi.suggested_response ? (
                <div>
                  <div className="text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
                    Suggested response
                  </div>
                  <p className="mt-1 border-l-2 border-secondary/40 pl-3 italic text-[13px] leading-6 text-subtle">
                    {rfi.suggested_response}
                  </p>
                </div>
              ) : null}

              {/* Response capture / display */}
              {(isIssued || isResponded || isClosed) && responding ? (
                <div>
                  <div className="text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
                    Design team response
                  </div>
                  <textarea
                    value={draftResponse}
                    onChange={(e) => setDraftResponse(e.target.value)}
                    rows={5}
                    placeholder="Paste the design team's reply here. Saving moves the RFI to 'responded'."
                    className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] leading-6 text-ink"
                  />
                  <div className="mt-2 flex items-center justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => {
                        setResponding(false);
                        setDraftResponse(rfi.response_text ?? "");
                      }}
                      className="focus-ring rounded-md border border-line bg-surface px-3 py-1 text-[12.5px] font-semibold text-ink hover:bg-panel"
                    >
                      Cancel
                    </button>
                    {rfi.suggested_response && !rfi.response_text ? (
                      <button
                        type="button"
                        onClick={() => setDraftResponse(rfi.suggested_response ?? "")}
                        className="focus-ring rounded-md border border-line bg-surface px-3 py-1 text-[12.5px] font-semibold text-ink hover:bg-panel"
                        title="Use the suggested response as the design team's answer"
                      >
                        Use suggested
                      </button>
                    ) : null}
                    <button
                      type="button"
                      onClick={async () => {
                        const ok = await onPatch({
                          response_text: draftResponse.trim() || null,
                        });
                        if (ok) setResponding(false);
                      }}
                      disabled={busy || !draftResponse.trim()}
                      className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1 text-[12.5px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {busy ? (
                        <Loader2 size={12} className="animate-spin" />
                      ) : (
                        <Save size={12} />
                      )}
                      Save response
                    </button>
                  </div>
                </div>
              ) : rfi.response_text ? (
                <div>
                  <div className="text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
                    Design team response
                  </div>
                  <p className="mt-1 whitespace-pre-line rounded-md border border-good/30 bg-good-soft/40 px-3 py-2 text-[13.5px] leading-6 text-ink">
                    {rfi.response_text}
                  </p>
                </div>
              ) : null}

              {/* Lifecycle timestamps */}
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-hairline pt-3 text-[11px] text-muted">
                <span className="inline-flex items-center gap-1">
                  <Clock size={11} /> Drafted {formatDate(rfi.created_at)}
                </span>
                {rfi.issued_at ? (
                  <span>· Issued {formatDate(rfi.issued_at)}</span>
                ) : null}
                {rfi.responded_at ? (
                  <span>· Responded {formatDate(rfi.responded_at)}</span>
                ) : null}
                {rfi.closed_at ? (
                  <span>· Closed {formatDate(rfi.closed_at)}</span>
                ) : null}
              </div>
            </div>
          )}
        </div>

        {/* Footer — lifecycle action row. Sticky at bottom so the
            primary action is always reachable without scrolling
            through long question/response bodies. */}
        {!editing ? (
          <footer className="flex flex-wrap items-center gap-1.5 border-t border-line bg-panel/30 px-5 py-3">
            {isDraft ? (
              <>
                <DrawerAction
                  icon={<Pencil size={12} />}
                  label="Edit"
                  onClick={() => setEditing(true)}
                  disabled={busy}
                />
                <DrawerAction
                  icon={<Mail size={12} />}
                  label="Mark issued"
                  primary
                  onClick={() => onPatch({ status: "issued" })}
                  disabled={busy}
                />
                <DrawerAction
                  icon={<X size={12} />}
                  label="Withdraw"
                  onClick={() => onPatch({ status: "withdrawn" })}
                  disabled={busy}
                />
              </>
            ) : null}
            {isIssued ? (
              <>
                <DrawerAction
                  icon={<Mail size={12} />}
                  label="Capture response"
                  primary
                  onClick={() => setResponding(true)}
                  disabled={busy}
                />
                <DrawerAction
                  icon={<CheckCircle2 size={12} />}
                  label="Close"
                  onClick={() => onPatch({ status: "closed" })}
                  disabled={busy}
                />
              </>
            ) : null}
            {isResponded ? (
              <>
                <DrawerAction
                  icon={<Pencil size={12} />}
                  label="Edit response"
                  onClick={() => setResponding(true)}
                  disabled={busy}
                />
                <DrawerAction
                  icon={<CheckCircle2 size={12} />}
                  label="Close"
                  primary
                  onClick={() => onPatch({ status: "closed" })}
                  disabled={busy}
                />
              </>
            ) : null}
            {(isClosed || isWithdrawn) ? (
              <DrawerAction
                icon={<Mail size={12} />}
                label="Reopen"
                onClick={() => onPatch({ status: "issued" })}
                disabled={busy}
              />
            ) : null}
            <DrawerAction
              icon={<Printer size={12} />}
              label="Print"
              onClick={() => window.print()}
              disabled={busy}
            />
            {(isDraft || isWithdrawn) ? (
              <button
                type="button"
                onClick={onDelete}
                disabled={busy}
                className="focus-ring ml-auto inline-flex items-center gap-1 rounded px-2 py-1 text-[11.5px] font-semibold text-risk hover:bg-risk-soft/50 disabled:opacity-50"
              >
                <Trash2 size={11} /> Delete
              </button>
            ) : null}
          </footer>
        ) : null}
      </aside>
    </>
  );
}

function DrawerAction({
  icon,
  label,
  primary,
  onClick,
  disabled,
}: {
  icon: React.ReactNode;
  label: string;
  primary?: boolean;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`focus-ring inline-flex items-center gap-1 rounded px-2 py-1 text-[11.5px] font-semibold disabled:opacity-50 ${
        primary
          ? "bg-secondary text-white hover:bg-secondary/90"
          : "border border-line bg-surface text-ink hover:border-secondary hover:text-secondary"
      }`}
    >
      {icon}
      {label}
    </button>
  );
}

function DrawerField({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <label className="block text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
        {label}
      </label>
      <div className="mt-1">{children}</div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Bulk action button
// ---------------------------------------------------------------------------

function BulkButton({
  icon,
  label,
  onClick,
  disabled,
  danger,
}: {
  icon: React.ReactNode;
  label: string;
  onClick: () => void;
  disabled?: boolean;
  danger?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`focus-ring inline-flex items-center gap-1 rounded px-2 py-1 text-[11.5px] font-semibold disabled:opacity-50 ${
        danger
          ? "border border-risk/30 bg-surface text-risk hover:bg-risk-soft/50"
          : "border border-line bg-surface text-ink hover:border-secondary hover:text-secondary"
      }`}
    >
      {icon}
      {label}
    </button>
  );
}

// ---------------------------------------------------------------------------
// Generate modal — unchanged from the previous implementation.
// ---------------------------------------------------------------------------

function GenerateModal({
  findings,
  submissionId,
  onClose,
  onCompleted,
}: {
  findings: Finding[];
  submissionId: string;
  onClose: () => void;
  onCompleted: () => void | Promise<void>;
}) {
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set(findings.map((f) => f.id)),
  );
  const [generating, setGenerating] = useState(false);
  const [result, setResult] = useState<
    { created: number; skipped: number; requested: number } | null
  >(null);

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  async function handleGenerate() {
    const ids = Array.from(selected);
    if (ids.length === 0) return;
    setGenerating(true);
    try {
      const res = await api.generateRfis(submissionId, ids);
      setResult({
        created: res.created,
        skipped: res.skipped,
        requested: res.requested,
      });
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to generate RFIs");
    } finally {
      setGenerating(false);
    }
  }

  const byDiscipline = useMemo(() => {
    const groups: Record<string, Finding[]> = {};
    for (const f of findings) {
      const key = f.discipline || "general";
      (groups[key] ??= []).push(f);
    }
    return groups;
  }, [findings]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 px-6 py-8 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget && !generating) onClose();
      }}
    >
      <div className="flex max-h-[80vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-raised">
        <header className="border-b border-line px-5 py-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-[16px] font-semibold text-ink">
                Generate RFIs from findings
              </h2>
              <p className="mt-1 text-[12.5px] text-subtle">
                Asif will rewrite each selected finding into a polite, formal
                RFI question with a suggested response field. Newly created
                RFIs land as drafts you can review before issuing to the
                design team.
              </p>
            </div>
            <button
              type="button"
              onClick={onClose}
              disabled={generating}
              className="focus-ring shrink-0 rounded-md p-1.5 text-muted hover:bg-panel disabled:opacity-50"
              aria-label="Close"
            >
              <X size={16} />
            </button>
          </div>
        </header>
        {result ? (
          <div className="flex flex-1 flex-col items-center justify-center p-8 text-center">
            <span className="grid h-12 w-12 place-items-center rounded-full bg-good-soft text-good">
              <CheckCircle2 size={20} />
            </span>
            <h3 className="mt-3 text-[16px] font-semibold text-ink">
              Generated {result.created} RFI{result.created === 1 ? "" : "s"}
            </h3>
            <p className="mt-1 max-w-md text-[13px] text-subtle">
              {result.skipped > 0
                ? `${result.skipped} finding${result.skipped === 1 ? " was" : "s were"} already promoted on this project and skipped.`
                : "All selected findings were promoted."}
            </p>
            <button
              type="button"
              onClick={() => onCompleted()}
              className="focus-ring mt-5 inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90"
            >
              View RFIs
            </button>
          </div>
        ) : findings.length === 0 ? (
          <div className="flex flex-1 flex-col items-center justify-center p-8 text-center">
            <p className="text-[14px] font-semibold text-ink">
              Nothing left to promote
            </p>
            <p className="mt-1 max-w-md text-[13px] text-subtle">
              Every Documentation Gap finding on this submission is already an
              RFI. Re-run the review or accept more findings to generate
              additional RFIs.
            </p>
          </div>
        ) : (
          <>
            <div className="thin-scroll flex-1 overflow-y-auto px-5 py-3">
              <div className="mb-2 flex items-center justify-between text-[11.5px] text-subtle">
                <span>
                  {selected.size} of {findings.length} selected
                </span>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      setSelected(new Set(findings.map((f) => f.id)))
                    }
                    className="focus-ring text-secondary hover:underline"
                  >
                    Select all
                  </button>
                  <span className="text-muted">·</span>
                  <button
                    type="button"
                    onClick={() => setSelected(new Set())}
                    className="focus-ring text-secondary hover:underline"
                  >
                    Clear
                  </button>
                </div>
              </div>
              {Object.entries(byDiscipline).map(([discipline, items]) => (
                <div key={discipline} className="mb-4">
                  <div className="mb-1.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted">
                    {discipline}
                  </div>
                  <div className="grid gap-1.5">
                    {items.map((f) => {
                      const checked = selected.has(f.id);
                      return (
                        <label
                          key={f.id}
                          className="flex cursor-pointer items-start gap-2 rounded-md border border-hairline bg-surface px-3 py-2 transition-colors hover:bg-panel/50"
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggle(f.id)}
                            className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-secondary"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="text-[13px] font-semibold leading-tight text-ink">
                              {f.title}
                            </div>
                            <div className="mt-0.5 line-clamp-2 text-[11.5px] text-subtle">
                              {f.recommendation || f.gap_analysis}
                            </div>
                          </div>
                        </label>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
            <footer className="flex items-center justify-end gap-2 border-t border-line bg-panel/30 px-5 py-3">
              {generating ? (
                <span className="mr-auto inline-flex items-center gap-1.5 text-[12px] text-secondary">
                  <Sparkles size={12} />
                  Asif is rewriting findings as RFIs
                  <AgentThinkingDots />
                </span>
              ) : null}
              <button
                type="button"
                onClick={onClose}
                disabled={generating}
                className="focus-ring rounded-md border border-line bg-surface px-3 py-1.5 text-[13px] font-semibold text-ink hover:bg-panel disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleGenerate}
                disabled={generating || selected.size === 0}
                className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {generating ? (
                  <Loader2 size={12} className="animate-spin" />
                ) : (
                  <Sparkles size={12} />
                )}
                Generate {selected.size > 0 ? `${selected.size} ` : ""}RFI
                {selected.size === 1 ? "" : "s"}
              </button>
            </footer>
          </>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Empty state
// ---------------------------------------------------------------------------

function RfiEmptyState({
  promotableCount,
  onGenerate,
}: {
  promotableCount: number;
  onGenerate: () => void;
}) {
  return (
    <div className="rounded-2xl border border-secondary/30 bg-gradient-to-br from-secondary-soft/40 via-surface to-surface p-8 text-center shadow-soft animate-fade-in-up">
      <div className="mx-auto mb-4 grid h-14 w-14 place-items-center rounded-2xl bg-secondary text-white shadow-raised">
        <Sparkles size={22} />
      </div>
      <h3 className="text-[18px] font-semibold tracking-tight text-ink">
        No RFIs yet
      </h3>
      <p className="mx-auto mt-2 max-w-xl text-[13.5px] leading-6 text-subtle">
        {promotableCount === 0
          ? "Once your review surfaces Documentation Gap findings, you'll be able to promote them to RFIs here."
          : `${promotableCount} Documentation Gap finding${
              promotableCount === 1 ? " is" : "s are"
            } ready to be promoted to formal RFIs.`}
      </p>
      {promotableCount > 0 ? (
        <button
          type="button"
          onClick={onGenerate}
          className="focus-ring mt-5 inline-flex items-center gap-2 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white shadow-soft transition-all hover:-translate-y-0.5 hover:bg-secondary/90 hover:shadow-raised"
        >
          <Plus size={14} /> Generate RFIs
        </button>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function countByStatus(rfis: Rfi[]): Record<RfiStatus, number> {
  const c: Record<RfiStatus, number> = {
    draft: 0,
    issued: 0,
    responded: 0,
    closed: 0,
    withdrawn: 0,
  };
  for (const r of rfis) c[r.status] += 1;
  return c;
}

function rfiStatusTone(status: RfiStatus): string {
  switch (status) {
    case "draft":
      return "bg-secondary-soft text-secondary";
    case "issued":
      return "bg-caution-soft text-caution";
    case "responded":
      return "bg-brand-soft text-brand";
    case "closed":
      return "bg-good-soft text-good";
    case "withdrawn":
      return "bg-panel text-subtle";
  }
}

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return iso;
  return new Date(ts).toLocaleDateString();
}

function relativeDate(iso: string | null | undefined): string {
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

// Suppress unused-import warnings for icons reserved for future
// affordances (sort indicators, expand toggle in a future master-
// detail mode).
const _Reserved = { ChevronDown, ChevronRight, ChevronUp, MoreHorizontal };
void _Reserved;
