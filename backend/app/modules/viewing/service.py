"""Viewing record reads, updates, observation append, and organize enqueue.

Checklist generation stays in its own step. Callers own the transaction.
This module flushes work on the given session and does not commit or roll back.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.modules.agent.jobs import enqueue
from app.modules.agent.queries import job_by_enqueue_key
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.modules.viewing.models import ViewingObservation, ViewingRecord
from app.modules.viewing.schemas import (
    ChecklistItem,
    ObservationCreate,
    ObservationDTO,
    ViewingDTO,
    ViewingUpdate,
)
from app.shared.errors import AppError

_MISSING = "资源不存在"
_INVALID = "请求参数不正确"
_KEY_MIN = 8
_KEY_MAX = 128


@dataclass(frozen=True)
class OrganizeEnqueued:
    """API-VIEW-06 body. The HTTP status is chosen by the caller from ``replayed``."""

    job_id: uuid.UUID
    replayed: bool


@dataclass(frozen=True)
class ChecklistSnapshot:
    """Checklist already produced for one new viewing record.

    ``generate_checklist`` builds this value. ``create_viewing`` stores it in
    the same session. The caller commits both the snapshot and the record.
    """

    items: tuple[ChecklistItem, ...]
    generated_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "items", tuple(self.items))


def list_viewings(db: Session, user: CurrentUser, property_id: uuid.UUID) -> list[ViewingDTO]:
    """API-VIEW-01. Return stored records. Do not rebuild a checklist."""

    _require_property(db, user, property_id)
    rows = db.scalars(
        select(ViewingRecord)
        .where(ViewingRecord.property_id == property_id)
        .options(selectinload(ViewingRecord.observations))
        .order_by(ViewingRecord.viewed_at.desc())
    ).all()
    return [_dto(row) for row in rows]


def create_viewing(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    viewed_at: datetime,
    remark: str | None,
    checklist: ChecklistSnapshot,
) -> ViewingDTO:
    """API-VIEW-02. Store one record and the supplied checklist snapshot.

    The client request does not carry a checklist. A later generator calls
    this function with ``ChecklistSnapshot`` before the caller commits.
    """

    _require_property(db, user, property_id)
    record = ViewingRecord(
        property_id=property_id,
        viewed_at=viewed_at,
        remark=remark,
        checklist=_stored_checklist(checklist.items),
        checklist_generated_at=checklist.generated_at,
    )
    db.add(record)
    db.flush()
    db.refresh(record)
    return _dto(record)


def get_viewing(db: Session, user: CurrentUser, viewing_id: uuid.UUID) -> ViewingDTO:
    """API-VIEW-03. Return the stored record and observations without writing."""

    record = _require_record(db, user, viewing_id)
    return _dto(record)


def add_observation(
    db: Session,
    user: CurrentUser,
    viewing_id: uuid.UUID,
    data: ObservationCreate,
) -> ObservationDTO:
    """API-VIEW-05. Append one observation and leave the record unchanged.

    ``observed_at`` is the current UTC time. ``created_at`` stays on the
    database default. Older observations are not updated or deleted.
    """

    record = _require_record(db, user, viewing_id)
    row = ViewingObservation(
        viewing_record_id=record.id,
        content=data.content,
        observed_at=_now(),
    )
    db.add(row)
    db.flush()
    db.refresh(row)
    return _observation_dto(row)


def enqueue_observation_organization(
    db: Session,
    user: CurrentUser,
    viewing_id: uuid.UUID,
    idempotency_key: str,
) -> OrganizeEnqueued:
    """API-VIEW-06. Enqueue organize_observation for one owned viewing record.

    The idempotency key is stored unchanged. Repeat calls reuse the M11 job
    for this user and key. No handler is registered and no observation is read.
    """

    if not _KEY_MIN <= len(idempotency_key) <= _KEY_MAX:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "Idempotency-Key", "issue": "invalid"}],
        )
    record = _require_record(db, user, viewing_id)

    replay = job_by_enqueue_key(db, user.id, idempotency_key)
    if replay is not None:
        _require_organize_target(replay, record.id)
        return OrganizeEnqueued(job_id=replay.id, replayed=True)

    result = enqueue(
        db,
        task_type="organize_observation",
        target_type="viewing_record",
        target_id=record.id,
        user_id=user.id,
        enqueue_key=idempotency_key,
        payload={},
    )
    if result.replayed:
        _require_organize_target(result, record.id)
    return OrganizeEnqueued(job_id=result.id, replayed=result.replayed)


def _require_organize_target(job: object, viewing_id: uuid.UUID) -> None:
    """A replay may only return the same viewing's organize job.

    M11's unique key is scoped to the user, not to the target. The caller must
    reject a reused key instead of returning another viewing's job.
    """

    if (
        getattr(job, "task_type", None) != "organize_observation"
        or getattr(job, "target_type", None) != "viewing_record"
        or getattr(job, "target_id", None) != viewing_id
    ):
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "Idempotency-Key", "issue": "mismatch"}],
        )


def update_viewing(
    db: Session,
    user: CurrentUser,
    viewing_id: uuid.UUID,
    payload: ViewingUpdate,
) -> ViewingDTO:
    """API-VIEW-04. Replace remark and, when present, the whole checklist.

    ``property_id``, ``viewed_at``, and ``checklist_generated_at`` stay as stored.
    An omitted checklist is left unchanged. A null checklist is rejected.
    """

    record = _require_record(db, user, viewing_id)
    changed = False
    if "remark" in payload.model_fields_set:
        record.remark = payload.remark
        changed = True
    if "checklist" in payload.model_fields_set:
        if payload.checklist is None:
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "checklist", "issue": "invalid"}],
            )
        record.checklist = _stored_checklist(payload.checklist)
        changed = True
    if changed:
        record.updated_at = _now()
    db.flush()
    db.refresh(record)
    return _dto(record)


def _require_property(db: Session, user: CurrentUser, property_id: uuid.UUID) -> Property:
    found = db.get(Property, property_id)
    if found is None:
        raise AppError("NOT_FOUND", _MISSING)
    owner = _plan_owner(db, found.plan_id)
    if owner is None:
        raise AppError("NOT_FOUND", _MISSING)
    if owner != user.id:
        raise AppError("OVERREACH", _MISSING)
    return found


def _require_record(db: Session, user: CurrentUser, viewing_id: uuid.UUID) -> ViewingRecord:
    record = db.scalar(
        select(ViewingRecord)
        .where(ViewingRecord.id == viewing_id)
        .options(selectinload(ViewingRecord.observations))
    )
    if record is None:
        raise AppError("NOT_FOUND", _MISSING)
    _require_property(db, user, record.property_id)
    return record


def _plan_owner(db: Session, plan_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(select(RentalPlan.user_id).where(RentalPlan.id == plan_id))


def _stored_checklist(items: Sequence[ChecklistItem]) -> list[dict[str, object]]:
    return [item.model_dump(mode="json") for item in items]


def _dto(record: ViewingRecord) -> ViewingDTO:
    observations = sorted(
        record.observations,
        key=lambda row: (row.observed_at, row.created_at, row.id),
    )
    return ViewingDTO(
        id=record.id,
        property_id=record.property_id,
        viewed_at=record.viewed_at,
        remark=record.remark,
        checklist=[ChecklistItem.model_validate(item) for item in record.checklist],
        observations=[_observation_dto(row) for row in observations],
    )


def _observation_dto(row: ViewingObservation) -> ObservationDTO:
    return ObservationDTO(id=row.id, content=row.content, created_at=row.created_at)


def _now() -> datetime:
    return datetime.now(timezone.utc)
