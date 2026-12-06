"""M10 persistence. Callers own the transaction."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.modules.comparison.models import (
    ComparisonDimension,
    ComparisonPlan,
    ComparisonPlanProperty,
    ComparisonResult,
)


def create_plan(
    db: Session,
    *,
    plan_id: uuid.UUID,
    created_by: uuid.UUID,
    name: str,
) -> ComparisonPlan:
    row = ComparisonPlan(plan_id=plan_id, created_by=created_by, name=name)
    db.add(row)
    db.flush()
    return row


def get_plan(db: Session, comparison_id: uuid.UUID) -> ComparisonPlan | None:
    return db.get(ComparisonPlan, comparison_id)


def get_plan_for_update(
    db: Session, comparison_id: uuid.UUID
) -> ComparisonPlan | None:
    return db.scalar(
        select(ComparisonPlan)
        .where(ComparisonPlan.id == comparison_id)
        .with_for_update()
    )


def list_plans(db: Session, plan_id: uuid.UUID) -> list[ComparisonPlan]:
    return list(
        db.scalars(
            select(ComparisonPlan)
            .where(ComparisonPlan.plan_id == plan_id)
            .order_by(ComparisonPlan.created_at.desc(), ComparisonPlan.id)
        )
    )


def list_dimensions(
    db: Session, comparison_plan_id: uuid.UUID
) -> list[ComparisonDimension]:
    return list(
        db.scalars(
            select(ComparisonDimension)
            .where(ComparisonDimension.comparison_plan_id == comparison_plan_id)
            .order_by(ComparisonDimension.sort_order.asc(), ComparisonDimension.id)
        )
    )


def replace_dimensions(
    db: Session,
    comparison_plan_id: uuid.UUID,
    rows: list[dict[str, object]],
) -> None:
    db.execute(
        delete(ComparisonDimension).where(
            ComparisonDimension.comparison_plan_id == comparison_plan_id
        )
    )
    for row in rows:
        db.add(ComparisonDimension(comparison_plan_id=comparison_plan_id, **row))
    db.flush()


def list_property_ids(
    db: Session, comparison_plan_id: uuid.UUID
) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(ComparisonPlanProperty.property_id)
            .where(ComparisonPlanProperty.comparison_plan_id == comparison_plan_id)
            .order_by(ComparisonPlanProperty.added_at.asc(), ComparisonPlanProperty.property_id)
        )
    )


def dimensions_for_plans(
    db: Session, comparison_plan_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[ComparisonDimension]]:
    """Batch-load dimensions for plan-list rendering; one query for all plans."""

    if not comparison_plan_ids:
        return {}
    rows = db.scalars(
        select(ComparisonDimension)
        .where(ComparisonDimension.comparison_plan_id.in_(comparison_plan_ids))
        .order_by(
            ComparisonDimension.comparison_plan_id.asc(),
            ComparisonDimension.sort_order.asc(),
            ComparisonDimension.id.asc(),
        )
    ).all()
    grouped: dict[uuid.UUID, list[ComparisonDimension]] = {}
    for row in rows:
        grouped.setdefault(row.comparison_plan_id, []).append(row)
    return grouped


def property_ids_for_plans(
    db: Session, comparison_plan_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Batch-load property columns for plan-list rendering; one query for all plans."""

    if not comparison_plan_ids:
        return {}
    rows = db.execute(
        select(
            ComparisonPlanProperty.comparison_plan_id,
            ComparisonPlanProperty.property_id,
        )
        .where(ComparisonPlanProperty.comparison_plan_id.in_(comparison_plan_ids))
        .order_by(
            ComparisonPlanProperty.comparison_plan_id.asc(),
            ComparisonPlanProperty.added_at.asc(),
            ComparisonPlanProperty.property_id.asc(),
        )
    ).all()
    grouped: dict[uuid.UUID, list[uuid.UUID]] = {}
    for comparison_plan_id, property_id in rows:
        grouped.setdefault(comparison_plan_id, []).append(property_id)
    return grouped


def has_property(
    db: Session, comparison_plan_id: uuid.UUID, property_id: uuid.UUID
) -> bool:
    return (
        db.scalar(
            select(ComparisonPlanProperty.comparison_plan_id).where(
                ComparisonPlanProperty.comparison_plan_id == comparison_plan_id,
                ComparisonPlanProperty.property_id == property_id,
            )
        )
        is not None
    )


def add_property(
    db: Session,
    comparison_plan_id: uuid.UUID,
    property_id: uuid.UUID,
    *,
    added_at: datetime | None = None,
) -> None:
    """Link one property. ``added_at`` keeps the caller's order when given.

    Rows written in one transaction share the database default ``now()``, so
    callers that add several properties must supply distinct timestamps.
    """
    row = ComparisonPlanProperty(
        comparison_plan_id=comparison_plan_id,
        property_id=property_id,
    )
    if added_at is not None:
        row.added_at = added_at
    db.add(row)
    db.flush()


def remove_property(
    db: Session, comparison_plan_id: uuid.UUID, property_id: uuid.UUID
) -> int:
    result = db.execute(
        delete(ComparisonPlanProperty).where(
            ComparisonPlanProperty.comparison_plan_id == comparison_plan_id,
            ComparisonPlanProperty.property_id == property_id,
        )
    )
    db.flush()
    return int(result.rowcount or 0)


def get_result(db: Session, result_id: uuid.UUID) -> ComparisonResult | None:
    return db.get(ComparisonResult, result_id)


def get_result_by_key(
    db: Session, created_by: uuid.UUID, idempotency_key: str
) -> ComparisonResult | None:
    return db.scalar(
        select(ComparisonResult).where(
            ComparisonResult.created_by == created_by,
            ComparisonResult.idempotency_key == idempotency_key,
        )
    )


def list_results(
    db: Session, comparison_plan_id: uuid.UUID
) -> list[ComparisonResult]:
    return list(
        db.scalars(
            select(ComparisonResult)
            .where(ComparisonResult.comparison_plan_id == comparison_plan_id)
            .order_by(ComparisonResult.created_at.desc(), ComparisonResult.id)
        )
    )


def insert_result(db: Session, row: ComparisonResult) -> ComparisonResult:
    db.add(row)
    db.flush()
    return row
