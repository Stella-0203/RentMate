"""Information-item state machine. Callers own the transaction.

Agent output is never written as confirmed. A pending or recheck item becomes
confirmed only through confirm(). Exclude and restore do not rewrite history.
"""

import hashlib
import json
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, NamedTuple

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.archive.item_models import InformationHistory, InformationItem, SourceAssertion
from app.modules.archive.models import Material
from app.modules.agent.models import AgentJob
from app.modules.agent.schemas import MaterialCandidate
from app.modules.archive.item_repo import (
    add,
    assertion_by_dedupe,
    assertion_by_origin_claim,
    assertion_stats,
    assertions_for,
    available_material_assertions,
    count_other_available_sources,
    difference_links,
    differences_for,
    history_for,
    item_owner,
    items_for_material,
    list_non_excluded_items,
    lock_item,
    open_difference_ids,
    property_plan,
)
from app.modules.archive.item_repo import list_items as list_item_rows
from app.modules.archive.item_repo import snapshot_items as snapshot_item_rows
from app.modules.archive.item_schemas import (
    ArchiveClaimInput,
    ArchiveClaimResult,
    AssertionDTO,
    ComparisonInputState,
    ConfirmValue,
    DifferenceAssertionDTO,
    DifferenceDTO,
    HistoryDTO,
    EffectiveValueView,
    ItemCreate,
    ItemDTO,
    ItemDetail,
    RecheckContext,
    RecheckSource,
    ValueSnapshot,
)
from app.modules.archive.repo import get_material, list_active_links, lock_material_key, plan_owner, property_record
from app.modules.identity.schemas import CurrentUser
from app.shared.errors import AppError

_MISSING = "资源不存在"
_INVALID = "请求参数不正确"
_CONFLICT = "内容已被修改"
_ILLEGAL = "当前状态不允许该操作"
_CONFIRMABLE = frozenset({"pending"})
_EXCLUDABLE = frozenset({"pending", "confirmed"})
_FOUR = Decimal("0.0001")


def create_manual_item(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    payload: ItemCreate,
) -> ItemDTO:
    _owned_property(db, user, property_id)
    name = _required(payload.name, "name", 120)
    category = _required(payload.category, "category", 32)
    nature = _required(payload.nature, "nature", 32)
    item_code = _optional(payload.item_code, "item_code", 64)
    unit = _optional(payload.value_unit, "value_unit", 16)
    condition = _optional(payload.condition_label, "condition_label", 200)
    value_text, value_num = _create_values(payload)
    now = _now()
    item = InformationItem(
        property_id=property_id,
        item_code=item_code,
        name=name,
        category=category,
        nature=nature,
        unit=unit,
        condition_label=condition,
        value_text=value_text,
        value_num=value_num,
        confirm_status="pending",
        version=1,
        created_at=now,
        updated_at=now,
    )
    add(db, item)
    assertion = SourceAssertion(
        item_id=item.id,
        source_type="manual",
        excerpt=_excerpt(value_text, value_num),
        content_text=value_text,
        content_num=value_num,
        unit=unit,
        condition_label=condition,
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        created_at=now,
    )
    add(db, assertion)
    _history(
        db,
        item,
        event_type="created",
        user_id=user.id,
        before=None,
        after=_snapshot(item, assertion.excerpt),
        before_status=None,
        after_status="pending",
        assertion_id=assertion.id,
        now=now,
    )
    return _one(db, item)


def confirm_item(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
    version: int,
    value: ConfirmValue | None,
) -> ItemDTO:
    item = _locked(db, user, item_id, version)
    _reject_ambiguous_value(value)
    previous = item.confirm_status
    if previous == "confirmed" and not _value_changes(item, value):
        return _one(db, item)
    if previous not in _CONFIRMABLE:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    assertion = _baseline_assertion(db, item)
    before = _snapshot(item, assertion.excerpt if assertion is not None else None)
    changed = _apply_value(item, value)
    if assertion is None:
        assertion = _manual_assertion(db, user, item, before)
    now = _now()
    item.baseline_value_text = item.value_text
    item.baseline_value_num = item.value_num
    item.baseline_value_bool = item.value_bool
    item.baseline_assertion_id = assertion.id
    item.confirm_status = "confirmed"
    item.confirmed_at = now
    item.version += 1
    item.updated_at = now
    _history(
        db,
        item,
        event_type="modified" if changed else "confirmed",
        user_id=user.id,
        before=before,
        after=_snapshot(item, assertion.excerpt),
        before_status=previous,
        after_status="confirmed",
        assertion_id=assertion.id,
        now=now,
    )
    return _one(db, item)


def archive_claim(
    db: Session,
    user: CurrentUser,
    payload: ArchiveClaimInput,
) -> ArchiveClaimResult:
    """M04 internal write path for one archived Claim.

    The whole write is one savepoint. A concurrent writer that wins the
    ``origin_claim_id`` unique index is reconciled by reading its assertion and
    returning the existing result. The caller still owns the outer transaction.
    """

    try:
        with db.begin_nested():
            return _archive_claim_once(db, user, payload)
    except IntegrityError:
        existing = assertion_by_origin_claim(db, payload.claim_id)
        if existing is not None:
            return _existing_archive_result(db, payload, existing)
        raise


