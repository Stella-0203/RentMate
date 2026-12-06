"""Material upload, links, and tombstone deletion. Callers own the transaction."""

import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.modules.agent.jobs import enqueue, load_job_payload
from app.modules.agent.queries import active_extract_job, job_by_enqueue_key
from app.modules.archive.files import UploadRejected, check_upload, storage_name
from app.modules.archive.item_schemas import ItemDTO
from app.modules.archive.items_service import (
    apply_material_deletion,
    assess_material_deletion,
    material_candidate_items,
)
from app.modules.archive.models import Material, MaterialLink
from app.modules.archive.parse import ParseOutcome, parse_text
from app.modules.archive.repo import (
    communication_record,
    get_active_link,
    get_material,
    insert_link,
    insert_material,
    issue_target,
    latest_extract_job,
    list_active_links,
    list_materials_for_plan,
    list_materials_for_property,
    lock_material_key,
    plan_owner,
    property_name,
    property_record,
    save_parse_result,
    tombstone_material,
    unlink_active,
    unlink_all_active,
    viewing_observation_target,
    viewing_record_target,
)
from app.modules.archive.schemas import IMAGE_STATUS_TEXT, JobDTO, job_dto
from app.modules.identity.schemas import CurrentUser
from app.ports.storage import StoragePort
from app.shared.errors import AppError

_MISSING = "资源不存在"
_LINK_TARGETS = {
    "property",
    "communication",
    "viewing_record",
    "viewing_observation",
    "verification_task",
    "issue",
}
_UNVERIFIED_TARGETS = {"verification_task"}


@dataclass(frozen=True)
class PreparedUpload:
    """Validated upload metadata; no file or database write has happened yet."""

    material_id: uuid.UUID
    plan_id: uuid.UUID
    material_type: str
    safe_name: str
    mime_type: str
    storage_key: str


def prepare_upload_file(
    db: Session,
    settings: Settings,
    user: CurrentUser,
    property_id: uuid.UUID,
    filename: str,
    declared_type: str | None,
    data: bytes,
) -> PreparedUpload:
    """Validate the upload and ownership without writing anything."""

    try:
        material_type, safe_name, mime_type = check_upload(
            filename, declared_type, data, settings.max_upload_bytes
        )
    except UploadRejected as exc:
        from app.modules.archive.files import reject

        raise reject(exc) from exc
    found = _owned_property(db, user, property_id)
    material_id = uuid.uuid4()
    return PreparedUpload(
        material_id=material_id,
        plan_id=found[1],
        material_type=material_type,
        safe_name=safe_name,
        mime_type=mime_type,
        storage_key=storage_name(str(material_id), safe_name),
    )


def upload_file(
    db: Session,
    storage: StoragePort,
    settings: Settings,
    user: CurrentUser,
    property_id: uuid.UUID,
    filename: str,
    declared_type: str | None,
    data: bytes,
    on_stored: Callable[[str], None],
) -> tuple[Material, JobDTO | None]:
    """Synchronous compatibility path: validate, parse, then persist.

    Production HTTP uploads use ``prepare_upload_file`` + ``ParsePool`` +
    ``persist_prepared_upload`` so parsing does not block the event loop.
    """

    prepared = prepare_upload_file(
        db, settings, user, property_id, filename, declared_type, data
    )
    if prepared.material_type == "image":
        outcome = None
    else:
        outcome = parse_text(prepared.material_type, data)
    return persist_prepared_upload(
        db, storage, user, property_id, prepared, data, outcome, on_stored
    )


def persist_prepared_upload(
    db: Session,
    storage: StoragePort,
    user: CurrentUser,
    property_id: uuid.UUID,
    prepared: PreparedUpload,
    data: bytes,
    outcome: ParseOutcome | None,
    on_stored: Callable[[str], None],
) -> tuple[Material, JobDTO | None]:
    """Write the file, material, link, parse result, and job in this transaction."""

    storage.write_bytes(prepared.storage_key, data)
    on_stored(prepared.storage_key)
    material = insert_material(
        db,
        Material(
            id=prepared.material_id,
            plan_id=prepared.plan_id,
            title=prepared.safe_name,
            material_type=prepared.material_type,
            origin="upload",
            storage_key=prepared.storage_key,
            mime_type=prepared.mime_type,
            byte_size=len(data),
            checksum_sha256=hashlib.sha256(data).hexdigest(),
            parse_status="stored" if prepared.material_type == "image" else "pending",
            uploaded_by=user.id,
        ),
    )
    _link_property(db, material.id, property_id, user.id)
    if prepared.material_type == "image":
        return material, None
    if outcome is None:
        raise ValueError("parse outcome is required for non-image material")
    return _apply_parse_outcome(db, user, material, outcome, property_id)


