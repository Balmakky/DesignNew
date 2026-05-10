"""Document-level reading pass — top-down project understanding.

The existing review pipeline is bottom-up: start from a fixed
28-topic compliance taxonomy, retrieve 4-6 evidence snippets per
topic via embedding similarity, ask the agent "is this a finding?"
That works for generic checklist findings ("construction type not
declared", "egress capacity calculation missing") but it misses
project-specific issues — the catwalk-removal-affects-fire-escape
class — because the agent never reads any document end-to-end.
It only sees ~500-character snippets pulled by similarity.

A senior reviewer does the opposite: reads the package narratives
end-to-end, builds a mental model of the project (height,
occupancy, structural concept, unusual conditions, cross-references
to other docs), and then connects observations to specific code
requirements. That's top-down review, and it's what catches the
project-specific findings the static taxonomy misses.

This module is the missing top-down pass. For each fact-bearing
document — narratives, reports, code summaries, calc reports,
spec books, cover sheets, drawings with substantial text — it
runs a single LLM call with the full extracted text and a
"senior reviewer reading this for the first time" system prompt.
The output is a structured PerDocObservations: project facts,
notable design choices, cross-references, identified risks, and
the compliance topics those observations touch.

The aggregate ProjectObservations is cached on
``submission.fact_model["project_observations"]`` so it only runs
once per submission. The review_engine reads it after
classification, injects the observations as PROJECT CONTEXT into
every finding-synthesis prompt, and (in a future iteration)
generates direct findings from observations the static taxonomy
won't reach.

Cost: one Sonnet call per fact-bearing doc. ~$0.02-0.10 per doc
depending on size. A 50-doc package with ~10 fact-bearing docs
runs $0.20-1.00 to observe, paid once.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.models import Submission, SubmissionFile

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class PerDocObservations:
    """What one document, read end-to-end, told us about the project."""

    file_id: str
    filename: str
    # Free-form project facts the doc declared. Free-text dict so the
    # observer can surface whatever the doc actually said without us
    # pre-deciding a schema. Examples seen in real packages: stories,
    # construction concept, occupancy hint, fire-rated assemblies,
    # height in metres, structural system type, project name.
    project_facts: dict[str, Any] = field(default_factory=dict)
    # Things that stand out about this design — unusual conditions,
    # design decisions a reviewer would flag, intent statements that
    # imply specific code requirements.
    notable_design_choices: list[dict[str, Any]] = field(default_factory=list)
    # References to OTHER documents this one mentions by name / number.
    # Used to surface "missing referenced documents" findings + to
    # connect observations across the package.
    cross_references: list[dict[str, Any]] = field(default_factory=list)
    # Risks / coordination items the document itself flags. Often
    # buried in narrative prose like "this needs to be coordinated"
    # or "implications affecting fire escape routes".
    identified_risks: list[dict[str, Any]] = field(default_factory=list)
    # Free-text summary — one paragraph the synthesis prompt can
    # inject as PROJECT CONTEXT.
    summary: str = ""
    # Source pages the model said it drew observations from, so
    # findings can cite back to specific pages.
    pages_referenced: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "filename": self.filename,
            "project_facts": dict(self.project_facts),
            "notable_design_choices": list(self.notable_design_choices),
            "cross_references": list(self.cross_references),
            "identified_risks": list(self.identified_risks),
            "summary": self.summary,
            "pages_referenced": list(self.pages_referenced),
        }


@dataclass
class ProjectObservations:
    """Aggregated reading across every fact-bearing document in a
    submission. Cached on submission.fact_model so subsequent reviews
    don't re-read."""

    per_doc: list[PerDocObservations] = field(default_factory=list)
    # Aggregated project-level facts — voted across docs when they
    # disagree, or merged when complementary.
    project_facts: dict[str, Any] = field(default_factory=dict)
    # All cross-references unified. Useful for the missing-doc check.
    cross_references: list[dict[str, Any]] = field(default_factory=list)
    # Aggregated free-text summary — what a reviewer would write as
    # the "project description" header in their report.
    project_summary: str = ""
    # Model that produced these.
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "per_doc": [d.to_dict() for d in self.per_doc],
            "project_facts": dict(self.project_facts),
            "cross_references": list(self.cross_references),
            "project_summary": self.project_summary,
            "model": self.model,
        }

    @classmethod
    def from_dict(cls, blob: dict[str, Any]) -> "ProjectObservations":
        if not isinstance(blob, dict):
            return cls()
        per_doc_raw = blob.get("per_doc") or []
        per_doc = [
            PerDocObservations(
                file_id=str(r.get("file_id") or ""),
                filename=str(r.get("filename") or ""),
                project_facts=dict(r.get("project_facts") or {}),
                notable_design_choices=list(r.get("notable_design_choices") or []),
                cross_references=list(r.get("cross_references") or []),
                identified_risks=list(r.get("identified_risks") or []),
                summary=str(r.get("summary") or ""),
                pages_referenced=list(r.get("pages_referenced") or []),
            )
            for r in per_doc_raw if isinstance(r, dict)
        ]
        return cls(
            per_doc=per_doc,
            project_facts=dict(blob.get("project_facts") or {}),
            cross_references=list(blob.get("cross_references") or []),
            project_summary=str(blob.get("project_summary") or ""),
            model=str(blob.get("model") or ""),
        )