def _archive_claim_once(
    db: Session,
    user: CurrentUser,
    payload: ArchiveClaimInput,
) -> ArchiveClaimResult:
    """Single archive attempt; runs inside the archiveClaim savepoint."""

    _validate_archive_target(payload)
    _validate_archive_source(payload)
    _owned_property(db, user, payload.property_id)
    if payload.asserted_by is not None and payload.asserted_by != user.id:
        raise AppError("OVERREACH", _MISSING)

    existing = assertion_by_origin_claim(db, payload.claim_id)
    if existing is not None:
        return _existing_archive_result(db, payload, existing)

    if payload.new_item is not None:
        return _archive_new_item(db, user, payload)

    item = lock_item(db, payload.target_item_id)
    if item is None or item.property_id != payload.property_id:
        raise AppError("OVERREACH", _MISSING)
    if payload.expected_item_version is None:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "expected_item_version", "issue": "required"}],
        )
    if payload.expected_item_version != item.version:
        raise AppError(
            "VERSION_CONFLICT",
            _CONFLICT,
            details={
                "expected_version": payload.expected_item_version,
                "actual_version": item.version,
            },
        )
    if item.confirm_status in {"recheck", "excluded"}:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    if open_difference_ids(db, [item.id]):
        raise AppError("STATE_ILLEGAL", _ILLEGAL)

    value = _archive_value(payload.final_value, item)
    if value[3] is None:
        value = value[0], value[1], value[2], item.unit
    now = _now()
    if item.confirm_status == "pending":
        if payload.confirm_replace:
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "confirm_replace", "issue": "invalid"}],
            )
        assertion = _insert_claim_assertion(db, user, payload, item, value, now)
        previous_assertion = _baseline_assertion(db, item)
        before = _snapshot(
            item,
            previous_assertion.excerpt if previous_assertion is not None else None,
        )
        _activate_archive_item(item, assertion, value, "pending", "confirmed", now)
        _history(
            db,
            item,
            event_type="confirmed",
            user_id=user.id,
            before=before,
            after=_snapshot(item, assertion.excerpt),
            before_status="pending",
            after_status="confirmed",
            assertion_id=assertion.id,
            now=now,
        )
        return ArchiveClaimResult(
            item=_one(db, item),
            assertion_id=assertion.id,
            created_item=False,
            baseline_changed=True,
        )

    if item.confirm_status != "confirmed":
        raise AppError("STATE_ILLEGAL", _ILLEGAL)

    desired_unit = value[3] if value[3] is not None else item.unit
    same = _archive_values_equal(item, value, desired_unit)
    if payload.confirm_replace and same:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "confirm_replace", "issue": "invalid"}],
        )
    if same:
        assertion = _insert_claim_assertion(db, user, payload, item, value, now)
        previous_assertion = _baseline_assertion(db, item)
        _history(
            db,
            item,
            event_type="source_revised",
            user_id=user.id,
            before=_snapshot(
                item,
                previous_assertion.excerpt if previous_assertion is not None else None,
            ),
            after=_snapshot(item, assertion.excerpt),
            before_status="confirmed",
            after_status="confirmed",
            assertion_id=assertion.id,
            now=now,
        )
        return ArchiveClaimResult(
            item=_one(db, item),
            assertion_id=assertion.id,
            created_item=False,
            baseline_changed=False,
        )

    if not payload.confirm_replace:
        raise AppError(
            "STATE_ILLEGAL",
            _ILLEGAL,
            details={
                "reason": "confirm_replace_required",
                "item_id": str(item.id),
                "item_version": item.version,
                "current_value": _item_value(item),
                "proposed_value": _value_snapshot(value),
            },
        )

    previous = _baseline_assertion(db, item)
    if previous is None:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    before = _snapshot(item, previous.excerpt)
    assertion = _insert_claim_assertion(db, user, payload, item, value, now)
    _supersede(previous, assertion)
    _activate_archive_item(item, assertion, value, "confirmed", "confirmed", now)
    _history(
        db,
        item,
        event_type="modified",
        user_id=user.id,
        before=before,
        after=_snapshot(item, assertion.excerpt),
        before_status="confirmed",
        after_status="confirmed",
        assertion_id=assertion.id,
        now=now,
    )
    return ArchiveClaimResult(
        item=_one(db, item),
        assertion_id=assertion.id,
        created_item=False,
        baseline_changed=True,
    )


# Prepared M07 contract name; Python service code keeps the snake_case name.
archiveClaim = archive_claim


def exclude_item(db: Session, user: CurrentUser, item_id: uuid.UUID, version: int) -> ItemDTO:
    item = _locked(db, user, item_id, version)
    if item.confirm_status == "excluded":
        return _one(db, item)
    if item.confirm_status not in _EXCLUDABLE:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    assertion = _baseline_assertion(db, item)
    excerpt = assertion.excerpt if assertion is not None else None
    previous = item.confirm_status
    now = _now()
    before = _snapshot(item, excerpt)
    item.status_before_exclusion = previous
    item.confirm_status = "excluded"
    item.excluded_at = now
    item.version += 1
    item.updated_at = now
    _history(
        db,
        item,
        event_type="excluded",
        user_id=user.id,
        before=before,
        after=_snapshot(item, excerpt),
        before_status=previous,
        after_status="excluded",
        assertion_id=assertion.id if assertion is not None else None,
        now=now,
    )
    db.flush()
    return _one(db, item)


def restore_item(db: Session, user: CurrentUser, item_id: uuid.UUID, version: int) -> ItemDTO:
    item = _locked(db, user, item_id, version)
    if item.confirm_status != "excluded":
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    assertion = _baseline_assertion(db, item)
    excerpt = assertion.excerpt if assertion is not None else None
    previous = item.status_before_exclusion
    if previous not in _EXCLUDABLE:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    now = _now()
    before = _snapshot(item, excerpt)
    item.confirm_status = previous
    item.status_before_exclusion = None
    item.excluded_at = None
    item.version += 1
    item.updated_at = now
    _history(
        db,
        item,
        event_type="restored",
        user_id=user.id,
        before=before,
        after=_snapshot(item, excerpt),
        before_status="excluded",
        after_status=previous,
        assertion_id=assertion.id if assertion is not None else None,
        now=now,
    )
    db.flush()
    return _one(db, item)


def get_item(db: Session, user: CurrentUser, item_id: uuid.UUID) -> ItemDetail:
    item = _visible(db, user, item_id)
    detail = ItemDetail(
        **_dto(db, item).model_dump(),
        assertions=[_assertion_dto(row, item.baseline_assertion_id) for row in assertions_for(db, item.id)],
        recheck_context=_recheck_context(db, item),
    )
    return detail


def list_items(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    *,
    confirm_status: str | None,
    category: str | None,
    page: int,
    size: int,
) -> tuple[list[ItemDTO], int]:
    _owned_property(db, user, property_id)
    rows, total = list_item_rows(
        db,
        property_id,
        confirm_status=confirm_status,
        category=category,
        offset=(page - 1) * size,
        limit=size,
    )
    return _many(db, rows), total


def property_snapshot_items(db: Session, property_id: uuid.UUID) -> list[ItemDTO]:
    """All items for a verification snapshot in one consistent SQL statement.

    The caller has already validated property ownership. This is the M04
    read-only boundary used by M08 create/recheck; it deliberately has no
    pagination so a concurrent insert cannot shift an offset page.
    """

    return [
        _dto(db, item, (total, available), has_open)
        for item, total, available, has_open in snapshot_item_rows(db, property_id)
    ]


def material_candidate_items(db: Session, material_id: uuid.UUID) -> list[ItemDTO]:
    """MAT-08 rows: every information item this material produced, whatever its confirm status.

    Read-only. The caller has already checked the material's owner. There is no
    round filter: the material path has no claim rounds (D-93), and a material
    assertion that is no longer available (its material was deleted) drops out.
    """

    return _many(db, items_for_material(db, material_id))


