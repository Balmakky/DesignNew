"""Applicability utilities for the V2 Project Applicability Record (PAR).

This module is intentionally small and side-effect free. The richer
predicate evaluator (Track T2) will build on top of the same PAR shape
but lives in its own file (planned: ``services/applicability_engine.py``).

Exports:
  * ``par_field_weights``: the ordered weight table used by ``par_completeness``
  * ``par_completeness``: scores a PAR 0..1 based on how many code-scope
    fields have been filled in, weighted by how much they constrain
    retrieval. Used by the UI progress indicator and by the "ready to run"
    gate.
  * ``par_missing_fields``: the unfilled fields in weight order, for UI
    hints and test assertions.
"""

from __future__ import annotations

from typing import Iterable

from app.models import (
    ApplicabilityRecord,
    MixedOccupancyMethod,
    SprinklerStatus,
)


# Field weights — higher means "matters more for scoping retrieval and
# applicability predicates." Calibrated against the failure-mode table in
# docs/product-v2-prd.md §9.1 (occupancy + construction type + sprinklered
# eliminate the largest share of irrelevant requirements).
par_field_weights: dict[str, float] = {
    "occupancy": 0.25,
    "construction_type": 0.20,
    "sprinklered": 0.15,
    "mixed_occupancy_method": 0.10,
    "height_ft": 0.08,
    "area_sqft": 0.07,
    "stories": 0.05,
    "fire_separation_ft": 0.05,
    "hazardous_materials": 0.05,
}

# Sentinel — we treat "unknown" enum values as unfilled.
_UNKNOWN_ENUM_VALUES: set[str] = {
    SprinklerStatus.unknown.value,
    MixedOccupancyMethod.unknown.value,
}


def _is_filled(par: ApplicabilityRecord, field: str) -> bool:
    value = getattr(par, field, None)
    if value is None:
        return False
    if hasattr(value, "value") and value.value in _UNKNOWN_ENUM_VALUES:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    # hazardous_materials is a bool — "filled" just means the user has
    # committed an answer. We default to False in the DB, so to
    # distinguish "not answered" from "answered false" we would need a
    # nullable column. For MVP we accept the default-false convention and
    # count the field as filled.
    return True


def par_completeness(par: ApplicabilityRecord) -> float:
    """Return a 0..1 completeness score for a PAR.

    The score is a weighted sum of filled fields. Full weight is applied
    for hazardous_materials because its default (False) is a legitimate
    answer.
    """
    total_weight = sum(par_field_weights.values())
    earned = 0.0
    for field, weight in par_field_weights.items():
        if _is_filled(par, field):
            earned += weight
    return round(min(earned / total_weight, 1.0), 4)


def par_missing_fields(par: ApplicabilityRecord) -> list[str]:
    """Return unfilled PAR fields in weight order (most important first)."""
    missing: list[str] = []
    for field, _weight in sorted(
        par_field_weights.items(), key=lambda kv: kv[1], reverse=True
    ):
        if not _is_filled(par, field):
            missing.append(field)
    return missing


def next_submission_label(existing_labels: Iterable[str]) -> str:
    """Return the next unused ``S-NNN`` label."""
    max_n = 0
    for label in existing_labels:
        if not label or not label.startswith("S-"):
            continue
        try:
            n = int(label.removeprefix("S-"))
        except ValueError:
            continue
        max_n = max(max_n, n)
    return f"S-{max_n + 1:03d}"
