/**
 * PAR (Project Applicability Record) field schema.
 *
 * The PAR is the structured fact set the review engine uses to decide
 * which code requirements actually apply to a submission. A static form
 * with the same fields for every project misses critical detail —
 * Group H buildings need control-area counts, high-rise buildings need
 * emergency-systems data, residential needs dwelling-unit counts. This
 * schema declares the fields and the predicates that decide *when* they
 * appear, so the form can adapt to what the project actually is without
 * overwhelming reviewers with fields that don't apply.
 *
 * Storage:
 *   - "Core" fields (the ones every project needs) live as columns on
 *     ApplicabilityRecord (occupancy, sprinklered, height_ft, etc.).
 *   - "Conditional" fields live in ApplicabilityRecord.additional_facts
 *     as a JSON object keyed by the field id below.
 *
 * Discipline readiness:
 *   - Each field declares which review disciplines need it.
 *   - The form renders a "ready for X review" pill per discipline based
 *     on whether the visible required fields for that discipline are
 *     filled.
 */

import type {
  ApplicabilityRecord,
  DynamicParField,
  MixedOccupancyMethod,
  ParFieldEvidence,
  SprinklerStatus,
} from "@/src/lib/types";

// ---------------------------------------------------------------------------
// State shape passed around the form
// ---------------------------------------------------------------------------

export type ParFormState = {
  // Core columns (§B — Code Applicability)
  occupancy: string;
  mixed_occupancy_method: MixedOccupancyMethod;
  construction_type: string;
  sprinklered: SprinklerStatus;
  height_ft: string;
  stories: string;
  area_sqft: string;
  fire_separation_ft: string;
  hazardous_materials: boolean;
  notes: string;
  status: ApplicabilityRecord["status"];
  // Conditional fields (§C and dynamic AI fields) — go into
  // ``additional_facts``. Keys mirror the ParFieldId values below.
  // Also stores the §A Project Header fields (under ``project_*``)
  // and the project_type / applicable_codes selectors — keeping
  // them in JSON avoids a DB migration.
  facts: Record<string, string | number | boolean | string[]>;
  // AI-proposed dynamic field specs.
  dynamicSpecs: DynamicParField[];
  // Per-field evidence (source page + confidence). Keyed by field id.
  fieldEvidence: Record<string, ParFieldEvidence>;
};

// Reserved fact keys for §A Project Header + meta. Stored on
// additional_facts so we don't need a DB migration for Phase 1.
export const PAR_FACT_KEYS = {
  PROJECT_TYPE: "_project_type",
  APPLICABLE_CODES: "_applicable_codes",       // string[] of folder ids
  PROJECT_NAME: "project_name",
  PROJECT_LOCATION: "project_location",
  JURISDICTION: "jurisdiction",
  ARCHITECT_OF_RECORD: "architect_of_record",
  MEP_ENGINEER: "mep_engineer",
  STRUCTURAL_ENGINEER: "structural_engineer",
  DRAWING_STATUS: "drawing_status",
  DESIGN_PHASE: "design_phase",
  REVISION: "revision",
  REVISION_DATE: "revision_date",
  CLIMATE_ZONE: "climate_zone",
  SEISMIC_DESIGN_CATEGORY: "seismic_design_category",
  DESIGN_WIND_SPEED_KMH: "design_wind_speed_kmh",
  RISK_CATEGORY: "risk_category",
} as const;

// ---------------------------------------------------------------------------
// Field schema
// ---------------------------------------------------------------------------

export type Discipline =
  | "fire-life-safety"
  | "structural"
  | "mechanical"
  | "electrical"
  | "accessibility";

export type ParFieldType = "select" | "number" | "boolean" | "text";

export type ParFieldOption = {
  value: string;
  label: string;
};

export type ParField = {
  id: string;
  /** Human label rendered above the input. */
  label: string;
  /** One-liner under the input explaining why this matters. */
  hint?: string;
  type: ParFieldType;
  options?: ReadonlyArray<ParFieldOption>;
  /** Number-input bounds. Ignored for non-number fields. */
  min?: number;
  max?: number;
  step?: number;
  /** Section grouping for the form layout. */
  section: ParSection;
  /** When does this field apply? Returns true to render. Always-on
   * fields use ``() => true``. */
  visible: (s: ParFormState) => boolean;
  /** Disciplines that need this field to produce an accurate review. */
  needed_by: ReadonlyArray<Discipline>;
  /** True if we should treat the field as REQUIRED for completeness when
   * it's visible. Some conditional fields are nice-to-have, not
   * required. */
  required_when_visible?: boolean;
};

export type ParSection =
  // ── §A — Project Header (auto-fillable from cover sheet) ──
  | "project-header"
  // ── §B — Code Applicability (the original PAR scope) ──
  | "occupancy"
  | "construction"
  | "fire"
  // ── §C — Code-driven detail (conditional) ──
  | "occupancy-detail"
  | "high-rise"
  | "hazmat-detail"
  | "project-context"
  | "ai-suggested";

