"""Read/lock boundaries for M07 viewing claims.

M07 only knows a viewing observation id. This module resolves it to its viewing
record and property while enforcing the ownership chain, and can lock the
record for a current-round/disposition transaction. It is deliberately
read-only; viewing writes remain in the viewing service.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.modules.viewing.models import ViewingObservation, ViewingRecord
from app.shared.errors import AppError

_MISSING = "资源不存在"


@dataclass(frozen=True)
class ViewingObservationContext:
    observation_id: uuid.UUID
    viewing_record_id: uuid.UUID
    property_id: uuid.UUID


@dataclass(frozen=True)
class ViewingRecordContext:
    viewing_record_id: uuid.UUID
    property_id: uuid.UUID


class ViewingQuery:
    @staticmethod
    def get_observation_context(
        db: Session,
        user_id: uuid.UUID,
        observation_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> ViewingObservationContext:
        row = db.execute(
            select(ViewingObservation, ViewingRecord)
            .join(ViewingRecord, ViewingRecord.id == ViewingObservation.viewing_record_id)
            .join(Property, Property.id == ViewingRecord.property_id)
            .join(RentalPlan, RentalPlan.id == Property.plan_id)
            .where(
                ViewingObservation.id == observation_id,
                RentalPlan.user_id == user_id,
            )
        ).first()
        if row is None:
            raise AppError("OVERREACH", _MISSING)
        observation, record = row
        if for_update:
            ViewingQuery.lock_record(db, user_id, record.id)
        return ViewingObservationContext(
            observation_id=observation.id,
            viewing_record_id=record.id,
            property_id=record.property_id,
        )

    @staticmethod
    def get_record_context(
        db: Session,
        user_id: uuid.UUID,
        viewing_id: uuid.UUID,
    ) -> ViewingRecordContext:
        """Read one viewing record through property -> plan -> user ownership."""

        row = db.scalar(
            select(ViewingRecord)
            .join(Property, Property.id == ViewingRecord.property_id)
            .join(RentalPlan, RentalPlan.id == Property.plan_id)
            .where(
                ViewingRecord.id == viewing_id,
                RentalPlan.user_id == user_id,
            )
        )
        if row is None:
            raise AppError("OVERREACH", _MISSING)
        return ViewingRecordContext(viewing_record_id=row.id, property_id=row.property_id)

    @staticmethod
    def lock_record(
        db: Session,
        user_id: uuid.UUID,
        viewing_id: uuid.UUID,
    ) -> ViewingRecordContext:
        record = db.scalar(
            select(ViewingRecord)
            .join(Property, Property.id == ViewingRecord.property_id)
            .join(RentalPlan, RentalPlan.id == Property.plan_id)
            .where(
                ViewingRecord.id == viewing_id,
                RentalPlan.user_id == user_id,
            )
            .with_for_update()
        )
        if record is None:
            raise AppError("OVERREACH", _MISSING)
        return ViewingRecordContext(
            viewing_record_id=record.id,
            property_id=record.property_id,
        )
