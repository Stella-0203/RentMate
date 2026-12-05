"""Read-only requirement queries shared by other modules.

This module is the M02 boundary for consumers such as viewing and comparison:
it returns RequirementDTO values, never ORM rows. Callers own the transaction;
the query neither commits nor writes.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.planning import repo
from app.modules.planning.models import Requirement
from app.modules.planning.schemas import RequirementDTO, requirement_dto
from app.shared.errors import AppError

_MISSING = "资源不存在"


@dataclass(frozen=True)
class PlanSummary:
    """Owned-plan identity for cross-module read-only callers."""

    id: uuid.UUID
    name: str


class PlanQuery:
    """Read-only plan ownership checks for other modules."""

    @staticmethod
    def owned_summary(
        db: Session,
        plan_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> PlanSummary:
        """Return the plan summary or raise 404 OVERREACH.

        Callers own the transaction; this method never writes or commits.
        """

        row = repo.get_plan(db, plan_id, user_id)
        if row is None:
            raise AppError("OVERREACH", _MISSING)
        return PlanSummary(id=row.id, name=row.name)


class RequirementQuery:
    """Read-only queries over requirements for an owned plan."""

    @staticmethod
    def for_plan(
        db: Session,
        plan_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> tuple[RequirementDTO, ...]:
        """Return current active requirements for a plan owned by ``user_id``.

        The order is stable: ``created_at`` then ``id``. Shelved and deleted
        requirements are excluded. A missing plan and a foreign plan both
        return the same 404 OVERREACH, so callers cannot enumerate plans.
        """

        if repo.get_plan(db, plan_id, user_id) is None:
            raise AppError("OVERREACH", _MISSING)
        rows = db.scalars(
            select(Requirement)
            .where(
                Requirement.plan_id == plan_id,
                Requirement.status == "active",
                Requirement.deleted_at.is_(None),
            )
            .order_by(Requirement.created_at.asc(), Requirement.id.asc())
        ).all()
        return tuple(requirement_dto(row) for row in rows)