// Project-type taxonomy. Drives field visibility — a master-plan
// study doesn't need "is the building sprinklered?", a renovation
// has different question shape than new construction. ``unknown``
// is the default until the user (or AI) commits to a type.
export type ProjectType =
  | "unknown"
  | "new_building_commercial"
  | "new_building_residential"
  | "renovation"
  | "tenant_fitout"
  | "master_plan"
  | "site_infrastructure"
  | "special_structure";

// Maps a project type to the §B field-id whitelist. Fields not in
// the whitelist get hidden regardless of their own ``visible(state)``
// predicate. Per-type "needed" lists — if the field isn't here, it
// doesn't show in the form OR contribute to completeness.
export const PROJECT_TYPE_VISIBLE_B_FIELDS: Record<ProjectType, ReadonlyArray<string>> = {
  unknown: [
    // Show everything until the user commits a type, so the form
    // looks unchanged for legacy PARs without a project_type set.
    "occupancy", "mixed_occupancy_method", "construction_type",
    "sprinklered", "height_ft", "stories", "area_sqft",
    "fire_separation_ft", "hazardous_materials",
  ],
  new_building_commercial: [
    "occupancy", "mixed_occupancy_method", "construction_type",
    "sprinklered", "height_ft", "stories", "area_sqft",
    "fire_separation_ft", "hazardous_materials",
  ],
  new_building_residential: [
    "occupancy", "construction_type", "sprinklered",
    "stories", "area_sqft", "fire_separation_ft",
  ],
  renovation: [
    "occupancy", "construction_type", "sprinklered",
    "stories", "area_sqft", "hazardous_materials",
  ],
  tenant_fitout: [
    "occupancy", "mixed_occupancy_method", "sprinklered",
    "area_sqft", "hazardous_materials",
  ],
  master_plan: [
    // Master-plan studies don't have a single occupancy or
    // construction type — they declare site/zoning envelopes.
  ],
  site_infrastructure: [
    // Civil / utilities / roads — no building-code §B fields.
  ],
  special_structure: [
    "occupancy", "construction_type", "height_ft", "stories",
    "area_sqft", "hazardous_materials",
  ],
};

export const PROJECT_TYPE_LABELS: Record<ProjectType, string> = {
  unknown: "Pick a type…",
  new_building_commercial: "New building — commercial",
  new_building_residential: "New building — residential",
  renovation: "Renovation / refurbishment",
  tenant_fitout: "Tenant fit-out",
  master_plan: "Master plan / urban design",
  site_infrastructure: "Site / infrastructure",
  special_structure: "Special structure (parking, hangar, stadium…)",
};

// ---------------------------------------------------------------------------
// Static option lists
// ---------------------------------------------------------------------------

const OCCUPANCY_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "A-1", label: "A-1 — Assembly, fixed seating" },
  { value: "A-2", label: "A-2 — Assembly, food & drink" },
  { value: "A-3", label: "A-3 — Assembly, worship/rec" },
  { value: "A-4", label: "A-4 — Assembly, indoor sport" },
  { value: "A-5", label: "A-5 — Assembly, outdoor" },
  { value: "B", label: "B — Business / office" },
  { value: "E", label: "E — Educational" },
  { value: "F-1", label: "F-1 — Factory, moderate" },
  { value: "F-2", label: "F-2 — Factory, low hazard" },
  { value: "H-1", label: "H-1 — Detonation hazard" },
  { value: "H-2", label: "H-2 — Deflagration / accelerated burning" },
  { value: "H-3", label: "H-3 — Physical hazard, readily combustible" },
  { value: "H-4", label: "H-4 — Health hazard" },
  { value: "H-5", label: "H-5 — Semiconductor fab / R&D HPM" },
  { value: "I-1", label: "I-1 — Institutional, supervised residential" },
  { value: "I-2", label: "I-2 — Institutional, medical care" },
  { value: "I-3", label: "I-3 — Institutional, detention" },
  { value: "I-4", label: "I-4 — Institutional, day care" },
  { value: "M", label: "M — Mercantile" },
  { value: "R-1", label: "R-1 — Residential, transient" },
  { value: "R-2", label: "R-2 — Residential, apartments" },
  { value: "R-3", label: "R-3 — Residential, 1–2 family" },
  { value: "R-4", label: "R-4 — Residential, assisted" },
  { value: "S-1", label: "S-1 — Storage, moderate" },
  { value: "S-2", label: "S-2 — Storage, low hazard" },
  { value: "U", label: "U — Utility / miscellaneous" },
];

