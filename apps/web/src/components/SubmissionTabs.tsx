"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import {
  FileSearch,
  FileSpreadsheet,
  HelpCircle,
  LayoutDashboard,
  PackageOpen,
  Sparkles,
} from "lucide-react";

/**
 * Tab nav shared across the /submissions/[id]/... routes.
 *
 *   1. Overview — status at a glance
 *   2. Project setup — code applicability, project metadata, KB pack selection
 *      (the route segment is still ``/context`` for backwards compatibility,
 *      but the user-facing label is "Project setup" because "Context" was
 *      opaque jargon).
 *   3. Documents — uploaded drawings / reports
 *   4. Review — keyboard-first triage
 *   5. Register — sortable / filterable findings table + CSV export
 */

type Tab = {
  segment: string;
  label: string;
  icon: LucideIcon;
  disabled?: boolean;
  title?: string;
};

const TABS: Tab[] = [
  { segment: "", label: "Overview", icon: LayoutDashboard },
  { segment: "context", label: "Project setup", icon: Sparkles },
  { segment: "documents", label: "Documents", icon: PackageOpen },
  { segment: "review", label: "Review", icon: FileSearch },
  // Phase 4: real Register tab replacing the old "Export soon" stub.
  { segment: "register", label: "Register", icon: FileSpreadsheet },
  // RFI tab — the "what gets sent back to the design team" deliverable.
  // Reviewer promotes Documentation Gap findings to numbered, formal
  // RFIs that drop straight into Procore / the firm's RFI tracker.
  { segment: "rfis", label: "RFIs", icon: HelpCircle },
];

export function SubmissionTabs({
  submissionId,
  right,
  className,
}: {
  submissionId: string;
  /**
   * Optional content rendered on the right side of the tab row,
   * separated from the tabs by a flex spacer. Pages with their own
   * toolbar (e.g. the Review page's progress + severity + layout
   * presets) pass it here so the toolbar lives in the SAME row as
   * the tabs — no extra chrome added below.
   */
  right?: ReactNode;
  /** Override the default ``mb-5`` if the page wants a tighter layout. */
  className?: string;
}) {
  const pathname = usePathname() ?? "";
  const activeSegment =
    pathname
      .replace(`/submissions/${submissionId}`, "")
      .replace(/^\//, "")
      .split("/")[0] ?? "";

  return (
    <nav
      aria-label="Submission tabs"
      className={`flex flex-wrap items-center gap-x-1 gap-y-2 overflow-x-auto border-b border-line ${
        className ?? "mb-5"
      }`}
    >
      <div className="flex items-center gap-1">
        {TABS.map((tab) => {
          const isActive = tab.segment === activeSegment;
          const href = tab.segment
            ? `/submissions/${submissionId}/${tab.segment}`
            : `/submissions/${submissionId}`;

          if (tab.disabled) {
            return (
              <span
                key={tab.label}
                title={tab.title}
                className="inline-flex items-center gap-1.5 border-b-2 border-transparent px-3.5 py-2.5 text-[13px] font-medium text-muted"
              >
                <tab.icon size={14} />
                {tab.label}
                <span className="ml-1 rounded bg-panel px-1.5 py-0.5 text-[9px] uppercase tracking-wide text-subtle">
                  soon
                </span>
              </span>
            );
          }

          return (
            <Link
              key={tab.label}
              href={href}
              className={`focus-ring-inset inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2.5 text-[13px] font-medium transition-colors ${
                isActive
                  ? "border-ink text-ink"
                  : "border-transparent text-subtle hover:text-ink"
              }`}
            >
              <tab.icon size={14} />
              {tab.label}
            </Link>
          );
        })}
      </div>
      {right ? (
        <div className="ml-auto flex items-center gap-x-2 gap-y-1 pb-1.5">
          {right}
        </div>
      ) : null}
    </nav>
  );
}