def upload_text(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    content_text: str,
    original_filename: str | None = None,
) -> tuple[Material, JobDTO | None]:
    text_value = content_text.strip()
    if not text_value:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": "content_text", "issue": "invalid"}])
    if len(text_value) > 20000:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": "content_text", "issue": "invalid"}])
    title = (original_filename or "").strip() or "paste.txt"
    if len(title) > 200:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "original_filename", "issue": "invalid"}],
        )
    found = _owned_property(db, user, property_id)
    encoded = text_value.encode("utf-8")
    material = insert_material(
        db,
        Material(
            id=uuid.uuid4(),
            plan_id=found[1],
            title=title,
            material_type="text",
            origin="upload",
            content_text=text_value,
            parsed_text=text_value,
            mime_type="text/plain",
            byte_size=len(encoded),
            checksum_sha256=hashlib.sha256(encoded).hexdigest(),
            parse_status="parsed",
            uploaded_by=user.id,
        ),
    )
    _link_property(db, material.id, property_id, user.id)
    job = _enqueue_extract(db, user, material.id, property_id)
    return material, job


def _owned_material_for_user(
    db: Session, user_id: uuid.UUID, material_id: uuid.UUID
) -> Material:
    material = get_material(db, material_id)
    if material is None or plan_owner(db, material.plan_id) != user_id:
        raise AppError("OVERREACH", _MISSING)
    return material


def _lock_owned_material(
    db: Session, user_id: uuid.UUID, material_id: uuid.UUID
) -> Material:
    """Lock the material row before a write that can create/remove its links.

    ``delete_material`` uses the same lock. Keeping this single lock order
    (material -> item/link) serializes tombstone deletion with extraction
    persistence and cross-module link creation. The locked row, not a prior
    identity-map read, decides whether the material is still alive.
    """

    locked = lock_material_key(db, material_id)
    if (
        locked is None
        or locked["deleted_at"] is not None
        or plan_owner(db, locked["plan_id"]) != user_id
    ):
        raise AppError("OVERREACH", _MISSING)
    material = db.scalar(
        select(Material)
        .where(Material.id == material_id)
        .execution_options(populate_existing=True)
    )
    if material is None:
        raise AppError("OVERREACH", _MISSING)
    return material


def lock_owned_material_for_write(
    db: Session,
    user_id: uuid.UUID,
    material_id: uuid.UUID,
) -> Material:
    """Public M04 write boundary for callers that create links to a material.

    The material row is locked before the caller inserts its link. Callers must
    hold the transaction and must not commit. This is intentionally a
    write-specific function; ordinary reads keep using ``get_owned_material``.
    """

    return _lock_owned_material(db, user_id, material_id)


def get_owned_material(db: Session, user: CurrentUser, material_id: uuid.UUID) -> Material:
    return _owned_material_for_user(db, user.id, material_id)


def list_property_materials(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    *,
    page: int,
    size: int,
) -> tuple[list[Material], int]:
    _owned_property(db, user, property_id)
    return list_materials_for_property(db, property_id, limit=size, offset=(page - 1) * size)


def has_active_property_link(
    db: Session,
    material_id: uuid.UUID,
    property_id: uuid.UUID,
) -> bool:
    """Single-statement check used by M08 after it has validated ownership."""

    return get_active_link(db, material_id, "property", property_id) is not None


def list_plan_materials(
    db: Session,
    user: CurrentUser,
    plan_id: uuid.UUID,
    *,
    page: int,
    size: int,
) -> tuple[list[Material], int]:
    if plan_owner(db, plan_id) != user.id:
        raise AppError("OVERREACH", _MISSING)
    return list_materials_for_plan(db, plan_id, limit=size, offset=(page - 1) * size)