const CONSTRUCTION_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "I-A", label: "Type I-A (most fire-resistive)" },
  { value: "I-B", label: "Type I-B" },
  { value: "II-A", label: "Type II-A" },
  { value: "II-B", label: "Type II-B" },
  { value: "III-A", label: "Type III-A" },
  { value: "III-B", label: "Type III-B" },
  { value: "IV", label: "Type IV (heavy timber)" },
  { value: "V-A", label: "Type V-A" },
  { value: "V-B", label: "Type V-B (least fire-resistive)" },
];

const SPRINKLER_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "unknown", label: "Unknown" },
  { value: "none", label: "None (unsprinklered)" },
  { value: "partial", label: "Partial" },
  { value: "full", label: "Full (NFPA 13)" },
];

const MIXED_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "unknown", label: "Unknown / not applicable" },
  { value: "single", label: "Single occupancy" },
  { value: "non_separated", label: "Non-separated occupancies" },
  { value: "separated", label: "Separated occupancies" },
];

const SMOKE_CONTROL_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "none-required", label: "None — exempt under code" },
  { value: "passive", label: "Passive (compartmentation only)" },
  { value: "active", label: "Active mechanical exhaust" },
  { value: "engineered", label: "Engineered, special-design analysis" },
];

const HAZMAT_STORAGE_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "exempt", label: "Below MAQ — exempt amounts only" },
  { value: "cabinet", label: "Approved cabinets / safety bins" },
  { value: "room", label: "Dedicated control area / hazmat room" },
  { value: "outdoor", label: "Outdoor storage area" },
  { value: "h-occupancy", label: "Group H occupancy required" },
];

// ---------------------------------------------------------------------------
// Predicates
// ---------------------------------------------------------------------------

function isHighRise(s: ParFormState): boolean {
  // SBC and IBC both treat 75 ft (≈ 23 m) as the high-rise threshold.
  // Stories ≥ 6 is a useful secondary indicator when height isn't filled.
  const heightFt = parseFloat(s.height_ft);
  if (Number.isFinite(heightFt) && heightFt >= 75) return true;
  const stories = parseInt(s.stories, 10);
  if (Number.isFinite(stories) && stories >= 6) return true;
  return false;
}

function occupancyStartsWith(s: ParFormState, prefix: string): boolean {
  return s.occupancy.startsWith(prefix);
}

/** True when the chosen project_type wants the given §B field. The
 * default ``unknown`` returns true for everything (legacy behaviour). */
export function projectTypeShowsField(s: ParFormState, fieldId: string): boolean {
  const pt = (s.facts[PAR_FACT_KEYS.PROJECT_TYPE] as ProjectType) || "unknown";
  return PROJECT_TYPE_VISIBLE_B_FIELDS[pt].includes(fieldId);
}

const PROJECT_TYPE_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "unknown", label: PROJECT_TYPE_LABELS.unknown },
  { value: "new_building_commercial", label: PROJECT_TYPE_LABELS.new_building_commercial },
  { value: "new_building_residential", label: PROJECT_TYPE_LABELS.new_building_residential },
  { value: "renovation", label: PROJECT_TYPE_LABELS.renovation },
  { value: "tenant_fitout", label: PROJECT_TYPE_LABELS.tenant_fitout },
  { value: "master_plan", label: PROJECT_TYPE_LABELS.master_plan },
  { value: "site_infrastructure", label: PROJECT_TYPE_LABELS.site_infrastructure },
  { value: "special_structure", label: PROJECT_TYPE_LABELS.special_structure },
];

const DRAWING_STATUS_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "S1", label: "S1 — Suitable for coordination" },
  { value: "S2", label: "S2 — Suitable for information" },
  { value: "S3", label: "S3 — Suitable for review & comment" },
  { value: "S4", label: "S4 — Suitable for stage approval" },
  { value: "S5", label: "S5 — Suitable for tender" },
  { value: "S6", label: "S6 — Suitable for construction" },
  { value: "AB", label: "As-built" },
];

const DESIGN_PHASE_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "concept", label: "Concept" },
  { value: "schematic", label: "Schematic Design" },
  { value: "dd", label: "Detailed Design (DD)" },
  { value: "cd", label: "Construction Documents (CD)" },
  { value: "tender", label: "Tender" },
  { value: "construction", label: "Construction / IFC" },
  { value: "as_built", label: "As-built" },
];

const RISK_CATEGORY_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "I", label: "I — Low hazard to human life on failure" },
  { value: "II", label: "II — Standard occupancies" },
  { value: "III", label: "III — Substantial hazard (assembly > 300, schools, etc.)" },
  { value: "IV", label: "IV — Essential facilities (hospitals, fire stations, etc.)" },
];

const SEISMIC_DESIGN_CATEGORY_OPTIONS: ReadonlyArray<ParFieldOption> = [
  { value: "", label: "Select…" },
  { value: "A", label: "A" },
  { value: "B", label: "B" },
  { value: "C", label: "C" },
  { value: "D", label: "D" },
  { value: "E", label: "E" },
  { value: "F", label: "F" },
];