def effective_values(
    db: Session,
    user: CurrentUser,
    property_ids: Sequence[uuid.UUID],
) -> list[EffectiveValueView]:
    """ItemQuery.effectiveValues. Read-only view for comparison and verification.

    Every non-excluded item is returned. ``effective`` is reserved for a
    confirmed item that has no open difference. Callers own the transaction.
    """

    ordered: list[uuid.UUID] = []
    for property_id in property_ids:
        if property_id in ordered:
            continue
        _owned_property(db, user, property_id)
        ordered.append(property_id)
    rows: list[InformationItem] = []
    for property_id in ordered:
        rows.extend(list_non_excluded_items(db, property_id))
    if not rows:
        return []
    ids = [row.id for row in rows]
    stats = assertion_stats(db, ids)
    opened = open_difference_ids(db, ids)
    views: list[EffectiveValueView] = []
    for item in rows:
        total, available = stats.get(item.id, (0, 0))
        has_open = item.id in opened
        dto = _dto(db, item, (total, available), has_open)
        views.append(
            EffectiveValueView(
                **{name: getattr(dto, name) for name in ItemDTO.model_fields},
                has_available_source=available > 0,
                has_baseline=item.baseline_assertion_id is not None,
                effective=item.confirm_status == "confirmed" and not has_open,
            )
        )
    return views


def comparison_input_state(
    db: Session,
    user: CurrentUser,
    property_ids: Sequence[uuid.UUID],
) -> list[ComparisonInputState]:
    """Return the non-excluded item count and max ``updated_at`` per property.

    This is the read-only M04 boundary used by comparison stale detection. It
    never writes, commits, or returns item content. Excluded items are ignored;
    a property with no non-excluded item reports count=0 and max=None.
    """

    ordered = list(dict.fromkeys(property_ids))
    if not ordered:
        return []
    from app.modules.planning.models import RentalPlan
    from app.modules.property.models import Property

    owned = set(
        db.scalars(
            select(Property.id)
            .join(RentalPlan, RentalPlan.id == Property.plan_id)
            .where(Property.id.in_(ordered), RentalPlan.user_id == user.id)
        )
    )
    if owned != set(ordered):
        raise AppError("OVERREACH", _MISSING)

    rows = db.execute(
        select(
            InformationItem.property_id,
            func.count(),
            func.max(InformationItem.updated_at),
        )
        .where(
            InformationItem.property_id.in_(ordered),
            InformationItem.confirm_status != "excluded",
        )
        .group_by(InformationItem.property_id)
    ).all()
    by_property = {
        property_id: (int(count), max_updated_at)
        for property_id, count, max_updated_at in rows
    }
    return [
        ComparisonInputState(
            property_id=property_id,
            item_count=by_property.get(property_id, (0, None))[0],
            max_updated_at=by_property.get(property_id, (0, None))[1],
        )
        for property_id in ordered
    ]


def list_history(db: Session, user: CurrentUser, item_id: uuid.UUID) -> list[HistoryDTO]:
    _visible(db, user, item_id)
    return [_history_dto(row) for row in history_for(db, item_id)]


def list_differences(db: Session, user: CurrentUser, item_id: uuid.UUID) -> list[DifferenceDTO]:
    item = _visible(db, user, item_id)
    records = differences_for(db, item.id)
    if item.confirm_status == "excluded":
        records = [row for row in records if row.status != "open"]
    return [_difference_dto(db, item, row) for row in records]


def add_material_assertion(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
    material_id: uuid.UUID,
    excerpt: str,
    *,
    content_text: str | None = None,
    content_num: Decimal | None = None,
) -> SourceAssertion:
    """Record one material statement. This does not confirm the item.

    P-4: a new assertion that changes the item's aggregate ``source_status``
    (for example unavailable -> available) bumps ``updated_at`` so comparison
    stale checks see the source-validity change. Adding same-value evidence
    while the source status stays the same does not bump it.
    """

    item = _visible(db, user, item_id)
    material = get_material(db, material_id)
    plan_id = property_plan(db, item.property_id)
    if material is None or material.deleted_at is not None or material.plan_id != plan_id:
        raise AppError("OVERREACH", _MISSING)
    text_value = excerpt.strip()
    if not text_value:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "excerpt", "issue": "required"}])
    if content_text is not None and content_num is not None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "content_text", "issue": "invalid"}])
    before_total, before_available = assertion_stats(db, [item.id]).get(item.id, (0, 0))
    before_status = _source_status(before_total, before_available)
    now = _now()
    row = SourceAssertion(
        item_id=item.id,
        source_type="material",
        material_id=material.id,
        excerpt=text_value,
        content_text=content_text,
        content_num=_quantize(content_num) if content_num is not None else None,
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        created_at=now,
    )
    add(db, row)
    db.flush()
    after_total, after_available = assertion_stats(db, [item.id]).get(item.id, (0, 0))
    if _source_status(after_total, after_available) != before_status:
        item.updated_at = now
    return row


class MaterialPersistResult(NamedTuple):
    """How many material candidates were inserted, and how many dedupe keys already existed."""

    created: int
    skipped: int


def persist_material_candidates(
    db: Session,
    user: CurrentUser,
    job_id: uuid.UUID,
    material_id: uuid.UUID,
    property_id: uuid.UUID,
    candidates: Sequence[MaterialCandidate],
) -> MaterialPersistResult:
    """Write pending items and material assertions for one extraction job.

    The caller owns the transaction. This function flushes and does not commit.
    A repeated evidence key skips that candidate and does not leave an item behind.
    """

    material = _owned_extract_material(db, user, material_id, property_id)
    _owned_extract_job(db, user, job_id, material.id)
    created = 0
    skipped = 0
    now = _now()
    for candidate in candidates:
        prepared = _prepare_candidate(candidate)
        key = _material_dedupe_key(property_id, material.id, prepared)
        if assertion_by_dedupe(db, key) is not None:
            skipped += 1
            continue
        nested = db.begin_nested()
        try:
            _insert_material_candidate(db, user, property_id, material.id, job_id, prepared, key, now)
            nested.commit()
        except IntegrityError:
            nested.rollback()
            if assertion_by_dedupe(db, key) is None:
                raise
            skipped += 1
            continue
        created += 1
    _mark_successful_extract_if_latest(db, material, job_id)
    return MaterialPersistResult(created, skipped)


