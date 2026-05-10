"use client";

import Link from "next/link";
import type {
  ChangeEvent,
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";
import { TopBar } from "./SidebarNav";

/**
 * Shared UI primitives — WhiteHelmet design tokens.
 *
 * One PageShell, one Panel, one Button family, one StatusPill, one set
 * of form inputs. Pages compose these; they don't reinvent them.
 *
 * Notable design rules:
 *   - 4px border radius everywhere.
 *   - Brand = near-black; Secondary = purple (used for AI accents only).
 *   - Cards get an optional 2.78px left accent stripe (blue / red /
 *     teal / purple / black) via `stripe` prop.
 *   - Page titles are 28px/700 (handled by TopBar).
 *   - Section headings are 14px/600; body copy is 14px/400.
 */

// ---------------------------------------------------------------------------
// Layout
// ---------------------------------------------------------------------------

export function PageShell({
  title,
  eyebrow,
  crumbs,
  actions,
  children,
  width = "default",
}: {
  title: string;
  eyebrow?: string;
  crumbs?: { href?: string; label: string }[];
  actions?: ReactNode;
  children: ReactNode;
  width?: "default" | "wide" | "full";
}) {
  const widthClass =
    width === "wide"
      ? "max-w-[1700px]"
      : width === "full"
        ? "max-w-none"
        : "max-w-[1400px]";
  return (
    <>
      <TopBar title={title} eyebrow={eyebrow} crumbs={crumbs} actions={actions} />
      {/* Phase 5: subtle page-enter animation. Keyed off the title so
          navigating between routes (which always changes the title)
          re-triggers the fade. Kept tasteful (240ms) — this is a
          professional reviewer surface, not a marketing site. */}
      <div
        key={title}
        className={`mx-auto ${widthClass} px-6 py-6 animate-fade-in-up`}
      >
        {children}
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Skeleton — shimmer loader for list states
// ---------------------------------------------------------------------------

/**
 * Animated placeholder used in place of "Loading…" text. Phase 5 polish:
 * gives users a hint of layout while data is in flight, instead of an
 * empty page that flashes content in.
 */
export function Skeleton({
  className = "",
  height = "1rem",
  width = "100%",
  rounded = "md",
}: {
  className?: string;
  height?: string;
  width?: string;
  rounded?: "sm" | "md" | "lg" | "xl" | "full";
}) {
  const radius = {
    sm: "rounded-sm",
    md: "rounded-md",
    lg: "rounded-lg",
    xl: "rounded-xl",
    full: "rounded-full",
  }[rounded];
  return (
    <span
      aria-hidden
      style={{
        height,
        width,
        backgroundImage:
          "linear-gradient(90deg, rgba(241,242,245,0.6) 0%, rgba(255,255,255,0.95) 50%, rgba(241,242,245,0.6) 100%)",
        backgroundSize: "200% 100%",
      }}
      className={`block animate-shimmer ${radius} ${className}`}
    />
  );
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------

type PanelTone = "default" | "raised" | "inset" | "ghost" | "brand";
type Stripe = "blue" | "red" | "teal" | "purple" | "black";

const PANEL_TONE: Record<PanelTone, string> = {
  default: "border-line bg-surface",
  raised: "border-line bg-surface shadow-raised",
  inset: "border-hairline bg-panel",
  ghost: "border-dashed border-hairline bg-transparent",
  brand: "border-brand/20 bg-brand-soft",
};

const STRIPE_CLASS: Record<Stripe, string> = {
  blue: "card-stripe-blue",
  red: "card-stripe-red",
  teal: "card-stripe-teal",
  purple: "card-stripe-purple",
  black: "card-stripe-black",
};

export function Panel({
  children,
  className = "",
  padded = false,
  tone = "default",
  stripe,
  as: Tag = "section",
}: {
  children: ReactNode;
  className?: string;
  padded?: boolean;
  tone?: PanelTone;
  stripe?: Stripe;
  as?: "section" | "div" | "article" | "aside";
}) {
  const pad = padded ? "p-5" : "";
  const stripeClass = stripe ? STRIPE_CLASS[stripe] : "";
  return (
    <Tag
      className={`rounded border ${PANEL_TONE[tone]} ${stripeClass} ${pad} ${className}`}
    >
      {children}
    </Tag>
  );
}

// ---------------------------------------------------------------------------
// Section heading + Divider + Toolbar
// ---------------------------------------------------------------------------

export function SectionHeading({
  title,
  caption,
  action,
  dense = false,
}: {
  title: string;
  caption?: string;
  action?: ReactNode;
  dense?: boolean;
}) {
  return (
    <div
      className={`flex items-end justify-between gap-3 ${dense ? "mb-2" : "mb-3"}`}
    >
      <div>
        <h2 className="text-[14px] font-semibold tracking-tight text-ink">
          {title}
        </h2>
        {caption ? (
          <p className="mt-0.5 text-[12px] text-subtle">{caption}</p>
        ) : null}
      </div>
      {action}
    </div>
  );
}

export function Divider({ className = "" }: { className?: string }) {
  return <hr className={`border-t border-hairline ${className}`} />;
}

export function Toolbar({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`flex flex-wrap items-center gap-2 rounded border border-line bg-surface px-2 py-1.5 ${className}`}
    >
      {children}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Button
// ---------------------------------------------------------------------------

type Tone = "brand" | "neutral" | "ghost" | "danger" | "secondary";

const BUTTON_TONE: Record<Tone, string> = {
  brand:
    "bg-brand-600 text-white border border-brand-600 hover:bg-brand-700 hover:border-brand-700",
  secondary:
    "bg-secondary text-white border border-secondary hover:bg-secondary-600",
  neutral:
    "bg-surface text-ink border border-line hover:border-brand hover:text-brand",
  ghost:
    "bg-transparent text-ink border border-transparent hover:bg-panel",
  danger: "bg-risk text-white border border-risk hover:bg-risk/90",
};

function sizeClass(size: "xs" | "sm" | "md", iconOnly: boolean) {
  if (iconOnly) {
    return size === "xs"
      ? "h-6 w-6 text-xs"
      : size === "sm"
        ? "h-7 w-7 text-xs"
        : "h-9 w-9 text-sm";
  }
  return size === "xs"
    ? "px-2 py-0.5 text-[11px]"
    : size === "sm"
      ? "px-2.5 py-1 text-[12px]"
      : "px-4 py-2 text-[14px]";
}

export function Button({
  onClick,
  children,
  tone = "brand",
  type = "button",
  size = "md",
  disabled = false,
  loading = false,
  iconOnly = false,
  title,
  className = "",
}: {
  onClick?: () => void;
  children: ReactNode;
  tone?: Tone;
  type?: "button" | "submit" | "reset";
  size?: "xs" | "sm" | "md";
  disabled?: boolean;
  loading?: boolean;
  iconOnly?: boolean;
  title?: string;
  className?: string;
}) {
  const sz = sizeClass(size, iconOnly);
  const isDisabled = disabled || loading;
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={isDisabled}
      title={title}
      className={`focus-ring inline-flex items-center justify-center gap-1.5 rounded font-medium transition-colors duration-150 ease-soft-out disabled:cursor-not-allowed disabled:opacity-50 ${sz} ${BUTTON_TONE[tone]} ${className}`}
    >
      {loading ? (
        <span
          aria-label="Loading"
          className="inline-block h-3 w-3 animate-spin rounded-full border border-current border-b-transparent"
        />
      ) : null}
      {children}
    </button>
  );
}

export function ButtonLink({
  href,
  children,
  tone = "brand",
  size = "md",
  iconOnly = false,
  className = "",
  title,
}: {
  href: string;
  children: ReactNode;
  tone?: Tone;
  size?: "xs" | "sm" | "md";
  iconOnly?: boolean;
  className?: string;
  title?: string;
}) {
  const sz = sizeClass(size, iconOnly);
  return (
    <Link
      href={href}
      title={title}
      className={`focus-ring inline-flex items-center justify-center gap-1.5 rounded font-medium transition-colors duration-150 ease-soft-out ${sz} ${BUTTON_TONE[tone]} ${className}`}
    >
      {children}
    </Link>
  );
}

// ---------------------------------------------------------------------------
// Pills / Badges
// ---------------------------------------------------------------------------

type PillTone =
  | "neutral"
  | "info"
  | "good"
  | "caution"
  | "risk"
  | "brand"
  | "accent"
  | "secondary";

const PILL_TONE: Record<PillTone, string> = {
  neutral: "bg-panel border-line text-subtle",
  info: "bg-accent-soft border-accent/20 text-accent",
  accent: "bg-accent-soft border-accent/30 text-accent",
  good: "bg-good-soft border-good/30 text-good",
  caution: "bg-caution-soft border-caution/30 text-caution",
  risk: "bg-risk-soft border-risk/30 text-risk",
  brand: "bg-brand-soft border-brand/30 text-brand",
  secondary: "bg-secondary-soft border-secondary/30 text-secondary",
};

const STATUS_TONE_MAP: Record<string, PillTone> = {
  completed: "good",
  failed: "risk",
  running: "info",
  queued: "neutral",
  received: "neutral",
  in_review: "info",
  revisions_requested: "caution",
  approved: "good",
  closed: "neutral",
  draft: "caution",
  confirmed: "good",
  stale: "neutral",
  open: "neutral",
  accepted: "good",
  dismissed: "neutral",
  needs_more_info: "caution",
  reopened: "info",
};

export function StatusPill({
  value,
  tone,
  dot = false,
}: {
  value: string;
  tone?: PillTone;
  dot?: boolean;
}) {
  const resolved = tone ?? STATUS_TONE_MAP[value] ?? "neutral";
  const dotColor =
    resolved === "good"
      ? "bg-good"
      : resolved === "risk"
        ? "bg-risk"
        : resolved === "caution"
          ? "bg-caution"
          : resolved === "info" || resolved === "accent"
            ? "bg-accent"
            : resolved === "brand"
              ? "bg-brand"
              : resolved === "secondary"
                ? "bg-secondary"
                : "bg-muted";
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium capitalize ${PILL_TONE[resolved]}`}
    >
      {dot ? (
        <span className={`h-1.5 w-1.5 rounded-full ${dotColor}`} />
      ) : null}
      {value.replaceAll("_", " ")}
    </span>
  );
}

export function Badge({
  tone = "neutral",
  children,
  mono = false,
  className = "",
}: {
  tone?: PillTone;
  children: ReactNode;
  mono?: boolean;
  className?: string;
}) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
        mono ? "font-mono" : ""
      } ${PILL_TONE[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Empty state
// ---------------------------------------------------------------------------

export function EmptyState({
  title,
  body,
  action,
  icon,
  tone = "default",
}: {
  title: string;
  body: string;
  action?: ReactNode;
  icon?: ReactNode;
  tone?: "default" | "compact";
}) {
  const pad = tone === "compact" ? "p-6" : "p-10";
  return (
    <div
      className={`rounded border border-dashed border-line bg-surface ${pad} text-center`}
    >
      {icon ? (
        <div className="mb-3 flex justify-center">
          <span className="grid h-10 w-10 place-items-center rounded-full bg-secondary-soft text-secondary">
            {icon}
          </span>
        </div>
      ) : null}
      <div className="text-[15px] font-semibold text-ink">{title}</div>
      <p className="mx-auto mt-1 max-w-md text-[13px] leading-6 text-subtle">
        {body}
      </p>
      {action ? <div className="mt-4 flex justify-center">{action}</div> : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Stat card
// ---------------------------------------------------------------------------

export function Stat({
  label,
  value,
  delta,
  tone = "neutral",
  icon,
}: {
  label: string;
  value: string | number;
  delta?: string;
  tone?: "neutral" | "good" | "risk" | "caution" | "brand" | "secondary";
  icon?: ReactNode;
}) {
  const toneClass =
    tone === "good"
      ? "text-good"
      : tone === "risk"
        ? "text-risk"
        : tone === "caution"
          ? "text-caution"
          : tone === "secondary"
            ? "text-secondary"
            : tone === "brand"
              ? "text-brand"
              : "text-ink";
  return (
    <div className="group relative rounded border border-line bg-surface p-4 transition-shadow duration-150 ease-soft-out hover:shadow-soft">
      <div className="flex items-start justify-between gap-2">
        <div className="text-[11px] font-semibold uppercase tracking-[0.12em] text-subtle">
          {label}
        </div>
        {icon ? <span className="text-muted">{icon}</span> : null}
      </div>
      <div
        className={`mt-1.5 text-[28px] font-semibold leading-none tabular-nums ${toneClass}`}
      >
        {value}
      </div>
      {delta ? (
        <div className="mt-2 text-[11px] text-subtle">{delta}</div>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Loading + progress
// ---------------------------------------------------------------------------

export function LoadingRow({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 rounded border border-line bg-surface p-6 text-sm text-subtle">
      <span className="inline-block h-3 w-3 animate-spin rounded-full border border-subtle border-b-transparent" />
      {label}
    </div>
  );
}

export function Progress({
  value,
  max = 100,
  tone = "brand",
  height = 6,
}: {
  value: number;
  max?: number;
  tone?: "brand" | "good" | "caution" | "risk" | "secondary";
  height?: number;
}) {
  const pct = max === 0 ? 0 : Math.min(100, Math.max(0, (value / max) * 100));
  const bar =
    tone === "good"
      ? "bg-good"
      : tone === "caution"
        ? "bg-caution"
        : tone === "risk"
          ? "bg-risk"
          : tone === "secondary"
            ? "bg-secondary"
            : "bg-brand";
  return (
    <div
      className="w-full overflow-hidden rounded-full bg-panel"
      style={{ height }}
    >
      <div
        className={`h-full rounded-full transition-[width] duration-200 ${bar}`}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Form inputs
// ---------------------------------------------------------------------------

const FIELD_BASE =
  "w-full rounded border border-line bg-surface px-3 py-2 text-[14px] text-ink placeholder:text-muted focus:outline-none disabled:cursor-not-allowed disabled:bg-panel disabled:text-muted";

export function Input({
  label,
  hint,
  error,
  className = "",
  ...props
}: InputHTMLAttributes<HTMLInputElement> & {
  label?: string;
  hint?: string;
  error?: string;
}) {
  return (
    <label className={`flex flex-col gap-1 ${className}`}>
      {label ? <FieldLabel>{label}</FieldLabel> : null}
      <input
        {...props}
        className={`${FIELD_BASE} ${error ? "border-risk" : ""}`}
      />
      {error ? (
        <span className="text-[11px] text-risk">{error}</span>
      ) : hint ? (
        <span className="text-[11px] text-subtle">{hint}</span>
      ) : null}
    </label>
  );
}

export function Textarea({
  label,
  hint,
  error,
  className = "",
  rows = 3,
  ...props
}: TextareaHTMLAttributes<HTMLTextAreaElement> & {
  label?: string;
  hint?: string;
  error?: string;
}) {
  return (
    <label className={`flex flex-col gap-1 ${className}`}>
      {label ? <FieldLabel>{label}</FieldLabel> : null}
      <textarea
        rows={rows}
        {...props}
        className={`${FIELD_BASE} resize-y ${error ? "border-risk" : ""}`}
      />
      {error ? (
        <span className="text-[11px] text-risk">{error}</span>
      ) : hint ? (
        <span className="text-[11px] text-subtle">{hint}</span>
      ) : null}
    </label>
  );
}

export function Select({
  label,
  hint,
  error,
  children,
  className = "",
  ...props
}: SelectHTMLAttributes<HTMLSelectElement> & {
  label?: string;
  hint?: string;
  error?: string;
}) {
  return (
    <label className={`flex flex-col gap-1 ${className}`}>
      {label ? <FieldLabel>{label}</FieldLabel> : null}
      <select
        {...props}
        className={`${FIELD_BASE} appearance-none pr-8 ${error ? "border-risk" : ""}`}
        style={{
          backgroundImage:
            'url("data:image/svg+xml;utf8,<svg xmlns=\'http://www.w3.org/2000/svg\' width=\'12\' height=\'12\' fill=\'none\' stroke=\'%238a8f97\' stroke-width=\'1.6\' stroke-linecap=\'round\' stroke-linejoin=\'round\'><polyline points=\'3 5 6 8 9 5\'/></svg>")',
          backgroundRepeat: "no-repeat",
          backgroundPosition: "right 10px center",
        }}
      >
        {children}
      </select>
      {error ? (
        <span className="text-[11px] text-risk">{error}</span>
      ) : hint ? (
        <span className="text-[11px] text-subtle">{hint}</span>
      ) : null}
    </label>
  );
}

export function Checkbox({
  label,
  hint,
  className = "",
  ...props
}: InputHTMLAttributes<HTMLInputElement> & {
  label?: ReactNode;
  hint?: string;
}) {
  return (
    <label className={`flex cursor-pointer items-start gap-2 ${className}`}>
      <input
        type="checkbox"
        {...props}
        className="mt-0.5 h-4 w-4 rounded border-line accent-secondary"
      />
      <span className="flex flex-col">
        <span className="text-[14px] text-ink">{label}</span>
        {hint ? <span className="text-[11px] text-subtle">{hint}</span> : null}
      </span>
    </label>
  );
}

export function FieldLabel({
  children,
  required,
}: {
  children: ReactNode;
  required?: boolean;
}) {
  return (
    <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-subtle">
      {children}
      {required ? <span className="ml-1 text-risk">*</span> : null}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

export type TabDef<K extends string = string> = {
  key: K;
  label: string;
  hint?: string;
  count?: number | string;
};

export function Tabs<K extends string>({
  tabs,
  active,
  onChange,
  size = "md",
}: {
  tabs: TabDef<K>[];
  active: K;
  onChange: (key: K) => void;
  size?: "sm" | "md";
}) {
  const padding = size === "sm" ? "px-2.5 py-1 text-xs" : "px-3 py-1.5 text-[13px]";
  return (
    <div
      role="tablist"
      className="inline-flex items-center gap-1 rounded border border-line bg-panel p-1"
    >
      {tabs.map((t) => {
        const isActive = t.key === active;
        return (
          <button
            key={t.key}
            role="tab"
            aria-selected={isActive}
            onClick={() => onChange(t.key)}
            title={t.hint}
            className={`focus-ring-inset inline-flex items-center gap-1.5 rounded-[3px] ${padding} font-medium transition-colors duration-150 ease-soft-out ${
              isActive
                ? "bg-surface text-ink shadow-soft"
                : "text-subtle hover:text-ink"
            }`}
          >
            {t.label}
            {t.count !== undefined && t.count !== null ? (
              <span
                className={`rounded-full px-1.5 text-[10px] font-semibold tabular-nums ${
                  isActive
                    ? "bg-brand-soft text-brand"
                    : "bg-hairline text-subtle"
                }`}
              >
                {t.count}
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Keyboard hints
// ---------------------------------------------------------------------------

export function KeyHint({ children }: { children: ReactNode }) {
  return <kbd className="kbd">{children}</kbd>;
}

export function ShortcutRow({
  keys,
  label,
}: {
  keys: string[];
  label: string;
}) {
  return (
    <div className="flex items-center justify-between gap-3 py-1 text-[12px]">
      <span className="text-subtle">{label}</span>
      <span className="flex items-center gap-1">
        {keys.map((k, i) => (
          <span key={i} className="flex items-center gap-1">
            <KeyHint>{k}</KeyHint>
            {i < keys.length - 1 ? <span className="text-faint">+</span> : null}
          </span>
        ))}
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Segmented control — for scope selection (KB hub, filters)
// ---------------------------------------------------------------------------

export function Segmented<K extends string>({
  options,
  value,
  onChange,
  size = "md",
}: {
  options: { key: K; label: string; hint?: string }[];
  value: K;
  onChange: (key: K) => void;
  size?: "sm" | "md";
}) {
  const pad =
    size === "sm" ? "px-2 py-0.5 text-[11px]" : "px-3 py-1 text-[12px]";
  return (
    <div className="inline-flex rounded border border-line bg-surface p-0.5">
      {options.map((o) => {
        const isActive = o.key === value;
        return (
          <button
            key={o.key}
            type="button"
            onClick={() => onChange(o.key)}
            title={o.hint}
            className={`focus-ring-inset rounded-[3px] font-medium transition-colors duration-150 ease-soft-out ${pad} ${
              isActive
                ? "bg-ink text-white"
                : "text-subtle hover:text-ink"
            }`}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Score bar — used to visualize 0-1 confidence / relevance scores
// ---------------------------------------------------------------------------

export function ScoreBar({
  score,
  label,
}: {
  score: number;
  label?: string;
}) {
  const pct = Math.max(0, Math.min(1, score));
  const tone: "good" | "caution" | "risk" =
    pct >= 0.7 ? "good" : pct >= 0.4 ? "caution" : "risk";
  const bar =
    tone === "good"
      ? "bg-good"
      : tone === "caution"
        ? "bg-caution"
        : "bg-risk";
  return (
    <div className="flex items-center gap-2 text-[11px] tabular-nums">
      <div className="h-1 w-16 overflow-hidden rounded-full bg-hairline">
        <div className={`h-full ${bar}`} style={{ width: `${pct * 100}%` }} />
      </div>
      <span className="text-subtle">
        {label ? `${label} · ` : ""}
        {(pct * 100).toFixed(0)}%
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Data table — lightweight, used across submission / projects lists
// ---------------------------------------------------------------------------

export function DataTable<Row extends { id: string }>({
  columns,
  rows,
  rowHref,
  empty,
}: {
  columns: {
    key: string;
    label: string;
    width?: string;
    align?: "left" | "right" | "center";
    render: (row: Row) => ReactNode;
  }[];
  rows: Row[];
  rowHref?: (row: Row) => string;
  empty?: ReactNode;
}) {
  if (rows.length === 0 && empty) {
    return <>{empty}</>;
  }
  return (
    <div className="overflow-hidden rounded border border-line bg-surface">
      <table className="w-full border-collapse text-[13px]">
        <thead>
          <tr className="border-b border-line bg-panel">
            {columns.map((c) => (
              <th
                key={c.key}
                className={`px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-[0.1em] text-subtle ${
                  c.align === "right"
                    ? "text-right"
                    : c.align === "center"
                      ? "text-center"
                      : ""
                }`}
                style={c.width ? { width: c.width } : undefined}
              >
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const href = rowHref?.(row);
            return (
              <tr
                key={row.id}
                className="group border-b border-hairline last:border-b-0 transition-colors hover:bg-panel"
              >
                {columns.map((c) => {
                  const content = c.render(row);
                  const cellClass = `px-4 py-3 text-ink ${
                    c.align === "right"
                      ? "text-right"
                      : c.align === "center"
                        ? "text-center"
                        : ""
                  }`;
                  return (
                    <td key={c.key} className={cellClass}>
                      {href ? (
                        <Link
                          href={href}
                          className="block -mx-4 -my-3 px-4 py-3"
                        >
                          {content}
                        </Link>
                      ) : (
                        content
                      )}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// Helpful tiny util — some pages pass onChange handlers into Input; this
// keeps typing concise without coupling to the underlying event shape.
export type ChangeHandler<
  T extends HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
> = (event: ChangeEvent<T>) => void;