// ---------------------------------------------------------------------------
// Field schema
// ---------------------------------------------------------------------------

export const PAR_FIELDS: ReadonlyArray<ParField> = [
  // ──────────────────────────────────────────────────────────────────────
  // §A — Project Header (cover-sheet data, AI-extractable)
  // Most of these fields land on the cover sheet of any commercial
  // submission. They were missing from the original PAR so the
  // completeness score never reflected what the AI actually read.
  // ──────────────────────────────────────────────────────────────────────
  {
    id: PAR_FACT_KEYS.PROJECT_TYPE,
    label: "Project type",
    hint: "What kind of project this is. Drives which §B fields apply — a master plan doesn't need 'sprinkler status', a renovation has different question shape than new construction.",
    type: "select",
    options: PROJECT_TYPE_OPTIONS,
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety", "structural", "mechanical", "accessibility"],
    required_when_visible: true,
  },
  {
    id: PAR_FACT_KEYS.PROJECT_NAME,
    label: "Project name",
    hint: "Cover-sheet project title.",
    type: "text",
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },
  {
    id: PAR_FACT_KEYS.PROJECT_LOCATION,
    label: "Project location",
    hint: "City, region, or full address.",
    type: "text",
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },
  {
    id: PAR_FACT_KEYS.JURISDICTION,
    label: "Authority Having Jurisdiction (AHJ)",
    hint: "The local authority enforcing the code (e.g. Riyadh Municipality, NEOM, RCJY).",
    type: "text",
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety"],
  },
  {
    id: PAR_FACT_KEYS.APPLICABLE_CODES,
    label: "Applicable codes",
    hint: "Pick the regulation packs the agent should review against. Sourced live from your Knowledge Hub — the agent only loads requirements from packs you select here.",
    type: "text",  // rendered as a custom multi-select in the form
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety", "structural", "mechanical", "accessibility"],
    required_when_visible: true,
  },
  {
    id: PAR_FACT_KEYS.ARCHITECT_OF_RECORD,
    label: "Architect of Record",
    type: "text",
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety"],
  },
  {
    id: PAR_FACT_KEYS.MEP_ENGINEER,
    label: "MEP engineer",
    type: "text",
    section: "project-header",
    visible: () => true,
    needed_by: ["mechanical", "electrical"],
  },
  {
    id: PAR_FACT_KEYS.STRUCTURAL_ENGINEER,
    label: "Structural engineer",
    type: "text",
    section: "project-header",
    visible: () => true,
    needed_by: ["structural"],
  },
  {
    id: PAR_FACT_KEYS.DRAWING_STATUS,
    label: "Drawing status",
    hint: "Document suitability per the issue stamp (S2 = information, S3 = review, S4 = stage approval, S5 = tender, S6 = construction).",
    type: "select",
    options: DRAWING_STATUS_OPTIONS,
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety"],
  },
  {
    id: PAR_FACT_KEYS.DESIGN_PHASE,
    label: "Design phase",
    type: "select",
    options: DESIGN_PHASE_OPTIONS,
    section: "project-header",
    visible: () => true,
    needed_by: ["fire-life-safety"],
  },
  {
    id: PAR_FACT_KEYS.SEISMIC_DESIGN_CATEGORY,
    label: "Seismic design category",
    hint: "Per SBC 301 / IBC §1613 — based on site class + mapped spectral parameters.",
    type: "select",
    options: SEISMIC_DESIGN_CATEGORY_OPTIONS,
    section: "project-header",
    visible: () => true,
    needed_by: ["structural"],
  },
  {
    id: PAR_FACT_KEYS.DESIGN_WIND_SPEED_KMH,
    label: "Design wind speed (km/h)",
    type: "number",
    min: 0,
    max: 400,
    step: 1,
    section: "project-header",
    visible: () => true,
    needed_by: ["structural"],
  },
  {
    id: PAR_FACT_KEYS.RISK_CATEGORY,
    label: "Risk category",
    hint: "Per IBC Table 1604.5 — drives importance factors and wind/seismic loads.",
    type: "select",
    options: RISK_CATEGORY_OPTIONS,
    section: "project-header",
    visible: () => true,
    needed_by: ["structural"],
  },

  // ──────────────────────────────────────────────────────────────────────
  // §B — Code Applicability (the original PAR scope)
  // Occupancy — always-on
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "occupancy",
    label: "Primary occupancy classification",
    hint: "The primary use of the building. Drives most downstream code scoping.",
    type: "select",
    options: OCCUPANCY_OPTIONS,
    section: "occupancy",
    visible: () => true,
    needed_by: ["fire-life-safety", "structural", "mechanical", "accessibility"],
    required_when_visible: true,
  },
  {
    id: "mixed_occupancy_method",
    label: "Mixed-occupancy method",
    hint: "How multiple occupancies are treated when present.",
    type: "select",
    options: MIXED_OPTIONS,
    section: "occupancy",
    visible: () => true,
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },

  // ──────────────────────────────────────────────────────────────────────
  // Group A detail — appears when occupancy starts with A
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "fact_assembly_occupant_load",
    label: "Total occupant load",
    hint: "Number of occupants per the egress capacity calculation. Drives required exits, panic hardware, and emergency lighting.",
    type: "number",
    min: 0,
    step: 1,
    section: "occupancy-detail",
    visible: (s) => occupancyStartsWith(s, "A"),
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },
  {
    id: "fact_assembly_fixed_seating",
    label: "Fixed seating provided",
    hint: "Affects egress calculations and aisle requirements (IBC 1029).",
    type: "boolean",
    section: "occupancy-detail",
    visible: (s) => occupancyStartsWith(s, "A"),
    needed_by: ["fire-life-safety"],
  },

  // ──────────────────────────────────────────────────────────────────────
  // Group H detail — appears when occupancy starts with H or hazmat flag is on
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "fact_hazmat_h_subgroup",
    label: "H sub-group",
    hint: "Hazardous-occupancy sub-classification per IBC/SBC Chapter 4.",
    type: "select",
    options: [
      { value: "", label: "Select…" },
      { value: "H-1", label: "H-1 (detonation)" },
      { value: "H-2", label: "H-2 (deflagration)" },
      { value: "H-3", label: "H-3 (combustion / oxidizers)" },
      { value: "H-4", label: "H-4 (health hazard)" },
      { value: "H-5", label: "H-5 (HPM)" },
    ],
    section: "occupancy-detail",
    visible: (s) => occupancyStartsWith(s, "H"),
    needed_by: ["fire-life-safety", "mechanical"],
    required_when_visible: true,
  },
  {
    id: "fact_hazmat_control_areas",
    label: "Number of control areas",
    hint: "Each control area can hold its own MAQ. Affects allowable hazmat quantity per floor.",
    type: "number",
    min: 0,
    step: 1,
    section: "occupancy-detail",
    visible: (s) => occupancyStartsWith(s, "H"),
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },

  // ──────────────────────────────────────────────────────────────────────
  // Group I detail
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "fact_institutional_patient_count",
    label: "Patient / resident count",
    hint: "Drives smoke compartment sizing and staffing assumptions.",
    type: "number",
    min: 0,
    step: 1,
    section: "occupancy-detail",
    visible: (s) => occupancyStartsWith(s, "I"),
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },
  {
    id: "fact_institutional_ambulatory",
    label: "Patients are ambulatory",
    hint: "Non-ambulatory care triggers stricter compartmentation and defend-in-place requirements (Chapter 4).",
    type: "boolean",
    section: "occupancy-detail",
    visible: (s) => s.occupancy === "I-2" || s.occupancy === "I-1",
    needed_by: ["fire-life-safety"],
  },

  // ──────────────────────────────────────────────────────────────────────
  // Group R detail
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "fact_residential_dwelling_units",
    label: "Dwelling unit count",
    hint: "Number of independent dwelling units. Drives accessibility scoping and unit-separation ratings.",
    type: "number",
    min: 0,
    step: 1,
    section: "occupancy-detail",
    visible: (s) => occupancyStartsWith(s, "R"),
    needed_by: ["fire-life-safety", "accessibility"],
    required_when_visible: true,
  },

  // ──────────────────────────────────────────────────────────────────────
  // Construction — always-on
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "construction_type",
    label: "Construction type",
    hint: "IBC/SBC construction type — sets the fire-resistance ratings of structural elements.",
    type: "select",
    options: CONSTRUCTION_OPTIONS,
    section: "construction",
    visible: () => true,
    needed_by: ["fire-life-safety", "structural"],
    required_when_visible: true,
  },
  {
    id: "stories",
    label: "Stories above grade",
    hint: "Counts above the grade plane. ≥ 6 stories is one of the high-rise triggers.",
    type: "number",
    min: 0,
    step: 1,
    section: "construction",
    visible: () => true,
    needed_by: ["fire-life-safety", "structural"],
    required_when_visible: true,
  },
  {
    id: "height_ft",
    label: "Building height (ft)",
    hint: "Measured per code. ≥ 75 ft (≈ 23 m) makes this a high-rise.",
    type: "number",
    min: 0,
    step: 0.5,
    section: "construction",
    visible: () => true,
    needed_by: ["fire-life-safety", "structural"],
    required_when_visible: true,
  },
  {
    id: "area_sqft",
    label: "Gross area (sq ft)",
    hint: "Used for allowable-area checks per Chapter 5.",
    type: "number",
    min: 0,
    step: 100,
    section: "construction",
    visible: () => true,
    needed_by: ["fire-life-safety", "structural"],
    required_when_visible: true,
  },

  // ──────────────────────────────────────────────────────────────────────
  // Fire — always-on
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "sprinklered",
    label: "Sprinkler protection",
    hint: "Sprinkler scope changes allowable area, height, and egress.",
    type: "select",
    options: SPRINKLER_OPTIONS,
    section: "fire",
    visible: () => true,
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },
  {
    id: "fire_separation_ft",
    label: "Fire separation distance (ft)",
    hint: "Distance from exterior wall to lot line, centreline of street, or assumed imaginary line.",
    type: "number",
    min: 0,
    step: 0.5,
    section: "fire",
    visible: () => true,
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },
  {
    id: "hazardous_materials",
    label: "Hazardous materials present",
    hint: "Tick if the project stores or uses materials whose quantities approach Group H MAQ. Triggers hazmat-detail questions below.",
    type: "boolean",
    section: "fire",
    visible: () => true,
    needed_by: ["fire-life-safety"],
  },

  // ──────────────────────────────────────────────────────────────────────
  // High-rise detail — appears when height ≥ 75 ft or stories ≥ 6
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "fact_highrise_emergency_power",
    label: "Standby emergency power provided",
    hint: "High-rise buildings must have standby power for life-safety systems (lighting, fire pumps, elevators).",
    type: "boolean",
    section: "high-rise",
    visible: isHighRise,
    needed_by: ["fire-life-safety", "electrical"],
    required_when_visible: true,
  },
  {
    id: "fact_highrise_smoke_control",
    label: "Smoke-control system",
    hint: "Required strategy for smoke management in high-rise occupancies.",
    type: "select",
    options: SMOKE_CONTROL_OPTIONS,
    section: "high-rise",
    visible: isHighRise,
    needed_by: ["fire-life-safety", "mechanical"],
    required_when_visible: true,
  },
  {
    id: "fact_highrise_fire_command_center",
    label: "Fire command center provided",
    hint: "Dedicated room for fire department operations (Chapter 4 / 911).",
    type: "boolean",
    section: "high-rise",
    visible: isHighRise,
    needed_by: ["fire-life-safety"],
  },

  // ──────────────────────────────────────────────────────────────────────
  // Hazmat detail — appears when hazardous_materials = true (independent
  // of whether the occupancy is Group H — most non-H buildings store some
  // amount of hazmat under exempt thresholds)
  // ──────────────────────────────────────────────────────────────────────
  {
    id: "fact_hazmat_categories",
    label: "Hazmat categories present",
    hint: "Comma-separated: flammable liquid, oxidizer, corrosive, toxic, etc.",
    type: "text",
    section: "hazmat-detail",
    visible: (s) => s.hazardous_materials,
    needed_by: ["fire-life-safety", "mechanical"],
    required_when_visible: true,
  },
  {
    id: "fact_hazmat_storage_method",
    label: "Hazmat storage method",
    hint: "How the materials are stored / contained on site.",
    type: "select",
    options: HAZMAT_STORAGE_OPTIONS,
    section: "hazmat-detail",
    visible: (s) => s.hazardous_materials,
    needed_by: ["fire-life-safety"],
    required_when_visible: true,
  },
];

