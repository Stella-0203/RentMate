"""Boundary tests for extract_material's structured output schema.

The schema must accept outputs that the archive service can persist and reject
outputs that would fail only later, at the service/DB boundary. No database and
no model call is used here.
"""

import math
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.modules.agent.schemas import MaterialCandidates


def _candidate(**overrides: object) -> dict[str, object]:
    candidate: dict[str, object] = {
        "target_item_code": "rent_monthly",
        "name": "月租金",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": "月租金4500元",
        "locator": {"page": 1, "char_start": 0, "char_end": 8},
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }
    candidate.update(overrides)
    return candidate


def _parse(candidate: dict[str, object]) -> MaterialCandidates:
    return MaterialCandidates.model_validate({"candidates": [candidate]})


def test_minimal_valid_output_is_accepted() -> None:
    parsed = _parse(
        _candidate(
            value={"number": 4500},
            locator={},
            uncertainty_note="",
        )
    )
    candidate = parsed.candidates[0]
    assert candidate.value.number == 4500
    assert candidate.value.text is None
    assert candidate.value.unit is None
    assert candidate.locator.page is None
    assert candidate.condition_label is None


def test_full_valid_output_is_accepted() -> None:
    parsed = _parse(
        _candidate(
            condition_label="月付",
            confidence=1.0,
        )
    )
    candidate = parsed.candidates[0]
    assert candidate.value.text == "4500元/月"
    assert candidate.value.unit == "元/月"
    assert candidate.condition_label == "月付"
    assert candidate.confidence == 1.0


def test_optional_fields_may_be_missing_or_null() -> None:
    candidate = _candidate(
        value={"number": 4500, "text": None, "unit": None},
        locator={"page": None, "char_start": None, "char_end": None},
        condition_label=None,
    )
    parsed = _parse(candidate)
    assert parsed.candidates[0].condition_label is None


def test_text_only_value_is_accepted() -> None:
    parsed = _parse(_candidate(value={"text": "押一付三"}))
    assert parsed.candidates[0].value.text == "押一付三"
    assert parsed.candidates[0].value.number is None


def test_text_and_number_together_remain_accepted() -> None:
    # Persistence prefers number when both are present; keeping both accepted
    # preserves compatibility with existing model examples and tests.
    parsed = _parse(_candidate(value={"text": "4500元/月", "number": 4500}))
    assert parsed.candidates[0].value.number == 4500


@pytest.mark.parametrize(
    "field,value",
    [
        ("target_item_code", " "),
        ("name", "   "),
        ("category", " "),
        ("nature", "\t"),
        ("excerpt", "  \n"),
    ],
)
def test_required_strings_reject_blank_values(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _parse(_candidate(**{field: value}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("target_item_code", "c" * 65),
        ("name", "n" * 121),
        ("category", "c" * 33),
        ("nature", "n" * 33),
        ("excerpt", "e" * 20_001),
    ],
)
def test_required_strings_enforce_persistence_limits(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _parse(_candidate(**{field: value}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("value", {"unit": "元/月"}),
        ("value", {}),
        ("value", {"text": "   "}),
        ("value", "4500"),
    ],
)
def test_invalid_value_objects_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _parse(_candidate(**{field: value}))


def test_optional_string_limits_match_persistence() -> None:
    parsed = _parse(
        _candidate(
            value={"number": 4500, "unit": "u" * 16},
            condition_label="条" * 200,
        )
    )
    assert len(parsed.candidates[0].value.unit or "") == 16
    assert len(parsed.candidates[0].condition_label or "") == 200

    with pytest.raises(ValidationError):
        _parse(_candidate(value={"number": 4500, "unit": "u" * 17}))
    with pytest.raises(ValidationError):
        _parse(_candidate(condition_label="条" * 201))


@pytest.mark.parametrize(
    "number",
    [0.00001, 1.234567, 10_000_000_000, -10_000_000_000, math.inf, math.nan],
)
def test_numbers_outside_persistence_range_are_rejected(number: float) -> None:
    with pytest.raises(ValidationError):
        _parse(_candidate(value={"number": number}))


def test_number_with_four_decimal_places_is_accepted() -> None:
    parsed = _parse(_candidate(value={"number": 0.0001}))
    assert parsed.candidates[0].value.number == 0.0001


@pytest.mark.parametrize("confidence", [-0.1, 1.1, math.inf, math.nan])
def test_confidence_outside_zero_to_one_is_rejected(confidence: float) -> None:
    with pytest.raises(ValidationError):
        _parse(_candidate(confidence=confidence))


@pytest.mark.parametrize("confidence", [0, 1, 0.5])
def test_confidence_boundaries_are_accepted(confidence: float) -> None:
    parsed = _parse(_candidate(confidence=confidence))
    assert parsed.candidates[0].confidence == confidence


@pytest.mark.parametrize(
    "overrides",
    [
        {"relation_to_existing": "related"},
        {"locator": []},
        {"confidence": "high"},
        {"target_item_code": 123},
        {"name": 123},
    ],
)
def test_invalid_types_and_enums_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _parse(_candidate(**overrides))


@pytest.mark.parametrize(
    "missing",
    [
        "target_item_code",
        "name",
        "category",
        "nature",
        "value",
        "excerpt",
        "locator",
        "relation_to_existing",
        "confidence",
        "uncertainty_note",
    ],
)
def test_missing_required_fields_are_rejected(missing: str) -> None:
    candidate = _candidate()
    candidate.pop(missing)
    with pytest.raises(ValidationError):
        _parse(candidate)


def test_extra_fields_are_rejected() -> None:
    candidate = _candidate(extra_field="not allowed")
    with pytest.raises(ValidationError):
        _parse(candidate)


def test_top_level_key_must_be_candidates() -> None:
    with pytest.raises(ValidationError):
        MaterialCandidates.model_validate({"items": []})
    with pytest.raises(ValidationError):
        MaterialCandidates.model_validate([_candidate()])


def test_empty_candidates_list_is_valid() -> None:
    assert MaterialCandidates.model_validate({"candidates": []}).candidates == []


def test_max_length_boundaries_are_accepted() -> None:
    candidate = _candidate(
        target_item_code="c" * 64,
        name="n" * 120,
        category="c" * 32,
        nature="n" * 32,
        excerpt="e" * 20_000,
        value={"text": "t" * 20_000, "unit": "u" * 16},
        condition_label="条" * 200,
    )
    parsed = _parse(candidate)
    assert len(parsed.candidates[0].name) == 120
    assert len(parsed.candidates[0].excerpt) == 20_000


def test_schema_does_not_mutate_the_caller_payload() -> None:
    candidate = _candidate()
    original = deepcopy(candidate)
    _parse(candidate)
    assert candidate == original
