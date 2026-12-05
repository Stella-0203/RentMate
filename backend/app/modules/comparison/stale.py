"""Read-time stale derivation for comparison results (P-4 / A3).

Only reads public M02/M04 query surfaces. It never writes ``stale_at`` or
``stale_reason``; the persisted snapshot remains immutable.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.modules.archive.item_schemas import ComparisonInputState
from app.modules.archive.items_service import comparison_input_state
from app.modules.comparison.models import ComparisonPlan, ComparisonResult
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.queries import RequirementQuery
from app.modules.planning.schemas import RequirementDTO
from app.shared.errors import AppError

_REASONS = ("requirement_changed", "item_changed", "dimension_changed")


def _time(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _after(value: datetime | None, base: datetime) -> bool:
    normalized = _time(value)
    return normalized is not None and normalized > _time(base)


def _internal() -> AppError:
    return AppError("INTERNAL_ERROR", "系统繁忙")


def snapshot_requirements(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    value = snapshot.get("requirements")
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise _internal()
    return value


def snapshot_property_ids(snapshot: dict[str, Any]) -> list[uuid.UUID]:
    value = snapshot.get("properties")
    if not isinstance(value, list):
        raise _internal()
    result: list[uuid.UUID] = []
    for row in value:
        if not isinstance(row, dict) or "id" not in row:
            raise _internal()
        try:
            result.append(uuid.UUID(str(row["id"])))
        except (TypeError, ValueError) as exc:
            raise _internal() from exc
    return result


def snapshot_item_states(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    value = snapshot.get("input_state")
    if not isinstance(value, dict):
        raise _internal()
    items = value.get("items")
    if not isinstance(items, dict):
        raise _internal()
    for entry in items.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("count"), int):
            raise _internal()
    return items


def stale_reasons(
    db: Session,
    user: CurrentUser,
    result: ComparisonResult,
    plan_row: ComparisonPlan,
    *,
    requirements: tuple[RequirementDTO, ...] | None = None,
    item_states: list[ComparisonInputState] | None = None,
) -> list[str]:
    """Return the fixed-order stale reasons for one result.

    Requirements use the active ID set plus ``updated_at``. Items use the
    snapshot's historical property IDs and M04's non-excluded count/max. The
    dimension signal is the comparison plan's ``updated_at`` (S1).
    """

    snapshot = result.snapshot
    if not isinstance(snapshot, dict) or snapshot.get("version") != 1:
        raise _internal()
    now = result.created_at
    current_requirements = (
        requirements
        if requirements is not None
        else RequirementQuery.for_plan(db, plan_row.plan_id, user.id)
    )
    reasons: set[str] = set()

    snapshot_req_ids = {
        str(row.get("id")) for row in snapshot_requirements(snapshot)
    }
    if snapshot_req_ids != {str(row.id) for row in current_requirements}:
        reasons.add("requirement_changed")
    elif any(
        _after(row.updated_at, now) for row in current_requirements
    ):
        reasons.add("requirement_changed")

    property_ids = snapshot_property_ids(snapshot)
    if property_ids:
        states = (
            item_states
            if item_states is not None
            else comparison_input_state(db, user, property_ids)
        )
        snapshot_states = snapshot_item_states(snapshot)
        for state in states:
            saved = snapshot_states.get(str(state.property_id))
            if saved is None:
                reasons.add("item_changed")
                break
            if state.item_count != saved["count"] or _after(
                state.max_updated_at, now
            ):
                reasons.add("item_changed")
                break

    if _after(plan_row.updated_at, now):
        reasons.add("dimension_changed")

    return [reason for reason in _REASONS if reason in reasons]


__all__ = [
    "snapshot_item_states",
    "snapshot_property_ids",
    "snapshot_requirements",
    "stale_reasons",
]
