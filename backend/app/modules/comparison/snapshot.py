"""Pure M10-B snapshot calculation.

No database access: callers pass public M02/M03/M04 DTOs. The rules here are
the frozen P-1/P-2/P-3 semantics only; persistence, locking and stale reads
live in service.py.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.archive.item_schemas import ComparisonInputState, EffectiveValueView
from app.modules.comparison.schemas import ComparisonDimensionDTO
from app.modules.extraction.alignment import normalize_text
from app.modules.planning.schemas import RequirementDTO
from app.modules.property.queries import PropertySummary

SNAPSHOT_VERSION = 1

_OPERATORS = {
    ">=": ">=",
    "gte": ">=",
    "<=": "<=",
    "lte": "<=",
    ">": ">",
    "gt": ">",
    "<": "<",
    "lt": "<",
    "=": "=",
    "eq": "=",
    "contains": "contains",
}
_MULTI_DISPLAY = "同一条件下存在 {count} 个信息项，无法确定唯一来源"
_PENDING_DISPLAY = "待确认"
_DIFFERENCE_DISPLAY = "存在待处理差异"
_SOURCE_WARNING = "（来源不可查证）"


@dataclass(frozen=True)
class SnapshotBuild:
    snapshot: dict[str, Any]
    input_fingerprint: str


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def request_hash(user_id: uuid.UUID, comparison_id: uuid.UUID) -> str:
    """Idempotency identity: same key is only replayable on the same comparison.

    Input changes deliberately do not change this hash: the frozen I1 rule
    replays the existing result and requires a new key for a fresh one.
    """

    return sha256_hex(
        _canonical_json(
            {
                "comparison_id": str(comparison_id),
                "user_id": str(user_id),
            }
        )
    )


def _format_number(value: float | int | Decimal | None) -> str:
    if value is None:
        return ""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    if not number.is_finite():
        return str(value)
    text = format(number, "f").rstrip("0").rstrip(".")
    return text or "0"


def _format_scalar(item: EffectiveValueView) -> str:
    if item.value_number is not None:
        text = _format_number(item.value_number)
    elif item.value_text is not None:
        text = item.value_text
    elif item.value_bool is not None:
        text = "是" if item.value_bool else "否"
    else:
        return "—"
    unit = (item.value_unit or "").strip()
    return f"{text} {unit}" if unit else text


def _with_condition(text: str, item: EffectiveValueView) -> str:
    label = (item.condition_label or "").strip()
    return f"{text}（{label}）" if label else text


def _with_source(text: str, item: EffectiveValueView) -> str:
    if item.source_status in {"partial_deleted", "unavailable"}:
        return f"{text}{_SOURCE_WARNING}"
    return text


def _value(item: EffectiveValueView) -> Any:
    if item.value_number is not None:
        return item.value_number
    if item.value_text is not None:
        return item.value_text
    if item.value_bool is not None:
        return item.value_bool
    return None


def _requirements_for(
    dimension: ComparisonDimensionDTO,
    item_code: str | None,
    requirements: Sequence[RequirementDTO],
) -> list[RequirementDTO]:
    code = item_code if item_code else dimension.item_code
    if code:
        by_code = [row for row in requirements if row.item_code == code]
        if by_code:
            return by_code
    dimension_key = normalize_text(dimension.name)
    return [
        row
        for row in requirements
        if not row.item_code and normalize_text(row.dimension) == dimension_key
    ]


def _has_hard(
    dimension: ComparisonDimensionDTO,
    item_code: str | None,
    requirements: Sequence[RequirementDTO],
) -> bool:
    return any(
        row.kind == "hard"
        for row in _requirements_for(dimension, item_code, requirements)
    )


def _quantized(value: float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return number.quantize(Decimal("0.0001"))


def _operator(raw: str | None) -> str | None:
    if raw is None:
        return None
    return _OPERATORS.get(raw.strip().lower())


def _compare_numeric(item: EffectiveValueView, requirement: RequirementDTO) -> bool | None:
    left = _quantized(item.value_number)
    right = _quantized(requirement.value_number)
    operator = _operator(requirement.operator)
    if left is None or right is None or operator in {None, "contains"}:
        return None
    if operator == ">=":
        return left >= right
    if operator == "<=":
        return left <= right
    if operator == ">":
        return left > right
    if operator == "<":
        return left < right
    if operator == "=":
        return left == right
    return None


def _compare_text(item: EffectiveValueView, requirement: RequirementDTO) -> bool | None:
    if item.value_text is None or requirement.value_text is None:
        return None
    operator = _operator(requirement.operator)
    if operator not in {"=", "contains"}:
        return None
    left = normalize_text(item.value_text)
    right = normalize_text(requirement.value_text)
    if operator == "=":
        return left == right
    return right in left


def _compare_one(item: EffectiveValueView, requirement: RequirementDTO) -> bool | None:
    if requirement.value_number is None and requirement.value_text is None:
        return None
    if item.value_number is None and item.value_text is None:
        return None
    if requirement.unit and item.value_unit and requirement.unit.strip() != item.value_unit.strip():
        return None
    has_number = requirement.value_number is not None
    has_text = requirement.value_text is not None
    if has_number and has_text:
        return None
    if has_number:
        if item.value_text is not None or item.value_number is None:
            return None
        return _compare_numeric(item, requirement)
    if item.value_number is not None or item.value_text is None:
        return None
    return _compare_text(item, requirement)


def _match_for_item(
    item: EffectiveValueView,
    dimension: ComparisonDimensionDTO,
    requirements: Sequence[RequirementDTO],
) -> str | None:
    matched = _requirements_for(dimension, item.item_code, requirements)
    hard = [row for row in matched if row.kind == "hard"]
    if not hard:
        return None
    results = [_compare_one(item, row) for row in hard]
    if any(result is False for result in results):
        return "mismatch"
    if any(result is None for result in results):
        return "undetermined"
    return "match"


def _match_without_confirmation(
    dimension: ComparisonDimensionDTO,
    item_code: str | None,
    requirements: Sequence[RequirementDTO],
) -> str | None:
    return "undetermined" if _has_hard(dimension, item_code, requirements) else None


def _info_status(item: EffectiveValueView) -> str:
    if item.confirm_status == "confirmed":
        return "difference" if item.has_open_difference else "confirmed"
    if item.confirm_status == "recheck":
        return "difference" if item.has_open_difference else "pending"
    return "pending"


def _display_for_single(item: EffectiveValueView) -> str:
    if item.confirm_status == "recheck":
        return f"待复核（参考值：{_format_scalar(item)}）"
    if item.confirm_status == "confirmed":
        if item.has_open_difference:
            return _DIFFERENCE_DISPLAY
        return _with_source(_with_condition(_format_scalar(item), item), item)
    return _PENDING_DISPLAY


def _single_cell(
    property_id: uuid.UUID,
    item: EffectiveValueView,
    dimension: ComparisonDimensionDTO,
    requirements: Sequence[RequirementDTO],
) -> dict[str, Any]:
    info_status = _info_status(item)
    if info_status == "confirmed" and item.effective:
        match_status = _match_for_item(item, dimension, requirements)
    elif info_status == "confirmed":
        match_status = "undetermined"
    elif info_status == "pending" and item.confirm_status != "recheck":
        match_status = _match_without_confirmation(
            dimension, item.item_code, requirements
        )
    else:
        # P-2/P-3: difference, recheck and multi-candidate cells never support
        # a deterministic match conclusion.
        match_status = "undetermined"
    return {
        "property_id": str(property_id),
        "info_status": info_status,
        "match_status": match_status,
        "value": _value(item) if info_status == "confirmed" else None,
        "value_display": _display_for_single(item),
        "source_item_id": str(item.id),
        "source_status": item.source_status,
        "evidence_count": item.assertion_count,
    }


def _missing_cell(
    property_id: uuid.UUID,
    dimension: ComparisonDimensionDTO,
    requirements: Sequence[RequirementDTO],
) -> dict[str, Any]:
    note = (dimension.note or "").strip()
    return {
        "property_id": str(property_id),
        "info_status": "no_info",
        "match_status": _match_without_confirmation(
            dimension, dimension.item_code, requirements
        ),
        "value": None,
        "value_display": note if not dimension.item_code and note else "—",
        "source_item_id": None,
        "source_status": "available",
        "evidence_count": 0,
    }


def _multi_cell(
    property_id: uuid.UUID,
    items: Sequence[EffectiveValueView],
    dimension: ComparisonDimensionDTO,
) -> dict[str, Any]:
    candidates = [
        {
            "item_id": str(item.id),
            "condition_label": item.condition_label,
            "value_text": item.value_text,
            "value_number": item.value_number,
            "value_bool": item.value_bool,
            "value_unit": item.value_unit,
            "source_status": item.source_status,
            "evidence_count": item.assertion_count,
            "updated_at": _iso(item.updated_at),
        }
        for item in sorted(items, key=lambda item: str(item.id))
    ]
    return {
        "property_id": str(property_id),
        "info_status": "no_info",
        "match_status": "undetermined",
        "value": None,
        "value_display": _MULTI_DISPLAY.format(count=len(items)),
        "source_item_id": None,
        "source_status": "available",
        "evidence_count": 0,
        "candidates": candidates,
    }


def _row(
    dimension: ComparisonDimensionDTO,
    condition_key: str,
    condition_labels: list[str],
    cells: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "dimension": dimension.model_dump(),
        "condition_label": condition_labels[0] if condition_labels else None,
        "condition_labels": condition_labels,
        "cells": cells,
    }


def _rows_for_dimension(
    dimension: ComparisonDimensionDTO,
    properties: Sequence[PropertySummary],
    values: Sequence[EffectiveValueView],
    requirements: Sequence[RequirementDTO],
) -> list[dict[str, Any]]:
    if not dimension.item_code:
        return [
            _row(
                dimension,
                "",
                [],
                [
                    _missing_cell(property_row.id, dimension, requirements)
                    for property_row in properties
                ],
            )
        ]

    by_property: dict[uuid.UUID, list[EffectiveValueView]] = defaultdict(list)
    for item in values:
        if item.item_code == dimension.item_code:
            by_property[item.property_id].append(item)

    keys = {
        normalize_text(item.condition_label)
        for property_items in by_property.values()
        for item in property_items
    }
    ordered_keys = sorted(key for key in keys if key)
    if "" in keys or not ordered_keys:
        ordered_keys = [""] + ordered_keys

    rows: list[dict[str, Any]] = []
    for key in ordered_keys:
        labels: list[str] = []
        if key:
            for property_row in properties:
                for item in sorted(
                    by_property.get(property_row.id, []), key=lambda row: str(row.id)
                ):
                    if normalize_text(item.condition_label) != key:
                        continue
                    label = item.condition_label
                    if label and label not in labels:
                        labels.append(label)
        cells: list[dict[str, Any]] = []
        for property_row in properties:
            candidates = [
                item
                for item in by_property.get(property_row.id, [])
                if normalize_text(item.condition_label) == key
            ]
            if not candidates:
                cells.append(_missing_cell(property_row.id, dimension, requirements))
            elif len(candidates) == 1:
                cells.append(
                    _single_cell(
                        property_row.id, candidates[0], dimension, requirements
                    )
                )
            else:
                cells.append(_multi_cell(property_row.id, candidates, dimension))
        rows.append(_row(dimension, key, labels, cells))
    return rows


def _requirement_json(row: RequirementDTO) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "dimension": row.dimension,
        "item_code": row.item_code,
        "kind": row.kind,
        "operator": row.operator,
        "unit": row.unit,
        "value_number": row.value_number,
        "value_text": row.value_text,
        "importance": row.importance,
        "updated_at": _iso(row.updated_at),
    }


def _requirement_state(row: RequirementDTO) -> dict[str, Any]:
    return {"id": str(row.id), "updated_at": _iso(row.updated_at)}


def _property_json(row: PropertySummary) -> dict[str, Any]:
    return {"id": str(row.id), "name": row.name, "status": row.status}


def _item_state(row: ComparisonInputState) -> dict[str, Any]:
    return {
        "count": row.item_count,
        "max_updated_at": _iso(row.max_updated_at),
    }


def build_snapshot(
    *,
    dimensions: Sequence[ComparisonDimensionDTO],
    properties: Sequence[PropertySummary],
    requirements: Sequence[RequirementDTO],
    values: Sequence[EffectiveValueView],
    input_states: Sequence[ComparisonInputState],
    open_issue_count: int,
    dimensions_updated_at: datetime,
) -> SnapshotBuild:
    """Build snapshot v1 and its input fingerprint.

    The public API never exposes ``condition_labels`` or ``candidates``; they
    are retained here for historical explanation and multi-candidate disclosure.
    """

    dimensions_json = [row.model_dump() for row in dimensions]
    properties_json = [_property_json(row) for row in properties]
    rows = [
        row
        for dimension in dimensions
        for row in _rows_for_dimension(
            dimension, properties, values, requirements
        )
    ]
    requirements_json = [_requirement_json(row) for row in requirements]
    item_states = {
        str(row.property_id): _item_state(row) for row in input_states
    }
    input_state = {
        "requirements": [_requirement_state(row) for row in requirements],
        "items": item_states,
        "dimensions_updated_at": _iso(dimensions_updated_at),
    }
    fingerprint = sha256_hex(
        _canonical_json(
            {"input_state": input_state, "dimensions": dimensions_json}
        )
    )
    snapshot = {
        "version": SNAPSHOT_VERSION,
        "requirements": requirements_json,
        "dimensions": dimensions_json,
        "properties": properties_json,
        "rows": rows,
        "open_issue_count": int(open_issue_count),
        "input_state": input_state,
    }
    return SnapshotBuild(snapshot=snapshot, input_fingerprint=fingerprint)


__all__ = [
    "SNAPSHOT_VERSION",
    "SnapshotBuild",
    "build_snapshot",
    "normalize_text",
    "request_hash",
    "sha256_hex",
]