# ---------------------------------------------------------------------------
# Selection — which files are worth a full read
# ---------------------------------------------------------------------------

# Document kinds whose text is worth a full LLM read. Drawings are
# excluded by default (their text is title-block + dimension callouts,
# not narrative) but included opportunistically when their extracted
# text is substantial — see _has_substantial_drawing_text.
_FACT_BEARING_KINDS: frozenset[str] = frozenset({
    "narrative",
    "report",
    "calculation",
    "specification",
    "other",
})

_FACT_BEARING_ROLES: frozenset[str] = frozenset({
    "cover_sheet",
    "code_summary",
    "life_safety_plan",
    "sheet_index",
    "narrative",
    "calc_report",
    "spec_section",
})

# Drawings with at least this many chars of extracted text get read
# too. Real cover sheets / general-notes sheets often have rich text
# (the "3-hour fire protection" note that should have generated a
# verification finding lived on a structural drawing). Threshold tuned
# so we don't waste a Sonnet call on title-block-only drawings (~500
# chars typical) but do pick up notes-heavy sheets (~3000+).
_DRAWING_TEXT_FULL_READ_THRESHOLD = 2500

# Hard cap on docs to read per submission. Bounds cost AND wallclock.
# Sorted by expected value (cover/code-summary first, then narratives,
# then specs, then drawings) so when we hit the cap we've prioritised
# the most useful sources. Lower than the original 12 — the marginal
# value of the 9th–12th docs in a typical package is small relative
# to the wallclock cost (each doc ~25–45s of synchronous Sonnet).
_MAX_DOCS_TO_OBSERVE = 8

# Per-doc text budget for the LLM call. Larger docs get truncated to
# this — most fact-bearing narratives fit well under 25K chars; spec
# books are the only common case that overflows. Lower than the
# original 40K because Sonnet latency scales with input size and
# 25K already covers the project-fact-bearing portions.
_MAX_DOC_CHARS = 25_000

# How many docs to read in parallel. Each doc is one Sonnet call, so
# 4 keeps the per-submission rate within Anthropic's tier-2 limits
# while turning a 9-minute sequential pass into roughly 2 minutes.
_OBSERVER_PARALLELISM = 4


def _is_observation_candidate(f: SubmissionFile) -> bool:
    """Decide whether a file is worth a full document read."""
    kind = (f.document_kind or "").strip().lower()
    role = (f.document_role or "").strip().lower()
    if kind in _FACT_BEARING_KINDS:
        return True
    if role in _FACT_BEARING_ROLES:
        return True
    # Drawings only when their text is substantial.
    if kind == "drawing" and len(f.extracted_text or "") >= _DRAWING_TEXT_FULL_READ_THRESHOLD:
        return True
    return False


def _observation_priority(f: SubmissionFile) -> tuple[int, int]:
    """Sort key — lower is better. Cover sheets / code summaries
    first, narratives second, calc reports third, specs fourth,
    text-rich drawings last. Tie-break by extracted_text length
    descending so info-rich docs go first."""
    role = (f.document_role or "").strip().lower()
    kind = (f.document_kind or "").strip().lower()
    role_priority = {
        "cover_sheet": 0,
        "code_summary": 0,
        "life_safety_plan": 1,
        "narrative": 2,
        "calc_report": 3,
        "sheet_index": 4,
        "spec_section": 5,
    }.get(role, 6 if kind in {"narrative", "report"} else 8)
    text_len = -(len(f.extracted_text or ""))  # negative so longer first
    return (role_priority, text_len)


# ---------------------------------------------------------------------------
# Per-doc reading prompt
# ---------------------------------------------------------------------------

