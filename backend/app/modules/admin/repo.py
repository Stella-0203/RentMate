"""Read-only aggregate counts for the M12 overview.

This is the documented admin aggregation exception: only COUNT(*) against
existing tables, no row content, no business-rule duplication, no writes.
Job counts are intentionally not read here; they go through M11's
``admin_queries`` so M12 never imports the AgentJob model.
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.archive.models import Material
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property

_UNFINISHED_MATERIAL_STATUSES = ("parse_failed", "extraction_failed")


@dataclass(frozen=True)
class MaterialHealth:
    pending: int
    failed: int


def count_plans(db: Session) -> int:
    value = db.scalar(select(func.count()).select_from(RentalPlan))
    return int(value or 0)


def count_properties(db: Session) -> int:
    value = db.scalar(select(func.count()).select_from(Property))
    return int(value or 0)


def material_health(db: Session) -> MaterialHealth:
    pending = db.scalar(
        select(func.count())
        .select_from(Material)
        .where(
            Material.deleted_at.is_(None),
            Material.parse_status == "pending",
        )
    )
    failed = db.scalar(
        select(func.count())
        .select_from(Material)
        .where(
            Material.deleted_at.is_(None),
            Material.parse_status.in_(_UNFINISHED_MATERIAL_STATUSES),
        )
    )
    return MaterialHealth(pending=int(pending or 0), failed=int(failed or 0))