def mark_extraction_failed(db: Session, material_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Mark one parsed material as extraction_failed. The caller owns the transaction.

    The material row is locked before the decision so this write serializes with
    tombstone deletion and a concurrent success callback. A deleted material is
    an idempotent no-op; a newer successful extract job is never overwritten by
    an older terminal failure.
    """

    locked = lock_material_key(db, material_id)
    if locked is None:
        raise AppError("OVERREACH", _MISSING)
    if locked["deleted_at"] is not None:
        return
    material = db.scalar(
        select(Material)
        .where(Material.id == material_id)
        .execution_options(populate_existing=True)
    )
    job = db.get(AgentJob, job_id)
    if (
        material is None
        or job is None
        or job.task_type != "extract_material"
        or job.target_type != "material"
        or job.target_id != material.id
        or plan_owner(db, material.plan_id) != job.user_id
    ):
        raise AppError("OVERREACH", _MISSING)
    latest_success = _latest_successful_extract_job(db, material.id)
    if latest_success is not None and _job_key(latest_success) > _job_key(job):
        return
    if material.parse_status == "extraction_failed":
        return
    if material.parse_status != "parsed":
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    material.parse_status = "extraction_failed"
    material.updated_at = _now()
    db.flush()


def _mark_successful_extract_if_latest(
    db: Session,
    material: Material,
    job_id: uuid.UUID,
) -> None:
    """Restore parsed status only for the latest successful extract job.

    A successful extract keeps the material in ``parsed``; this matters after a
    previous failed attempt (or a tombstone race) left it extraction_failed. An
    older success callback must not overwrite a newer job's material state.
    """

    latest = _latest_extract_job(db, material.id)
    if latest is None or latest.id != job_id:
        return
    if material.deleted_at is not None:
        return
    if material.parse_status == "extraction_failed":
        material.parse_status = "parsed"
        material.updated_at = _now()
        db.flush()


def _latest_extract_job(db: Session, material_id: uuid.UUID) -> AgentJob | None:
    return db.scalar(
        select(AgentJob)
        .where(
            AgentJob.task_type == "extract_material",
            AgentJob.target_type == "material",
            AgentJob.target_id == material_id,
        )
        .order_by(AgentJob.created_at.desc(), AgentJob.id.desc())
        .limit(1)
    )


def _latest_successful_extract_job(db: Session, material_id: uuid.UUID) -> AgentJob | None:
    return db.scalar(
        select(AgentJob)
        .where(
            AgentJob.task_type == "extract_material",
            AgentJob.target_type == "material",
            AgentJob.target_id == material_id,
            AgentJob.status == "succeeded",
        )
        .order_by(AgentJob.created_at.desc(), AgentJob.id.desc())
        .limit(1)
    )


def _job_key(job: AgentJob) -> tuple[object, object]:
    return (job.created_at, job.id)


class MaterialDeletionImpact(NamedTuple):
    will_clear: int
    will_keep: int
    will_clear_assertions: int


def assess_material_deletion(db: Session, material_id: uuid.UUID) -> MaterialDeletionImpact:
    """Count what deleting this material would change. Does not write."""

    assertions = available_material_assertions(db, material_id)
    will_clear = 0
    will_keep = 0
    seen: set[uuid.UUID] = set()
    for row in assertions:
        if row.item_id in seen:
            continue
        seen.add(row.item_id)
        item = db.get(InformationItem, row.item_id)
        if item is not None and _pending_candidate_is_exclusive(db, item, material_id):
            will_clear += 1
        else:
            will_keep += 1
    return MaterialDeletionImpact(will_clear, will_keep, len(assertions))


def apply_material_deletion(db: Session, material_id: uuid.UUID, actor_user_id: uuid.UUID) -> None:
    """Retire this material's assertions and clear exclusive pending candidates.

    The caller owns the transaction. Items are locked and the decision is read
    again here, so a preview from an earlier request is not reused.
    """

    locked: set[uuid.UUID] = set()
    while True:
        found = sorted({row.item_id for row in available_material_assertions(db, material_id)})
        fresh = [item_id for item_id in found if item_id not in locked]
        if not fresh:
            break
        for item_id in fresh:
            lock_item(db, item_id)
            locked.add(item_id)
    retire_material_sources(db, material_id, actor_user_id)
    now = _now()
    for item_id in sorted(locked):
        item = db.get(InformationItem, item_id)
        if item is None:
            continue
        # P-4: a retired source changes source_status for every affected item,
        # not only the exclusive pending candidates whose value is cleared.
        item.updated_at = now
        if not _pending_candidate_is_exclusive(db, item, material_id):
            continue
        before = _snapshot(item, None)
        item.value_text = None
        item.value_num = None
        item.value_bool = None
        item.unit = None
        item.version += 1
        _history(
            db,
            item,
            event_type="source_deleted",
            user_id=actor_user_id,
            before=before,
            after=_snapshot(item, None),
            before_status="pending",
            after_status="pending",
            assertion_id=None,
            now=now,
        )


def retire_material_sources(db: Session, material_id: uuid.UUID, actor_user_id: uuid.UUID) -> None:
    """Mark material assertions deleted and clear excerpts. Item values stay.

    P-4: every affected item gets a comparison-visible ``updated_at`` change,
    even when its stored value is not cleared.
    """

    now = _now()
    affected: set[uuid.UUID] = set()
    for row in available_material_assertions(db, material_id):
        affected.add(row.item_id)
        before = {
            "excerpt": row.excerpt,
            "value_text": row.content_text,
            "value_number": _json_number(row.content_num),
            "value_bool": row.content_bool,
            "value_unit": row.unit,
        }
        row.source_status = "deleted"
        row.excerpt = None
        add(
            db,
            InformationHistory(
                item_id=row.item_id,
                event_type="source_deleted",
                actor_user_id=actor_user_id,
                actor_type="user",
                before_value=before,
                after_value={**before, "excerpt": None},
                related_assertion_id=row.id,
                created_at=now,
            ),
        )
    for item_id in sorted(affected):
        item = db.get(InformationItem, item_id)
        if item is not None:
            item.updated_at = now


def _validate_archive_target(payload: ArchiveClaimInput) -> None:
    if (payload.target_item_id is None) == (payload.new_item is None):
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "item_id", "issue": "invalid"}],
        )
    if payload.new_item is None:
        if payload.expected_item_version is None:
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "expected_item_version", "issue": "required"}],
            )
    else:
        if payload.confirm_replace:
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "confirm_replace", "issue": "invalid"}],
            )


def _validate_archive_source(payload: ArchiveClaimInput) -> None:
    if payload.source_type == "communication":
        if payload.communication_version_id is None or payload.viewing_observation_id is not None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        return
    if payload.source_type == "viewing_observation":
        if payload.viewing_observation_id is None or payload.communication_version_id is not None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        return
    raise AppError("VALIDATION_FAILED", _INVALID)


def _archive_value(
    value: object,
    item: InformationItem | None = None,
    value_type: str | None = None,
) -> tuple[str | None, Decimal | None, bool | None, str | None]:
    text_value = getattr(value, "value_text", None)
    number = getattr(value, "value_number", None)
    flag = getattr(value, "value_bool", None)
    unit = _optional(getattr(value, "value_unit", None), "value_unit", 16)
    filled = sum(value is not None for value in (text_value, number, flag))
    if filled != 1:
        raise AppError("VALIDATION_FAILED", _INVALID)

    if value_type is None and item is not None:
        existing_type = _value_type(item.value_text, item.value_num, item.value_bool)
        has_existing = any(
            value is not None
            for value in (item.value_text, item.value_num, item.value_bool)
        )
        if has_existing:
            value_type = existing_type
    if value_type is None:
        if number is not None:
            value_type = "number"
        elif flag is not None:
            value_type = "boolean"
        else:
            value_type = "text"

    if value_type in {"text", "enum"}:
        if text_value is None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        return text_value, None, None, unit
    if value_type == "number":
        if number is None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        return None, _quantize(Decimal(str(number))), None, unit
    if value_type == "boolean":
        if flag is None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        return None, None, flag, unit
    raise AppError("VALIDATION_FAILED", _INVALID)


def _archive_values_equal(
    item: InformationItem,
    value: tuple[str | None, Decimal | None, bool | None, str | None],
    unit: str | None,
) -> bool:
    text_value, number, flag, _ = value
    return (
        item.value_text == text_value
        and _same_number(item.value_num, number)
        and item.value_bool is flag
        and item.unit == unit
    )


def _insert_claim_assertion(
    db: Session,
    user: CurrentUser,
    payload: ArchiveClaimInput,
    item: InformationItem,
    value: tuple[str | None, Decimal | None, bool | None, str | None],
    now: datetime,
) -> SourceAssertion:
    text_value, number, flag, unit = value
    condition = _optional(payload.condition_label, "condition_label", 200)
    if condition is None:
        condition = item.condition_label
    row = SourceAssertion(
        item_id=item.id,
        source_type=payload.source_type,
        communication_version_id=payload.communication_version_id,
        viewing_observation_id=payload.viewing_observation_id,
        excerpt=payload.excerpt.strip(),
        locator=payload.locator,
        content_text=text_value,
        content_num=number,
        content_bool=flag,
        unit=unit,
        condition_label=condition,
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        origin_claim_id=payload.claim_id,
        dedupe_key=None,
        created_at=now,
    )
    add(db, row)
    return row


def _activate_archive_item(
    item: InformationItem,
    assertion: SourceAssertion,
    value: tuple[str | None, Decimal | None, bool | None, str | None],
    before_status: str,
    after_status: str,
    now: datetime,
) -> None:
    text_value, number, flag, unit = value
    item.value_text = text_value
    item.value_num = number
    item.value_bool = flag
    item.unit = unit
    item.baseline_value_text = text_value
    item.baseline_value_num = number
    item.baseline_value_bool = flag
    item.baseline_assertion_id = assertion.id
    item.confirm_status = after_status
    item.confirmed_at = now
    item.version += 1
    item.updated_at = now


def _supersede(previous: SourceAssertion, adopted: SourceAssertion) -> None:
    if previous.id == adopted.id:
        return
    if previous.superseded_by is not None and previous.superseded_by != adopted.id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    previous.superseded_by = adopted.id


def _archive_new_item(
    db: Session,
    user: CurrentUser,
    payload: ArchiveClaimInput,
) -> ArchiveClaimResult:
    new_item = payload.new_item
    assert new_item is not None
    name = _required(new_item.name, "name", 120)
    category = _required(new_item.category, "category", 32)
    nature = _required(new_item.nature, "nature", 32)
    item_code = _optional(new_item.item_code, "item_code", 64)
    condition = _optional(new_item.condition_label, "condition_label", 200)
    input_condition = _optional(payload.condition_label, "condition_label", 200)
    if condition is not None and input_condition is not None and condition != input_condition:
        raise AppError("VALIDATION_FAILED", _INVALID)
    if condition is None:
        condition = input_condition
    if new_item.group_id is not None and condition is None:
        raise AppError("VALIDATION_FAILED", _INVALID)
    value = _archive_value(payload.final_value, value_type=new_item.value_type)
    value_unit = value[3]
    metadata_unit = _optional(new_item.unit, "unit", 16)
    if value_unit is not None and metadata_unit is not None and value_unit != metadata_unit:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "unit", "issue": "invalid"}],
        )
    unit = value_unit if value_unit is not None else metadata_unit
    value = value[0], value[1], value[2], unit
    now = _now()
    item = InformationItem(
        property_id=payload.property_id,
        item_code=item_code,
        name=name,
        category=category,
        nature=nature,
        unit=unit,
        condition_label=condition,
        group_id=new_item.group_id,
        value_text=value[0],
        value_num=value[1],
        value_bool=value[2],
        confirm_status="pending",
        version=1,
        created_at=now,
        updated_at=now,
    )
    add(db, item)
    assertion = _insert_claim_assertion(db, user, payload, item, value, now)
    _history(
        db,
        item,
        event_type="created",
        user_id=user.id,
        before=None,
        after=_snapshot(item, assertion.excerpt),
        before_status=None,
        after_status="pending",
        assertion_id=assertion.id,
        now=now,
    )
    before = _snapshot(item, assertion.excerpt)
    _activate_archive_item(item, assertion, value, "pending", "confirmed", now)
    _history(
        db,
        item,
        event_type="confirmed",
        user_id=user.id,
        before=before,
        after=_snapshot(item, assertion.excerpt),
        before_status="pending",
        after_status="confirmed",
        assertion_id=assertion.id,
        now=now,
    )
    return ArchiveClaimResult(
        item=_one(db, item),
        assertion_id=assertion.id,
        created_item=True,
        baseline_changed=True,
    )


def _existing_archive_result(
    db: Session,
    payload: ArchiveClaimInput,
    assertion: SourceAssertion,
) -> ArchiveClaimResult:
    item = db.get(InformationItem, assertion.item_id)
    if item is None or item.property_id != payload.property_id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    if payload.target_item_id is not None and item.id != payload.target_item_id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    # Idempotency must not depend on the item's current value or unit: either
    # can have moved on after this assertion was archived.
    value = _archive_value(payload.final_value)
    if value[3] is None:
        value = value[0], value[1], value[2], assertion.unit
    if (
        assertion.source_type != payload.source_type
        or assertion.communication_version_id != payload.communication_version_id
        or assertion.viewing_observation_id != payload.viewing_observation_id
        or assertion.excerpt != payload.excerpt.strip()
        or assertion.content_text != value[0]
        or not _same_number(assertion.content_num, value[1])
        or assertion.content_bool is not value[2]
        or assertion.unit != value[3]
    ):
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    if payload.new_item is not None:
        new_item = payload.new_item
        if (
            item.name != new_item.name.strip()
            or item.category != new_item.category.strip()
            or item.nature != new_item.nature.strip()
            or item.item_code != _optional(new_item.item_code, "item_code", 64)
        ):
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
    return ArchiveClaimResult(
        item=_one(db, item),
        assertion_id=assertion.id,
        created_item=False,
        baseline_changed=False,
    )


def _item_value(item: InformationItem) -> dict[str, Any]:
    return {
        "value_text": item.value_text,
        "value_number": _json_number(item.value_num),
        "value_bool": item.value_bool,
        "value_unit": item.unit,
    }


def _value_snapshot(value: tuple[str | None, Decimal | None, bool | None, str | None]) -> dict[str, Any]:
    return {
        "value_text": value[0],
        "value_number": _json_number(value[1]),
        "value_bool": value[2],
        "value_unit": value[3],
    }


def _locked(db: Session, user: CurrentUser, item_id: uuid.UUID, version: int) -> InformationItem:
    if item_owner(db, item_id) != user.id:
        raise AppError("OVERREACH", _MISSING)
    item = lock_item(db, item_id)
    if item is None:
        raise AppError("OVERREACH", _MISSING)
    if item.version != version:
        raise AppError("VERSION_CONFLICT", _CONFLICT)
    return item


def _visible(db: Session, user: CurrentUser, item_id: uuid.UUID) -> InformationItem:
    if item_owner(db, item_id) != user.id:
        raise AppError("OVERREACH", _MISSING)
    item = db.get(InformationItem, item_id)
    if item is None:
        raise AppError("OVERREACH", _MISSING)
    return item


class _PreparedCandidate(NamedTuple):
    item_code: str
    name: str
    category: str
    nature: str
    unit: str | None
    condition_label: str | None
    excerpt: str
    content_text: str | None
    content_num: Decimal | None
    locator: dict[str, Any]
    normalized: str


def _owned_extract_material(
    db: Session,
    user: CurrentUser,
    material_id: uuid.UUID,
    property_id: uuid.UUID,
):
    locked = lock_material_key(db, material_id)
    if locked is None or locked["deleted_at"] is not None or plan_owner(db, locked["plan_id"]) != user.id:
        raise AppError("OVERREACH", _MISSING)
    material = db.scalar(
        select(Material)
        .where(Material.id == material_id)
        .execution_options(populate_existing=True)
    )
    if material is None:
        raise AppError("OVERREACH", _MISSING)
    _owned_property(db, user, property_id)
    if property_plan(db, property_id) != locked["plan_id"]:
        raise AppError("OVERREACH", _MISSING)
    linked = any(
        link.target_type == "property" and link.target_id == property_id
        for link in list_active_links(db, material.id)
    )
    if not linked:
        raise AppError("OVERREACH", _MISSING)
    return material


def _owned_extract_job(db: Session, user: CurrentUser, job_id: uuid.UUID, material_id: uuid.UUID) -> None:
    job = db.get(AgentJob, job_id)
    if (
        job is None
        or job.user_id != user.id
        or job.task_type != "extract_material"
        or job.target_type != "material"
        or job.target_id != material_id
    ):
        raise AppError("OVERREACH", _MISSING)


def _prepare_candidate(candidate: MaterialCandidate) -> _PreparedCandidate:
    item_code = _required(candidate.target_item_code, "target_item_code", 64)
    name = _required(candidate.name, "name", 120)
    category = _required(candidate.category, "category", 32)
    nature = _required(candidate.nature, "nature", 32)
    excerpt = _required(candidate.excerpt, "excerpt", 20000)
    unit = _optional(candidate.value.unit, "value_unit", 16)
    condition = _optional(candidate.condition_label, "condition_label", 200)
    number = _candidate_number(candidate.value.number)
    text_value = candidate.value.text.strip() if candidate.value.text else None
    if text_value is not None and len(text_value) > 20000:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_text", "issue": "invalid"}])
    if number is None and text_value is None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value", "issue": "invalid"}])
    content_num = number
    content_text = None if number is not None else text_value
    locator = candidate.locator.model_dump(mode="json")
    normalized = _normalized_content(content_text, content_num, unit)
    return _PreparedCandidate(
        item_code,
        name,
        category,
        nature,
        unit,
        condition,
        excerpt,
        content_text,
        content_num,
        locator,
        normalized,
    )


def _candidate_number(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return _quantize(Decimal(str(value)))


def _normalized_content(text_value: str | None, number: Decimal | None, unit: str | None) -> str:
    if number is not None:
        body = format(number, "f")
    else:
        body = text_value or ""
    return f"{body}\n{unit or ''}"


def _material_dedupe_key(property_id: uuid.UUID, material_id: uuid.UUID, prepared: _PreparedCandidate) -> str:
    """Phase-4 evidence key. The job id is not part of the hash."""

    locator = json.dumps(prepared.locator, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    raw = "\n".join(
        [
            str(property_id),
            prepared.item_code,
            "material",
            str(material_id),
            prepared.normalized,
            locator,
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _insert_material_candidate(
    db: Session,
    user: CurrentUser,
    property_id: uuid.UUID,
    material_id: uuid.UUID,
    job_id: uuid.UUID,
    prepared: _PreparedCandidate,
    dedupe_key: str,
    now: datetime,
) -> None:
    item = InformationItem(
        property_id=property_id,
        item_code=prepared.item_code,
        name=prepared.name,
        category=prepared.category,
        nature=prepared.nature,
        unit=prepared.unit,
        condition_label=prepared.condition_label,
        value_text=prepared.content_text,
        value_num=prepared.content_num,
        confirm_status="pending",
        version=1,
        created_at=now,
        updated_at=now,
    )
    add(db, item)
    assertion = SourceAssertion(
        item_id=item.id,
        source_type="material",
        material_id=material_id,
        excerpt=prepared.excerpt,
        locator=prepared.locator,
        content_text=prepared.content_text,
        content_num=prepared.content_num,
        unit=prepared.unit,
        condition_label=prepared.condition_label,
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        agent_job_id=job_id,
        dedupe_key=dedupe_key,
        created_at=now,
    )
    add(db, assertion)
    _history(
        db,
        item,
        event_type="created",
        user_id=user.id,
        before=None,
        after=_snapshot(item, assertion.excerpt),
        before_status=None,
        after_status="pending",
        assertion_id=assertion.id,
        now=now,
    )


def _owned_property(db: Session, user: CurrentUser, property_id: uuid.UUID) -> None:
    found = property_record(db, property_id)
    if found is None or found[2] != user.id:
        raise AppError("OVERREACH", _MISSING)


def _create_values(payload: ItemCreate) -> tuple[str | None, Decimal | None]:
    if payload.value_type == "boolean":
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_type", "issue": "invalid"}])
    if payload.value_type not in {"text", "number", "enum"}:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_type", "issue": "invalid"}])
    if payload.value_text is not None and payload.value_number is not None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_text", "issue": "invalid"}])
    if payload.value_type == "number" and payload.value_text is not None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_text", "issue": "invalid"}])
    if payload.value_type in {"text", "enum"} and payload.value_number is not None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_number", "issue": "invalid"}])
    text_value = payload.value_text
    if text_value is not None and len(text_value) > 20000:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_text", "issue": "invalid"}])
    number = _quantize(payload.value_number) if payload.value_number is not None else None
    return text_value, number


def _reject_ambiguous_value(value: ConfirmValue | None) -> None:
    if value is not None and value.value_text is not None and value.value_number is not None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_text", "issue": "invalid"}])


def _apply_value(item: InformationItem, value: ConfirmValue | None) -> bool:
    if value is None:
        return False
    if value.value_text is not None and value.value_number is not None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_text", "issue": "invalid"}])
    if value.value_text is None and value.value_number is None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value", "issue": "invalid"}])
    changed = False
    if value.value_number is not None:
        number = _quantize(value.value_number)
        changed = not _same_number(item.value_num, number) or item.value_text is not None or item.value_bool is not None
        item.value_text = None
        item.value_num = number
        item.value_bool = None
    else:
        text_value = value.value_text or ""
        if len(text_value) > 20000:
            raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_text", "issue": "invalid"}])
        changed = item.value_text != text_value or item.value_num is not None or item.value_bool is not None
        item.value_text = text_value
        item.value_num = None
        item.value_bool = None
    if "value_unit" in value.model_fields_set:
        unit = _optional(value.value_unit, "value_unit", 16)
        if item.unit != unit:
            changed = True
        item.unit = unit
    return changed


def _value_changes(item: InformationItem, value: ConfirmValue | None) -> bool:
    if value is None:
        return False
    if value.value_text is not None and value.value_number is not None:
        return True
    if value.value_number is not None:
        number = _quantize(value.value_number)
        if not _same_number(item.value_num, number) or item.value_text is not None:
            return True
    elif value.value_text is not None:
        if item.value_text != value.value_text or item.value_num is not None:
            return True
    else:
        return True
    if "value_unit" in value.model_fields_set and item.unit != _optional(value.value_unit, "value_unit", 16):
        return True
    return False


def _baseline_assertion(db: Session, item: InformationItem) -> SourceAssertion | None:
    if item.baseline_assertion_id is not None:
        found = db.get(SourceAssertion, item.baseline_assertion_id)
        if found is not None and found.item_id == item.id:
            return found
    rows = assertions_for(db, item.id)
    return rows[0] if rows else None


def _manual_assertion(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    before: dict[str, Any],
) -> SourceAssertion:
    now = _now()
    row = SourceAssertion(
        item_id=item.id,
        source_type="manual",
        excerpt=before.get("excerpt") or _excerpt(before.get("value_text"), _decimal(before.get("value_number"))),
        content_text=before.get("value_text"),
        content_num=_decimal(before.get("value_number")),
        content_bool=before.get("value_bool"),
        unit=before.get("value_unit"),
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        created_at=now,
    )
    add(db, row)
    return row


def _history(
    db: Session,
    item: InformationItem,
    *,
    event_type: str,
    user_id: uuid.UUID,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    before_status: str | None,
    after_status: str | None,
    assertion_id: uuid.UUID | None,
    now: datetime,
    difference_id: uuid.UUID | None = None,
    reason: str | None = None,
) -> None:
    add(
        db,
        InformationHistory(
            item_id=item.id,
            event_type=event_type,
            actor_user_id=user_id,
            actor_type="user",
            before_value=before,
            after_value=after,
            before_status=before_status,
            after_status=after_status,
            related_assertion_id=assertion_id,
            related_difference_id=difference_id,
            reason=reason,
            created_at=now,
        ),
    )


def _one(db: Session, item: InformationItem) -> ItemDTO:
    return _many(db, [item])[0]


def _many(db: Session, rows: list[InformationItem]) -> list[ItemDTO]:
    ids = [row.id for row in rows]
    stats = assertion_stats(db, ids)
    opened = open_difference_ids(db, ids)
    return [_dto(db, row, stats.get(row.id, (0, 0)), row.id in opened) for row in rows]


def _dto(
    db: Session,
    item: InformationItem,
    stats: tuple[int, int] | None = None,
    has_open: bool | None = None,
) -> ItemDTO:
    if stats is None:
        stats = assertion_stats(db, [item.id]).get(item.id, (0, 0))
    if has_open is None:
        has_open = item.id in open_difference_ids(db, [item.id])
    total, available = stats
    open_now = has_open and item.confirm_status != "excluded"
    return ItemDTO(
        id=item.id,
        property_id=item.property_id,
        item_code=item.item_code,
        name=item.name,
        category=item.category,
        nature=item.nature,
        value_type=_value_type(item.value_text, item.value_num, item.value_bool),
        value_text=item.value_text,
        value_number=_json_number(item.value_num),
        value_unit=item.unit,
        value_bool=item.value_bool,
        condition_label=item.condition_label,
        group_id=item.group_id,
        confirm_status=item.confirm_status,
        has_open_difference=open_now,
        source_status=_source_status(total, available),
        baseline_value_text=item.baseline_value_text,
        baseline_value_number=_json_number(item.baseline_value_num),
        baseline_value_bool=item.baseline_value_bool,
        baseline_value_unit=item.unit if item.baseline_assertion_id is not None else None,
        assertion_count=total,
        version=item.version,
        updated_at=item.updated_at,
    )


def _assertion_dto(row: SourceAssertion, baseline_id: uuid.UUID | None) -> AssertionDTO:
    carrier = row.material_id or row.communication_version_id or row.viewing_observation_id
    return AssertionDTO(
        id=row.id,
        item_id=row.item_id,
        source_type=row.source_type,
        carrier_id=carrier,
        excerpt=row.excerpt,
        locator=row.locator,
        source_status=row.source_status,
        is_baseline=row.id == baseline_id,
    )


def _history_dto(row: InformationHistory) -> HistoryDTO:
    return HistoryDTO(
        id=int(row.id),
        item_id=row.item_id,
        event_type=row.event_type,
        before_value=_value_model(row.before_value),
        after_value=_value_model(row.after_value),
        actor=row.actor_type,
        created_at=row.created_at,
    )


def _difference_dto(db: Session, item: InformationItem, row: Any) -> DifferenceDTO:
    links = difference_links(db, row.id)
    assertions: list[DifferenceAssertionDTO] = []
    for link in links:
        source = db.get(SourceAssertion, link.assertion_id)
        if source is None:
            continue
        base = _assertion_dto(source, item.baseline_assertion_id)
        assertions.append(DifferenceAssertionDTO(**base.model_dump(), role=link.role))
    return DifferenceDTO(
        id=row.id,
        item_id=row.item_id,
        status=row.status,
        resolution_type=row.resolution_type,
        resolution_note=row.resolution_note,
        assertions=assertions,
        opened_at=row.opened_at,
        resolved_at=row.resolved_at,
    )


def _recheck_context(db: Session, item: InformationItem) -> RecheckContext | None:
    if item.confirm_status != "recheck":
        return None
    entered = _latest_recheck_entry(db, item.id)
    assertion = _recheck_source_assertion(db, item, entered)
    source_type = assertion.source_type if assertion is not None else "manual"
    carrier = None
    if assertion is not None:
        carrier = assertion.material_id or assertion.communication_version_id or assertion.viewing_observation_id
    before, after = _recheck_bounds(db, item, assertion, entered)
    return RecheckContext(
        baseline=ValueSnapshot(
            value_text=item.baseline_value_text,
            value_number=_json_number(item.baseline_value_num),
            value_bool=item.baseline_value_bool,
            value_unit=item.unit,
        ),
        source=RecheckSource(source_type=source_type, carrier_id=carrier),
        before=_value_model(before) or ValueSnapshot(),
        after=_value_model(after) or ValueSnapshot(),
    )


def _latest_recheck_entry(db: Session, item_id: uuid.UUID) -> InformationHistory | None:
    for row in reversed(history_for(db, item_id)):
        if row.event_type == "recheck_entered":
            return row
    return None


def _recheck_source_assertion(
    db: Session,
    item: InformationItem,
    entered: InformationHistory | None,
) -> SourceAssertion | None:
    if entered is not None and entered.related_assertion_id is not None:
        found = db.get(SourceAssertion, entered.related_assertion_id)
        if found is not None and found.item_id == item.id:
            return found
    return _baseline_assertion(db, item)


def _recheck_bounds(
    db: Session,
    item: InformationItem,
    assertion: SourceAssertion | None,
    entered: InformationHistory | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if entered is not None and (entered.before_value is not None or entered.after_value is not None):
        return entered.before_value or {}, entered.after_value or {}
    latest = history_for(db, item.id)
    previous = next((row.before_value for row in reversed(latest) if row.before_value), None)
    excerpt = assertion.excerpt if assertion is not None and assertion.excerpt else None
    before = previous if excerpt is None and previous is not None else _snapshot(item, excerpt)
    if assertion is None:
        return before, _snapshot(item, excerpt)
    return before, {
        "excerpt": assertion.excerpt,
        "value_text": assertion.content_text,
        "value_number": _json_number(assertion.content_num),
        "value_bool": assertion.content_bool,
        "value_unit": assertion.unit,
    }


def _snapshot(item: InformationItem, excerpt: str | None) -> dict[str, Any]:
    return {
        "excerpt": excerpt,
        "value_text": item.value_text,
        "value_number": _json_number(item.value_num),
        "value_bool": item.value_bool,
        "value_unit": item.unit,
    }


def _value_model(value: dict[str, Any] | None) -> ValueSnapshot | None:
    if value is None:
        return None
    return ValueSnapshot(
        excerpt=value.get("excerpt"),
        value_text=value.get("value_text"),
        value_number=value.get("value_number"),
        value_bool=value.get("value_bool"),
        value_unit=value.get("value_unit"),
    )


def _pending_candidate_is_exclusive(db: Session, item: InformationItem, material_id: uuid.UUID) -> bool:
    """A pending item loses its candidate only when this material is its only source.

    Confirmed, recheck, and excluded rows keep their current value and baseline.
    Excluded content is not a pending candidate; source deletion does not change
    that status or its baseline.
    """

    if item.confirm_status != "pending":
        return False
    if item.value_text is None and item.value_num is None and item.value_bool is None and item.unit is None:
        return False
    return count_other_available_sources(db, item.id, material_id) == 0


def _source_status(total: int, available: int) -> str:
    if total == 0 or available == 0:
        return "unavailable"
    if available == total:
        return "available"
    return "partial_deleted"


def _value_type(value_text: str | None, value_num: Decimal | None, value_bool: bool | None) -> str:
    if value_bool is not None:
        return "boolean"
    if value_num is not None:
        return "number"
    if value_text is not None:
        return "text"
    return "text"


def _required(value: str, field: str, limit: int) -> str:
    text_value = value.strip()
    if not text_value:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "required"}])
    if len(text_value) > limit:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    return text_value


def _optional(value: str | None, field: str, limit: int) -> str | None:
    if value is None:
        return None
    text_value = value.strip()
    if not text_value:
        return None
    if len(text_value) > limit:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    return text_value


def _quantize(value: Decimal) -> Decimal:
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -4:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "value_number", "issue": "invalid"}])
    return value.quantize(_FOUR)


def _same_number(left: Decimal | None, right: Decimal | None) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return Decimal(left).quantize(_FOUR) == Decimal(right).quantize(_FOUR)


def _json_number(value: Decimal | None) -> float | None:
    if value is None:
        return None
    number = Decimal(value).quantize(_FOUR)
    if number == number.to_integral():
        return float(int(number))
    return float(number)


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _excerpt(value_text: str | None, value_num: Decimal | None) -> str | None:
    if value_text:
        return value_text
    rendered = _json_number(value_num)
    if rendered is None:
        return None
    if rendered == int(rendered):
        return str(int(rendered))
    return format(rendered, "f").rstrip("0").rstrip(".")


def _now() -> datetime:
    return datetime.now(timezone.utc)
