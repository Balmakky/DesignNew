"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import {
  ChevronLeft,
  ChevronRight,
  LayoutPanelLeft,
  ListChecks,
  MessageCircle,
  Minimize2,
  Rows3,
  Rows4,
} from "lucide-react";

/**
 * Customizable three-pane review layout.
 *
 * The page is intentionally split into three columns — findings list,
 * evidence viewer, finding detail / chat — but each column is now:
 *   - resizable via a drag handle on its right edge,
 *   - collapsible to a 32px strip with a rotated label,
 *   - sized differently per saved layout preset.
 *
 * Three presets ship out of the box:
 *   - **Investigate** (default): wide evidence pane for verifying drawings.
 *   - **Triage**: wide list, evidence collapsed — burn through findings fast.
 *   - **Chat-first**: wide right pane, evidence collapsed — AI-led workflow.
 *
 * State is persisted to ``localStorage`` per user. Reload the page and
 * the reviewer's chosen layout sticks. Compact density on the findings
 * list is a separate toggle so the user can switch independently of
 * the column widths.
 */

export type LayoutPreset = "investigate" | "triage" | "chat";
export type ListDensity = "comfortable" | "compact";
export type RightTab = "details" | "chat";

export type PaneId = "left" | "middle" | "right";

export type LayoutState = {
  preset: LayoutPreset;
  leftPx: number;
  rightPx: number;
  collapsed: Record<PaneId, boolean>;
  density: ListDensity;
  rightTab: RightTab;
};

const MIN_LEFT = 220;
const MIN_RIGHT = 320;
const MIN_MIDDLE = 240;
const MAX_LEFT = 720;
const MAX_RIGHT = 720;
const COLLAPSED_PX = 36;

const PRESETS: Record<LayoutPreset, Omit<LayoutState, "preset">> = {
  investigate: {
    leftPx: 320,
    rightPx: 440,
    collapsed: { left: false, middle: false, right: false },
    density: "comfortable",
    rightTab: "details",
  },
  triage: {
    leftPx: 560,
    rightPx: 460,
    collapsed: { left: false, middle: true, right: false },
    density: "compact",
    rightTab: "details",
  },
  chat: {
    leftPx: 280,
    rightPx: 560,
    collapsed: { left: false, middle: true, right: false },
    density: "comfortable",
    rightTab: "chat",
  },
};

const STORAGE_KEY = "wh.reviewLayout.v1";

function applyPreset(p: LayoutPreset): LayoutState {
  return { preset: p, ...PRESETS[p] };
}

function loadInitial(): LayoutState {
  if (typeof window === "undefined") return applyPreset("investigate");
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return applyPreset("investigate");
    const parsed = JSON.parse(raw) as Partial<LayoutState>;
    const preset: LayoutPreset =
      parsed.preset === "triage" || parsed.preset === "chat"
        ? parsed.preset
        : "investigate";
    return {
      preset,
      leftPx: clampLeft(parsed.leftPx ?? PRESETS[preset].leftPx),
      rightPx: clampRight(parsed.rightPx ?? PRESETS[preset].rightPx),
      collapsed: {
        left: !!parsed.collapsed?.left,
        middle: !!parsed.collapsed?.middle,
        right: !!parsed.collapsed?.right,
      },
      density: parsed.density === "compact" ? "compact" : "comfortable",
      rightTab: parsed.rightTab === "chat" ? "chat" : "details",
    };
  } catch {
    return applyPreset("investigate");
  }
}

function clampLeft(px: number): number {
  return Math.max(MIN_LEFT, Math.min(MAX_LEFT, Math.round(px)));
}
function clampRight(px: number): number {
  return Math.max(MIN_RIGHT, Math.min(MAX_RIGHT, Math.round(px)));
}

