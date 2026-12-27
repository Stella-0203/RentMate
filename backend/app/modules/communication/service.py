"""Communication business rules as pure functions (no database access).

M06 has no state machine of its own; its contract rules that are
expressible without a database:

1. versions are append-only and immutable: creating a record makes v1,
   every append assigns current + 1 (phase-4 §3.6.2 UNIQUE(record_id,
   version_no), CHECK version_no >= 1; old rows are never UPDATEd — INV-06);
2. every create and every append enqueues one extract_commitments job, and
   old jobs are NOT recycled when a new version appears (M06 spec §7) —
   that orchestration lands in tier 2 with the enqueue port;
3. attachments attach through the M04 link service only; cross-plan
   attachments are rejected there (422) — also tier 2.
4. the extract_commitments enqueue key is a pure function of the version
   id (design doc §2.5), so it can be defined before the M06 migration.

Payload construction stays tier 2: the concrete keys are owned by M11
(design doc §8-C15) and must not be invented here.
"""

from uuid import UUID

FIRST_VERSION_NO = 1

# Both values are already reserved in app.db.checks (JOB_TASK_TYPES,
# JOB_TARGET_TYPES, JOB_TASK_TARGET_PAIRS) — no constraint change needed.
EXTRACT_COMMITMENTS_TASK_TYPE = "extract_commitments"
COMMUNICATION_VERSION_TARGET_TYPE = "communication_version"
_ENQUEUE_KEY_PREFIX = f"{EXTRACT_COMMITMENTS_TASK_TYPE}:{COMMUNICATION_VERSION_TARGET_TYPE}:"


def next_version_no(current_version_no: int) -> int:
    """Version number for the next appended version.

    current_version_no is the record's current maximum (>= 1). Callers pass
    the value read inside the same transaction that inserts the new version,
    so two concurrent appends cannot produce the same number.
    """
    if current_version_no < FIRST_VERSION_NO:
        raise ValueError("current_version_no must be >= 1")
    return current_version_no + 1


def extract_commitments_enqueue_key(version_id: UUID) -> str:
    """Idempotency key for one communication version's extraction job.

    Design doc §2.5: ``extract_commitments:communication_version:{version_id}``.
    The version UUID is naturally unique and the string is well under the
    String(200) column, so the (user_id, enqueue_key) unique constraint makes
    one version enqueue exactly once. A repeat append of an existing version
    is therefore a no-op without reusing/recycling old jobs.
    """
    return f"{_ENQUEUE_KEY_PREFIX}{version_id}"


# ---------------------------------------------------------------------------
# Transaction orchestration (layer 2). Pure rules above stay untouched;
# everything below composes them with repo calls and owns no SQL of its own.
# ---------------------------------------------------------------------------

import uuid
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.modules.property.models import Property
from app.modules.communication import repo
from app.modules.communication.models import CommunicationRecord, CommunicationVersion
from app.modules.communication.schemas import CommunicationCreate, VersionCreate
from app.shared.errors import AppError

_MISSING = "资源不存在"

# Enqueue is a port so the API and tests can supply their own payload builder.
# Concrete payload keys belong to M11 (design doc §8-C15); the default below is
# deliberately minimal and marked TODO(M11) rather than inventing field names.
EnqueuePort = Callable[..., Any]
PayloadBuilder = Callable[[CommunicationVersion], Mapping[str, Any]]


def _default_payload(version: CommunicationVersion) -> Mapping[str, Any]:
    """The job carries the immutable version id, not a second copy of the text."""
    return {"communication_version_id": str(version.id)}


def _enqueue(
    db: Session,
    *,
    version: CommunicationVersion,
    user_id: uuid.UUID,
    enqueue_port: EnqueuePort,
    payload_builder: PayloadBuilder,
) -> None:
    """One version -> one queued job, inside the caller's transaction.

    ``enqueue`` uses ON CONFLICT DO NOTHING on (user_id, enqueue_key), so a
    repeat call is a no-op; old jobs are never recycled.
    """
    enqueue_port(
        db,
        task_type=EXTRACT_COMMITMENTS_TASK_TYPE,
        target_type=COMMUNICATION_VERSION_TARGET_TYPE,
        target_id=version.id,
        user_id=user_id,
        enqueue_key=extract_commitments_enqueue_key(version.id),
        payload=dict(payload_builder(version)),
    )


def _overreach() -> AppError:
    return AppError("OVERREACH", _MISSING)