_OBSERVER_SYSTEM = """\
You are a senior building-code compliance reviewer reading ONE document from a construction-design submission for the first time. Your job is NOT to write findings yet — it is to BUILD UNDERSTANDING of what this project actually is and what stands out about it.

Read the document end-to-end. Then output STRICT JSON with this exact schema:

{
  "summary": "<one paragraph (2-4 sentences) describing what this document covers and what kind of project this is — what a reviewer would want to know in 30 seconds>",
  "project_facts": {
    "<arbitrary key>": "<arbitrary value>"
    // Free-form. Capture project-level facts the document declares: stories, height (with units), occupancy hint, construction concept, structural system type, sprinklered status, fire-rated assembly ratings, total area, number of buildings, project name. Don't invent values; only record what's actually stated.
  },
  "notable_design_choices": [
    {
      "description": "<a design decision, intent statement, or unusual condition that stands out and likely has compliance implications>",
      "compliance_topics": ["<short list of code areas this touches: egress, fire-resistance, accessibility, structural, mechanical, electrical, etc.>"],
      "page": <page number where this came from, or null>
    }
    // Examples of what counts: 'Catwalks at odd levels double as the fire escape route', 'Service floors are 2-HR fire rated', 'Building proposes external columns relocated outside fire-rated envelope', 'Atrium connects 7 stories with no smoke separation declared'.
    // Be selective — only flag things a senior reviewer would actually mention.
  ],
  "cross_references": [
    {
      "referenced_doc": "<filename or sheet number this doc mentions, exactly as it appears>",
      "context": "<short — what role that referenced doc plays>",
      "page": <page number, or null>
    }
    // Surface every explicit reference to another sheet, plan, report, or specification — especially when the referenced doc isn't in this submission. Used downstream to flag missing-document findings.
  ],
  "identified_risks": [
    {
      "description": "<a coordination issue, unresolved item, or compliance risk that the document itself raises or implies>",
      "page": <page number, or null>
    }
    // Examples: 'Removing catwalks impacts fire escape strategy — needs coordination', 'Construction type pending fire engineer confirmation', 'Live load assumptions are placeholder values'.
  ],
  "pages_referenced": [<page numbers your observations came from>]
}

Rules:
- Be conservative on project_facts. Capture only values the document explicitly declares. Don't infer from context.
- Be aggressive on notable_design_choices. The platform's value-add over a checklist is catching project-specific issues — that's what these are.
- Always populate compliance_topics on design choices so the synthesis layer can route them.
- Cross-references are gold. If the doc mentions another sheet/plan/spec, capture it verbatim — even (especially) if you don't think that doc is in the submission.
- Return JSON ONLY — no markdown fences, no commentary outside the JSON.
"""


def observe_one_document(
    f: SubmissionFile,
    *,
    llm: Any,
) -> PerDocObservations | None:
    """Run the senior-reviewer reading pass on one document. Returns
    None when the LLM is disabled or the call fails — caller should
    skip cleanly."""
    text = (f.extracted_text or "").strip()
    if not text:
        return None
    # Truncate large specs / calc reports to keep cost bounded.
    sample = text[:_MAX_DOC_CHARS]
    if len(text) > _MAX_DOC_CHARS:
        sample += f"\n\n[... document truncated; full length {len(text)} chars ...]"

    user = (
        f"=== DOCUMENT ===\n"
        f"Filename: {f.filename}\n"
        f"Document role: {f.document_role or 'unknown'}\n"
        f"Document kind: {f.document_kind or 'unknown'}\n"
        f"Page count: {f.page_count or 'unknown'}\n\n"
        f"=== TEXT ===\n{sample}\n"
    )

    try:
        raw = llm.complete_json(system=_OBSERVER_SYSTEM, user=user)
    except Exception:
        logger.exception("Project-observer read failed for %s", f.filename)
        return None
    if not isinstance(raw, dict):
        return None

    return PerDocObservations(
        file_id=f.id,
        filename=f.filename,
        project_facts=_clean_dict(raw.get("project_facts")),
        notable_design_choices=_clean_list(raw.get("notable_design_choices")),
        cross_references=_clean_list(raw.get("cross_references")),
        identified_risks=_clean_list(raw.get("identified_risks")),
        summary=str(raw.get("summary") or "")[:1500],
        pages_referenced=_clean_int_list(raw.get("pages_referenced")),
    )


# ---------------------------------------------------------------------------
# Public entry point — build or load
# ---------------------------------------------------------------------------


