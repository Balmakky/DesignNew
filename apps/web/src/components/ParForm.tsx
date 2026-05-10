"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronRight,
  FileSearch,
  Info,
  Sparkles,
} from "lucide-react";
import type {
  ApplicabilityRecord,
  ApplicabilityRecordUpsert,
  DynamicParField,
  MixedOccupancyMethod,
  ParFieldEvidence,
  ParStatus,
  SprinklerStatus,
} from "@/src/lib/types";
import {
  type Discipline,
  type ParField,
  type ParFormState,
  type ParSection,
  PAR_FACT_KEYS,
  PAR_FIELDS,
  PROJECT_TYPE_VISIBLE_B_FIELDS,
  SECTIONS,
  disciplineReadiness,
  fieldValue,
  isFieldFilled,
  isReservedFactKey,
  projectTypeShowsField,
  visibleMissingFields,
  withDynamicFields,
} from "@/src/lib/parSchema";

/**
 * Schema-driven PAR form with progressive disclosure.
 *
 * The form is rendered from ``PAR_FIELDS`` in ``parSchema.ts`` rather
 * than hard-coded. Each field carries a ``visible(state)`` predicate
 * that decides whether it shows up — so the reviewer only sees the
 * questions that *actually apply* to their project.
 *
 * Sections:
 *   1. Occupancy           — always shown
 *   2. Construction        — always shown
 *   3. Fire                — always shown
 *   4. Occupancy-specific  — shown when occupancy triggers it (A/H/I/R)
 *   5. High-rise systems   — shown when height ≥ 75 ft or stories ≥ 6
 *   6. Hazmat detail       — shown when hazardous materials = true
 *
 * As the reviewer fills the always-shown sections, dependent sections
 * fade in. The "Discipline readiness" panel at the bottom shows which
 * review domains have enough data to produce an accurate analysis.
 */

const STATUS_OPTIONS: ReadonlyArray<{ value: ParStatus; label: string }> = [
  { value: "draft", label: "Draft" },
  { value: "confirmed", label: "Confirmed" },
  { value: "stale", label: "Stale (needs refresh)" },
];

// ---------------------------------------------------------------------------
// State helpers
// ---------------------------------------------------------------------------

function emptyForm(): ParFormState {
  return {
    occupancy: "",
    mixed_occupancy_method: "unknown",
    construction_type: "",
    sprinklered: "unknown",
    height_ft: "",
    stories: "",
    area_sqft: "",
    fire_separation_ft: "",
    hazardous_materials: false,
    notes: "",
    status: "draft",
    facts: {},
    dynamicSpecs: [],
    fieldEvidence: {},
  };
}

function toForm(par: ApplicabilityRecord): ParFormState {
  // additional_facts is the JSON column where conditional fields live.
  // It also (since the dynamic-PAR work) carries two reserved keys:
  //   - _dynamic_fields  → the AI-proposed extra field specs
  //   - _field_evidence  → per-field source citation + confidence
  // We pull those into structured slots and copy through every other
  // fact_* value as a regular form input.
  const incoming = (par.additional_facts ?? {}) as Record<string, unknown>;

  const dynamicSpecsRaw = incoming["_dynamic_fields"];
  const dynamicSpecs: DynamicParField[] = Array.isArray(dynamicSpecsRaw)
    ? (dynamicSpecsRaw as DynamicParField[])
    : [];

  const fieldEvidenceRaw = incoming["_field_evidence"];
  const fieldEvidence: Record<string, ParFieldEvidence> =
    fieldEvidenceRaw && typeof fieldEvidenceRaw === "object"
      ? (fieldEvidenceRaw as Record<string, ParFieldEvidence>)
      : {};

  // Merge the static + dynamic field defs so we can copy through any
  // saved fact_* value, regardless of whether it came from the static
  // schema or from an AI suggestion the user previously confirmed.
  const merged = withDynamicFields(PAR_FIELDS, dynamicSpecs);
  const facts: Record<string, string | number | boolean> = {};
  for (const field of merged) {
    if (!field.id.startsWith("fact_")) continue;
    const v = incoming[field.id];
    if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
      facts[field.id] = v;
    }
  }

  return {
    occupancy: par.occupancy ?? "",
    mixed_occupancy_method: par.mixed_occupancy_method,
    construction_type: par.construction_type ?? "",
    sprinklered: par.sprinklered,
    height_ft: par.height_ft == null ? "" : String(par.height_ft),
    stories: par.stories == null ? "" : String(par.stories),
    area_sqft: par.area_sqft == null ? "" : String(par.area_sqft),
    fire_separation_ft:
      par.fire_separation_ft == null ? "" : String(par.fire_separation_ft),
    hazardous_materials: Boolean(par.hazardous_materials),
    notes: par.notes ?? "",
    status: par.status,
    facts,
    dynamicSpecs,
    fieldEvidence,
  };
}

