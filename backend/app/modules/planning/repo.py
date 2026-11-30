"""M02 data access. Callers own the transaction.

API-name -> DB-column mapping lives in dto.py; this module touches only ORM
columns. Ownership is enforced by filtering rental_plans.user_id.
"""

import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.planning.models import RentalPlan, Requirement

FOUR_PLACES = Decimal("0.0001")
MAX_ABS = Decimal("10") ** 10  # Numeric(14,4) -> 10 integer digits


class _Unset(Enum):
    TOKEN = 0


UNSET = _Unset.TOKEN
"""Sentinel: a PATCH field that is absent must not overwrite the column."""


class ValueNumberError(ValueError):
    """value_number cannot be represented as Numeric(14,4)."""


def quantize_value_number(value: object) -> Decimal | None:
    """Convert an API value_number to the DB's Numeric(14,4) format.

    HALF_UP to four decimal places (the column scale). A value outside 10
    integer digits is rejected instead of being silently truncated by PG.
    """
    if value is None:
        return None
    try:
        raw = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueNumberError("value_number is not a number") from exc
    if not raw.is_finite():
        raise ValueNumberError("value_number must be finite")
    rounded = raw.quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)
    if abs(rounded) >= MAX_ABS:
        raise ValueNumberError("value_number exceeds Numeric(14,4) range")
    return rounded


# --- plans -----------------------------------------------------------------

def list_plans(
    db: Session, user_id: uuid.UUID, page: int, size: int
) -> tuple[list[RentalPlan], int]:
    base = select(RentalPlan).where(RentalPlan.user_id == user_id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(
        db.scalars(
            base.order_by(RentalPlan.created_at.desc(), RentalPlan.id)
            .offset((page - 1) * size)
            .limit(size)
        )
    )
    return rows, total


def get_plan(db: Session, plan_id: uuid.UUID, user_id: uuid.UUID) -> RentalPlan | None:
    return db.scalar(
        select(RentalPlan).where(RentalPlan.id == plan_id, RentalPlan.user_id == user_id)
    )


def create_plan(
    db: Session,
    user_id: uuid.UUID,
    *,
    name: str,
    city: str | None,
    area: str | None,
    note: str | None,
) -> RentalPlan:
    row = RentalPlan(
        user_id=user_id,
        name=name,
        target_city=city,
        target_area=area,
        note=note,
        is_demo=False,
    )
    db.add(row)
    db.flush()
    return row


def update_plan(
    db: Session,
    row: RentalPlan,
    *,
    name: str | None | object,
    city: str | None | object,
    area: str | None | object,
    note: str | None | object,
) -> RentalPlan:
    for column, value in (
        ("name", name),
        ("target_city", city),
        ("target_area", area),
        ("note", note),
    ):
        if value is not UNSET:
            setattr(row, column, value)
    db.flush()
    return row


def count_requirements(db: Session, plan_id: uuid.UUID, *, active_only: bool) -> int:
    stmt = select(func.count()).select_from(Requirement).where(Requirement.plan_id == plan_id)
    if active_only:
        stmt = stmt.where(Requirement.status == "active")
    return db.scalar(stmt) or 0


def count_properties(db: Session, plan_id: uuid.UUID) -> int:
    from app.modules.property.models import Property

    return db.scalar(
        select(func.count()).select_from(Property).where(Property.plan_id == plan_id)
    ) or 0


# --- requirements ----------------------------------------------------------

def list_requirements(
    db: Session, plan_id: uuid.UUID, page: int, size: int
) -> tuple[list[Requirement], int]:
    base = (
        select(Requirement)
        .where(Requirement.plan_id == plan_id, Requirement.status != "deleted")
        .order_by(Requirement.created_at.asc(), Requirement.id)
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(db.scalars(base.offset((page - 1) * size).limit(size)))
    return rows, total


def get_requirement(
    db: Session, requirement_id: uuid.UUID, plan_id: uuid.UUID
) -> Requirement | None:
    return db.scalar(
        select(Requirement).where(
            Requirement.id == requirement_id, Requirement.plan_id == plan_id
        )
    )


def get_requirement_for_update(
    db: Session, requirement_id: uuid.UUID
) -> Requirement | None:
    """Load a requirement by id across plans, with a row lock.

    The orchestration layer re-checks ownership after loading, so a deleted
    or foreign row can be rejected before any write.
    """
    return db.scalar(
        select(Requirement).where(Requirement.id == requirement_id).with_for_update()
    )


def get_owned_requirement(
    db: Session, requirement_id: uuid.UUID, user_id: uuid.UUID
) -> Requirement | None:
    """Load a requirement only when its plan belongs to ``user_id``."""
    return db.scalar(
        select(Requirement)
        .join(RentalPlan, RentalPlan.id == Requirement.plan_id)
        .where(Requirement.id == requirement_id, RentalPlan.user_id == user_id)
        .with_for_update(of=Requirement)
    )


def insert_requirement(
    db: Session,
    plan_id: uuid.UUID,
    *,
    name: str,
    kind: str,
    dimension: str,
    content: str | None,
    unit: str | None,
    operator: str | None,
    value_number: Decimal | None,
    value_text: str | None,
    item_code: str | None,
    importance: int | None,
) -> Requirement:
    row = Requirement(
        plan_id=plan_id,
        name=name,
        constraint_type=kind,
        dimension=dimension,
        description=content,
        unit=unit,
        operator=operator,
        value_num=value_number,
        value_text=value_text,
        item_code=item_code,
        importance=importance,
        status="active",
    )
    db.add(row)
    db.flush()
    return row


def update_requirement_fields(
    db: Session,
    row: Requirement,
    *,
    name: str | None | object,
    kind: str | None | object,
    dimension: str | None | object,
    content: str | None | object,
    unit: str | None | object,
    operator: str | None | object,
    value_number: Decimal | None | object,
    value_text: str | None | object,
    item_code: str | None | object,
    importance: int | None | object,
    status: str | None | object,
) -> Requirement:
    """Apply only fields the caller explicitly provided (UNSET = absent)."""
    changes = {
        "name": name,
        "constraint_type": kind,
        "dimension": dimension,
        "description": content,
        "unit": unit,
        "operator": operator,
        "value_num": value_number,
        "value_text": value_text,
        "item_code": item_code,
        "importance": importance,
        "status": status,
    }
    for column, value in changes.items():
        if value is not UNSET:
            setattr(row, column, value)
    db.flush()
    return row


def soft_delete_requirement(db: Session, row: Requirement) -> None:
    """Soft delete: status and deleted_at flip in one flush (DB CHECK)."""
    row.status = "deleted"
    row.deleted_at = func.now()
    db.flush()
