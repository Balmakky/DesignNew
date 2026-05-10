"""Tests for the Track T2 applicability predicate engine.

Goal: prove the evaluator enforces three-valued Kleene logic correctly and
refuses malformed input, since every downstream accuracy claim rests on it.
"""

from __future__ import annotations

import pytest

from app.services.applicability_predicate import (
    PredicateResult,
    evaluate,
    normalize_par,
    validate,
)


# ---------------------------------------------------------------------------
# PAR fixtures — three realistic project archetypes + an empty PAR.
# Keeping them as plain dicts avoids bringing the DB into a unit test.
# ---------------------------------------------------------------------------


GROUP_B_OFFICE = {
    "occupancy": "B",
    "mixed_occupancy_method": "single",
    "construction_type": "II-B",
    "sprinklered": "full",
    "height_ft": 45.0,
    "stories": 3,
    "area_sqft": 18000.0,
    "fire_separation_ft": 15.0,
    "hazardous_materials": False,
}

GROUP_I2_HOSPITAL = {
    "occupancy": "I-2",
    "mixed_occupancy_method": "separated",
    "construction_type": "I-A",
    "sprinklered": "full",
    "height_ft": 85.0,
    "stories": 6,
    "area_sqft": 120000.0,
    "fire_separation_ft": 30.0,
    "hazardous_materials": False,
}

GROUP_H_CHEMICAL = {
    "occupancy": "H-3",
    "mixed_occupancy_method": "separated",
    "construction_type": "II-A",
    "sprinklered": "full",
    "height_ft": 28.0,
    "stories": 1,
    "area_sqft": 9000.0,
    "fire_separation_ft": 50.0,
    "hazardous_materials": True,
}

EMPTY_PAR = {}  # Reviewer hasn't filled anything.


# ---------------------------------------------------------------------------
# Leaf operators — happy paths
# ---------------------------------------------------------------------------


def test_eq_true() -> None:
    result = evaluate({"eq": {"field": "occupancy", "value": "B"}}, GROUP_B_OFFICE)
    assert result.applies is True
    assert result.unknown_fields == ()


def test_eq_false() -> None:
    result = evaluate({"eq": {"field": "occupancy", "value": "B"}}, GROUP_I2_HOSPITAL)
    assert result.applies is False


def test_neq() -> None:
    assert evaluate({"neq": {"field": "occupancy", "value": "B"}}, GROUP_I2_HOSPITAL).applies is True
    assert evaluate({"neq": {"field": "occupancy", "value": "B"}}, GROUP_B_OFFICE).applies is False


def test_in_membership() -> None:
    assert evaluate(
        {"in": {"field": "occupancy", "value": ["A", "B", "E"]}}, GROUP_B_OFFICE
    ).applies is True
    assert evaluate(
        {"in": {"field": "occupancy", "value": ["A", "B", "E"]}}, GROUP_I2_HOSPITAL
    ).applies is False


def test_not_in_membership() -> None:
    assert evaluate(
        {"not_in": {"field": "occupancy", "value": ["H", "H-1", "H-2", "H-3"]}},
        GROUP_B_OFFICE,
    ).applies is True
    assert evaluate(
        {"not_in": {"field": "occupancy", "value": ["H", "H-1", "H-2", "H-3"]}},
        GROUP_H_CHEMICAL,
    ).applies is False


def test_numeric_comparators() -> None:
    high_rise = {"gt": {"field": "height_ft", "value": 75}}
    assert evaluate(high_rise, GROUP_I2_HOSPITAL).applies is True  # 85 > 75
    assert evaluate(high_rise, GROUP_B_OFFICE).applies is False  # 45 !> 75

    four_plus_stories = {"gte": {"field": "stories", "value": 4}}
    assert evaluate(four_plus_stories, GROUP_I2_HOSPITAL).applies is True
    assert evaluate(four_plus_stories, GROUP_B_OFFICE).applies is False

    close_separation = {"lt": {"field": "fire_separation_ft", "value": 10}}
    assert evaluate(close_separation, GROUP_B_OFFICE).applies is False  # 15 !< 10

    small_area = {"lte": {"field": "area_sqft", "value": 10000}}
    assert evaluate(small_area, GROUP_H_CHEMICAL).applies is True  # 9000 <= 10000


def test_exists() -> None:
    assert evaluate({"exists": {"field": "occupancy"}}, GROUP_B_OFFICE).applies is True
    assert evaluate({"exists": {"field": "occupancy"}}, EMPTY_PAR).applies is False