def _owned_property(db: Session, property_id: uuid.UUID, user_id: uuid.UUID):
    row = repo.get_owned_property(db, property_id, user_id)
    if row is None:
        raise _overreach()
    return row


def _owned_record(db: Session, record_id: uuid.UUID, user_id: uuid.UUID) -> CommunicationRecord:
    row = repo.get_owned_record(db, record_id, user_id)
    if row is None:
        raise _overreach()
    return row


def _link_attachments(
    db: Session,
    *,
    record: CommunicationRecord,
    material_ids: list[uuid.UUID],
    user_id: uuid.UUID,
) -> None:
    """Attach materials owned by the same plan; cross-plan ids are rejected."""
    from app.modules.archive.models import Material

    # create_communication already verified the user owns this property.
    property_row = db.get(Property, record.property_id)
    if property_row is None:
        raise _overreach()
    for material_id in material_ids:
        material = db.get(Material, material_id)
        if material is None or material.deleted_at is not None:
            raise _overreach()
        # Ownership first: a material in another user's plan must look missing
        # (404 OVERREACH), matching the general ownership contract.
        from app.modules.planning.repo import get_plan

        if get_plan(db, material.plan_id, user_id) is None:
            raise _overreach()
        # M06 spec §8: 附件材料跨计划 → 422. Materials carry plan_id, not
        # property_id (design checklist C12); same-plan is the usable check
        # until the lead rules on the stricter same-property口径.
        if material.plan_id != property_row.plan_id:
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "attachment_material_ids", "issue": "cross_plan"}],
            )
        from app.modules.archive.service import link_owned_material

        link_owned_material(
            db,
            user_id=user_id,
            material_id=material.id,
            target_type="communication",
            target_id=record.id,
        )


def create_communication(
    db: Session,
    user_id: uuid.UUID,
    property_id: uuid.UUID,
    payload: CommunicationCreate,
    *,
    enqueue_port: EnqueuePort | None = None,
    payload_builder: PayloadBuilder | None = None,
) -> CommunicationRecord:
    """COMM-02: create record + v1 + attachments + one extraction job."""
    from app.modules.agent.jobs import enqueue

    property_row = _owned_property(db, property_id, user_id)
    if payload.channel is not None and payload.channel.value not in (
        "wechat", "phone", "offline", "other"
    ):
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "channel", "issue": "invalid"}],
        )
    record = repo.insert_record(
        db,
        property_row.id,
        occurred_at=payload.occurred_at,
        counterparty=payload.counterparty,
        channel=payload.channel.value if payload.channel is not None else None,
    )
    version = repo.insert_version(
        db,
        record.id,
        version_no=FIRST_VERSION_NO,
        content=payload.content,
        change_type="create",
        created_by=user_id,
    )
    if payload.attachment_material_ids:
        _link_attachments(
            db,
            record=record,
            material_ids=payload.attachment_material_ids,
            user_id=user_id,
        )
    _enqueue(
        db,
        version=version,
        user_id=user_id,
        enqueue_port=enqueue_port or enqueue,
        payload_builder=payload_builder or _default_payload,
    )
    return record


def append_version(
    db: Session,
    user_id: uuid.UUID,
    record_id: uuid.UUID,
    payload: VersionCreate,
    *,
    enqueue_port: EnqueuePort | None = None,
    payload_builder: PayloadBuilder | None = None,
) -> CommunicationVersion:
    """COMM-04: append current+1 in one transaction; never UPDATE old rows."""
    from app.modules.agent.jobs import enqueue

    _owned_record(db, record_id, user_id)
    record = repo.get_record_for_update(db, record_id)
    if record is None:
        raise _overreach()
    version_no = next_version_no(record.current_version_no)
    version = repo.insert_version(
        db,
        record.id,
        version_no=version_no,
        content=payload.content,
        change_type="append",
        created_by=user_id,
    )
    record.current_version_no = version_no
    db.flush()
    _enqueue(
        db,
        version=version,
        user_id=user_id,
        enqueue_port=enqueue_port or enqueue,
        payload_builder=payload_builder or _default_payload,
    )
    return version


def list_communications(db: Session, property_id: uuid.UUID, user_id: uuid.UUID, page: int, size: int):
    _owned_property(db, property_id, user_id)
    return repo.list_records(db, property_id, page, size)


def get_communication(db: Session, record_id: uuid.UUID, user_id: uuid.UUID) -> CommunicationRecord:
    return _owned_record(db, record_id, user_id)

