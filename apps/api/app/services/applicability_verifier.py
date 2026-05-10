"""ApplicabilityVerifier — T2 filter stage between retrieval and synthesis.

The retriever returns a mix of `kb_chunk` and `kb_requirement` hits. Every
`kb_requirement` row may carry a structured `applicability_predicate` (JSON)
that declares which projects it applies to. This stage:

  1. Loads the predicate for each retrieved requirement.
  2. Evaluates it against the current submission's PAR.
  3. Drops requirements that are proven not to apply.
  4. Tags requirements with unknown applicability (PAR fields missing) so the
     UI can render a "needs PAR data" chip instead of pretending they're
     fully-qualified findings.
  5. Attaches an `applicability_snapshot` — the normalized PAR fields at the
     moment of decision — to every surviving result's metadata, so the
     resulting `ReviewIssue.applicability_snapshot` column gets populated
     downstream for auditability.

The verifier is deliberately ignorant of retrieval internals: it receives a
list of `SearchResult` dicts and returns a filtered/annotated list of the same
shape. That keeps it unit-testable without spinning up a real retriever.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ApplicabilityRecord, KbRequirement, Submission
from app.services.applicability_predicate import (
    PredicateResult,
    evaluate,
    normalize_par,
)

logger = logging.getLogger(__name__)


# Marker values written into `metadata["applicability"]["status"]` so
# downstream code (UI, synthesizer confidence calc) can branch cleanly
# without re-interpreting the tri-state boolean.
STATUS_APPLIES = "applies"
STATUS_UNKNOWN = "unknown_par_field"
STATUS_DROPPED = "does_not_apply"  # included only in `dropped` list, not kept.


@dataclass(frozen=True)
class VerificationStats:
    kept: int
    dropped: int
    unknown: int
    applies: int


@dataclass
class VerifiedResults:
    """Filtered retrieval results plus provenance for the trace.

    ``kept`` keeps its list-of-dict shape on purpose — the review engine treats
    retrieval results as dicts (via ``SearchResult.model_dump()``).
    """

    kept: list[dict[str, Any]]
    dropped: list[dict[str, Any]]
    stats: VerificationStats


class ApplicabilityVerifier:
    """Filter retrieval hits against a submission's PAR."""

    def verify(
        self,
        db: Session,
        results: Sequence[Mapping[str, Any]],
        par: ApplicabilityRecord | Mapping[str, Any] | None,
    ) -> VerifiedResults:
        """Return a filtered copy of ``results`` plus a provenance payload."""
        par_snapshot = normalize_par(par)

        # Collect requirement ids so we can load their predicates in a single
        # query. kb_chunk hits pass through untouched — the predicate lives on
        # the requirement, not the chunk, and we'd rather keep chunk-level
        # advisory content than drop it.
        requirement_ids = [
            str(row["source_id"])
            for row in results
            if row.get("source_type") == "kb_requirement" and row.get("source_id")
        ]
        predicates_by_id: dict[str, Any] = {}
        if requirement_ids:
            stmt = select(KbRequirement.id, KbRequirement.applicability_predicate).where(
                KbRequirement.id.in_(requirement_ids)
            )
            for rid, predicate in db.execute(stmt).all():
                predicates_by_id[rid] = predicate or {}

        kept: list[dict[str, Any]] = []
        dropped: list[dict[str, Any]] = []
        applies_count = 0
        unknown_count = 0

        for row in results:
            # Shallow copy so we don't mutate the caller's list.
            result = dict(row)
            metadata = dict(result.get("metadata") or {})

            if result.get("source_type") != "kb_requirement":
                # Non-requirement hits — pass through, but still snapshot the
                # PAR for consistent downstream audit.
                metadata["applicability"] = {
                    "status": STATUS_APPLIES,
                    "reason": "not a requirement; applicability not evaluated",
                    "unknown_fields": [],
                }
                metadata["applicability_snapshot"] = par_snapshot
                result["metadata"] = metadata
                kept.append(result)
                applies_count += 1
                continue

            predicate = predicates_by_id.get(str(result.get("source_id")), {})
            outcome: PredicateResult = evaluate(predicate, par_snapshot)

            if outcome.applies is False:
                # Hard-drop: the predicate proved the requirement doesn't
                # apply. Preserve the row on `dropped` so the trace can
                # show reviewers *why* a result was filtered out.
                metadata["applicability"] = {
                    "status": STATUS_DROPPED,
                    "reason": outcome.reason,
                    "unknown_fields": list(outcome.unknown_fields),
                }
                metadata["applicability_snapshot"] = par_snapshot
                result["metadata"] = metadata
                dropped.append(result)
                continue

            status = STATUS_APPLIES if outcome.applies is True else STATUS_UNKNOWN
            metadata["applicability"] = {
                "status": status,
                "reason": outcome.reason,
                "unknown_fields": list(outcome.unknown_fields),
            }
            metadata["applicability_snapshot"] = par_snapshot
            result["metadata"] = metadata
            kept.append(result)
            if outcome.applies is True:
                applies_count += 1
            else:
                unknown_count += 1

        stats = VerificationStats(
            kept=len(kept),
            dropped=len(dropped),
            unknown=unknown_count,
            applies=applies_count,
        )
        logger.info(
            "ApplicabilityVerifier: kept=%d (applies=%d, unknown=%d) dropped=%d",
            stats.kept,
            stats.applies,
            stats.unknown,
            stats.dropped,
        )
        return VerifiedResults(kept=kept, dropped=dropped, stats=stats)


