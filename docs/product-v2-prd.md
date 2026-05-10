# ConstructIQ V2 — Product Plan & Accuracy Program

> **Status:** Draft for review — April 2026
> **Author:** Product
> **Mirror of:** `ConstructIQ-V2-Product-Plan.docx`

A compliance review platform built for design reviewers, project owners, and compliance engineers.

---

## 1. Executive Summary

ConstructIQ today is a functional alpha: a FastAPI + Next.js platform with a real hybrid retrieval stack (pgvector + BM25 + RRF + optional reranker), a deterministic review engine, grounded chat, and a usable operator UI. It works. It is not yet a tool that a senior design reviewer or compliance engineer would trust as a primary line of defense.

The gap between what we have and what V2 needs to be sits in three places:

- **Applicability.** The engine retrieves regulations without rigorously validating that they apply to the project at hand. Code scope — occupancy, construction type, height/area, sprinklered status, jurisdiction, code edition — is captured loosely or not at all, so downstream findings are often noise.
- **Grounding.** Issue synthesis trusts the LLM to not invent. There is no verifier that the cited clause actually says what the finding claims, and no link from a finding to a specific region of a drawing. Confidence is not calibrated.
- **Reviewer workflow.** The UX is built around "sessions" and does not reflect how a compliance reviewer actually works — projects with revisions, structured applicability, keyboard-first triage, defensible reports, and jurisdictional scoping.

V2 fixes these in order of leverage. The accuracy program is built around a Project Applicability Record (PAR), a structured jurisdiction + code-edition model, citation grounding verification in the synthesis loop, an evaluation harness, and calibrated confidence. The UX is rebuilt around projects, submissions, and a reviewer-grade triage workspace.

### 1.1 What success looks like

- A senior reviewer running a real submission through V2 reaches a defensible report faster than they would doing it by hand, with no more than 1 false positive per 20 findings at the "high" severity level.
- Every finding links to a specific code section and edition, a verifiable clause quote, and a drawing region or spec page. Every "does not apply" decision has an audit trail.
- The reviewer can triage an issue in under 5 seconds with the keyboard, including capturing a reason.
- Re-running a review on a new submission produces a clean diff: what was resolved, what is new, what is still open.
- Retrieval and synthesis accuracy are measurable against a versioned evaluation fixture set. Every release includes the eval report.

---

## 2. Context & Problem

Compliance review sits at the junction of regulatory text, design artifacts, and professional judgement. It is a workflow where being confidently wrong is worse than being slow.

### 2.1 Why this problem is hard

- **Regulatory context is fragmented.** A single project is governed by a base model code (IBC, NFPA, ASHRAE, etc.), a specific edition (2018, 2021, 2024), and a jurisdictional overlay with local amendments (California CBC, Florida FBC, NYC, Seattle, Chicago). Citing the wrong edition is a silent correctness failure.
- **Applicability is non-trivial.** Whether IBC Chapter 10 applies at all depends on occupancy classification (A-1 through U), construction type (Type I-A through V-B), height, area, sprinkler status (fully, partially, unsprinklered), mixed-occupancy method (separated vs. non-separated), and fire-separation distance. Without structured applicability, retrieval returns noise.
- **Evidence lives in drawings, not prose.** Compliance is evaluated against sheets: floor plans, life-safety plans, sections, details, schedules. Plain-text extraction from a PDF is often a poor proxy for what is actually drawn.
- **Trust is fragile.** A reviewer who sees two false positives in the first five findings will stop trusting the tool. Conservative synthesis beats confident hallucination every time.

### 2.2 Why now

Three capabilities have matured enough to make a reviewer-grade product plausible in 2026: dense retrieval at quality (OpenAI text-embedding-3 and equivalents), LLMs that can follow schema-constrained tool use with low hallucination at low temperature (Claude Opus 4.x, GPT-4.1), and pgvector + tsvector as a commodity hybrid search backbone. We have all three in the stack already. What we are missing is the product discipline around them.

---

## 3. Primary Personas

V2 is designed around three user archetypes. All three use the product; **Design Reviewer is the primary** — the UI and accuracy program optimize for their workflow first.

### 3.1 Primary — "Dana" the Design Reviewer

