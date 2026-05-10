"""Applicability predicate engine (Track T2).

A *predicate* is a small deterministic JSON expression attached to a
``KbRequirement`` that decides whether the requirement applies to a given
project's PAR (Project Applicability Record). The engine is pure Python,
side-effect free, and does NOT call an LLM. That's the point — applicability
decisions have to be explainable and auditable.

Grammar
-------

A predicate is a dict with exactly one top-level key.

Boolean combinators::

    {"all": [<p1>, <p2>, ...]}   # AND
    {"any": [<p1>, <p2>, ...]}   # OR
    {"not": <p>}                 # NOT

Leaf tests (the sub-object is always ``{"field": "<par_field>", "value": ...}``;
``value`` is omitted for ``exists``)::

    {"eq":     {"field": "occupancy",         "value": "B"}}
    {"neq":    {"field": "occupancy",         "value": "H"}}
    {"in":     {"field": "occupancy",         "value": ["A", "B", "E"]}}
    {"not_in": {"field": "occupancy",         "value": ["H"]}}
    {"gt":     {"field": "height_ft",         "value": 75}}
    {"gte":    {"field": "stories",           "value": 4}}
    {"lt":     {"field": "fire_separation_ft","value": 10}}
    {"lte":    {"field": "area_sqft",         "value": 12000}}
    {"exists": {"field": "construction_type"}}

Three-valued logic
------------------

Evaluation returns ``True``, ``False``, or ``None``. ``None`` means "the PAR
doesn't carry enough information to decide" — typically because a referenced
field is unpopulated. Unknowns propagate through the combinators using the
standard Kleene semantics::

    all([True,  None, True])   → None
    all([False, None])         → False     # any hard-False still wins
    any([True,  None])         → True      # any hard-True still wins
    any([False, None])         → None
    not(None)                  → None

The caller is expected to treat ``None`` as "show this requirement but flag it
as needing more PAR data," not as "drop it." That policy lives in the
``ApplicabilityVerifier`` (review engine), not here.

Normalization
-------------

The PAR is normalized into a flat string/number/bool dict before evaluation so
the engine doesn't depend on the ORM shape. Enum values expose their ``.value``
attribute. ``unknown`` enum values are treated as unpopulated.

Why not JSONLogic?
------------------

JSONLogic is clever but uses ``$.field`` JSON-path refs that are clumsy to
validate, doesn't have a proper unknown-value story, and the nested bracketed
syntax reads poorly in review notes. Our grammar is a deliberate, minimal
subset designed to be readable in audit output.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

from app.models import (
    ApplicabilityRecord,
    MixedOccupancyMethod,
    SprinklerStatus,
)


# ---------------------------------------------------------------------------
# Typed sentinels
# ---------------------------------------------------------------------------


# Enum values that mean "the user hasn't answered this yet" — equivalent to
# None for predicate purposes.
_UNKNOWN_ENUM_VALUES: frozenset[str] = frozenset(
    {
        SprinklerStatus.unknown.value,
        MixedOccupancyMethod.unknown.value,
    }
)


# Fields the engine can reference. Guard against typos in hand-authored
# predicates and keep retrieval auditing easy ("a predicate touched the
# occupancy field" is meaningful; "$.xxxjhjkyz" is not).
_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "occupancy",
        "mixed_occupancy_method",
        "construction_type",
        "sprinklered",
        "height_ft",
        "stories",
        "area_sqft",
        "fire_separation_ft",
        "hazardous_materials",
    }
)


_COMBINATORS: frozenset[str] = frozenset({"all", "any", "not"})
_LEAF_OPS: frozenset[str] = frozenset(
    {"eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "exists"}
)


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PredicateResult:
    """Outcome of a predicate evaluation against a PAR.

    ``applies``
        True  — predicate proven true (the requirement applies)
        False — predicate proven false (the requirement does NOT apply)
        None  — not enough PAR information to decide

    ``unknown_fields``
        PAR fields referenced by the predicate that were not populated.
        Useful for UI hints: "this requirement's applicability depends on
        occupancy and sprinklered, which your PAR hasn't captured yet."

    ``reason``
        Short human-readable trace for audit logs. E.g. "occupancy in [A,B,E]
        matched 'B'" or "height_ft > 75 but PAR is missing height_ft".
    """

    applies: bool | None
    unknown_fields: tuple[str, ...] = ()
    reason: str = ""


# ---------------------------------------------------------------------------
# PAR normalization
# ---------------------------------------------------------------------------


def normalize_par(par: ApplicabilityRecord | Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a flat ``{field: value}`` dict suitable for predicate eval.

    Strings that are empty/whitespace, ``None``, and enum values that are
    equivalent to "unknown" are coerced to ``None`` so the evaluator can
    propagate missing-data state cleanly.
    """
    if par is None:
        return {}

    out: dict[str, Any] = {}
    for field in _ALLOWED_FIELDS:
        if isinstance(par, Mapping):
            value = par.get(field)
        else:
            value = getattr(par, field, None)

        # Unwrap SQLAlchemy enum values.
        if hasattr(value, "value"):
            value = value.value

        # Empty strings → None.
        if isinstance(value, str):
            value = value.strip()
            if not value or value in _UNKNOWN_ENUM_VALUES:
                value = None

        # NaN → None (guard against upstream float weirdness).
        if isinstance(value, float) and math.isnan(value):
            value = None

        out[field] = value
    return out