def read_content(db: Session, storage: StoragePort, user: CurrentUser, material_id: uuid.UUID) -> tuple[bytes, str]:
    material = get_owned_material(db, user, material_id)
    if material.deleted_at is not None:
        raise AppError("NOT_FOUND", _MISSING)
    if material.storage_key:
        return storage.read_bytes(material.storage_key), material.mime_type or "application/octet-stream"
    if material.content_text is not None:
        return material.content_text.encode("utf-8"), "text/plain"
    raise AppError("NOT_FOUND", _MISSING)


def impact_for(
    db: Session,
    user: CurrentUser,
    material_id: uuid.UUID,
) -> tuple[Material, list[MaterialLink], dict[uuid.UUID, str | None], tuple[int, int, int]]:
    material = get_owned_material(db, user, material_id)
    links = list_active_links(db, material.id)
    labels: dict[uuid.UUID, str | None] = {}
    for link in links:
        if link.target_type == "property":
            labels[link.target_id] = property_name(db, link.target_id)
        else:
            labels[link.target_id] = None
    impact = assess_material_deletion(db, material.id)
    return material, links, labels, (impact.will_clear, impact.will_keep, impact.will_clear_assertions)


def material_candidates(db: Session, user: CurrentUser, material_id: uuid.UUID) -> list[ItemDTO]:
    """MAT-08: the candidate information items this material produced (not claims).

    Same owner check as the material detail and impact reads. No status filter
    and no round filter: each item reports its own confirm status.
    """
    get_owned_material(db, user, material_id)
    return material_candidate_items(db, material_id)


def _validate_link_target(
    db: Session,
    material: Material,
    user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
) -> None:
    if target_type == "property":
        found = property_record(db, target_id)
        if found is None or found[1] != material.plan_id:
            raise AppError("OVERREACH", _MISSING)
        return
    if target_type == "communication":
        found = communication_record(db, target_id)
        if found is None or found[1] != material.plan_id or found[2] != user_id:
            raise AppError("OVERREACH", _MISSING)
        return
    if target_type == "viewing_record":
        found = viewing_record_target(db, target_id)
        if found is None or found[1] != material.plan_id or found[2] != user_id:
            raise AppError("OVERREACH", _MISSING)
        return
    if target_type == "viewing_observation":
        found = viewing_observation_target(db, target_id)
        if found is None or found[1] != material.plan_id or found[2] != user_id:
            raise AppError("OVERREACH", _MISSING)
        return
    if target_type == "issue":
        found = issue_target(db, target_id)
        if found is None or found[1] != material.plan_id or found[2] != user_id:
            raise AppError("OVERREACH", _MISSING)
        return
    raise AppError("OVERREACH", _MISSING)


def link_owned_material(
    db: Session,
    *,
    user_id: uuid.UUID,
    material_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
) -> MaterialLink:
    """Link an owned material to a supported target in the caller's transaction.

    M06 calls this with its user id; the public M04 API uses ``create_link``.
    Communication targets resolve through the communication record's property
    and the material's plan.
    """
    material = _lock_owned_material(db, user_id, material_id)
    if target_type not in _LINK_TARGETS:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "target_type", "issue": "invalid"}],
        )
    if target_type in _UNVERIFIED_TARGETS:
        raise AppError("OVERREACH", _MISSING)
    _validate_link_target(db, material, user_id, target_type, target_id)
    if get_active_link(db, material.id, target_type, target_id) is not None:
        raise AppError("STATE_ILLEGAL", "该引用已存在")
    try:
        return insert_link(
            db,
            MaterialLink(
                material_id=material.id,
                target_type=target_type,
                target_id=target_id,
                linked_by=user_id,
            ),
        )
    except IntegrityError as exc:
        raise AppError("STATE_ILLEGAL", "该引用已存在") from exc


def create_link(
    db: Session,
    user: CurrentUser,
    material_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
) -> MaterialLink:
    return link_owned_material(
        db,
        user_id=user.id,
        material_id=material_id,
        target_type=target_type,
        target_id=target_id,
    )