// ---------------------------------------------------------------------------
// Section metadata for the layout
// ---------------------------------------------------------------------------

export type SectionMeta = {
  id: ParSection;
  title: string;
  description?: string;
};

export const SECTIONS: ReadonlyArray<SectionMeta> = [
  {
    id: "project-header",
    title: "Project header",
    description:
      "Cover-sheet metadata. Asif fills these from the design package on upload — review and correct anything that's wrong.",
  },
  {
    id: "occupancy",
    title: "Occupancy",
    description: "What kind of building this is. Drives nearly every downstream check.",
  },
  {
    id: "construction",
    title: "Construction & dimensions",
    description: "Type, height, stories, area — sets fire-resistance and allowable-area baselines.",
  },
  {
    id: "fire",
    title: "Fire & egress",
    description: "Sprinkler protection, fire separation, hazmat presence.",
  },
  {
    id: "occupancy-detail",
    title: "Occupancy-specific detail",
    description: "Fields that appear based on the occupancy you selected.",
  },
  {
    id: "high-rise",
    title: "High-rise systems",
    description: "Required because the building is ≥ 75 ft (or ≥ 6 stories above grade).",
  },
  {
    id: "hazmat-detail",
    title: "Hazardous materials detail",
    description: "Required because hazardous materials are present.",
  },
  {
    id: "ai-suggested",
    title: "Project-specific facts (AI-suggested)",
    description:
      "Extra questions the AI proposed after reading your design + context. Each one is tied to a specific clue it found in the uploaded materials.",
  },
];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