# ---------------------------------------------------------------------------
# Public evaluator
# ---------------------------------------------------------------------------


def evaluate(
    predicate: Mapping[str, Any] | None,
    par: ApplicabilityRecord | Mapping[str, Any] | None,
) -> PredicateResult:
    """Evaluate a predicate against a PAR.

    Missing or empty predicates return ``applies=True`` — the requirement is
    considered unconditionally applicable. This matches the conservative
    default used by authors who haven't yet attached a predicate.
    """
    if not predicate:
        return PredicateResult(applies=True, reason="no predicate attached")

    par_dict = normalize_par(par)
    unknown: set[str] = set()
    applies, reason = _eval(predicate, par_dict, unknown)
    return PredicateResult(
        applies=applies,
        unknown_fields=tuple(sorted(unknown)),
        reason=reason,
    )


def validate(predicate: Mapping[str, Any] | None) -> list[str]:
    """Return a list of human-readable problems with a predicate.

    Empty list means the predicate is well-formed. Used by seed tooling and
    future authoring UIs to catch typos early.
    """
    errors: list[str] = []
    if predicate is None:
        return errors
    if not isinstance(predicate, Mapping):
        return ["predicate must be a JSON object"]
    _validate(predicate, path="$", errors=errors)
    return errors


# ---------------------------------------------------------------------------
# Internal evaluation
# ---------------------------------------------------------------------------