function toPayload(state: ParFormState): ApplicabilityRecordUpsert {
  const num = (raw: string): number | null => {
    const v = raw.trim();
    if (!v) return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  };

  // Walk the merged schema (static + AI-proposed) so values for any
  // dynamic field also round-trip.
  const merged = withDynamicFields(PAR_FIELDS, state.dynamicSpecs);

  const facts: Record<string, unknown> = {};
  for (const field of merged) {
    if (!field.id.startsWith("fact_")) continue;
    if (!field.visible(state)) continue;
    const v = state.facts[field.id];
    if (v == null) continue;
    if (field.type === "number") {
      const n = typeof v === "number" ? v : Number(String(v).trim());
      if (Number.isFinite(n)) facts[field.id] = n;
    } else if (field.type === "boolean") {
      facts[field.id] = Boolean(v);
    } else {
      const s = String(v).trim();
      if (s) facts[field.id] = s;
    }
  }

  // Pass-through reserved meta keys so the AI's proposals + per-field
  // citations survive a save → reload round-trip without needing a
  // dedicated DB column.
  if (state.dynamicSpecs && state.dynamicSpecs.length > 0) {
    facts["_dynamic_fields"] = state.dynamicSpecs;
  }
  if (state.fieldEvidence && Object.keys(state.fieldEvidence).length > 0) {
    facts["_field_evidence"] = state.fieldEvidence;
  }

  return {
    occupancy: state.occupancy.trim() || null,
    mixed_occupancy_method: state.mixed_occupancy_method,
    construction_type: state.construction_type.trim() || null,
    sprinklered: state.sprinklered,
    height_ft: num(state.height_ft),
    stories: num(state.stories),
    area_sqft: num(state.area_sqft),
    fire_separation_ft: num(state.fire_separation_ft),
    hazardous_materials: state.hazardous_materials,
    notes: state.notes.trim() || null,
    status: state.status,
    additional_facts: facts,
  };
}

// Backwards-compatibility shim — older PAR page calls this to compute
// the unfilled-fields list. Now derived from the schema.
export function clientMissingFields(state: ParFormState): string[] {
  return visibleMissingFields(state);
}

// ---------------------------------------------------------------------------
// Main form
// ---------------------------------------------------------------------------