export function fieldValue(
  state: ParFormState,
  field: ParField,
): string | number | boolean | string[] | null {
  // Core columns are read directly off state; conditional fields live
  // in state.facts under the field id. The applicable_codes meta field
  // stores ``string[]`` (folder ids) — every other field is scalar.
  const id = field.id;
  if (id in state && id !== "facts") {
    // @ts-expect-error — runtime narrowing on a discriminated key.
    return state[id];
  }
  const fromFacts = state.facts[id];
  if (fromFacts !== undefined) return fromFacts;
  return field.type === "boolean" ? false : "";
}

export function isFieldFilled(state: ParFormState, field: ParField): boolean {
  const v = fieldValue(state, field);
  if (Array.isArray(v)) return v.length > 0;
  if (typeof v === "boolean") {
    // The project-type "unknown" sentinel and the sprinklered/mixed
    // "unknown" enum are treated as unfilled in the string branch
    // above. Other booleans (e.g. hazardous_materials) count as
    // answered the moment the user commits a value.
    return true;
  }
  if (typeof v === "number") return Number.isFinite(v);
  if (typeof v === "string") {
    const trimmed = v.trim();
    if (!trimmed) return false;
    if (
      field.id === "sprinklered" ||
      field.id === "mixed_occupancy_method" ||
      field.id === PAR_FACT_KEYS.PROJECT_TYPE
    ) {
      return trimmed !== "unknown";
    }
    return true;
  }
  return v != null;
}