- **Role.** Senior plan reviewer at a third-party compliance firm or an AHJ. 15–30 years of experience. Often a licensed architect or engineer. May specialize (fire-life-safety, accessibility, structural).
- **Volume.** Reviews 4–20 projects per week. A typical project has 20–200 drawing sheets plus a specifications book.
- **Tools today.** Bluebeam Revu (markup), the printed or PDF code, internal reviewer checklists in Excel, email/Teams for comments, Deltek Vantagepoint or Ajera for time tracking.
- **Values.** Defensibility (every finding has to survive a pushback from the design team). Throughput. Memory ("we decided this was fine last submission"). Keyboard efficiency. A report she can sign her name to.
- **Hates.** Being told a rule applies when it does not. Losing a comment. Re-keying the same information. Tools that look impressive but miss things a junior reviewer would catch.

### 3.2 Secondary — "Owen" the Project Owner

- **Role.** Owner's rep, development manager, or institutional owner's compliance lead. Does not do line-by-line review but is accountable for what gets submitted and approved.
- **Values.** Visibility across projects. Summary reports. Confidence that the submitted package will clear review on the first attempt. Time and cost implications of open findings.
- **Hates.** Surprises late in the process. Reports written in reviewer-speak he cannot hand to a contractor.

### 3.3 Tertiary — "Casey" the Compliance Engineer

- **Role.** In-house compliance or life-safety engineer at an AE firm. Reviews their own team's work before external submission. May maintain internal compliance knowledge.
- **Values.** Self-check iteration speed. A scratchpad for exploring "what if." Evidence that the team has addressed prior comments. Reusable templates for typical project types.
- **Hates.** Rework because of sloppy early-stage checks. Rules that look right for a hospital applied to an office building.

---

## 4. Jobs to Be Done

### 4.1 Dana (Design Reviewer) — core jobs

1. When I start a new review, I want to confirm code scope (jurisdiction, edition, occupancy, construction type) before anything else, so I know the rules of engagement and I do not waste time on findings outside scope.
2. When I work through a submission, I want to see findings ordered by what will actually require redesign vs. informational, so I can triage efficiently.
3. When I look at a finding, I want to see the code clause, the evidence from the drawing, and the reasoning side-by-side, so I can confirm or reject in seconds without context-switching.
4. When I reject a finding, I want to capture the reason in one keystroke, so next time the tool does not re-raise it.
5. When I get a revised submission, I want a diff: what was resolved, what is new, what is still open, so I focus my time on changes and do not re-review unchanged scope.
6. When I am done, I want to export a report with my firm's branding, my name, and a clean citation list, so I can deliver it.

### 4.2 Owen (Owner) — core jobs

1. When I look at a project, I want a one-page view of risk: severity mix, open findings, where we are in review, so I can see if we will clear on first pass.
2. When I look across projects, I want to see which ones are stuck and why, so I can unblock them.

### 4.3 Casey (Compliance Engineer) — core jobs

1. When my team finishes a design package, I want to run it through the tool and get a punch list I can hand back to the team before external submission.
2. When I find a firm-specific interpretation, I want to capture it so future reviews incorporate it.

---

## 5. Current-State Audit

### 5.1 What works

- Hybrid retrieval is real. pgvector + BM25 + RRF + optional reranker with pluggable OpenAI embeddings (hashed fallback). Postgres path and Python-fallback path. Covered by tests.
- Deterministic review pipeline with separable stages: classifier, applicability planner, retriever, evidence matcher, synthesizer, verifier. Modular enough to improve piece-by-piece.
- Ingestion supports text-based and scanned PDFs (vision LLM extraction for scanned). Requirements are extracted and stored separately from raw chunks.
- Grounded chat answers questions using retrieved KB content with citations.
- Basic operator UI: dashboard, KB admin, session setup, review workspace, settings. Functional for demonstration.

### 5.2 What is broken or missing

**Data model**

- No Project entity above Session. A single long-lived project with multiple submissions/revisions cannot be represented.
- No Submission/Revision versioning. Cannot diff submissions.
- No structured ApplicabilityRecord.
- No Jurisdiction or CodeEdition entities. KbFolder has free-text `code_family` and `version`.
- No issue-decision audit trail.
- No reviewer comment thread on findings.
- No report versioning. Runs are not the same thing as reports.

**Review engine**

- Applicability planner generates hardcoded query strings by discipline. It does not check whether a requirement actually applies to project facts.
- Classifier is substring keyword matching.
- Issue synthesis calls the LLM and trusts the output. There is no verifier that the synthesized claim is grounded in the supplied regulation text.
- Confidence is coarse (0.72 with evidence, 0.46 without) and not calibrated against any ground truth.
- Evidence matching is keyword-regex.