export function ParForm({
  initial,
  onSave,
  saving,
  error,
  onFormChange,
}: {
  initial: ApplicabilityRecord | null;
  onSave: (payload: ApplicabilityRecordUpsert) => void;
  saving: boolean;
  error?: string | null;
  onFormChange?: (state: ParFormState) => void;
}) {
  const [state, setState] = useState<ParFormState>(() =>
    initial ? toForm(initial) : emptyForm(),
  );
  const lastInitialId = useRef<string | null>(initial?.id ?? null);

  useEffect(() => {
    if (initial && initial.id !== lastInitialId.current) {
      setState(toForm(initial));
      lastInitialId.current = initial.id;
    }
  }, [initial]);

  // Notify parent of state changes — but only when ``state`` itself
  // actually changes, NOT when the parent passes a fresh
  // ``onFormChange`` closure. Including ``onFormChange`` in the dep
  // array creates an infinite render loop when the parent inlines
  // the callback (every parent render → new closure → effect fires
  // → setState in parent → another parent render → …). A ref stores
  // the latest callback so we can call it without depending on it.
  const onFormChangeRef = useRef(onFormChange);
  useEffect(() => {
    onFormChangeRef.current = onFormChange;
  }, [onFormChange]);
  useEffect(() => {
    onFormChangeRef.current?.(state);
  }, [state]);

  // Merge the static schema with the AI-proposed dynamic fields once
  // per state change. All section / field walks below operate on this
  // combined list so dynamic fields get the same first-class treatment
  // as the curated ones (readiness, missing-fields banner, save).
  const fields = useMemo(
    () => withDynamicFields(PAR_FIELDS, state.dynamicSpecs ?? []),
    [state.dynamicSpecs],
  );

  const visibleSections = useMemo(() => {
    // A section is shown when at least one of its fields is currently
    // visible. Conditional sections (occupancy-detail, high-rise,
    // hazmat-detail, ai-suggested) hide entirely until their predicates
    // fire — that's what makes the form feel progressive instead of
    // overwhelming.
    return SECTIONS.filter((section) =>
      fields.some((f) => f.section === section.id && f.visible(state)),
    );
  }, [state, fields]);

  const readiness = useMemo(() => disciplineReadiness(state), [state]);
  const missing = useMemo(() => visibleMissingFields(state), [state]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    onSave(toPayload(state));
  };

  const handleField = (field: ParField, raw: unknown) => {
    setState((prev) => {
      // Core fields live as top-level keys, conditional fields live in
      // the facts dict.
      if (field.id.startsWith("fact_")) {
        return {
          ...prev,
          facts: { ...prev.facts, [field.id]: raw as string | number | boolean },
        };
      }
      return { ...prev, [field.id]: raw } as ParFormState;
    });
  };

  return (
    <form onSubmit={handleSubmit} className="grid gap-6">
      {visibleSections.map((section, idx) => (
        <FormSection
          key={section.id}
          state={state}
          fields={fields}
          section={section.id}
          title={section.title}
          description={section.description}
          conditional={idx >= 3}
          onField={handleField}
        />
      ))}

      {/* Status + free-form notes — kept together at the bottom so the
          form ends with the "save state" controls rather than buried
          mid-flow. */}
      <Panel
        title="Notes & status"
        description="Context the predicate engine can't see — owner preferences, prior approvals, jurisdictional quirks. Mark Confirmed once you've locked the facts."
      >
        <div className="grid gap-4 md:grid-cols-2">
          <Field label="PAR status">
            <select
              value={state.status}
              onChange={(e) =>
                setState((prev) => ({
                  ...prev,
                  status: e.target.value as ParStatus,
                }))
              }
              className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
            >
              {STATUS_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Notes">
            <textarea
              value={state.notes}
              onChange={(e) =>
                setState((prev) => ({ ...prev, notes: e.target.value }))
              }
              rows={3}
              className="focus-ring w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink placeholder:text-muted"
              placeholder="Anything the AI reviewer can't infer from documents…"
            />
          </Field>
        </div>
      </Panel>

      {/* Discipline readiness — what can we accurately review now? */}
      <ReadinessPanel readiness={readiness} />

      {missing.length > 0 ? (
        <div className="rounded-md border border-caution/30 bg-caution-soft px-4 py-3 text-[12.5px] text-caution">
          <strong className="font-semibold">Still unfilled:</strong>{" "}
          {missing.join(", ")}.
          <div className="mt-1 text-[12px] text-caution/80">
            Findings that depend on these will be flagged as <em>unknown
            applicability</em> and confidence will be capped.
          </div>
        </div>
      ) : null}

      {error ? (
        <div className="rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      <div className="flex items-center justify-end gap-3">
        <button
          type="submit"
          disabled={saving}
          className="focus-ring inline-flex items-center rounded-md bg-brand-600 px-4 py-2 text-[13px] font-semibold text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-60"
        >
          {saving ? "Saving…" : "Save PAR"}
        </button>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------------------
// Form section — renders all visible fields for a given section
// ---------------------------------------------------------------------------

function FormSection({
  state,
  fields,
  section,
  title,
  description,
  conditional,
  onField,
}: {
  state: ParFormState;
  fields: ParField[];
  section: ParSection;
  title: string;
  description?: string;
  conditional: boolean;
  onField: (field: ParField, value: unknown) => void;
}) {
  // §B core fields are also gated by the chosen project type — a
  // master plan doesn't render "is the building sprinklered?" because
  // PROJECT_TYPE_VISIBLE_B_FIELDS["master_plan"] doesn't include it.
  // §A header fields and dynamic AI fields are unaffected.
  const allBCoreIds = new Set(
    Object.values(PROJECT_TYPE_VISIBLE_B_FIELDS).flat() as string[],
  );
  const visible = fields.filter((f) => {
    if (f.section !== section) return false;
    if (!f.visible(state)) return false;
    if (allBCoreIds.has(f.id) && !projectTypeShowsField(state, f.id)) {
      return false;
    }
    return true;
  });
  if (visible.length === 0) return null;

  // Look up AI-side metadata for fields rendered in this section.
  // We pass it down to the renderer so AI-suggested fields can show
  // their justification + source page pill, and standard fields can
  // optionally show a "Source: ..." note when the AI prefilled them.
  const dynamicById = new Map(state.dynamicSpecs.map((s) => [s.id, s]));

  return (
    <Panel
      title={title}
      description={description}
      conditional={conditional}
      isAi={section === "ai-suggested"}
    >
      <div className="grid gap-4 md:grid-cols-2">
        {visible.map((field) => (
          <FieldRenderer
            key={field.id}
            field={field}
            state={state}
            spec={dynamicById.get(field.id)}
            evidence={state.fieldEvidence[field.id]}
            onChange={(v) => onField(field, v)}
          />
        ))}
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------
// Generic field renderer — picks the right input by field.type
// ---------------------------------------------------------------------------

function FieldRenderer({
  field,
  state,
  spec,
  evidence,
  onChange,
}: {
  field: ParField;
  state: ParFormState;
  spec?: DynamicParField;
  evidence?: ParFieldEvidence;
  onChange: (v: unknown) => void;
}) {
  const value = fieldValue(state, field);
  const filled = isFieldFilled(state, field);
  const isAi = field.section === "ai-suggested";

  // Gather the citation pages we want to show under the input. For
  // AI-suggested fields we lean on the spec's evidence_pages list;
  // for static fields we fall back to whatever evidence the AI
  // attached at extraction time.
  const sourcePages =
    spec?.evidence_pages?.filter(Boolean) ??
    (evidence?.source ? [evidence.source] : []);

  return (
    <div
      className={`flex flex-col ${isAi ? "rounded-md border border-secondary/25 bg-secondary-soft/15 p-3" : ""}`}
    >
      <div className="flex items-center gap-1.5">
        <label className="text-[13px] font-semibold text-ink">
          {field.label}
          {spec?.unit ? (
            <span className="ml-1 text-[11.5px] font-normal text-subtle">
              ({spec.unit})
            </span>
          ) : null}
        </label>
        {isAi ? (
          <span
            title="AI-proposed for this project after reading your design + context."
            className="inline-flex items-center gap-0.5 rounded-full bg-secondary px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-white"
          >
            <Sparkles size={9} />
            AI
          </span>
        ) : null}
        {field.required_when_visible ? (
          filled ? (
            <CheckCircle2 size={11} className="text-good" />
          ) : (
            <span className="rounded-full bg-caution-soft px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-caution">
              required
            </span>
          )
        ) : null}
      </div>

      {field.type === "select" ? (
        <select
          value={typeof value === "string" ? value : ""}
          onChange={(e) => onChange(e.target.value)}
          className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
        >
          {(field.options ?? []).map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      ) : field.type === "number" ? (
        <input
          type="number"
          inputMode="decimal"
          min={field.min}
          max={field.max}
          step={field.step ?? 1}
          value={
            typeof value === "string" || typeof value === "number"
              ? String(value)
              : ""
          }
          onChange={(e) => onChange(e.target.value)}
          className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] tabular-nums text-ink"
        />
      ) : field.type === "boolean" ? (
        <label className="mt-1 flex items-start gap-2.5 rounded-md border border-line bg-surface px-3 py-2.5 cursor-pointer hover:border-secondary">
          <input
            type="checkbox"
            checked={Boolean(value)}
            onChange={(e) => onChange(e.target.checked)}
            className="mt-0.5 h-4 w-4 rounded border-line accent-secondary"
          />
          <span className="text-[13px] text-ink">
            {value ? "Yes" : "No"}
          </span>
        </label>
      ) : (
        <input
          type="text"
          value={typeof value === "string" ? value : ""}
          onChange={(e) => onChange(e.target.value)}
          className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
        />
      )}

      {field.hint ? (
        <span className="mt-1 flex items-start gap-1 text-[11.5px] leading-5 text-subtle">
          <Info size={11} className="mt-0.5 shrink-0 text-muted" />
          {field.hint}
        </span>
      ) : null}

      {sourcePages.length > 0 ? (
        <div className="mt-1.5 flex flex-wrap items-start gap-1 text-[10.5px] leading-4 text-subtle">
          <FileSearch size={11} className="mt-0.5 shrink-0 text-secondary" />
          <span>
            <span className="font-semibold text-ink/80">Source:</span>{" "}
            {sourcePages.join(" · ")}
            {evidence?.confidence && evidence.confidence > 0 ? (
              <span className="ml-1 tabular-nums text-muted">
                · AI confidence {Math.round(evidence.confidence * 100)}%
              </span>
            ) : null}
          </span>
        </div>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Simple section panel
// ---------------------------------------------------------------------------

function Panel({
  title,
  description,
  conditional,
  isAi,
  children,
}: {
  title: string;
  description?: string;
  conditional?: boolean;
  isAi?: boolean;
  children: React.ReactNode;
}) {
  return (
    <section
      className={`overflow-hidden rounded-lg border bg-surface shadow-soft ${
        isAi ? "border-secondary/40" : "border-line"
      }`}
    >
      <header
        className={`flex items-center gap-2 border-b px-5 py-3 ${
          isAi
            ? "border-secondary/30 bg-secondary-soft/40"
            : "border-line bg-panel/40"
        }`}
      >
        {isAi ? <Sparkles size={13} className="shrink-0 text-secondary" /> : null}
        <h3 className="text-[13px] font-semibold text-ink">{title}</h3>
        {isAi ? (
          <span className="rounded-full bg-secondary px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-white">
            AI-suggested
          </span>
        ) : conditional ? (
          <span className="rounded-full bg-secondary-soft px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-secondary">
            applicable to your project
          </span>
        ) : null}
      </header>
      {description ? (
        <p
          className={`border-b px-5 py-2 text-[12px] leading-5 text-subtle ${
            isAi ? "border-secondary/15 bg-secondary-soft/15" : "border-hairline"
          }`}
        >
          {description}
        </p>
      ) : null}
      <div className="px-5 py-4">{children}</div>
    </section>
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
      <label className="text-[13px] font-semibold text-ink">{label}</label>
      <div className="mt-1">{children}</div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Discipline readiness — what disciplines can we review accurately now?
// ---------------------------------------------------------------------------

const DISCIPLINE_LABEL: Record<Discipline, string> = {
  "fire-life-safety": "Fire & Life Safety",
  structural: "Structural",
  mechanical: "Mechanical",
  electrical: "Electrical",
  accessibility: "Accessibility",
};

function ReadinessPanel({
  readiness,
}: {
  readiness: ReturnType<typeof disciplineReadiness>;
}) {
  const ready = readiness.filter((r) => r.ready);
  const partial = readiness.filter((r) => !r.ready && r.total > 0);

  return (
    <Panel
      title="Review readiness"
      description="Which review disciplines have enough PAR context to run accurately. Each is computed from the visible required fields above."
    >
      <ul className="grid gap-2 md:grid-cols-2">
        {readiness.map((r) => (
          <li
            key={r.discipline}
            className={`flex items-start gap-2.5 rounded-md border px-3 py-2.5 ${
              r.ready
                ? "border-good/30 bg-good-soft/40"
                : r.total === 0
                  ? "border-line bg-panel/30"
                  : "border-caution/30 bg-caution-soft/40"
            }`}
          >
            <span
              className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full ${
                r.ready
                  ? "bg-good text-white"
                  : r.total === 0
                    ? "bg-panel text-subtle"
                    : "bg-caution text-white"
              }`}
            >
              {r.ready ? (
                <CheckCircle2 size={11} />
              ) : (
                <ChevronRight size={11} />
              )}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="text-[13px] font-semibold text-ink">
                  {DISCIPLINE_LABEL[r.discipline]}
                </span>
                <span className="text-[11px] tabular-nums text-subtle">
                  {r.filled}/{r.total}
                </span>
              </div>
              {r.ready ? (
                <p className="mt-0.5 text-[11.5px] leading-5 text-good">
                  Ready — every required field is filled.
                </p>
              ) : r.total === 0 ? (
                <p className="mt-0.5 text-[11.5px] leading-5 text-subtle">
                  No required fields for this discipline yet.
                </p>
              ) : (
                <p className="mt-0.5 text-[11.5px] leading-5 text-caution">
                  Missing: {r.missing.join(", ")}.
                </p>
              )}
            </div>
          </li>
        ))}
      </ul>

      {ready.length > 0 || partial.length > 0 ? (
        <p className="mt-3 text-[11.5px] text-subtle">
          {ready.length} of {readiness.length} disciplines ready. The review
          engine will still run for partial-context disciplines but will cap
          confidence on requirements that depend on the missing fields.
        </p>
      ) : null}
    </Panel>
  );
}
