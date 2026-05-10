"use client";

import { useEffect, useState } from "react";
import {
  Edit2,
  MoreHorizontal,
  Trash2,
  type LucideIcon,
} from "lucide-react";

/**
 * Generic card used by the home (project cards) and project-detail
 * (session cards) screens. Same hover-to-reveal kebab menu pattern as
 * the KB folder cards so the platform feels consistent.
 *
 * - Click anywhere on the card body → ``onOpen`` (navigate into it).
 * - Hover the card → kebab fades in top-right.
 * - Click the kebab → small menu with Rename + Delete.
 * - Stripe accent on the left edge tinted by ``stripeTone`` to give
 *   the grid a touch of color without being noisy.
 */

export type EntityStripeTone = "brand" | "accent" | "good" | "caution" | "neutral";

const STRIPE_TONE: Record<EntityStripeTone, string> = {
  brand: "bg-brand",
  accent: "bg-accent-blue",
  good: "bg-good",
  caution: "bg-caution",
  neutral: "bg-line",
};

const ICON_TONE: Record<EntityStripeTone, string> = {
  brand: "bg-brand-soft text-brand",
  accent: "bg-accent-blue/10 text-accent-blue",
  good: "bg-good-soft text-good",
  caution: "bg-caution-soft text-caution",
  neutral: "bg-panel text-subtle",
};

export type EntityCardStat = {
  label: string;
  value: string | number;
};

export type EntityCardProps = {
  title: string;
  subtitle?: string | null;
  icon: LucideIcon;
  stripeTone?: EntityStripeTone;
  badges?: Array<{ label: string; tone?: "brand" | "good" | "caution" | "risk" | "neutral" }>;
  stats?: EntityCardStat[];
  meta?: string | null;
  onOpen: () => void;
  onEdit?: () => void;
  onDelete?: () => void;
};

export function EntityCard({
  title,
  subtitle,
  icon: Icon,
  stripeTone = "brand",
  badges,
  stats,
  meta,
  onOpen,
  onEdit,
  onDelete,
}: EntityCardProps) {
  const [menuOpen, setMenuOpen] = useState(false);

  // Close the menu on any click outside the card.
  useEffect(() => {
    if (!menuOpen) return;
    const onDocClick = () => setMenuOpen(false);
    document.addEventListener("click", onDocClick);
    return () => document.removeEventListener("click", onDocClick);
  }, [menuOpen]);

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
      className="group relative flex cursor-pointer flex-col gap-3 overflow-hidden rounded-xl border border-hairline bg-surface p-4 pl-5 shadow-soft transition-all duration-200 ease-soft-out hover:-translate-y-0.5 hover:border-secondary/40 hover:shadow-raised active:scale-[0.995] animate-fade-in-up"
    >
      {/* Left stripe accent — tints the card without competing with content. */}
      <span
        aria-hidden
        className={`absolute inset-y-0 left-0 w-1 ${STRIPE_TONE[stripeTone]}`}
      />

      <div className="flex items-start gap-3">
        <span
          className={`grid h-10 w-10 shrink-0 place-items-center rounded-md transition-colors ${ICON_TONE[stripeTone]}`}
        >
          <Icon size={18} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-[15px] font-semibold leading-tight text-ink group-hover:text-brand-ink">
            {title}
          </div>
          {subtitle ? (
            <div className="mt-0.5 truncate text-[12px] text-subtle">{subtitle}</div>
          ) : null}
        </div>

        {hasMenu ? (
          <div className="relative">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setMenuOpen((v) => !v);
              }}
              className="focus-ring grid h-7 w-7 place-items-center rounded-md text-subtle opacity-0 transition-opacity hover:bg-panel hover:text-ink group-hover:opacity-100 data-[open=true]:opacity-100"
              data-open={menuOpen}
              aria-label="More actions"
            >
              <MoreHorizontal size={14} />
            </button>
            {menuOpen ? (
              <div
                onClick={(e) => e.stopPropagation()}
                className="absolute right-0 top-8 z-20 w-40 overflow-hidden rounded-md border border-hairline bg-surface-raised shadow-raised"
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
                    <Edit2 size={12} /> Rename…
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

      {badges && badges.length > 0 ? (
        <div className="flex flex-wrap items-center gap-1.5">
          {badges.map((b, i) => (
            <span
              key={i}
              className={`rounded-full px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] ${
                b.tone === "good"
                  ? "bg-good-soft text-good"
                  : b.tone === "caution"
                    ? "bg-caution-soft text-caution"
                    : b.tone === "risk"
                      ? "bg-risk-soft text-risk"
                      : b.tone === "brand"
                        ? "bg-brand-soft text-brand"
                        : "bg-panel text-subtle"
              }`}
            >
              {b.label}
            </span>
          ))}
        </div>
      ) : null}

      {stats && stats.length > 0 ? (
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11.5px] text-subtle">
          {stats.map((s, i) => (
            <span key={i} className="inline-flex items-baseline gap-1">
              <span className="font-mono text-[13px] tabular-nums text-ink">
                {s.value}
              </span>
              <span>{s.label}</span>
            </span>
          ))}
        </div>
      ) : null}

      {meta ? (
        <div className="border-t border-hairline pt-2 text-[11px] text-muted">
          {meta}
        </div>
      ) : null}
    </div>
  );
}

/**
 * Plus-tile that lives in the same grid as EntityCards. Big, friendly,
 * always at the end of the list so the user sees an obvious next action
 * after their existing items.
 */
export function CreateCard({
  label,
  description,
  onClick,
}: {
  label: string;
  description?: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="focus-ring group flex min-h-[148px] flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed border-line bg-panel/30 p-5 text-center transition-all duration-200 ease-soft-out hover:-translate-y-0.5 hover:border-secondary/50 hover:bg-secondary-soft/30 active:scale-[0.99] animate-fade-in-up"
    >
      <span className="grid h-12 w-12 place-items-center rounded-full bg-secondary text-white shadow-soft transition-transform group-hover:scale-110">
        <span className="text-[22px] leading-none">+</span>
      </span>
      <div className="text-[13.5px] font-semibold text-ink">{label}</div>
      {description ? (
        <div className="max-w-xs text-[11.5px] leading-5 text-subtle">
          {description}
        </div>
      ) : null}
    </button>
  );
}