# ---------------------------------------------------------------------------
# PAR resolution helpers — the review engine operates on ReviewRun; we need
# to find the PAR associated with its submission (or fall back to the
# project-level PAR).
# ---------------------------------------------------------------------------


def par_for_review_run(db: Session, submission_id: str | None) -> ApplicabilityRecord | None:
    """Return the submission-level PAR, or fall back to the project-level PAR.

    Legacy Session-based reviews don't have a submission → no PAR. Returning
    ``None`` is fine: the verifier treats it as "every field unknown" and
    falls back to permissive (universe-of-requirements) behavior so we don't
    break the V1 flow.
    """
    if not submission_id:
        return None
    submission = db.get(Submission, submission_id)
    if submission is None:
        return None

    # Submission-level PAR wins when present.
    sub_par = (
        db.query(ApplicabilityRecord)
        .filter(ApplicabilityRecord.submission_id == submission.id)
        .first()
    )
    if sub_par is not None:
        return sub_par

    # Fall back to the project-level "default" PAR.
    project_par = (
        db.query(ApplicabilityRecord)
        .filter(
            ApplicabilityRecord.project_id == submission.project_id,
            ApplicabilityRecord.submission_id.is_(None),
        )
        .first()
    )
    return project_par


def _par_is_empty(par: ApplicabilityRecord | None) -> bool:
    """A PAR is "empty" if no facts the retrieval planner cares about
    are populated. We don't count ``status`` or ``notes`` because those
    don't help retrieval/applicability — we want to know whether we can
    actually filter clauses against this PAR.
    """
    if par is None:
        return True
    facts = (
        par.occupancy,
        par.construction_type,
        par.height_ft,
        par.stories,
        par.area_sqft,
        par.fire_separation_ft,
    )
    has_sprinkler = par.sprinklered is not None and (
        par.sprinklered.value if hasattr(par.sprinklered, "value") else par.sprinklered
    ) not in {None, "unknown", ""}
    return all(v in (None, "") for v in facts) and not has_sprinkler


