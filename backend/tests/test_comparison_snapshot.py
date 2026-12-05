"""Pure M10-B snapshot tests: P-1/P-2/P-3 and hard match rules."""

import uuid
from datetime import datetime, timezone
from typing import get_args

from app.modules.archive.item_schemas import ComparisonInputState, EffectiveValueView
from app.modules.comparison.schemas import ComparisonDimensionDTO, ResultCellDTO
from app.modules.comparison.snapshot import build_snapshot, request_hash
from app.modules.planning.schemas import RequirementDTO
from app.modules.property.queries import PropertySummary

_NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
_PLAN = uuid.uuid4()


def _property(name: str = "房源") -> PropertySummary:
    return PropertySummary(id=uuid.uuid4(), name=name, status="considering")


def _dimension(
    name: str = "租金",
    item_code: str | None = "rent_monthly",
    *,
    note: str | None = None,
) -> ComparisonDimensionDTO:
    return ComparisonDimensionDTO(
        name=name,
        item_code=item_code,
        note=note,
        source="default" if item_code else "custom",
        sort_order=1,
    )


def _requirement(
    *,
    kind: str = "hard",
    operator: str | None = "lte",
    value_number: float | None = 4500,
    value_text: str | None = None,
    item_code: str | None = "rent_monthly",
    dimension: str = "租金",
    unit: str | None = "元/月",
) -> RequirementDTO:
    return RequirementDTO(
        id=uuid.uuid4(),
        plan_id=_PLAN,
        name="需求",
        content=None,
        kind=kind,
        dimension=dimension,
        unit=unit,
        operator=operator,
        value_number=value_number,
        value_text=value_text,
        item_code=item_code,
        importance=3,
        status="active",
        created_at=_NOW,
        updated_at=_NOW,
    )


def _item(
    property_id: uuid.UUID,
    *,
    value_number: float | None = 4500,
    value_text: str | None = None,
    value_unit: str | None = "元/月",
    condition_label: str | None = None,
    confirm_status: str = "confirmed",
    has_open_difference: bool = False,
    source_status: str = "available",
    effective: bool = True,
    item_code: str | None = "rent_monthly",
    evidence_count: int = 1,
) -> EffectiveValueView:
    return EffectiveValueView(
        id=uuid.uuid4(),
        property_id=property_id,
        item_code=item_code,
        name="租金",
        category="费用",
        nature="费用信息",
        value_type="number" if value_number is not None else "text",
        value_text=value_text,
        value_number=value_number,
        value_unit=value_unit,
        value_bool=None,
        condition_label=condition_label,
        group_id=None,
        confirm_status=confirm_status,
        has_open_difference=has_open_difference,
        source_status=source_status,
        baseline_value_text=None,
        baseline_value_number=None,
        baseline_value_bool=None,
        baseline_value_unit=None,
        assertion_count=evidence_count,
        version=1,
        updated_at=_NOW,
        has_available_source=source_status == "available",
        has_baseline=confirm_status != "pending",
        effective=effective,
    )


def _states(properties, values):
    result = []
    for property_row in properties:
        rows = [item for item in values if item.property_id == property_row.id]
        result.append(
            ComparisonInputState(
                property_id=property_row.id,
                item_count=len(rows),
                max_updated_at=max((row.updated_at for row in rows), default=None),
            )
        )
    return result


def _build(properties, dimensions, requirements, values):
    return build_snapshot(
        dimensions=dimensions,
        properties=properties,
        requirements=requirements,
        values=values,
        input_states=_states(properties, values),
        open_issue_count=0,
        dimensions_updated_at=_NOW,
    )


def test_single_confirmed_value_produces_match_and_mismatch():
    first = _property("甲")
    second = _property("乙")
    values = [
        _item(first.id, value_number=4200),
        _item(second.id, value_number=4800),
    ]
    built = _build(
        [first, second],
        [_dimension()],
        [_requirement(operator="lte", value_number=4500)],
        values,
    )
    row = built.snapshot["rows"][0]
    assert row["condition_label"] is None
    assert row["condition_labels"] == []
    assert [cell["info_status"] for cell in row["cells"]] == ["confirmed", "confirmed"]
    assert [cell["match_status"] for cell in row["cells"]] == ["match", "mismatch"]
    assert [cell["value"] for cell in row["cells"]] == [4200, 4800]
    assert row["cells"][0]["value_display"] == "4200 元/月"
    assert "confirm_status" not in row["cells"][0]
    assert built.input_fingerprint
    assert len(built.input_fingerprint) == 64