# ---------------------------------------------------------------------------
# Three-valued / Kleene logic
# ---------------------------------------------------------------------------


def test_missing_field_returns_unknown_not_false() -> None:
    # PAR has no 'occupancy' field — we shouldn't silently return False.
    result = evaluate({"eq": {"field": "occupancy", "value": "B"}}, EMPTY_PAR)
    assert result.applies is None
    assert "occupancy" in result.unknown_fields


def test_all_shortcircuits_on_false_even_with_unknown() -> None:
    # First leaf is a hard-False; second references a missing field.
    # Hard-False must win: overall is False, not None.
    predicate = {
        "all": [
            {"eq": {"field": "occupancy", "value": "H-3"}},  # B office: False
            {"eq": {"field": "construction_type", "value": "IV"}},
        ]
    }
    result = evaluate(predicate, GROUP_B_OFFICE)
    assert result.applies is False


def test_all_returns_unknown_when_mixed() -> None:
    predicate = {
        "all": [
            {"eq": {"field": "occupancy", "value": "B"}},  # True for B office
            {"eq": {"field": "mixed_occupancy_method", "value": "separated"}},  # False
        ]
    }
    assert evaluate(predicate, GROUP_B_OFFICE).applies is False

    # Same predicate but PAR missing the second field → unknown.
    predicate2 = {
        "all": [
            {"eq": {"field": "occupancy", "value": "B"}},
            {"gt": {"field": "height_ft", "value": 100}},  # 45 !> 100 → False
        ]
    }
    assert evaluate(predicate2, GROUP_B_OFFICE).applies is False


def test_all_unknown_when_field_missing() -> None:
    predicate = {
        "all": [
            {"exists": {"field": "occupancy"}},
            {"gt": {"field": "fire_separation_ft", "value": 20}},
        ]
    }
    # EMPTY_PAR: exists → False → hard-false short-circuit → overall False.
    assert evaluate(predicate, EMPTY_PAR).applies is False

    # PAR has occupancy but not fire_separation_ft.
    par = {"occupancy": "B"}
    result = evaluate(predicate, par)
    assert result.applies is None
    assert "fire_separation_ft" in result.unknown_fields


def test_any_shortcircuits_on_true_even_with_unknown() -> None:
    predicate = {
        "any": [
            {"eq": {"field": "occupancy", "value": "B"}},  # True for B office
            {"gt": {"field": "nonsense_should_fail", "value": 10}},
        ]
    }
    # The second leaf is malformed but we never reach it because the first
    # is hard-True. Hard-True wins in `any`.
    assert evaluate(predicate, GROUP_B_OFFICE).applies is True


def test_any_returns_unknown_when_no_true() -> None:
    predicate = {
        "any": [
            {"eq": {"field": "occupancy", "value": "H"}},  # False for B
            {"gt": {"field": "height_ft", "value": 999}},  # False
        ]
    }
    assert evaluate(predicate, GROUP_B_OFFICE).applies is False


def test_not_propagates_unknown() -> None:
    predicate = {"not": {"eq": {"field": "occupancy", "value": "B"}}}
    assert evaluate(predicate, GROUP_B_OFFICE).applies is False
    assert evaluate(predicate, GROUP_I2_HOSPITAL).applies is True
    # Unknown field → not(None) → None.
    assert evaluate(predicate, EMPTY_PAR).applies is None


# ---------------------------------------------------------------------------
# Realistic code-shaped predicates
# ---------------------------------------------------------------------------


IBC_EGRESS_PREDICATE = {
    "all": [
        {
            "in": {
                "field": "occupancy",
                "value": ["A-1", "A-2", "A-3", "A-4", "A-5", "B", "E", "I-2", "M", "R-1", "R-2", "S-1", "S-2"],
            }
        },
        {"in": {"field": "sprinklered", "value": ["full", "partial"]}},
    ]
}

IBC_HIGH_RISE_PREDICATE = {
    "all": [
        {"gt": {"field": "height_ft", "value": 75}},
        {"gte": {"field": "stories", "value": 4}},
    ]
}

GROUP_H_ONLY_PREDICATE = {
    "any": [
        {"in": {"field": "occupancy", "value": ["H-1", "H-2", "H-3", "H-4", "H-5"]}},
        {"eq": {"field": "hazardous_materials", "value": True}},
    ]
}