def build_or_load_project_observations(
    db: Session,
    submission: Submission,
    *,
    force_rebuild: bool = False,
    on_progress: "ProgressCallback | None" = None,
) -> ProjectObservations:
    """Return the structured project-observations map for a submission.

    Caches on ``submission.fact_model['project_observations']`` so
    subsequent reviews of the same submission reuse it. Pass
    ``force_rebuild=True`` to re-run after a meaningful change to the
    submission (new files added, file content updated).

    ``on_progress`` is an optional callback ``fn(done, total, message)``
    invoked after each doc is read, so the caller (typically the
    review engine) can heartbeat the ``review_run`` row while the
    long Sonnet reads are in flight. Without it, the run row would
    sit stale at the same ``stage='classification'`` for several
    minutes and the UI would show a frozen progress bar.
    """
    fm = submission.fact_model or {}
    if not force_rebuild:
        cached = fm.get("project_observations")
        if isinstance(cached, dict) and cached.get("per_doc"):
            # Cached path — emit one final progress tick so callers
            # don't have to special-case "no work was done".
            if on_progress is not None:
                try:
                    on_progress(1, 1, "Project observations loaded from cache")
                except Exception:
                    logger.exception("on_progress callback raised")
            return ProjectObservations.from_dict(cached)

    obs = _build_project_observations(submission, on_progress=on_progress)
    submission.fact_model = {**fm, "project_observations": obs.to_dict()}
    db.add(submission)
    db.commit()
    db.refresh(submission)
    return obs


# Type alias so ``on_progress`` reads cleanly at call sites. Defined
# at module scope so other modules can import it for parity.
from typing import Callable  # noqa: E402

ProgressCallback = Callable[[int, int, str], None]


def _build_project_observations(
    submission: Submission,
    *,
    on_progress: ProgressCallback | None = None,
) -> ProjectObservations:
    """Run the per-doc reading pass over every fact-bearing file."""
    from app.services.llm import get_synthesis_llm_provider

    # Use the synthesis-tier provider (Sonnet) — this is a reading +
    # reasoning task, not classification, and accuracy matters here.
    # The cost ceiling is bounded by the per-submission cap.
    llm = get_synthesis_llm_provider()
    if not getattr(llm, "is_enabled", False):
        return ProjectObservations()

    files = list(submission.files or [])
    candidates = [f for f in files if _is_observation_candidate(f)]
    candidates.sort(key=_observation_priority)
    candidates = candidates[:_MAX_DOCS_TO_OBSERVE]

    if not candidates:
        return ProjectObservations()

    total = len(candidates)
    # Initial "0/N done" tick on the main thread, before any worker
    # has finished. Gives the UI a starting message so users see
    # progress flip from "Classifying" placeholder to "Reading project
    # narratives" the moment this phase starts.
    if on_progress is not None:
        try:
            on_progress(
                0, total,
                f"Reading {total} project doc{'s' if total != 1 else ''} in parallel",
            )
        except Exception:
            logger.exception("on_progress callback raised")

    # Parallelise the LLM-heavy doc loop. ThreadPoolExecutor is fine
    # for I/O-bound work like HTTP-to-Anthropic calls. We collect
    # results in submission order so per_doc stays sorted by
    # _observation_priority — that ordering matters for _aggregate.
    from concurrent.futures import ThreadPoolExecutor, as_completed

    per_doc_results: list[PerDocObservations | None] = [None] * total
    completed_count = 0

    def _worker(idx_and_file: tuple[int, SubmissionFile]) -> tuple[int, PerDocObservations | None]:
        idx, f = idx_and_file
        try:
            return idx, observe_one_document(f, llm=llm)
        except Exception:
            logger.exception(
                "observe_one_document raised for %s; skipping",
                getattr(f, "filename", "?"),
            )
            return idx, None

    work_items = list(enumerate(candidates))
    with ThreadPoolExecutor(max_workers=_OBSERVER_PARALLELISM) as ex:
        futures = [ex.submit(_worker, item) for item in work_items]
        for future in as_completed(futures):
            try:
                idx, result = future.result()
            except Exception:
                logger.exception("project_observer worker future failed")
                continue
            per_doc_results[idx] = result
            completed_count += 1
            if on_progress is not None:
                try:
                    fname = candidates[idx].filename
                    on_progress(
                        completed_count, total,
                        f"Read {completed_count}/{total}: {fname}",
                    )
                except Exception:
                    logger.exception("on_progress callback raised")

    per_doc = [r for r in per_doc_results if r is not None]

    obs = ProjectObservations(
        per_doc=per_doc,
        model=getattr(llm, "label", ""),
    )
    _aggregate(obs)
    return obs


