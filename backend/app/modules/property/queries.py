"""Read-only property summaries for cross-module consumers.

M03 owns property rows and plan ownership checks. Callers receive summaries,
never ORM rows; the query neither writes nor commits.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.modules.property.schemas import PropertyStatus
from app.shared.errors import AppError

_MISSING = "资源不存在"


@dataclass(frozen=True)
class PropertySummary:
    id: uuid.UUID
    name: str
    status: PropertyStatus


class PropertyQuery:
    """Read-only property summaries for an owned plan."""

    @staticmethod
    def owned_summary(
        db: Session,
        property_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> PropertySummary:
        """Return one property owned by ``user_id`` through its plan.

        A missing property and a foreign property both raise 404 OVERREACH.
        """

        row = db.scalar(
            select(Property)
            .join(RentalPlan, RentalPlan.id == Property.plan_id)
            .where(Property.id == property_id, RentalPlan.user_id == user_id)
        )
        if row is None:
            raise AppError("OVERREACH", _MISSING)
        return PropertySummary(
            id=row.id,
            name=row.name,
            status=PropertyStatus(row.status),
        )

    @staticmethod
    def list_for_plan(
        db: Session,
        plan_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> tuple[PropertySummary, ...]:
        """Return all properties of an owned plan in stable creation order.

        A missing plan and a foreign plan both raise 404 OVERREACH. The order
        is ``created_at`` then ``id``. Comparison column order is not taken
        from here: it is the requested order kept on
        ``comparison_plan_properties.added_at``.
        """

        plan = db.scalar(
            select(RentalPlan).where(
                RentalPlan.id == plan_id,
                RentalPlan.user_id == user_id,
            )
        )
        if plan is None:
            raise AppError("OVERREACH", _MISSING)
        rows = db.scalars(
            select(Property)
            .where(Property.plan_id == plan_id)
            .order_by(Property.created_at.asc(), Property.id.asc())
        ).all()
        return tuple(
            PropertySummary(
                id=row.id,
                name=row.name,
                status=PropertyStatus(row.status),
            )
            for row in rows
        )


__all__ = ["PropertyQuery", "PropertySummary"]