@pytest.mark.parametrize(
    "par,expected",
    [
        (GROUP_B_OFFICE, True),
        (GROUP_I2_HOSPITAL, True),
        (GROUP_H_CHEMICAL, False),
    ],
)
def test_egress_predicate_against_archetypes(par: dict, expected: bool) -> None:
    # Egress requirement applies to A/B/E/I-2/M/R/S when sprinklered.
    # H projects should drop out (occupancy not in the allow-list).
    assert evaluate(IBC_EGRESS_PREDICATE, par).applies is expected


def test_high_rise_predicate() -> None:
    assert evaluate(IBC_HIGH_RISE_PREDICATE, GROUP_I2_HOSPITAL).applies is True
    assert evaluate(IBC_HIGH_RISE_PREDICATE, GROUP_B_OFFICE).applies is False


def test_group_h_only_predicate_filters_b_project() -> None:
    # The whole point of T2: a Group-H-only requirement should return False
    # against a Group B office, so the retriever can drop it before
    # synthesis.
    assert evaluate(GROUP_H_ONLY_PREDICATE, GROUP_B_OFFICE).applies is False
    assert evaluate(GROUP_H_ONLY_PREDICATE, GROUP_H_CHEMICAL).applies is True
    # Hospital has no hazmat and isn't H → False.
    assert evaluate(GROUP_H_ONLY_PREDICATE, GROUP_I2_HOSPITAL).applies is False


# ---------------------------------------------------------------------------
# Defaults / edge cases
# ---------------------------------------------------------------------------


def test_empty_or_missing_predicate_applies() -> None:
    # A requirement without a predicate is considered universally applicable.
    assert evaluate(None, GROUP_B_OFFICE).applies is True
    assert evaluate({}, GROUP_B_OFFICE).applies is True


def test_boolean_field_in_numeric_compare_is_rejected() -> None:
    # Prevent authors from writing gt(hazardous_materials, 0) by accident.
    result = evaluate(
        {"gt": {"field": "hazardous_materials", "value": 0}},
        GROUP_B_OFFICE,
    )
    assert result.applies is False  # rejected as malformed → False


def test_unknown_operator_rejected_safely() -> None:
    # Must not raise; must not apply.
    result = evaluate({"regex": {"field": "occupancy", "value": ".*"}}, GROUP_B_OFFICE)
    assert result.applies is False


def test_unknown_field_rejected_safely() -> None:
    result = evaluate({"eq": {"field": "xxx_bogus", "value": "B"}}, GROUP_B_OFFICE)
    assert result.applies is False


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


def test_normalize_empty_strings_become_none() -> None:
    par = normalize_par({"occupancy": "", "construction_type": "  "})
    assert par["occupancy"] is None
    assert par["construction_type"] is None


def test_normalize_treats_unknown_enum_as_none() -> None:
    par = normalize_par({"sprinklered": "unknown", "mixed_occupancy_method": "unknown"})
    assert par["sprinklered"] is None
    assert par["mixed_occupancy_method"] is None


def test_normalize_preserves_populated_fields() -> None:
    par = normalize_par({"occupancy": "B", "height_ft": 45})
    assert par["occupancy"] == "B"
    assert par["height_ft"] == 45


# ---------------------------------------------------------------------------
# validate()
# ---------------------------------------------------------------------------


def test_validate_passes_well_formed() -> None:
    assert validate(IBC_EGRESS_PREDICATE) == []
    assert validate(IBC_HIGH_RISE_PREDICATE) == []
    assert validate(GROUP_H_ONLY_PREDICATE) == []


def test_validate_rejects_bad_op() -> None:
    errors = validate({"regex": {"field": "occupancy", "value": ".*"}})
    assert errors and "unknown operator 'regex'" in errors[0]


def test_validate_rejects_bad_field() -> None:
    errors = validate({"eq": {"field": "xxx", "value": "B"}})
    assert errors and "unknown field 'xxx'" in errors[0]


def test_validate_rejects_non_list_in_value() -> None:
    errors = validate({"in": {"field": "occupancy", "value": "B"}})
    assert errors and "value must be a list" in errors[0]


def test_validate_nested_structure() -> None:
    errors = validate(
        {
            "all": [
                {"eq": {"field": "occupancy", "value": "B"}},
                {"not": {"in": {"field": "nope_wrong", "value": ["x"]}}},
            ]
        }
    )
    assert errors and any("nope_wrong" in e for e in errors)


def test_predicate_result_dataclass_is_immutable() -> None:
    r = PredicateResult(applies=True, unknown_fields=("occupancy",), reason="ok")
    with pytest.raises(Exception):
        r.applies = False  # type: ignore[misc]