**UX**

- Dashboard is a session list. No project grouping, no filters, no pagination.
- Session detail does not show an applicability header.
- Review workspace shows issues but has no keyboard-first triage, no accept/dismiss with reason, no diff across submissions, no inline commenting.
- KB admin has no jurisdiction/edition picker, no version history view.
- No drawing viewer with sheet/region awareness.

**Accuracy tooling**

- No evaluation fixture set. No precision/recall numbers.
- No citation grounding verifier.
- No tool-use calls for structured clause lookup.
- No code-edition awareness at retrieval time.

---

## 6. V2 Design Principles

Ranked: higher beats lower when in conflict.

1. **Defensibility over throughput.** A finding that cannot be defended is worse than no finding. When in doubt, the system marks "needs more info."
2. **Applicability is a first-class artifact.** The PAR must be filled in enough to scope retrieval before findings are synthesized.
3. **Keyboard-first, mouse-second.** Triage in under five seconds with the keyboard. `j/k` move, `a` accept, `d` dismiss, `n` needs-info, `,` comment, `/` search, `?` shortcuts.
4. **Plain language, reviewer vocabulary.** No invented terminology.
5. **Conservative by default.** Low-temp LLM calls, structured tool use, mandatory clause-quote grounding, demote-on-fail verifier.
6. **Everything is versioned.** Projects → Submissions → Reviews → Reports. Findings have a decision history.
7. **Performance is a feature.** Findings list loads in <500ms for up to 2,000 findings; drawing viewer loads active sheet in <2s.

---

## 7. Information Architecture

### 7.1 Top-level navigation

- **Home** — reviewer queue (submissions assigned to me, sorted by SLA).
- **Projects** — filterable by status/phase/reviewer/jurisdiction/occupancy.
- **Knowledge Base** — code families, editions, jurisdictional overlays, standards, firm interpretations.
- **Evaluation** — accuracy reports, fixture set, regression history (admin).
- **Admin** — system config, re-embed, user and org settings.

### 7.2 Project hierarchy

- A **Project** has: name, address, jurisdiction, code edition, phase (schematic/DD/CD/permit/bidding/CA), owner, design team, project team.
- Each Project contains 1..N **Submissions**. A Submission has: label (S-001…), date received, files, a **PAR**, status (preprocessing / questions ready / in review / reviewed / withdrawn).
- Each Submission contains 1..N **Reviews** (engine runs).
- Each Submission has 0..N **Reports** (versioned deliverables).

### 7.3 Entity map

| Entity | Key fields | Purpose |
|---|---|---|
| Project | name, address, jurisdiction_id, code_edition_id, phase, owner, members | Long-lived container |
| Submission | project_id, label, received_at, status, par_id | One design package version |
| ApplicabilityRecord (PAR) | occupancy, construction_type, sprinklered, height_ft, area_sqft, mixed_method, fire_separation_ft, additional_facts | Scopes retrieval and applicability |
| Review | submission_id, kb_scope, reviewer_id, started_at, stage, progress | One execution of the engine |
| Finding (issue) | review_id, clause_ref, severity, confidence, decision, decision_reason, decision_by, decision_at, evidence[] | Reviewer-grade finding |
| Report | submission_id, version, reviewer_id, generated_at, export_url | Versioned deliverable |
| Jurisdiction | code, name, parent, amendments_doc_id | Scopes code edition |
| CodeEdition | family (IBC/NFPA/…), year, jurisdiction_id | Tags chunks and requirements |

---

## 8. Key Screens & Flows

### 8.1 Reviewer Queue (Home)

Dana's landing page. Prioritized list of submissions assigned to her: project name, submission label, received date, SLA countdown, status, findings summary. Filter by jurisdiction/phase/status. Saved views. `j/k` to move, `enter` to open.

### 8.2 Project Overview

Project-level view. Header with project metadata and PAR summary ("Occupancy A-2 / Type II-B / Fully sprinklered / IBC 2021 + NYCBC 2022"). Tabs: Submissions, Knowledge Scope, Team, History, Settings.

### 8.3 Applicability Record (PAR) form

