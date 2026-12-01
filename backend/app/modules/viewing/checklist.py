"""Checklist snapshots for a new viewing record.

Callers own the transaction. Generation only reads the plan's active
requirements and the archive effective-value view, then the existing
``create_viewing`` stores the snapshot. This module does not commit.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.archive.item_schemas import EffectiveValueView
from app.modules.archive.items_service import effective_values
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import Requirement
from app.modules.viewing.schemas import ChecklistItem, ChecklistSourceType, ViewingDTO
from app.modules.viewing.service import ChecklistSnapshot, _require_property, create_viewing

_THIRD = frozenset({"pending_item", "difference_item"})


def generate_checklist(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    *,
    generated_at: datetime | None = None,
) -> ChecklistSnapshot:
    """Build one snapshot for this property. Do not write a viewing record."""

    prop = _require_property(db, user, property_id)
    requirements = list(
        db.scalars(
            select(Requirement).where(
                Requirement.plan_id == prop.plan_id,
                Requirement.status == "active",
            )
        ).all()
    )
    requirements.sort(key=lambda row: (row.name, row.id))
    values = effective_values(db, user, [property_id])
    confirmed: list[EffectiveValueView] = []
    third: list[tuple[ChecklistSourceType, EffectiveValueView]] = []
    for item in values:
        kind = _kind(item)
        if kind == "confirmed_item":
            confirmed.append(item)
        elif kind in _THIRD:
            third.append((kind, item))
    confirmed.sort(key=lambda item: (item.name, item.id))
    third.sort(key=lambda pair: (pair[1].name, pair[1].id))

    built: list[ChecklistItem] = []
    for row in requirements:
        built.append(_requirement_item(row, len(built)))
    for item in confirmed:
        built.append(_archive_item(item, "confirmed_item", len(built)))
    for kind, item in third:
        built.append(_archive_item(item, kind, len(built)))
    return ChecklistSnapshot(items=tuple(built), generated_at=_stamp(generated_at))


def create_viewing_with_checklist(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    viewed_at: datetime,
    remark: str | None,
) -> ViewingDTO:
    """Generate a snapshot and store the record in this session.

    The caller commits or rolls back. A client checklist is not accepted.
    """

    snapshot = generate_checklist(db, user, property_id)
    return create_viewing(db, user, property_id, viewed_at, remark, snapshot)


def _kind(item: EffectiveValueView) -> ChecklistSourceType | None:
    if item.has_open_difference:
        return "difference_item"
    if item.confirm_status == "pending":
        return "pending_item"
    if item.confirm_status == "confirmed":
        return "confirmed_item"
    return None


def _requirement_item(row: Requirement, order: int) -> ChecklistItem:
    return ChecklistItem(
        id=uuid.uuid4(),
        text=_requirement_text(row),
        source_type="requirement",
        source_ref=row.id,
        checked=False,
        note=None,
        order=order,
    )


def _archive_item(item: EffectiveValueView, source_type: ChecklistSourceType, order: int) -> ChecklistItem:
    return ChecklistItem(
        id=uuid.uuid4(),
        text=_item_text(item),
        source_type=source_type,
        source_ref=item.id,
        checked=False,
        note=None,
        order=order,
    )


def _requirement_text(row: Requirement) -> str:
    parts = [_line(row.name)]
    description = _line(row.description)
    if description:
        parts.append(description)
    return "\n".join(part for part in parts if part)


def _item_text(item: EffectiveValueView) -> str:
    parts = [_line(item.name), _line(item.condition_label), _value_text(item)]
    return "\n".join(part for part in parts if part)


def _value_text(item: EffectiveValueView) -> str:
    written = _line(item.value_text)
    if written:
        return written
    if item.value_number is not None:
        number = _number_text(item.value_number)
        unit = _line(item.value_unit)
        if unit:
            return f"{number} {unit}"
        return number
    if item.value_bool is True:
        return "true"
    if item.value_bool is False:
        return "false"
    return ""


def _number_text(value: float) -> str:
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _line(value: str | None) -> str:
    if value is None:
        return ""
    return value.strip()


def _stamp(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