def _aggregate(obs: ProjectObservations) -> None:
    """Roll up per-doc observations into the project-level fields:
    project_facts (last-write-wins on overlap, prioritising higher-
    priority docs since per_doc is sorted), unified cross_references,
    aggregated project_summary."""
    facts: dict[str, Any] = {}
    refs: list[dict[str, Any]] = []
    summaries: list[str] = []

    # Iterate IN REVERSE of the per_doc order so higher-priority docs
    # (which come first) overwrite lower-priority docs. This makes a
    # cover sheet's stated occupancy beat a spec's incidental mention.
    for d in reversed(obs.per_doc):
        for k, v in (d.project_facts or {}).items():
            facts[k] = v

    for d in obs.per_doc:
        for r in d.cross_references or []:
            refs.append(r)
        if d.summary:
            summaries.append(f"• {d.summary}")

    obs.project_facts = facts
    obs.cross_references = refs
    obs.project_summary = "\n".join(summaries[:8])  # cap


# ---------------------------------------------------------------------------
# Synthesis-prompt context renderer
# ---------------------------------------------------------------------------


def render_project_context_for_prompt(obs: ProjectObservations) -> str:
    """Render the observations as a compact prose block for injection
    into a synthesis prompt. Designed to fit within ~1500 tokens so it
    can be added to every per-finding prompt without blowing budget.

    Returns empty string when there are no observations — callers
    should treat that as "skip the PROJECT CONTEXT section entirely".
    """
    if not obs.per_doc:
        return ""

    parts: list[str] = []
    if obs.project_summary:
        parts.append("Project summary (read across the package):")
        parts.append(obs.project_summary)
        parts.append("")

    if obs.project_facts:
        parts.append("Project facts the package declares:")
        for k, v in obs.project_facts.items():
            parts.append(f"  - {k}: {v}")
        parts.append("")

    # Surface notable design choices (limit to top 12 by appearance
    # order — the senior-reviewer items the static taxonomy might miss).
    notables: list[dict[str, Any]] = []
    for d in obs.per_doc:
        for choice in (d.notable_design_choices or [])[:6]:
            notables.append({**choice, "_filename": d.filename})
    if notables:
        parts.append(
            "Notable design choices the reviewer should consider when "
            "writing findings (these are project-specific items the "
            "topic taxonomy alone won't surface):"
        )
        for n in notables[:12]:
            desc = str(n.get("description") or "").strip()
            topics = ", ".join(n.get("compliance_topics") or [])
            page = n.get("page")
            page_str = f" (p.{page})" if page else ""
            parts.append(f"  - {desc}{page_str}  [topics: {topics}]")
        parts.append("")

    # Cross-references — especially important when a referenced doc
    # ISN'T in the submission. The synthesis layer should call out
    # missing referenced docs as findings.
    if obs.cross_references:
        parts.append(
            "Documents referenced in the submission's narratives — "
            "verify each is also uploaded; if not, the package is "
            "incomplete and synthesis should flag it:"
        )
        seen: set[str] = set()
        for r in obs.cross_references[:20]:
            ref = str(r.get("referenced_doc") or "").strip()
            if not ref or ref.lower() in seen:
                continue
            seen.add(ref.lower())
            ctx = str(r.get("context") or "").strip()
            parts.append(f"  - {ref}" + (f"  ({ctx})" if ctx else ""))
        parts.append("")

    # Risks / coordination items — give the agent the prompts it
    # needs to write project-specific findings.
    risks: list[str] = []
    for d in obs.per_doc:
        for r in (d.identified_risks or [])[:4]:
            risks.append(f"  - {str(r.get('description') or '').strip()}  ({d.filename})")
    if risks:
        parts.append(
            "Risks / coordination items flagged in the package — "
            "each is a candidate for a project-specific finding:"
        )
        parts.extend(risks[:12])
        parts.append("")

    return "\n".join(parts).strip()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _clean_dict(value: Any) -> dict[str, Any]:
    """Coerce model output into a string-keyed dict; drop empty values."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in value.items():
        if not k:
            continue
        key = str(k).strip()
        if not key:
            continue
        if v in (None, "", []):
            continue
        out[key] = v
    return out


def _clean_list(value: Any) -> list[dict[str, Any]]:
    """Coerce to list-of-dicts; drop non-dict items + empty entries."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        # Drop entries with no description / referenced_doc.
        has_text = any(
            str(item.get(k) or "").strip()
            for k in ("description", "referenced_doc", "summary")
        )
        if not has_text:
            continue
        out.append(item)
    return out


def _clean_int_list(value: Any) -> list[int]:
    """Coerce to list of non-negative ints; drop garbage."""
    if not isinstance(value, list):
        return []
    out: list[int] = []
    for v in value:
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n >= 0:
            out.append(n)
    return out
