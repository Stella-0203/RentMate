"""M08 verification task creation and snapshot-only detail reads.

The caller owns the transaction; the service does not commit. Creation reads
M04 archive values, M07 eligible claims and M11 job creation through public
services. Reads use only M08 snapshots and never re-query M04/M07.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.agent.jobs import EnqueueResult, enqueue
from app.modules.agent.queries import contract_job_by_enqueue_key, contract_jobs_for_task
from app.modules.archive import items_service as archive_items
from app.modules.archive import service as archive_service
from app.modules.archive.item_schemas import ItemDTO
from app.modules.extraction.queries import ClaimQuery
from app.modules.extraction.schemas import AvailableClaimView
from app.modules.identity.schemas import CurrentUser
from app.modules.property.service import get_owned_property
from app.modules.verification import repo
from app.modules.verification.constants import (
    SNAPSHOT_VERSION,
    UNLINKED_CLAIM_SNAPSHOT_VERSION,
    VERIFICATION_ITEM_CODES,
    VERIFICATION_ITEMS,
)
from app.modules.verification.models import VerificationItem, VerificationTask
from app.modules.verification.schemas import (
    EvidenceView,
    UnlinkedClaimView,
    VerificationFinding,
    VerificationItemView,
    VerificationTaskSummaryView,
    VerificationTaskView,
)
from app.shared.errors import AppError

logger = logging.getLogger("rentmate.verification")

_KEY_MIN = 8
_KEY_MAX = 128
_TASK_TYPE = "extract_contract_items"
_TARGET_TYPE = "verification_task"
_MATERIAL_TYPES = frozenset({"text", "pdf", "word"})
_CLAIM_LABEL = "沟通记录中的单方陈述"
_UNLINKED_REASON = "no_exact_verification_item_code"
_INVALID = "请求参数不正确"
_MISSING = "资源不存在"
_STATE_ILLEGAL = "该材料已有未完成任务"
_CLOSED_REASON = "user_recheck"
_CLOSED = "核验任务已关闭"
_COMPLETED = "核验任务已完成"


@dataclass(frozen=True)
class CreatedTask:
    """Result of a create/replay request. ``task`` is the persisted ORM row."""

    task: VerificationTask
    job_id: uuid.UUID
    replayed: bool

    @property
    def task_id(self) -> uuid.UUID:
        return self.task.id


def create_task(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    material_id: uuid.UUID,
    idempotency_key: str,
) -> CreatedTask:
    """Create one verification task with ten items and one queued AgentJob.

    The caller owns the transaction. On any error the caller must roll back;
    this includes the queued Job, task, items and M04 link.
    """

    key = _validate_key(idempotency_key)
    property_row = get_owned_property(db, property_id, user.id)
    material = archive_service.get_owned_material(db, user, material_id)
    _validate_material(db, user, property_row, material)
    return _create_task(
        db,
        user,
        property_id,
        material_id,
        key,
        supersedes_task_id=None,
    )


def _create_task(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    material_id: uuid.UUID,
    key: str,
    *,
    supersedes_task_id: uuid.UUID | None,
) -> CreatedTask:
    """Create task/items/link/job inside the caller transaction."""

    if len(VERIFICATION_ITEMS) != 10 or len(set(VERIFICATION_ITEM_CODES)) != 10:
        _internal("verification_item_definitions_invalid")

    task_id = uuid.uuid4()
    enqueued = enqueue(
        db,
        task_type=_TASK_TYPE,
        target_type=_TARGET_TYPE,
        target_id=task_id,
        user_id=user.id,
        enqueue_key=key,
        payload={
            "material_id": str(material_id),
            "property_id": str(property_id),
        },
    )
    if enqueued.replayed:
        return _replayed_task(
            db,
            enqueued,
            user=user,
            property_id=property_id,
            material_id=material_id,
        )

    existing = repo.unfinished_task_for_material(db, material_id)
    if existing is not None:
        raise AppError("STATE_ILLEGAL", _STATE_ILLEGAL)

    now = datetime.now(timezone.utc)
    archive_rows = _property_items(db, user, property_id)
    claims = ClaimQuery.list_available(db, user, property_id)
    items, unlinked_claims = _build_items(task_id, archive_rows, claims, now)
    task = VerificationTask(
        id=task_id,
        property_id=property_id,
        contract_material_id=material_id,
        created_by=user.id,
        completed_at=None,
        closed_at=None,
        closed_reason=None,
        supersedes_task_id=supersedes_task_id,
        unlinked_claim_snapshot=unlinked_claims,
        unlinked_claim_snapshot_version=UNLINKED_CLAIM_SNAPSHOT_VERSION,
    )

    try:
        with db.begin_nested():
            repo.insert_task(db, task)
            repo.insert_items(db, items)
    except IntegrityError as exc:
        # The partial unique index is the concurrency authority for one
        # active task per material. A savepoint keeps the outer transaction
        # usable so the existing task can be reported as a 409.
        if repo.unfinished_task_for_material(db, material_id) is not None:
            raise AppError("STATE_ILLEGAL", _STATE_ILLEGAL) from exc
        raise

    archive_service.link_verification_material(
        db,
        user_id=user.id,
        material_id=material_id,
        property_id=property_id,
        verification_task_id=task_id,
    )

    actual = repo.count_items(db, task_id)
    if actual != 10:
        _internal("verification_items_count_mismatch", task_id=task_id, actual=actual)

    return CreatedTask(task=task, job_id=enqueued.id, replayed=False)


def recheck_task(
    db: Session,
    user: CurrentUser,
    task_id: uuid.UUID,
    idempotency_key: str,
) -> CreatedTask:
    """Close one failed/cancelled task and create a fresh snapshot task.

    The old task remains readable. The old Job must be the single contract Job
    for the task and must already be failed or cancelled.
    """

    key = _validate_key(idempotency_key)

    replay = contract_job_by_enqueue_key(db, user.id, key)
    if replay is not None:
        target = repo.task_by_id(db, replay.target_id)
        if (
            target is None
            or target.created_by != user.id
            or target.supersedes_task_id != task_id
        ):
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "Idempotency-Key", "issue": "mismatch"}],
            )
        return CreatedTask(task=target, job_id=replay.id, replayed=True)

    old = repo.task_by_id_for_update(db, task_id)
    if old is None:
        raise AppError("OVERREACH", _MISSING)
    _require_owned_task(db, user, old)
    if old.completed_at is not None:
        raise AppError("STATE_ILLEGAL", _COMPLETED)
    if old.closed_at is not None:
        # A concurrent request using the same recheck Key may have committed
        # after our pre-check but before this lock was acquired. Re-read the
        # key now that the old task is locked and return its successor.
        replay = contract_job_by_enqueue_key(db, user.id, key)
        target = None if replay is None else repo.task_by_id(db, replay.target_id)
        if (
            replay is not None
            and target is not None
            and target.supersedes_task_id == task_id
            and target.created_by == user.id
        ):
            return CreatedTask(task=target, job_id=replay.id, replayed=True)
        raise AppError("STATE_ILLEGAL", _CLOSED)

    jobs = contract_jobs_for_task(db, user.id, task_id)
    if not jobs:
        raise AppError("STATE_ILLEGAL", "核验任务尚无可重核的终态任务")
    if len(jobs) != 1:
        _internal(
            "verification_contract_job_count_mismatch",
            task_id=task_id,
            actual=len(jobs),
        )
    job = jobs[0]
    if job.status not in {"failed", "cancelled"}:
        raise AppError("STATE_ILLEGAL", "核验任务尚未进入可重核终态")

    property_row = get_owned_property(db, old.property_id, user.id)
    material = archive_service.get_owned_material(db, user, old.contract_material_id)
    _validate_material(db, user, property_row, material)

    now = datetime.now(timezone.utc)
    if repo.close_task(db, old.id, _CLOSED_REASON, now) != 1:
        raise AppError("STATE_ILLEGAL", _CLOSED)
    created = _create_task(
        db,
        user,
        old.property_id,
        old.contract_material_id,
        key,
        supersedes_task_id=old.id,
    )
    if created.replayed and created.task.supersedes_task_id != old.id:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "Idempotency-Key", "issue": "mismatch"}],
        )
    return created


def get_task(
    db: Session,
    user: CurrentUser,
    task_id: uuid.UUID,
) -> VerificationTaskView:
    """Read one owned task and its ten items from M08 snapshots only."""

    task = repo.task_by_id(db, task_id)
    if task is None:
        raise AppError("OVERREACH", _MISSING)
    _require_owned_task(db, user, task)
    items = _validated_items(db, task.id)
    return _task_view(task, items)


def list_tasks(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
) -> list[VerificationTaskSummaryView]:
    """List owned tasks for one property without loading their items."""

    get_owned_property(db, property_id, user.id)
    return [
        VerificationTaskSummaryView(
            id=task.id,
            material_id=task.contract_material_id,
            status=_task_status(task),
            closed_reason=task.closed_reason,
            supersedes_task_id=task.supersedes_task_id,
        )
        for task in repo.list_tasks_for_property(db, property_id)
    ]


def get_item(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
) -> VerificationItemView:
    """Read one owned item; its task must still have exactly ten items."""

    item = repo.item_by_id(db, item_id)
    if item is None:
        raise AppError("OVERREACH", _MISSING)
    task = repo.task_by_id(db, item.task_id)
    if task is None:
        _internal("verification_item_missing_task", item_id=item_id)
    _require_owned_task(db, user, task)
    items = _validated_items(db, task.id)
    target = next((row for row in items if row.id == item.id), None)
    if target is None:
        _internal("verification_item_missing_from_task", item_id=item_id)
    return _item_view(target)


def dispose_item(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
    action: str,
    excerpt: str | None,
    note: str | None,
) -> VerificationItemView:
    """Persist one item disposition. The caller owns the transaction."""

    task, item = _lock_task_and_item(db, user, item_id)
    if task.completed_at is not None:
        raise AppError("STATE_ILLEGAL", _COMPLETED)
    if task.closed_at is not None:
        raise AppError("STATE_ILLEGAL", _CLOSED)
    if item.disposition != "pending":
        raise AppError("STATE_ILLEGAL", "核验项已处置")

    disposition = _ACTION_DISPOSITION.get(action)
    if disposition is None:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "action", "issue": "invalid"}],
        )

    now = datetime.now(timezone.utc)
    manual_excerpt = (
        excerpt if action in {"modify", "manual"} else item.manual_excerpt
    )
    effective_excerpt = (
        manual_excerpt if manual_excerpt is not None else item.excerpt
    )
    snapshot = _archive_snapshot(item)
    text_match = _compute_text_match(
        item,
        snapshot,
        effective_excerpt,
    )
    changed = repo.update_disposition(
        db,
        item.id,
        disposition=disposition,
        manual_excerpt=manual_excerpt,
        disposition_note=note,
        disposed_by=user.id,
        disposed_at=now,
        text_match=text_match,
        now=now,
    )
    if changed != 1:
        raise AppError("STATE_ILLEGAL", "核验项已处置")
    db.refresh(item)
    _complete_if_ready(db, task.id, now)
    return _item_view(item)


def persist_agent_findings(
    db: Session,
    user: CurrentUser,
    task_id: uuid.UUID,
    findings: list[VerificationFinding],
) -> int:
    """Apply one complete Agent result set to pending items only.

    The caller owns the transaction. Completed/closed tasks are a safe no-op;
    user-disposed items are never overwritten. The result is not a disposition
    and never changes archive links or Claim snapshots.
    """

    task = repo.task_by_id_for_update(db, task_id)
    if task is None:
        raise AppError("OVERREACH", _MISSING)
    _require_owned_task(db, user, task)
    if task.completed_at is not None or task.closed_at is not None:
        return 0

    items = _validated_items(db, task.id)
    if [finding.item_code for finding in findings] != list(VERIFICATION_ITEM_CODES):
        _internal("verification_agent_codes_mismatch", task_id=task_id)
    by_code = {item.item_code: item for item in items}
    updated = 0
    now = datetime.now(timezone.utc)
    for finding in findings:
        item = by_code[finding.item_code]
        if item.disposition != "pending":
            continue
        if finding.found and (
            finding.excerpt is None or not finding.excerpt.strip()
        ):
            _internal("verification_agent_excerpt_missing", item_id=item.id)
        excerpt = finding.excerpt if finding.found else None
        locator = finding.locator if finding.found else None
        text_match = _compute_text_match_for(
            finding.found,
            _archive_snapshot(item),
            excerpt,
        )
        changed = repo.update_agent_result(
            db,
            item.id,
            found=finding.found,
            excerpt=excerpt,
            locator=locator,
            text_match=text_match,
            now=now,
        )
        updated += changed
    return updated


def complete_task(
    db: Session,
    user: CurrentUser,
    task_id: uuid.UUID,
) -> VerificationTaskView:
    """Complete a task only when all ten items are non-pending."""

    task = repo.task_by_id_for_update(db, task_id)
    if task is None:
        raise AppError("OVERREACH", _MISSING)
    _require_owned_task(db, user, task)
    if task.completed_at is not None:
        raise AppError("STATE_ILLEGAL", _COMPLETED)
    if task.closed_at is not None:
        raise AppError("STATE_ILLEGAL", _CLOSED)

    items = _validated_items(db, task.id)
    if any(item.disposition == "pending" for item in items):
        raise AppError("STATE_ILLEGAL", "仍有核验项待处置")

    now = datetime.now(timezone.utc)
    if repo.complete_task(db, task.id, now) != 1:
        raise AppError("STATE_ILLEGAL", "核验任务已完成")
    db.refresh(task)
    return _task_view(task, items)


def link_archive_item(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
    archive_item_id: uuid.UUID,
) -> VerificationItemView:
    """First-select or replace the archive Item for one pending item."""

    task, item = _lock_task_and_item(db, user, item_id)
    _require_mutable_item(task, item)

    archive_item = archive_items.get_item(db, user, archive_item_id)
    if archive_item.property_id != task.property_id:
        raise AppError("OVERREACH", _MISSING)
    if (
        item.archive_link_status == "linked"
        and item.archive_item_id == archive_item_id
    ):
        return _item_view(item)

    now = datetime.now(timezone.utc)
    snapshot = _build_archive_snapshot(archive_item, now)
    effective_excerpt = (
        item.manual_excerpt if item.manual_excerpt is not None else item.excerpt
    )
    text_match = _compute_text_match(item, snapshot, effective_excerpt)
    changed = repo.set_archive_link(
        db,
        item.id,
        archive_link_status="linked",
        archive_item_id=archive_item_id,
        archive_value_snapshot=snapshot,
        text_match=text_match,
        now=now,
    )
    if changed != 1:
        raise AppError("STATE_ILLEGAL", "核验项已处置")
    db.refresh(item)
    return _item_view(item)


def clear_archive_item(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
) -> VerificationItemView:
    """Clear the archive link for one pending item; no history is retained."""

    task, item = _lock_task_and_item(db, user, item_id)
    _require_mutable_item(task, item)
    if item.archive_link_status == "unlinked" and item.archive_item_id is None:
        return _item_view(item)

    now = datetime.now(timezone.utc)
    changed = repo.set_archive_link(
        db,
        item.id,
        archive_link_status="unlinked",
        archive_item_id=None,
        archive_value_snapshot=None,
        text_match=None,
        now=now,
    )
    if changed != 1:
        raise AppError("STATE_ILLEGAL", "核验项已处置")
    db.refresh(item)
    return _item_view(item)


def _lock_task_and_item(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
) -> tuple[VerificationTask, VerificationItem]:
    initial = repo.item_by_id(db, item_id)
    if initial is None:
        raise AppError("OVERREACH", _MISSING)
    task = repo.task_by_id_for_update(db, initial.task_id)
    if task is None:
        raise AppError("OVERREACH", _MISSING)
    _require_owned_task(db, user, task)
    _validated_items(db, task.id)
    item = repo.item_by_id_for_update(db, item_id)
    if item is None or item.task_id != task.id:
        _internal("verification_item_missing_from_task", item_id=item_id)
    return task, item


def _require_mutable_item(task: VerificationTask, item: VerificationItem) -> None:
    if task.completed_at is not None:
        raise AppError("STATE_ILLEGAL", _COMPLETED)
    if task.closed_at is not None:
        raise AppError("STATE_ILLEGAL", _CLOSED)
    if item.disposition != "pending":
        raise AppError("STATE_ILLEGAL", "核验项已处置")


def _complete_if_ready(db: Session, task_id: uuid.UUID, now: datetime) -> None:
    items = repo.items_for_task(db, task_id)
    if len(items) == 10 and all(item.disposition != "pending" for item in items):
        repo.complete_task(db, task_id, now)


def _compute_text_match(
    item: VerificationItem,
    snapshot: dict[str, Any] | None,
    excerpt: str | None,
) -> str | None:
    return _compute_text_match_for(item.found, snapshot, excerpt)


def _compute_text_match_for(
    found: bool,
    snapshot: dict[str, Any] | None,
    excerpt: str | None,
) -> str | None:
    if not found or snapshot is None:
        return None
    status = _snapshot_status(snapshot)
    if status in {"pending", "excluded"}:
        return "undetermined"
    archive_value = _comparable_archive_value(snapshot)
    if archive_value is None or excerpt is None or not excerpt.strip():
        return "undetermined"
    return (
        "match"
        if _normalize_text(excerpt) == _normalize_text(archive_value)
        else "mismatch"
    )


def _comparable_archive_value(snapshot: dict[str, Any]) -> str | None:
    status = _snapshot_status(snapshot)
    if status == "recheck":
        return _format_snapshot_value(snapshot, baseline=True)
    return _format_snapshot_value(snapshot, baseline=False)


def _normalize_text(value: str) -> str:
    return " ".join(value.split()).casefold()


_ACTION_DISPOSITION = {
    "accept": "accepted",
    "modify": "modified",
    "ignore": "ignored",
    "manual": "modified",
}


def _require_owned_task(db: Session, user: CurrentUser, task: VerificationTask) -> None:
    if task.created_by != user.id:
        raise AppError("OVERREACH", _MISSING)
    get_owned_property(db, task.property_id, user.id)


def _validated_items(db: Session, task_id: uuid.UUID) -> list[VerificationItem]:
    items = repo.items_for_task(db, task_id)
    codes = set(VERIFICATION_ITEM_CODES)
    if len(items) != 10 or {item.item_code for item in items} != codes:
        _internal(
            "verification_items_count_mismatch",
            task_id=task_id,
            actual=len(items),
        )
    return items


def _task_status(task: VerificationTask) -> str:
    if task.completed_at is not None:
        return "completed"
    if task.closed_at is not None:
        return "closed"
    return "processing"


def _task_view(
    task: VerificationTask,
    items: list[VerificationItem],
) -> VerificationTaskView:
    return VerificationTaskView(
        id=task.id,
        property_id=task.property_id,
        material_id=task.contract_material_id,
        status=_task_status(task),
        closed_reason=task.closed_reason,
        supersedes_task_id=task.supersedes_task_id,
        items=[_item_view(item) for item in items],
        unlinked_claims=_unlinked_views(task.unlinked_claim_snapshot),
    )


def _unlinked_views(raw: object) -> list[UnlinkedClaimView]:
    if not isinstance(raw, list):
        _internal("unlinked_claim_snapshot_invalid")
    result: list[UnlinkedClaimView] = []
    for entry in raw:
        if not isinstance(entry, dict):
            _internal("unlinked_claim_entry_invalid")
        try:
            result.append(
                UnlinkedClaimView(
                    claim_id=uuid.UUID(str(entry["claim_id"])),
                    claim_type=str(entry["claim_type"]),
                    content=str(entry["content"]),
                    excerpt=str(entry["excerpt"]),
                    target_item_code=entry.get("target_item_code"),
                    target_item_name=entry.get("target_item_name"),
                    condition_label=entry.get("condition_label"),
                    source_kind=str(entry["source_kind"]),
                    source_id=uuid.UUID(str(entry["source_id"])),
                    participation=str(entry["participation"]),
                    label=str(entry["label"]),
                    reason=str(entry["reason"]),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError("INTERNAL_ERROR", "系统繁忙") from exc
    return result


def _item_view(item: VerificationItem) -> VerificationItemView:
    snapshot = _archive_snapshot(item)
    status = _snapshot_status(snapshot)
    return VerificationItemView(
        id=item.id,
        item_code=item.item_code,
        found=item.found,
        excerpt=item.excerpt,
        locator=item.locator,
        archive_link_status=item.archive_link_status,
        archive_value=_archive_value(item, snapshot),
        archive_item_id=item.archive_item_id,
        evidence=_evidence(item, snapshot),
        text_match=_text_match(item, status),
        disposition=item.disposition,
        disposition_note=item.disposition_note,
        manual_excerpt=item.manual_excerpt,
        display_hint=_display_hint(item, status),
    )


def _archive_snapshot(item: VerificationItem) -> dict[str, Any] | None:
    if item.archive_link_status != "linked":
        return None
    snapshot = item.archive_value_snapshot
    if not isinstance(snapshot, dict):
        _internal("archive_value_snapshot_missing", item_id=item.id)
    return snapshot


def _snapshot_status(snapshot: dict[str, Any] | None) -> str | None:
    if snapshot is None:
        return None
    status = snapshot.get("confirm_status")
    return status if isinstance(status, str) else None


def _archive_value(
    item: VerificationItem,
    snapshot: dict[str, Any] | None,
) -> str | None:
    if snapshot is None:
        return None
    status = _snapshot_status(snapshot)
    if status in {"pending", "excluded"}:
        return None
    if status == "recheck":
        return _format_snapshot_value(snapshot, baseline=True)
    return _format_snapshot_value(snapshot, baseline=False)


def _format_snapshot_value(snapshot: dict[str, Any], *, baseline: bool) -> str | None:
    prefix = "baseline_" if baseline else ""
    text_value = snapshot.get(f"{prefix}value_text")
    number = snapshot.get(f"{prefix}value_number")
    flag = snapshot.get(f"{prefix}value_bool")
    unit = snapshot.get(f"{prefix}value_unit")
    if baseline and text_value is None and number is None and flag is None:
        # A recheck snapshot should carry a baseline; fall back to the current
        # value rather than dropping the display entirely.
        return _format_snapshot_value(snapshot, baseline=False)
    if text_value is not None:
        value = str(text_value)
    elif number is not None:
        value = _format_number(number)
    elif flag is not None:
        value = "是" if flag else "否"
    else:
        return None
    if unit:
        return f"{value} {unit}"
    return value


def _format_number(value: object) -> str:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    text = format(number, "f").rstrip("0").rstrip(".")
    return text or "0"


def _evidence(
    item: VerificationItem,
    snapshot: dict[str, Any] | None,
) -> list[EvidenceView]:
    result: list[EvidenceView] = []
    status = _snapshot_status(snapshot)
    if snapshot is not None and status in {"confirmed", "recheck"}:
        result.append(
            EvidenceView(
                role="archive",
                claim_id=None,
                excerpt=None,
                label=_archive_label(snapshot),
            )
        )
    claims = item.claim_snapshot
    if not isinstance(claims, list):
        _internal("claim_snapshot_invalid", item_id=item.id)
    for entry in claims:
        if not isinstance(entry, dict):
            _internal("claim_snapshot_entry_invalid", item_id=item.id)
        try:
            result.append(
                EvidenceView(
                    role="communication_claim",
                    claim_id=uuid.UUID(str(entry["claim_id"])),
                    excerpt=entry.get("excerpt"),
                    label=_CLAIM_LABEL,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError("INTERNAL_ERROR", "系统繁忙") from exc
    return result


def _archive_label(snapshot: dict[str, Any]) -> str | None:
    labels: list[str] = []
    if snapshot.get("source_status") in {"partial_deleted", "unavailable"}:
        labels.append("来源不可查证")
    if snapshot.get("confirm_status") == "recheck":
        labels.append("待复核")
    if snapshot.get("has_open_difference") is True:
        labels.append("存在待处理差异")
    return "；".join(labels) if labels else None


def _text_match(
    item: VerificationItem,
    status: str | None,
) -> str | None:
    if not item.found or item.archive_link_status != "linked":
        return None
    if status in {"pending", "excluded"}:
        return "undetermined"
    if item.text_match in {"match", "mismatch", "undetermined"}:
        return item.text_match
    return None


def _display_hint(item: VerificationItem, status: str | None) -> str | None:
    if item.archive_link_status == "linked" and status in {"pending", "excluded"}:
        return "档案信息待确认，无法对照"
    if not item.found:
        return "未检索到相关条款"
    if item.archive_link_status == "unlinked":
        return "未关联档案信息"
    return None


def _validate_key(raw: str) -> str:
    key = (raw or "").strip()
    if not (_KEY_MIN <= len(key) <= _KEY_MAX):
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[
                {
                    "field": "Idempotency-Key",
                    "issue": "required" if not key else "invalid",
                }
            ],
        )
    return key


def _validate_material(
    db: Session,
    user: CurrentUser,
    property_row: Any,
    material: Any,
) -> None:
    if material.deleted_at is not None:
        raise AppError("OVERREACH", _MISSING)
    if material.plan_id != property_row.plan_id:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "material_id", "issue": "cross_plan"}],
        )
    if material.material_type not in _MATERIAL_TYPES:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "material_id", "issue": "not_contract"}],
        )
    if not _material_linked_to_property(db, user, property_row.id, material.id):
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "material_id", "issue": "not_linked"}],
        )


def _material_linked_to_property(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    material_id: uuid.UUID,
) -> bool:
    page = 1
    size = 200
    while True:
        rows, total = archive_service.list_property_materials(
            db, user, property_id, page=page, size=size
        )
        if any(row.id == material_id for row in rows):
            return True
        if page * size >= total:
            return False
        page += 1


def _property_items(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
) -> list[ItemDTO]:
    rows: list[ItemDTO] = []
    page = 1
    size = 500
    while True:
        batch, total = archive_items.list_items(
            db,
            user,
            property_id,
            confirm_status=None,
            category=None,
            page=page,
            size=size,
        )
        rows.extend(batch)
        if page * size >= total:
            return rows
        page += 1


def _build_items(
    task_id: uuid.UUID,
    archive_rows: list[ItemDTO],
    claims: list[AvailableClaimView],
    now: datetime,
) -> tuple[list[VerificationItem], list[dict[str, Any]]]:
    codes = set(VERIFICATION_ITEM_CODES)
    by_code: dict[str, list[ItemDTO]] = {}
    for item in archive_rows:
        if item.item_code in codes:
            by_code.setdefault(item.item_code, []).append(item)

    exact_claims: dict[str, list[dict[str, Any]]] = {}
    unlinked_claims: list[dict[str, Any]] = []
    for view in claims:
        if view.eligibility.participation != "communication_claim":
            # ``archive`` claims are represented by the archive Item; ``none``
            # is already filtered by M07.
            continue
        code = view.claim.target_item_code
        if code in codes:
            exact_claims.setdefault(code, []).append(_claim_snapshot(view))
        else:
            unlinked_claims.append(_unlinked_claim_snapshot(view))

    items: list[VerificationItem] = []
    for code in VERIFICATION_ITEM_CODES:
        candidates = by_code.get(code, [])
        selected = candidates[0] if len(candidates) == 1 else None
        linked = selected is not None
        items.append(
            VerificationItem(
                task_id=task_id,
                item_code=code,
                found=False,
                excerpt=None,
                locator=None,
                archive_item_id=selected.id if selected is not None else None,
                archive_link_status="linked" if linked else "unlinked",
                archive_value_snapshot=(
                    _build_archive_snapshot(selected, now) if selected is not None else None
                ),
                claim_snapshot=exact_claims.get(code, []),
                snapshot_version=SNAPSHOT_VERSION,
                text_match=None,
                disposition="pending",
                manual_excerpt=None,
                disposition_note=None,
                disposed_by=None,
                disposed_at=None,
            )
        )
    return items, unlinked_claims


def _build_archive_snapshot(item: ItemDTO, now: datetime) -> dict[str, Any]:
    return {
        "snapshot_version": SNAPSHOT_VERSION,
        "captured_at": now.isoformat(),
        "item_id": str(item.id),
        "item_code": item.item_code,
        "name": item.name,
        "category": item.category,
        "nature": item.nature,
        "value_type": item.value_type,
        "value_text": item.value_text,
        "value_number": item.value_number,
        "value_unit": item.value_unit,
        "value_bool": item.value_bool,
        "condition_label": item.condition_label,
        "group_id": str(item.group_id) if item.group_id is not None else None,
        "confirm_status": item.confirm_status,
        "has_open_difference": item.has_open_difference,
        "source_status": item.source_status,
        "baseline_value_text": item.baseline_value_text,
        "baseline_value_number": item.baseline_value_number,
        "baseline_value_bool": item.baseline_value_bool,
        "baseline_value_unit": item.baseline_value_unit,
        "version": item.version,
    }


def _claim_snapshot(view: AvailableClaimView) -> dict[str, Any]:
    claim = view.claim
    return {
        "claim_id": str(claim.id),
        "claim_type": claim.claim_type,
        "content": claim.content,
        "excerpt": claim.excerpt,
        "target_item_code": claim.target_item_code,
        "target_item_name": claim.target_item_name,
        "condition_label": claim.condition_label,
        "source_kind": claim.source_kind,
        "source_id": str(claim.source_id),
        "participation": view.eligibility.participation,
        "label": _CLAIM_LABEL,
    }


def _unlinked_claim_snapshot(view: AvailableClaimView) -> dict[str, Any]:
    snapshot = _claim_snapshot(view)
    snapshot["reason"] = _UNLINKED_REASON
    return snapshot


def _replayed_task(
    db: Session,
    enqueued: EnqueueResult,
    *,
    user: CurrentUser,
    property_id: uuid.UUID,
    material_id: uuid.UUID,
) -> CreatedTask:
    if enqueued.task_type != _TASK_TYPE or enqueued.target_type != _TARGET_TYPE:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "Idempotency-Key", "issue": "mismatch"}],
        )
    task = repo.task_by_id(db, enqueued.target_id)
    if (
        task is None
        or task.property_id != property_id
        or task.contract_material_id != material_id
        or task.created_by != user.id
    ):
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "Idempotency-Key", "issue": "mismatch"}],
        )
    return CreatedTask(task=task, job_id=enqueued.id, replayed=True)


def _internal(reason: str, **context: object) -> None:
    logger.error("verification invariant failed reason=%s context=%s", reason, context)
    raise AppError("INTERNAL_ERROR", "系统繁忙")