export function useReviewLayout() {
  const [state, setState] = useState<LayoutState>(() => applyPreset("investigate"));
  const [hydrated, setHydrated] = useState(false);

  // Hydrate from localStorage AFTER mount so SSR + client render match.
  useEffect(() => {
    setState(loadInitial());
    setHydrated(true);
  }, []);

  // Persist on every change once we've hydrated.
  useEffect(() => {
    if (!hydrated) return;
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {
      /* localStorage may be disabled — silently no-op */
    }
  }, [state, hydrated]);

  const setPreset = useCallback((p: LayoutPreset) => {
    setState(applyPreset(p));
  }, []);

  const setDensity = useCallback((d: ListDensity) => {
    setState((s) => ({ ...s, density: d }));
  }, []);

  const setRightTab = useCallback((t: RightTab) => {
    setState((s) => ({ ...s, rightTab: t }));
  }, []);

  const toggleCollapse = useCallback((id: PaneId) => {
    setState((s) => ({
      ...s,
      collapsed: { ...s.collapsed, [id]: !s.collapsed[id] },
    }));
  }, []);

  const setLeftPx = useCallback((px: number) => {
    setState((s) => ({ ...s, leftPx: clampLeft(px) }));
  }, []);

  const setRightPx = useCallback((px: number) => {
    setState((s) => ({ ...s, rightPx: clampRight(px) }));
  }, []);

  const reset = useCallback(() => setState(applyPreset("investigate")), []);

  return {
    state,
    hydrated,
    setPreset,
    setDensity,
    setRightTab,
    toggleCollapse,
    setLeftPx,
    setRightPx,
    reset,
  };
}

// ---------------------------------------------------------------------------
// Resize handle — 6px-wide vertical strip the user drags to resize.
// ---------------------------------------------------------------------------

export function ResizeHandle({
  onResize,
  ariaLabel,
  disabled = false,
}: {
  onResize: (deltaPx: number) => void;
  ariaLabel: string;
  disabled?: boolean;
}) {
  const startXRef = useRef(0);
  const dragRef = useRef(false);

  const onPointerDown = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      if (disabled) return;
      e.preventDefault();
      dragRef.current = true;
      startXRef.current = e.clientX;
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
      const handleMove = (ev: PointerEvent) => {
        if (!dragRef.current) return;
        const delta = ev.clientX - startXRef.current;
        if (delta !== 0) {
          startXRef.current = ev.clientX;
          onResize(delta);
        }
      };
      const handleUp = () => {
        dragRef.current = false;
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
        document.removeEventListener("pointermove", handleMove);
        document.removeEventListener("pointerup", handleUp);
      };
      document.addEventListener("pointermove", handleMove);
      document.addEventListener("pointerup", handleUp);
    },
    [disabled, onResize],
  );

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={ariaLabel}
      onPointerDown={onPointerDown}
      className={`group relative w-1.5 shrink-0 ${
        disabled ? "cursor-default" : "cursor-col-resize"
      }`}
    >
      <span
        aria-hidden
        className={`absolute left-1/2 top-1/2 h-12 w-px -translate-x-1/2 -translate-y-1/2 rounded-full transition-colors ${
          disabled
            ? "bg-transparent"
            : "bg-line group-hover:bg-secondary group-active:bg-secondary"
        }`}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Pane — wraps a column. When collapsed, renders a 36px strip.
// ---------------------------------------------------------------------------

export function Pane({
  paneId,
  label,
  collapsed,
  onToggleCollapse,
  width,
  flex,
  grow,
  children,
}: {
  paneId: PaneId;
  label: string;
  collapsed: boolean;
  onToggleCollapse: () => void;
  /** Initial width in px when not collapsed and not flex. */
  width?: number;
  /** When true, the pane is the "main" column and takes remaining space. */
  flex?: boolean;
  /**
   * When true, ``width`` is treated as a *floor* — the pane will use
   * ``width`` as its base size but may grow to absorb leftover space
   * when the row has free width (e.g. when the middle pane is
   * collapsed in Triage / Chat presets).
   */
  grow?: boolean;
  children: ReactNode;
}) {
  if (collapsed) {
    return (
      <button
        type="button"
        onClick={onToggleCollapse}
        title={`Expand ${label}`}
        aria-label={`Expand ${label}`}
        className="focus-ring group relative flex h-full shrink-0 flex-col items-center justify-between gap-3 rounded-lg border border-line bg-surface py-3 text-[11px] font-semibold text-subtle shadow-soft hover:border-secondary hover:text-secondary"
        style={{ width: COLLAPSED_PX }}
      >
        <ChevronRight
          size={12}
          className="text-muted transition-transform group-hover:text-secondary"
          style={
            paneId === "right"
              ? { transform: "rotate(180deg)" }
              : undefined
          }
        />
        <span
          className="rotate-180 select-none whitespace-nowrap uppercase tracking-[0.18em]"
          style={{ writingMode: "vertical-rl" }}
        >
          {label}
        </span>
        <span className="h-2 w-2 rounded-full bg-secondary/30" />
      </button>
    );
  }
  // Pick a flex-* style based on which pane wants the remaining space.
  // ``flex`` (the middle column) always grows. ``grow`` (a side column
  // that should fill space when middle is collapsed) gets ``flex: 1``
  // with ``flex-basis: width`` so it starts at its set width but
  // absorbs any free space. Plain side columns stay fixed.
  const sectionStyle: React.CSSProperties = flex
    ? { flex: "1 1 0%", minWidth: MIN_MIDDLE }
    : grow
      ? { flex: `1 1 ${width}px`, minWidth: width }
      : { width, flex: "0 0 auto" };
  return (
    <section
      className="relative flex h-full min-w-0 flex-col rounded-lg border border-line bg-surface shadow-soft"
      style={sectionStyle}
    >
      <PaneHeader
        label={label}
        paneId={paneId}
        onToggleCollapse={onToggleCollapse}
      />
      <div className="relative flex-1 overflow-hidden">{children}</div>
    </section>
  );
}