/** Visible fields that block completeness for a given discipline.
 *
 * The dynamic AI-proposed fields contribute to discipline readiness too —
 * pass `state.dynamicSpecs` so the readiness numbers reflect what the
 * AI considered project-relevant, not just the static schema.
 */
export function disciplineRequiredFields(
  state: ParFormState,
  discipline: Discipline,
): ParField[] {
  const merged = withDynamicFields(PAR_FIELDS, state.dynamicSpecs ?? []);
  return merged.filter(
    (f) =>
      f.needed_by.includes(discipline) &&
      f.required_when_visible &&
      f.visible(state),
  );
}

export type DisciplineReadiness = {
  discipline: Discipline;
  filled: number;
  total: number;
  missing: string[];
  ready: boolean;
};

export function disciplineReadiness(
  state: ParFormState,
): DisciplineReadiness[] {
  const disciplines: Discipline[] = [
    "fire-life-safety",
    "structural",
    "mechanical",
    "electrical",
    "accessibility",
  ];
  return disciplines.map((discipline) => {
    const fields = disciplineRequiredFields(state, discipline);
    const filled = fields.filter((f) => isFieldFilled(state, f));
    const missing = fields
      .filter((f) => !isFieldFilled(state, f))
      .map((f) => f.label);
    return {
      discipline,
      filled: filled.length,
      total: fields.length,
      missing,
      ready: missing.length === 0 && fields.length > 0,
    };
  });
}

/** Currently-visible required fields whose value is empty.
 *
 * Includes both static schema fields AND any AI-proposed dynamic
 * fields the reviewer hasn't filled yet — so the "fields still empty"
 * banner accurately reflects everything the form is asking for.
 *
 * §B core fields are also gated by the chosen project type: a master
 * plan doesn't need "is the building sprinklered?", a renovation has
 * a different question shape than new construction. Without this gate
 * the form would scream about missing fields that don't apply.
 */
export function visibleMissingFields(state: ParFormState): string[] {
  const merged = withDynamicFields(PAR_FIELDS, state.dynamicSpecs ?? []);
  return merged
    .filter((f) => {
      if (!f.required_when_visible) return false;
      if (!f.visible(state)) return false;
      // Project-type filter — applies to the original §B fields only
      // (their ids appear in PROJECT_TYPE_VISIBLE_B_FIELDS). §A header
      // fields and dynamic AI fields aren't subject to this gate.
      const isCoreB = (
        Object.values(PROJECT_TYPE_VISIBLE_B_FIELDS).flat() as string[]
      ).includes(f.id);
      if (isCoreB && !projectTypeShowsField(state, f.id)) return false;
      return !isFieldFilled(state, f);
    })
    .map((f) => f.label);
}

/**
 * Section-weighted completeness score. Replaces the flat-percentage
 * score that conflated "missing the architect's name" with "haven't
 * decided mixed-occupancy method yet". §A is mostly auto-fillable
 * from the cover sheet; §B is reviewer judgment; §C only applies
 * when conditional triggers fire.
 */