The single most important data-entry moment in the product. Structured fields with enumerations: Jurisdiction, Code Edition, Occupancy, Mixed occupancy method, Construction Type, Sprinklered, Height, Area, Fire separation distance, Hazardous materials. Each field explains why it matters. Show which retrieval queries are being emitted by the planner given the PAR — transparency builds trust.

### 8.4 Review Workspace

Triple-pane core of V2. Left: findings list, grouped by discipline, filterable. Center: active finding with tabs (Clause / Evidence / Reasoning / Comments / History). Right: drawing/document viewer pinned to the referenced sheet and region. Sticky header with PAR summary and progress. `j/k` to move; `a` accept; `d` dismiss (reason prompt); `n` needs-info; `c` comment; `/` search. Every decision writes an audit-trail entry.

### 8.5 Report Builder & Export

Header (firm branding, reviewer name, signature, date). Cover: PAR, executive summary, findings count by severity/discipline. Body: findings by discipline with clause, applicability reasoning, evidence, recommendation, status. Appendix: full citation list, methodology, tool version, eval metrics for the run. Preview, edit, include/exclude findings, sign, export as PDF or DOCX, archive version.

---

## 9. Accuracy Program

### 9.1 Failure-mode taxonomy

| Failure mode | What it looks like | Primary mitigation |
|---|---|---|
| Wrong code edition cited | Finding quotes 2018 IBC when project is 2021 IBC | Edition-tagged KB + PAR-scoped retrieval |
| Inapplicable rule fired | Hospital rule applied to an office | Structured PAR + applicability verifier |
| Fabricated clause | Clause text quoted but not in doc | Citation grounding verifier; LLM must quote verbatim; re-verify against source |
| Weak evidence linkage | Wrong sheet or region | Sheet-aware ingestion + evidence verifier + drawing OCR |
| False positive (noise) | Low-signal findings | Stricter verifier + calibrated confidence + dedup by clause+evidence |
| False negative (miss) | Known-applicable rule not flagged | Per-occupancy required-checks checklist |
| Overconfident rating | Shaky finding at 'high confidence' | Calibrate against labeled fixture set; require evidence + verifier-pass to exceed 0.7 |

### 9.2 Mitigations (engineering)

**9.2.1 Jurisdiction and code edition as first-class entities.** Every `KbDocumentVersion` tagged with `(code_family, edition_year, jurisdiction_id)`. Retrieval scoped to `(Project.code_edition_id + Project.jurisdiction amendments)`. A finding citing an out-of-scope chunk is a bug.

**9.2.2 Project Applicability Record.** Structured PAR replaces unstructured `SessionAnswers`. The applicability planner reads PAR and emits retrieval queries and applicability filters. Every requirement has an applicability predicate (JSON schema: `occupancy-in`, `construction-type-in`, `requires-sprinkler`, `above-height-ft`, etc.). A requirement only becomes a finding candidate if its predicate evaluates true against the PAR.

**9.2.3 Citation grounding verifier.** Synthesis becomes a two-step tool-use call. (1) LLM produces a candidate finding with a verbatim quote. (2) Deterministic check that the quoted string appears character-for-character in the retrieved chunk's source text. On fail: drop or demote. Evidence anchor is a structured reference (`file_id, page, optional bbox`) the UI can render. No verifiable anchor → max confidence 0.5.

**9.2.4 Applicability verifier.** Every retrieved requirement runs through the applicability predicate against the PAR. Failures are filtered; the reason is logged.

**9.2.5 Structured tool use.** Replace free-form LLM calls with Anthropic tool-use / OpenAI function-calling. Tools: `lookup_section(section_number)`, `search_kb(query)`, `attach_evidence(file_id, page, region)`, `require_quote_verbatim(text)`.

**9.2.6 Confidence calibration.** Calibrated score from: retrieval rank, applicability-predicate strictness, verifier pass/fail, evidence anchor strength. Buckets: advisory (<0.4), low (0.4–0.6), medium (0.6–0.75), high (>0.75).

**9.2.7 Drawing-aware evidence.** Extend ingestion to detect sheet numbers in title blocks, map PDF pages to sheet IDs, extract drawing region bounding boxes. Specs remain page-based.

### 9.3 Evaluation harness

**Fixture set.** 10 fixture projects spanning common occupancies (A-2 restaurant, B office, E school, I-2 hospital, R-2 mid-rise, S-1 warehouse, M retail) and mixed-use. Each has a PAR, a 3–10-sheet package + specs, and a labeled gold set. Grow to 30 by Q3.