def link_verification_material(
    db: Session,
    *,
    user_id: uuid.UUID,
    material_id: uuid.UUID,
    property_id: uuid.UUID,
    verification_task_id: uuid.UUID,
) -> MaterialLink:
    """Trusted M08 link from a contract material to a verification task.

    M04 validates only the material side: the material is owned by the user,
    not tombstoned, and belongs to the same plan as the property. The caller
    (M08) must already have validated that ``verification_task_id`` exists,
    belongs to ``property_id``, and was created by ``user_id``. M04 does not
    import M08 or fabricate a verification-task row; the public M04 link API
    remains fail-closed for this target type.

    The caller owns the transaction. A repeated call returns the existing
    active link; a concurrent duplicate is reduced to the same active link.
    """

    material = _lock_owned_material(db, user_id, material_id)
    found = property_record(db, property_id)
    if found is None or found[2] != user_id:
        raise AppError("OVERREACH", _MISSING)
    if material.plan_id != found[1]:
        raise AppError("OVERREACH", _MISSING)
    if get_active_link(db, material.id, "property", property_id) is None:
        raise AppError("OVERREACH", _MISSING)

    existing = get_active_link(
        db, material.id, "verification_task", verification_task_id
    )
    if existing is not None:
        return existing
    try:
        with db.begin_nested():
            return insert_link(
                db,
                MaterialLink(
                    material_id=material.id,
                    target_type="verification_task",
                    target_id=verification_task_id,
                    linked_by=user_id,
                ),
            )
    except IntegrityError as exc:
        existing = get_active_link(
            db, material.id, "verification_task", verification_task_id
        )
        if existing is not None:
            return existing
        raise AppError("STATE_ILLEGAL", "该引用已存在") from exc


def remove_link(
    db: Session,
    user: CurrentUser,
    material_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
) -> None:
    material = _lock_owned_material(db, user.id, material_id)
    if target_type not in _LINK_TARGETS:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": "target_type", "issue": "invalid"}])
    if target_type in _UNVERIFIED_TARGETS:
        raise AppError("OVERREACH", _MISSING)
    removed = unlink_active(db, material.id, target_type, target_id, _now())
    if not removed:
        raise AppError("OVERREACH", _MISSING)


def delete_material(db: Session, user: CurrentUser, material_id: uuid.UUID) -> str:
    """Tombstone, unlink, and enqueue cleanup in the caller's transaction.

    Returns ``first`` or ``repeat``. The physical file stays until the worker runs.
    """

    owned = get_owned_material(db, user, material_id)
    locked = lock_material_key(db, owned.id)
    if locked is None:
        raise AppError("OVERREACH", _MISSING)
    if locked["deleted_at"] is not None:
        return "repeat"
    storage_key = locked["storage_key"]
    deleted_at = _now()
    if not tombstone_material(db, owned.id, deleted_at):
        return "repeat"
    unlink_all_active(db, owned.id, deleted_at)
    apply_material_deletion(db, owned.id, user.id)
    enqueue(
        db,
        task_type="cleanup_material_file",
        target_type="material",
        target_id=owned.id,
        user_id=user.id,
        enqueue_key=cleanup_enqueue_key(owned.id, deleted_at),
        payload={"material_id": str(owned.id), "storage_key": storage_key},
    )
    db.expire(owned)
    return "first"


def reextract(
    db: Session,
    user: CurrentUser,
    material_id: uuid.UUID,
    idempotency_key: str,
    property_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, bool]:
    key = idempotency_key.strip()
    if not key or len(key) > 200:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": "Idempotency-Key", "issue": "invalid"}])
    material = _lock_owned_material(db, user.id, material_id)
    if material.material_type == "image":
        raise AppError("STATE_ILLEGAL", IMAGE_STATUS_TEXT)
    if material.parse_status not in {"parsed", "extraction_failed"}:
        raise AppError("STATE_ILLEGAL", "材料尚未解析成功")

    active = [
        link.target_id
        for link in list_active_links(db, material.id)
        if link.target_type == "property"
    ]
    selected = _selected_property(db, user, material, active, property_id)

    replay = job_by_enqueue_key(db, user.id, key)
    if replay is not None:
        if (
            replay.task_type != "extract_material"
            or replay.target_type != "material"
            or replay.target_id != material.id
        ):
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "Idempotency-Key", "issue": "mismatch"}],
            )
        previous = load_job_payload(db, replay.id)
        previous_property = previous.get("property_id")
        if previous_property is not None and previous_property != str(selected):
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "property_id", "issue": "mismatch"}],
            )
        if previous_property is None and len(active) > 1:
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "property_id", "issue": "required"}],
            )
        return replay.id, True

    if active_extract_job(db, user.id, material.id) is not None:
        raise AppError("STATE_ILLEGAL", "材料已有进行中的提取任务")
    try:
        with db.begin_nested():
            result = enqueue(
                db,
                task_type="extract_material",
                target_type="material",
                target_id=material.id,
                user_id=user.id,
                enqueue_key=key,
                payload={"material_id": str(material.id), "property_id": str(selected)},
            )
    except IntegrityError as exc:
        # The 0017 partial unique index is the concurrency authority for one
        # active extract job per material. A concurrent request may have won
        # after our friendly pre-check; map the raw database race to 409.
        if active_extract_job(db, user.id, material.id) is not None:
            raise AppError("STATE_ILLEGAL", "材料已有进行中的提取任务") from exc
        raise
    if result.replayed:
        previous = load_job_payload(db, result.id)
        previous_property = previous.get("property_id")
        if previous_property is not None and previous_property != str(selected):
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "property_id", "issue": "mismatch"}],
            )
        if previous_property is None and len(active) > 1:
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "property_id", "issue": "required"}],
            )
    return result.id, result.replayed