def test_condition_labels_normalize_and_keep_originals():
    first = _property("甲")
    second = _property("乙")
    values = [
        _item(first.id, condition_label="含 物业费", value_number=4500),
        _item(second.id, condition_label="含  物业费", value_number=4200),
    ]
    built = _build(
        [first, second],
        [_dimension()],
        [_requirement()],
        values,
    )
    rows = built.snapshot["rows"]
    assert len(rows) == 1
    assert rows[0]["condition_label"] == "含 物业费"
    assert rows[0]["condition_labels"] == ["含 物业费", "含  物业费"]
    assert [cell["info_status"] for cell in rows[0]["cells"]] == [
        "confirmed",
        "confirmed",
    ]
    assert rows[0]["cells"][0]["value_display"] == "4500 元/月（含 物业费）"
    assert rows[0]["cells"][1]["value_display"] == "4200 元/月（含  物业费）"


def test_internal_space_is_significant_and_conditions_do_not_merge():
    first = _property("甲")
    second = _property("乙")
    values = [
        _item(first.id, condition_label="含 物业费", value_number=4500),
        _item(second.id, condition_label="含物业费", value_number=4200),
    ]
    built = _build([first, second], [_dimension()], [_requirement()], values)
    rent_rows = [
        row
        for row in built.snapshot["rows"]
        if row["dimension"]["item_code"] == "rent_monthly"
    ]
    assert {row["condition_label"] for row in rent_rows} == {
        "含 物业费",
        "含物业费",
    }
    assert all(len(row["cells"]) == 2 for row in rent_rows)
    for row in rent_rows:
        assert row["condition_labels"] in (["含 物业费"], ["含物业费"])
        assert all("candidates" not in cell for cell in row["cells"])
    # Each property has exactly its own row; no property sees a multi-candidate
    # cell caused by merging the two differently-spaced labels.
    statuses = {
        row["condition_label"]: {
            cell["property_id"]: cell["info_status"] for cell in row["cells"]
        }
        for row in rent_rows
    }
    assert statuses["含 物业费"][str(first.id)] == "confirmed"
    assert statuses["含 物业费"][str(second.id)] == "no_info"
    assert statuses["含物业费"][str(first.id)] == "no_info"
    assert statuses["含物业费"][str(second.id)] == "confirmed"


def test_unconditional_row_first_then_sorted_conditions():
    first = _property("甲")
    second = _property("乙")
    values = [
        _item(first.id, condition_label=None, value_number=4500),
        _item(second.id, condition_label="含物业费", value_number=4200),
        _item(second.id, condition_label="不含物业费", value_number=4800),
    ]
    built = _build(
        [first, second],
        [_dimension()],
        [_requirement()],
        values,
    )
    labels = [row["condition_label"] for row in built.snapshot["rows"]]
    assert labels[0] is None
    assert labels[1:] == sorted(labels[1:])
    assert set(labels[1:]) == {"含物业费", "不含物业费"}


def test_multi_candidates_are_no_info_and_preserved():
    first = _property("甲")
    second = _property("乙")
    values = [
        _item(first.id, condition_label="含 物业费", value_number=4500),
        _item(
            first.id,
            condition_label="含  物业费",
            value_number=4700,
            confirm_status="pending",
            effective=False,
        ),
        _item(second.id, condition_label="含 物业费", value_number=4200),
    ]
    built = _build(
        [first, second],
        [_dimension()],
        [_requirement()],
        values,
    )
    row = built.snapshot["rows"][0]
    cell = row["cells"][0]
    assert cell["info_status"] == "no_info"
    assert cell["match_status"] == "undetermined"
    assert cell["value"] is None
    assert cell["source_item_id"] is None
    assert cell["evidence_count"] == 0
    assert cell["value_display"] == "同一条件下存在 2 个信息项，无法确定唯一来源"
    assert len(cell["candidates"]) == 2
    assert {candidate["condition_label"] for candidate in cell["candidates"]} == {
        "含 物业费",
        "含  物业费",
    }
    assert {candidate["value_number"] for candidate in cell["candidates"]} == {4500, 4700}
    assert row["cells"][1]["info_status"] == "confirmed"