**Metrics.**

- Precision at high-severity (≥ 0.95 target).
- Recall vs. gold set (≥ 0.75 at launch; ≥ 0.90 by end of Q4).
- Citation grounding pass rate (≥ 0.98).
- Applicability pruning accuracy (≥ 0.95).
- Review time per finding (median).

**Reporting.** `/evaluation` shows last run's metrics per discipline and fixture. CI runs a smoke subset on merge. Nightly full run + on release-tag. Regressions block release.

---

## 10. Data Model Changes

### 10.1 New entities

- **Project** — long-lived; owns submissions, jurisdiction, code edition, team.
- **Submission** — one design package version; owns files, PAR, reviews.
- **ApplicabilityRecord (PAR)** — structured PAR fields.
- **Jurisdiction** — hierarchical (country/state/city); amendments docs.
- **CodeEdition** — (family, year, jurisdiction); every KB version points at one.
- **Report** — versioned deliverable per submission.
- **FindingDecision** — audit trail entry on triage state change.
- **FindingComment** — threaded comments on a finding.

### 10.2 Evolved entities

- **ReviewSession → Review** — remains, belongs to a Submission, references a Reviewer.
- **ReviewIssue → Finding** — gains `decision`, `decision_reason`, `decision_by`, `decision_at`, `verifier_passed`, `clause_quote`, `applicability_snapshot`.
- **KbRequirement** — gains structured `applicability_predicate` and `code_edition_id`.

### 10.3 Migration strategy

Additive first: new tables in a new Alembic migration (`0003_v2_foundation`), keep existing tables intact. Seed a default Jurisdiction (`US-Model`) and CodeEdition (`IBC-2021-Model`). Backfill existing `ReviewSessions` into a synthesized Project + Submission. Keep `/api/sessions` behind a feature flag while the UI migrates to `/api/projects`, `/api/submissions`, `/api/reviews`. Deprecate `/api/sessions` by end of Q3 after UI cutover.

---

## 11. Implementation Roadmap

### 11.1 Now

| Track | Scope | Exit criteria |
|---|---|---|
| **T1 — V2 data-model foundation** (shipping alongside this PRD) | Add Project, Submission, ApplicabilityRecord, Jurisdiction, CodeEdition, Report, FindingDecision, FindingComment schemas + Alembic migration. Backfill existing sessions. Basic CRUD APIs. Existing UI unchanged. | Migration applied cleanly; existing review flow unchanged; new tables reachable via API; tests cover backfill. |
| **T2 — PAR form + applicability predicate engine** | Structured PAR UI. Applicability predicate JSON schema + Python evaluator. Applicability verifier filters retrieved requirements pre-synthesis. | PAR captured for a new submission; retrieval returns fewer, higher-precision results against the fixture set. |
| **T3 — Citation grounding verifier** | Two-step synthesis: LLM produces verbatim quote; deterministic check against source chunk; demotion on fail. | ≥ 98% citation grounding pass rate on fixture runs. |

### 11.2 Next

| Track | Scope | Exit criteria |
|---|---|---|
| **T4 — Reviewer workspace v1** | Rebuild review page as triple-pane. Keyboard-first triage. Decision audit trail. Comment threads. Applicability header. | Dana can triage a 50-finding review in <15 minutes, keyboard only. |
| **T5 — Jurisdiction + code-edition scoping** | First-class Jurisdiction/CodeEdition. KB re-ingestion with edition tags. Retrieval scoped to project edition + amendments. | Findings cannot reference a chunk outside project scope; eval confirms. |
| **T6 — Evaluation harness v1** | Fixture set of 10 projects. Run-on-merge smoke + nightly full. `/evaluation` dashboard. | Every release tag has an eval report; regressions block. |
| **T7 — Report builder** | Versioned Report entity. PDF + DOCX export. Firm branding. Sign + archive. | A Report is the primary deliverable. |

### 11.3 Later