function PaneHeader({
  label,
  paneId,
  onToggleCollapse,
}: {
  label: string;
  paneId: PaneId;
  onToggleCollapse: () => void;
}) {
  return (
    <div className="flex shrink-0 items-center justify-between border-b border-line/70 bg-panel/30 px-2.5 py-1.5">
      <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-subtle">
        {label}
      </span>
      <button
        type="button"
        onClick={onToggleCollapse}
        title={`Collapse ${label}`}
        aria-label={`Collapse ${label}`}
        className="focus-ring rounded p-0.5 text-muted hover:text-secondary"
      >
        {paneId === "right" ? (
          <ChevronRight size={12} />
        ) : (
          <ChevronLeft size={12} />
        )}
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Toolbar — preset + density + reset
// ---------------------------------------------------------------------------

export function LayoutToolbar({
  preset,
  density,
  onPresetChange,
  onDensityChange,
  onReset,
}: {
  preset: LayoutPreset;
  density: ListDensity;
  onPresetChange: (p: LayoutPreset) => void;
  onDensityChange: (d: ListDensity) => void;
  onReset: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <div className="inline-flex items-center gap-0.5 rounded-md border border-line bg-surface p-0.5 shadow-soft">
        <PresetButton
          active={preset === "investigate"}
          onClick={() => onPresetChange("investigate")}
          icon={<LayoutPanelLeft size={12} />}
          label="Investigate"
          hint="Wide evidence pane for verifying drawings + clauses"
        />
        <PresetButton
          active={preset === "triage"}
          onClick={() => onPresetChange("triage")}
          icon={<ListChecks size={12} />}
          label="Triage"
          hint="Wide findings list, evidence collapsed — burn through fast"
        />
        <PresetButton
          active={preset === "chat"}
          onClick={() => onPresetChange("chat")}
          icon={<MessageCircle size={12} />}
          label="Chat"
          hint="AI assistant takes the right column, evidence collapsed"
        />
      </div>

      <div className="inline-flex items-center gap-0.5 rounded-md border border-line bg-surface p-0.5 shadow-soft">
        <DensityButton
          active={density === "comfortable"}
          onClick={() => onDensityChange("comfortable")}
          icon={<Rows3 size={12} />}
          label="Comfortable"
        />
        <DensityButton
          active={density === "compact"}
          onClick={() => onDensityChange("compact")}
          icon={<Rows4 size={12} />}
          label="Compact"
        />
      </div>

      <button
        type="button"
        onClick={onReset}
        title="Reset layout to default"
        className="focus-ring inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2 py-1 text-[11.5px] font-semibold text-subtle hover:border-secondary hover:text-secondary"
      >
        <Minimize2 size={11} />
        Reset
      </button>
    </div>
  );
}

function PresetButton({
  active,
  onClick,
  icon,
  label,
  hint,
}: {
  active: boolean;
  onClick: () => void;
  icon: ReactNode;
  label: string;
  hint: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={hint}
      aria-pressed={active}
      className={`focus-ring inline-flex items-center gap-1.5 rounded px-2.5 py-1 text-[11.5px] font-semibold transition-colors ${
        active
          ? "bg-secondary text-white shadow-soft"
          : "bg-transparent text-subtle hover:bg-panel/60 hover:text-ink"
      }`}
    >
      {icon}
      {label}
    </button>
  );
}

function DensityButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  icon: ReactNode;
  label: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-pressed={active}
      aria-label={label}
      className={`focus-ring inline-flex items-center justify-center rounded p-1 transition-colors ${
        active
          ? "bg-ink text-white shadow-soft"
          : "bg-transparent text-subtle hover:bg-panel/60 hover:text-ink"
      }`}
    >
      {icon}
    </button>
  );
}