def test_info_status_mapping_including_recheck_and_difference():
    properties = [_property(f"p{index}") for index in range(5)]
    values = [
        _item(properties[0].id, value_number=4500),
        _item(
            properties[1].id,
            value_number=4800,
            has_open_difference=True,
            effective=False,
        ),
        _item(
            properties[2].id,
            value_number=4600,
            confirm_status="recheck",
            effective=False,
        ),
        _item(
            properties[3].id,
            value_number=4700,
            confirm_status="recheck",
            has_open_difference=True,
            effective=False,
        ),
    ]
    built = _build(
        properties,
        [_dimension()],
        [_requirement()],
        values,
    )
    cells = built.snapshot["rows"][0]["cells"]
    assert [cell["info_status"] for cell in cells] == [
        "confirmed",
        "difference",
        "pending",
        "difference",
        "no_info",
    ]
    assert cells[0]["value"] == 4500
    assert cells[1]["value"] is None
    assert cells[1]["value_display"] == "存在待处理差异"
    assert cells[2]["value"] is None
    assert cells[2]["value_display"] == "待复核（参考值：4600 元/月）"
    assert cells[3]["value_display"] == "待复核（参考值：4700 元/月）"
    assert cells[4]["value_display"] == "—"
    assert [cell["match_status"] for cell in cells] == [
        "match",
        "undetermined",
        "undetermined",
        "undetermined",
        "undetermined",
    ]


def test_hard_match_aliases_multi_hard_and_unknown_cases():
    property_row = _property()
    dimension = _dimension()
    values = [_item(property_row.id, value_number=4800, value_unit="元/月")]

    def match(requirements):
        built = _build([property_row], [dimension], requirements, values)
        return built.snapshot["rows"][0]["cells"][0]["match_status"]

    assert match([_requirement(operator="lte", value_number=4500)]) == "mismatch"
    assert match([_requirement(operator="LTE", value_number=5000)]) == "match"
    assert match(
        [
            _requirement(operator="lte", value_number=4500),
            _requirement(operator="gte", value_number=4000),
        ]
    ) == "mismatch"
    assert match([_requirement(operator="in", value_number=4000)]) == "undetermined"
    assert match([_requirement(operator="lte", value_number=4500, unit="元")]) == "undetermined"
    assert match([_requirement(kind="preference", operator=None)]) is None
    assert match([]) is None


def test_text_and_source_unavailable_rules():
    property_row = _property()
    text_value = _item(
        property_row.id,
        value_number=None,
        value_text="朝南",
        value_unit=None,
        source_status="unavailable",
    )
    text_requirement = _requirement(
        operator="contains",
        value_number=None,
        value_text="朝",
        item_code="rent_monthly",
    )
    built = _build([property_row], [_dimension()], [text_requirement], [text_value])
    cell = built.snapshot["rows"][0]["cells"][0]
    assert cell["info_status"] == "confirmed"
    assert cell["match_status"] == "match"
    assert cell["value_display"] == "朝南（来源不可查证）"


def test_empty_item_code_dimension_uses_note_and_has_no_rows_without_dimensions():
    property_row = _property()
    built = _build(
        [property_row],
        [_dimension(name="备注", item_code=None, note="需要人工确认")],
        [],
        [],
    )
    row = built.snapshot["rows"][0]
    assert row["condition_label"] is None
    assert row["cells"][0]["info_status"] == "no_info"
    assert row["cells"][0]["value_display"] == "需要人工确认"
    assert row["cells"][0]["match_status"] is None

    empty = _build([property_row], [], [], [])
    assert empty.snapshot["rows"] == []


def test_fingerprint_stable_and_request_hash_is_comparison_scoped():
    property_row = _property()
    values = [_item(property_row.id)]
    requirement = _requirement()
    first = _build([property_row], [_dimension()], [requirement], values)
    second = _build([property_row], [_dimension()], [requirement], values)
    assert first.input_fingerprint == second.input_fingerprint
    user_id = uuid.uuid4()
    comparison_id = uuid.uuid4()
    assert request_hash(user_id, comparison_id) == request_hash(
        user_id, comparison_id
    )
    assert request_hash(user_id, comparison_id) != request_hash(
        user_id, uuid.uuid4()
    )


def test_condition_casefold_aligns_without_fuzzy_matching():
    first = _property("甲")
    second = _property("乙")
    values = [
        _item(first.id, condition_label="Rent Included", value_number=4500),
        _item(second.id, condition_label="rent included", value_number=4200),
    ]
    built = _build([first, second], [_dimension()], [_requirement()], values)
    assert len(built.snapshot["rows"]) == 1
    assert built.snapshot["rows"][0]["condition_labels"] == [
        "Rent Included",
        "rent included",
    ]


def test_info_status_vocabulary_is_five_and_not_applicable_is_not_produced():
    allowed = set(get_args(ResultCellDTO.model_fields["info_status"].annotation))
    assert allowed == {
        "confirmed",
        "pending",
        "no_info",
        "difference",
        "not_applicable",
    }
    property_row = _property()
    built = _build([property_row], [_dimension()], [_requirement()], [])
    statuses = {
        cell["info_status"]
        for row in built.snapshot["rows"]
        for cell in row["cells"]
    }
    assert statuses == {"no_info"}