| Track | Scope | Exit criteria |
|---|---|---|
| **T8 — Drawing-aware evidence** | Sheet number extraction, page-to-sheet map, region bounding boxes, evidence anchors with region data in viewer. | Evidence anchor highlights region on correct sheet. |
| **T9 — Submission diff** | Resolved / new / still-open findings across submissions. | Re-review of S-002 after S-001 shows delta by default. |
| **T10 — Firm interpretations KB** | Private KB layer for firm-specific interpretations, precedent, lessons learned, scoped by org. | Casey can add an interpretation that propagates. |
| **T11 — Tool-use synthesis** | Rewrite synthesis as Anthropic tool-use. Tools: `lookup_section`, `search_kb`, `attach_evidence`, `require_quote`. | Cleaner prompt; higher grounding pass rate; structured logs. |
| **T12 — Confidence calibration v2** | Calibrate buckets against labeled fixture set. Isotonic or Platt scaling. | ECE < 0.05 across buckets. |

---

## 12. Success Metrics

### 12.1 Accuracy

| Metric | Launch target | Definition |
|---|---|---|
| Precision at high severity | ≥ 0.95 | Fraction of 'high' findings a reviewer confirms. |
| Recall vs. gold set | ≥ 0.75 | Fraction of gold-labeled findings caught. |
| Citation grounding pass rate | ≥ 0.98 | Fraction of findings whose quoted clause appears verbatim in source. |
| Applicability pruning accuracy | ≥ 0.95 | Fraction of 'does not apply' decisions humans confirm. |
| Confidence calibration error | < 0.05 | \|predicted − empirical\| by bucket. |

### 12.2 Workflow

| Metric | Launch target | Definition |
|---|---|---|
| Median triage latency | < 5 sec | Finding opened → decision recorded. |
| Review completion time | −30% vs. manual | For fixture projects. |
| Submission-diff adoption | ≥ 70% of re-reviews | Fraction started from diff view. |

### 12.3 Reliability

| Metric | Launch target | Definition |
|---|---|---|
| Review run success rate | ≥ 99% | Runs complete without operator intervention. |
| P95 review latency | < 3 min for 50-sheet submission | Launch → report ready. |
| P95 UI page load | < 1.5 sec | Across core pages, measured in prod. |

---

## 13. Risks & Open Questions

### 13.1 Technical risks

- **KB quality ceiling.** Retrieval is upper-bounded by chunk/requirement quality. Mitigation: manual KB audit workflow per code family.
- **LLM hallucination under structured tool use.** Tool use reduces but does not eliminate fabrication. Mitigation: verifier + demotion + eval regression gates.
- **Drawing OCR fidelity.** Mitigation: graceful degradation — page-level anchor is better than nothing.

### 13.2 Product risks

- **Scope creep.** V2 must resist becoming a markup tool, a time-tracker, or a PM app. Mitigation: non-goals per track.
- **Reviewer trust fragility.** A loud false-positive at launch is worse than shipping quiet. Mitigation: friendly-customer beta; conservative confidence defaults; private preview of high-risk tracks.

### 13.3 Open questions

1. Which jurisdictions at launch? (Rec: IBC 2018, IBC 2021, one state overlay — CA or NY.)
2. Is the AHJ reviewer a first-class persona at launch, or served via the 3rd-party firm path?
3. Multi-reviewer on a single submission in V2, or park for V3?
4. Appetite for a firm-interpretations KB (T10) — needed for AE firms, optional for AHJs?

---

## Appendix A — Glossary

- **AHJ.** Authority Having Jurisdiction.
- **Applicability.** Whether a given requirement applies to a given project.
- **CBC.** California Building Code.
- **Construction Type.** IBC classification of a building's fire resistance (Type I-A through V-B).
- **Edition.** Year-specific version of a code family (e.g., IBC 2021).
- **Finding.** V2 term for a potential code compliance issue (replaces "issue").
- **IBC.** International Building Code.
- **Jurisdiction.** Legal authority's scope — city, county, state, country.
- **NFPA.** National Fire Protection Association.
- **Occupancy.** IBC classification of how a building is used (A, B, E, F, H, I, M, R, S, U).
- **PAR.** Project Applicability Record.
- **RRF.** Reciprocal Rank Fusion.
- **Submission.** A version of a design package received for review.

## Appendix B — Reference documents in repo

- `docs/architecture.md` — current system architecture. Hybrid retrieval already documented.
- `docs/product-v2-prd.md` — this file.
- `apps/api/migrations/versions/` — Alembic migrations including `0002_hybrid_search` and `0003_v2_foundation`.
- `apps/api/app/services/retrieval.py` — hybrid retrieval implementation.
- `apps/api/app/services/review_engine.py` — review pipeline; target of T2, T3, T4.