def _selected_property(
    db: Session,
    user: CurrentUser,
    material: Material,
    active: list[uuid.UUID],
    property_id: uuid.UUID | None,
) -> uuid.UUID:
    if property_id is None:
        if len(active) == 1:
            return active[0]
        if not active:
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "property_id", "issue": "property_link_required"}],
            )
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "property_id", "issue": "required"}],
        )
    found = property_record(db, property_id)
    if found is None or found[1] != material.plan_id or found[2] != user.id:
        raise AppError("OVERREACH", _MISSING)
    if property_id not in active:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "property_id", "issue": "not_linked"}],
        )
    return property_id


def latest_job(db: Session, material_id: uuid.UUID, *, replayed: bool = False) -> JobDTO | None:
    row = latest_extract_job(db, material_id)
    if row is None:
        return None
    return job_dto(row, replayed=replayed)


def cleanup_enqueue_key(material_id: uuid.UUID, deleted_at: datetime) -> str:
    """Stable key for one tombstone. A repeat delete does not call this again."""

    stamp = deleted_at.astimezone(timezone.utc).isoformat()
    raw = f"cleanup_material_file\0{material_id}\0{stamp}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _finish_parse(
    db: Session,
    user: CurrentUser,
    material: Material,
    material_type: str,
    data: bytes,
    property_id: uuid.UUID,
) -> tuple[Material, JobDTO | None]:
    """Synchronous compatibility path used by ``upload_file`` only."""

    return _apply_parse_outcome(
        db,
        user,
        material,
        parse_text(material_type, data),
        property_id,
    )


def _apply_parse_outcome(
    db: Session,
    user: CurrentUser,
    material: Material,
    outcome: ParseOutcome,
    property_id: uuid.UUID,
) -> tuple[Material, JobDTO | None]:
    now = _now()
    if outcome.ok:
        save_parse_result(
            db,
            material,
            parse_status="parsed",
            parsed_text=outcome.text,
            parse_error=None,
            updated_at=now,
        )
        return material, _enqueue_extract(db, user, material.id, property_id)
    save_parse_result(
        db,
        material,
        parse_status="parse_failed",
        parsed_text=None,
        parse_error=outcome.error,
        updated_at=now,
    )
    return material, None


def _enqueue_extract(
    db: Session,
    user: CurrentUser,
    material_id: uuid.UUID,
    property_id: uuid.UUID,
) -> JobDTO:
    result = enqueue(
        db,
        task_type="extract_material",
        target_type="material",
        target_id=material_id,
        user_id=user.id,
        enqueue_key=_extract_enqueue_key(material_id),
        payload={"material_id": str(material_id), "property_id": str(property_id)},
    )
    row = latest_extract_job(db, material_id)
    if row is None:
        raise RuntimeError("extract job was not found")
    return job_dto(row, replayed=result.replayed)


def _extract_enqueue_key(material_id: uuid.UUID) -> str:
    raw = f"extract_material\0material\0{material_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _link_property(db: Session, material_id: uuid.UUID, property_id: uuid.UUID, user_id: uuid.UUID) -> None:
    insert_link(
        db,
        MaterialLink(
            material_id=material_id,
            target_type="property",
            target_id=property_id,
            linked_by=user_id,
        ),
    )


def _owned_property(db: Session, user: CurrentUser, property_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    found = property_record(db, property_id)
    if found is None or found[2] != user.id:
        raise AppError("OVERREACH", _MISSING)
    return found


def _now() -> datetime:
    return datetime.now(timezone.utc)