def _eval(
    node: Mapping[str, Any],
    par: Mapping[str, Any],
    unknown: set[str],
) -> tuple[bool | None, str]:
    if not isinstance(node, Mapping) or len(node) != 1:
        return False, "malformed predicate node"

    op, arg = next(iter(node.items()))

    if op == "all":
        if not isinstance(arg, list) or not arg:
            return False, "'all' requires a non-empty list"
        return _kleene_all(arg, par, unknown)
    if op == "any":
        if not isinstance(arg, list) or not arg:
            return False, "'any' requires a non-empty list"
        return _kleene_any(arg, par, unknown)
    if op == "not":
        sub, reason = _eval(arg, par, unknown)
        if sub is None:
            return None, f"not({reason})"
        return not sub, f"not({reason})"

    if op not in _LEAF_OPS:
        return False, f"unknown operator '{op}'"

    if not isinstance(arg, Mapping) or "field" not in arg:
        return False, f"'{op}' requires a field arg"

    field = arg["field"]
    if field not in _ALLOWED_FIELDS:
        return False, f"unknown field '{field}' in '{op}'"

    value = par.get(field)

    if op == "exists":
        result = value is not None
        if not result:
            unknown.add(field)
        return result, f"exists({field})→{result}"

    if value is None:
        unknown.add(field)
        return None, f"{op}({field}, …) unknown — {field} missing"

    if op == "eq":
        return value == arg.get("value"), f"eq({field}={value!r}, {arg.get('value')!r})"
    if op == "neq":
        return value != arg.get("value"), f"neq({field}={value!r}, {arg.get('value')!r})"
    if op == "in":
        choices = arg.get("value")
        if not isinstance(choices, list):
            return False, "'in' value must be a list"
        return value in choices, f"in({field}={value!r}, {choices})"
    if op == "not_in":
        choices = arg.get("value")
        if not isinstance(choices, list):
            return False, "'not_in' value must be a list"
        return value not in choices, f"not_in({field}={value!r}, {choices})"

    # Numeric comparators. Coerce both sides; bool is rejected because
    # ``True > 0`` is accidental in Python and not what authors mean.
    if op in {"gt", "gte", "lt", "lte"}:
        threshold = arg.get("value")
        if isinstance(value, bool) or isinstance(threshold, bool):
            return False, f"{op}({field}): boolean not allowed in numeric compare"
        if not isinstance(value, (int, float)) or not isinstance(threshold, (int, float)):
            return False, f"{op}({field}): non-numeric operand"
        if op == "gt":
            return value > threshold, f"gt({field}={value}, {threshold})"
        if op == "gte":
            return value >= threshold, f"gte({field}={value}, {threshold})"
        if op == "lt":
            return value < threshold, f"lt({field}={value}, {threshold})"
        if op == "lte":
            return value <= threshold, f"lte({field}={value}, {threshold})"

    # Defensive: every op above is either handled or listed in _LEAF_OPS.
    return False, f"unhandled operator '{op}'"  # pragma: no cover


def _kleene_all(
    nodes: list[Any],
    par: Mapping[str, Any],
    unknown: set[str],
) -> tuple[bool | None, str]:
    saw_unknown = False
    reasons: list[str] = []
    for node in nodes:
        sub, reason = _eval(node, par, unknown)
        reasons.append(reason)
        if sub is False:
            return False, f"all({'; '.join(reasons)})"  # hard-false wins
        if sub is None:
            saw_unknown = True
    if saw_unknown:
        return None, f"all({'; '.join(reasons)})"
    return True, f"all({'; '.join(reasons)})"


def _kleene_any(
    nodes: list[Any],
    par: Mapping[str, Any],
    unknown: set[str],
) -> tuple[bool | None, str]:
    saw_unknown = False
    reasons: list[str] = []
    for node in nodes:
        sub, reason = _eval(node, par, unknown)
        reasons.append(reason)
        if sub is True:
            return True, f"any({'; '.join(reasons)})"  # hard-true wins
        if sub is None:
            saw_unknown = True
    if saw_unknown:
        return None, f"any({'; '.join(reasons)})"
    return False, f"any({'; '.join(reasons)})"


def _validate(node: Any, path: str, errors: list[str]) -> None:
    if not isinstance(node, Mapping) or len(node) != 1:
        errors.append(f"{path}: must be a single-key object")
        return
    op, arg = next(iter(node.items()))
    if op in _COMBINATORS:
        if op == "not":
            _validate(arg, f"{path}.not", errors)
            return
        if not isinstance(arg, list) or not arg:
            errors.append(f"{path}.{op}: must be a non-empty list")
            return
        for i, sub in enumerate(arg):
            _validate(sub, f"{path}.{op}[{i}]", errors)
        return
    if op not in _LEAF_OPS:
        errors.append(f"{path}: unknown operator '{op}'")
        return
    if not isinstance(arg, Mapping) or "field" not in arg:
        errors.append(f"{path}.{op}: needs a 'field' key")
        return
    if arg["field"] not in _ALLOWED_FIELDS:
        errors.append(f"{path}.{op}: unknown field '{arg['field']}'")
    if op in {"in", "not_in"} and not isinstance(arg.get("value"), list):
        errors.append(f"{path}.{op}: value must be a list")
    if op in {"gt", "gte", "lt", "lte"}:
        if not isinstance(arg.get("value"), (int, float)) or isinstance(arg.get("value"), bool):
            errors.append(f"{path}.{op}: value must be numeric")
    if op in {"eq", "neq"} and "value" not in arg:
        errors.append(f"{path}.{op}: missing 'value'")