def ensure_par_for_review_run(
    db: Session, submission_id: str | None
) -> ApplicabilityRecord | None:
    """Like ``par_for_review_run`` but auto-runs context extraction when
    the PAR is missing or empty.

    Why: most users don't fill the PAR. With an empty PAR the retrieval
    planner falls back to generic queries and the predicate evaluator
    can't filter — we get the 3-finding-from-empty-context failure
    pattern we hit on the Mukaab demo. This helper closes that gap by
    invoking the same context_extractor the wizard uses ("Extract from
    documents") whenever a review launch finds an empty PAR. The user
    never sees a prompt; the platform just does the right thing.

    Best-effort. If extraction fails (LLM disabled, model overloaded,
    documents unreadable) we return whatever PAR we had — possibly None
    — and downstream applicability handles missing fields gracefully.
    """
    par = par_for_review_run(db, submission_id)
    if par is not None and not _par_is_empty(par):
        return par

    if not submission_id:
        return par

    submission = db.get(Submission, submission_id)
    if submission is None:
        return par

    # Lazy import — context_extractor pulls in the LLM provider chain
    # and we don't want to do that work on the import path of every
    # caller of par_for_review_run (tests, predicate evaluator, etc.).
    try:
        from app.services.context_extractor import extract_submission_context
    except Exception:  # pragma: no cover — import failure is fatal
        logger.exception("Failed to import context_extractor for auto-PAR")
        return par

    try:
        result = extract_submission_context(db, submission)
    except Exception:
        logger.exception(
            "Auto-PAR extraction crashed for submission %s — "
            "continuing review with empty PAR",
            submission_id,
        )
        return par

    suggestions = (result or {}).get("suggestions") or {}
    if not suggestions:
        return par

    # Materialize a PAR record from the extracted suggestions. Mirror
    # the same field mapping used by the upsert_submission_par
    # endpoint so a later UI edit overwrites cleanly.
    if par is None or par.submission_id != submission.id:
        # Either no PAR at all, or only a project-level one — create a
        # submission-scoped record so subsequent runs see real facts.
        par = ApplicabilityRecord(
            project_id=submission.project_id,
            submission_id=submission.id,
        )
        db.add(par)

    _apply_suggestions_to_par(par, suggestions)

    try:
        db.flush()
        from app.services.applicability import par_completeness  # local

        par.completeness_score = par_completeness(par)
    except Exception:
        # par_completeness lives in a sibling module that may not be
        # importable in every test fixture. Score is non-essential.
        pass

    db.commit()
    db.refresh(par)
    logger.info(
        "Auto-extracted PAR for submission %s: occupancy=%s "
        "construction_type=%s sprinklered=%s height_ft=%s stories=%s",
        submission_id,
        par.occupancy,
        par.construction_type,
        par.sprinklered,
        par.height_ft,
        par.stories,
    )
    return par


def _apply_suggestions_to_par(
    par: ApplicabilityRecord, suggestions: dict[str, Any]
) -> None:
    """Map the wizard-shaped suggestions dict onto the PAR ORM fields.

    Only sets fields that the extractor returned a value for — leaves
    everything else untouched so partial extractions add to whatever
    the user already filled rather than overwriting it.
    """
    from app.models import SprinklerStatus  # local — avoid circular

    string_fields = (
        "occupancy",
        "mixed_occupancy_method",
        "construction_type",
        "notes",
    )
    for field in string_fields:
        v = suggestions.get(field)
        if v not in (None, ""):
            setattr(par, field, str(v))

    sprinklered = suggestions.get("sprinklered")
    if sprinklered:
        try:
            par.sprinklered = SprinklerStatus(sprinklered)
        except ValueError:
            # Unknown enum string — skip rather than corrupt the
            # column. Predicate eval treats it as None.
            pass

    numeric_fields = (
        "height_ft",
        "stories",
        "area_sqft",
        "fire_separation_ft",
    )
    for field in numeric_fields:
        v = suggestions.get(field)
        if v is None:
            continue
        try:
            setattr(par, field, float(v) if field != "stories" else int(v))
        except (TypeError, ValueError):
            continue

    haz = suggestions.get("hazardous_materials")
    if haz is not None:
        par.hazardous_materials = bool(haz)

    # Dynamic fields go into additional_facts so the predicate
    # evaluator can still find them by key. Existing values stay.
    dyn = suggestions.get("dynamic_fields")
    if isinstance(dyn, list) and dyn:
        existing = dict(par.additional_facts or {})
        for entry in dyn:
            if not isinstance(entry, dict):
                continue
            key = (entry.get("field_id") or entry.get("name") or "").strip()
            value = entry.get("value")
            if key and value not in (None, ""):
                existing[key] = value
        par.additional_facts = existing

    # §A Project Header keys — context_extractor's
    # ``_backfill_par_from_observations`` parks these under
    # ``suggestions["header_facts"]`` because they aren't PAR columns.
    # Land them in ``additional_facts`` under the same keys the
    # frontend reads from (``project_name``, ``jurisdiction``, etc.,
    # mirroring the PAR_FACT_KEYS constant in parSchema.ts). Existing
    # reviewer-confirmed values are NOT overwritten.
    header = suggestions.get("header_facts")
    if isinstance(header, dict) and header:
        existing = dict(par.additional_facts or {})
        for key, value in header.items():
            if not isinstance(key, str) or not key:
                continue
            if value in (None, ""):
                continue
            # Only fill empty cells — don't clobber what the reviewer
            # already typed.
            if existing.get(key) in (None, ""):
                existing[key] = value
        par.additional_facts = existing