export function sectionWeightedCompleteness(state: ParFormState): {
  pct: number;
  sections: Array<{ id: string; label: string; pct: number; weight: number }>;
} {
  const merged = withDynamicFields(PAR_FIELDS, state.dynamicSpecs ?? []);
  const sectionWeights: Record<string, number> = {
    "project-header": 0.25,
    occupancy: 0.20,
    construction: 0.15,
    fire: 0.15,
    "occupancy-detail": 0.08,
    "high-rise": 0.05,
    "hazmat-detail": 0.05,
    "project-context": 0.05,
    "ai-suggested": 0.02,
  };

  const sections: Array<{ id: string; label: string; pct: number; weight: number }> = [];
  let totalWeight = 0;
  let weightedScore = 0;

  for (const [sectionId, weight] of Object.entries(sectionWeights)) {
    const fields = merged.filter((f) => {
      if (f.section !== sectionId) return false;
      if (!f.visible(state)) return false;
      const isCoreB = (
        Object.values(PROJECT_TYPE_VISIBLE_B_FIELDS).flat() as string[]
      ).includes(f.id);
      if (isCoreB && !projectTypeShowsField(state, f.id)) return false;
      return true;
    });
    if (fields.length === 0) continue;
    const filled = fields.filter((f) => isFieldFilled(state, f));
    const pct = filled.length / fields.length;
    sections.push({
      id: sectionId,
      label: SECTION_LABELS[sectionId] || sectionId,
      pct,
      weight,
    });
    totalWeight += weight;
    weightedScore += pct * weight;
  }

  const pct = totalWeight > 0 ? weightedScore / totalWeight : 0;
  return { pct: Math.round(pct * 100) / 100, sections };
}

const SECTION_LABELS: Record<string, string> = {
  "project-header": "Project header",
  occupancy: "Occupancy",
  construction: "Construction",
  fire: "Fire & life safety",
  "occupancy-detail": "Occupancy detail",
  "high-rise": "High-rise",
  "hazmat-detail": "Hazmat detail",
  "project-context": "Project context",
  "ai-suggested": "AI-suggested",
};

// ---------------------------------------------------------------------------
// Dynamic-field state helpers
// ---------------------------------------------------------------------------

/** Reserved keys we hide inside additional_facts so the AI's spec
 * list and per-field evidence ride along with the saved PAR without
 * needing a DB migration. */
export const RESERVED_FACT_KEYS = ["_dynamic_fields", "_field_evidence"] as const;

export function isReservedFactKey(key: string): boolean {
  return key.startsWith("_");
}

// ---------------------------------------------------------------------------
// AI-suggested dynamic fields
// ---------------------------------------------------------------------------

/**
 * Convert one AI-proposed dynamic field spec into the same `ParField`
 * shape the form already knows how to render. The result is
 * deliberately always-visible — once the LLM has decided this field
 * is relevant given what it saw in the design + context, the answer
 * is part of the project's PAR until the user removes it.
 *
 * Reasoning + evidence (`why_it_matters`, `evidence_pages`) flow
 * through as runtime metadata the form looks up by id rather than
 * extending the static `ParField` type for what's purely AI output.
 */
export function dynamicFieldToParField(spec: DynamicParField): ParField {
  const validDisciplines = new Set<Discipline>([
    "fire-life-safety",
    "structural",
    "mechanical",
    "electrical",
    "accessibility",
  ]);
  const needed_by = (spec.needed_by || [])
    .filter((d): d is Discipline => validDisciplines.has(d as Discipline));

  // Map the AI's field type to the form's renderer.
  const type: ParFieldType = ((): ParFieldType => {
    if (spec.type === "number") return "number";
    if (spec.type === "boolean") return "boolean";
    if (spec.type === "select") return "select";
    return "text";
  })();

  const options =
    type === "select" && spec.options.length > 0
      ? [{ value: "", label: "Select…" }, ...spec.options]
      : undefined;

  // Append the unit to the hint so the user sees "in feet" without us
  // having to invent a separate unit chip.
  const why = spec.why_it_matters?.trim() || "";
  const unit = spec.unit?.trim() ? ` (${spec.unit.trim()})` : "";
  const hint = why ? `${why}${unit}`.trim() : unit.trim();

  return {
    id: spec.id,
    label: spec.label,
    hint: hint || undefined,
    type,
    options,
    section: "ai-suggested",
    visible: () => true,
    needed_by: needed_by.length > 0 ? needed_by : ["fire-life-safety"],
    required_when_visible: spec.required,
  };
}

/**
 * Combine the static schema with the AI-proposed fields, de-duping by
 * id. The static schema wins on conflicts so we never accidentally
 * mask a curated field with an AI guess that happens to share a name.
 */
export function withDynamicFields(
  base: ReadonlyArray<ParField>,
  specs: ReadonlyArray<DynamicParField>,
): ParField[] {
  const known = new Set(base.map((f) => f.id));
  const extras: ParField[] = [];
  for (const spec of specs) {
    if (known.has(spec.id)) continue;
    extras.push(dynamicFieldToParField(spec));
    known.add(spec.id);
  }
  return [...base, ...extras];
}
