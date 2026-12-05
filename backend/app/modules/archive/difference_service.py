"""Difference registration and the four resolve outcomes.

Callers own the request transaction. A failed open-difference insert is rolled
back to a savepoint, then the winner row is read and the new assertion is
attached. This module does not move an item to recheck.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.archive.item_models import (
    DifferenceRecord,
    DifferenceRecordAssertion,
    InformationItem,
    SourceAssertion,
)
from app.modules.archive.item_repo import (
    add,
    assertion_by_dedupe,
    difference_by_id,
    has_challenger,
    history_for,
    link_for,
    lock_open_difference,
    property_plan,
)
from app.modules.archive.item_schemas import ItemDTO, ResolveResult
from app.modules.archive.items_service import (
    _difference_dto,
    _history,
    _locked,
    _one,
    _snapshot,
)
from app.modules.archive.repo import get_material
from app.modules.identity.schemas import CurrentUser
from app.shared.errors import AppError

_MISSING = "资源不存在"
_INVALID = "请求参数不正确"
_ILLEGAL = "当前状态不允许该操作"
_OPEN_UNIQUE = "ux_difference_records_open_item"
_DEDUPE_UNIQUE = "uq_source_assertions_dedupe_key"
_SIBLING_PREFIX = "siblings:"
_FOUR = Decimal("0.0001")
_RESOLVED = {
    "keep": "keep_baseline",
    "adopt": "adopt_new",
    "split": "split_conditions",
}


@dataclass(frozen=True)
class ChallengeStatement:
    """One new source statement. The caller has already decided it conflicts."""

    excerpt: str
    source_type: str = "manual"
    material_id: uuid.UUID | None = None
    content_text: str | None = None
    content_num: Decimal | None = None
    content_bool: bool | None = None
    unit: str | None = None
    locator: dict[str, Any] | None = None
    condition_label: str | None = None


@dataclass(frozen=True)
class RegisteredConflict:
    difference_id: uuid.UUID
    assertion_id: uuid.UUID
    created: bool
    item: ItemDTO


def column_values_conflict(
    left_num: Decimal | None,
    left_bool: bool | None,
    right_num: Decimal | None,
    right_bool: bool | None,
) -> bool | None:
    """Compare number or boolean columns. Text has no reliable type, so it returns None."""

    if left_bool is not None or right_bool is not None:
        if left_bool is None or right_bool is None:
            return None
        return left_bool is not right_bool
    if left_num is not None or right_num is not None:
        if left_num is None or right_num is None:
            return None
        return _quantize(left_num) != _quantize(right_num)
    return None


def register_conflict(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
    challenge: ChallengeStatement,
) -> RegisteredConflict:
    """Record one conflicting statement and open or merge a single open difference."""

    item = _confirmed_item(db, user, item_id)
    baseline = _baseline(db, item)
    content_text, content_num, content_bool, unit = _challenge_content(challenge)
    excerpt = _required(challenge.excerpt, "excerpt", 20000)
    assertion, _fresh = _upsert_assertion(
        db,
        user,
        item,
        challenge,
        excerpt,
        content_text,
        content_num,
        content_bool,
        unit,
    )
    if assertion.item_id != item.id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    now = _now()
    record, created = _open_difference(db, item, now)
    _ensure_link(db, record, item.id, baseline.id, "baseline", now)
    linked = False
    if assertion.id != baseline.id:
        role = "challenger" if not has_challenger(db, record.id) else "additional"
        linked = _ensure_link(db, record, item.id, assertion.id, role, now)
    if created:
        _history(
            db,
            item,
            event_type="difference_opened",
            user_id=user.id,
            before=_snapshot(item, baseline.excerpt),
            after=_snapshot(item, assertion.excerpt),
            before_status="confirmed",
            after_status="confirmed",
            assertion_id=assertion.id,
            now=now,
            difference_id=record.id,
        )
    return RegisteredConflict(record.id, assertion.id, created, _one(db, item))


def resolve_difference(
    db: Session,
    user: CurrentUser,
    difference_id: uuid.UUID,
    outcome: str,
    version: int,
    note: str | None = None,
    conditions: list[str] | None = None,
) -> ResolveResult:
    """Apply one user decision. Repeated identical outcomes do not write again."""

    if outcome not in {"keep", "adopt", "split", "uncertain"}:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "outcome", "issue": "invalid"}])
    record = difference_by_id(db, difference_id)
    if record is None:
        raise AppError("OVERREACH", _MISSING)
    item = _locked(db, user, record.item_id, version)
    cleaned = _note(note)
    if record.status == "resolved":
        return _repeat_or_reject(db, item, record, outcome)
    if outcome == "uncertain":
        if cleaned is not None and record.resolution_note != cleaned:
            record.resolution_note = cleaned
        return _result(db, item, record, None)
    if outcome == "split":
        labels = _labels(conditions)
    else:
        labels = []
    now = _now()
    before = _snapshot(item, _baseline(db, item).excerpt)
    siblings: list[InformationItem] = []
    adopted: SourceAssertion | None = None
    if outcome == "keep":
        pass
    elif outcome == "adopt":
        adopted = _adopt(db, item, record)
    else:
        siblings = _split(db, user, item, record, labels, now)
    record.status = "resolved"
    record.resolution_type = _RESOLVED[outcome]
    record.resolution_note = cleaned
    record.resolved_at = now
    record.resolved_by = user.id
    item.version += 1
    item.updated_at = now
    _history(
        db,
        item,
        event_type="difference_resolved",
        user_id=user.id,
        before=before,
        after=_snapshot(item, before.get("excerpt")),
        before_status=item.confirm_status,
        after_status=item.confirm_status,
        assertion_id=adopted.id if adopted is not None else item.baseline_assertion_id,
        now=now,
        difference_id=record.id,
    )
    db.flush()
    return _result(db, item, record, siblings)


def _confirmed_item(db: Session, user: CurrentUser, item_id: uuid.UUID) -> InformationItem:
    from app.modules.archive.item_repo import item_owner, lock_item

    if item_owner(db, item_id) != user.id:
        raise AppError("OVERREACH", _MISSING)
    item = lock_item(db, item_id)
    if item is None:
        raise AppError("OVERREACH", _MISSING)
    if item.confirm_status != "confirmed" or item.baseline_assertion_id is None:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    return item


def _baseline(db: Session, item: InformationItem) -> SourceAssertion:
    found = db.get(SourceAssertion, item.baseline_assertion_id)
    if found is None or found.item_id != item.id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    return found


def _challenge_content(
    challenge: ChallengeStatement,
) -> tuple[str | None, Decimal | None, bool | None, str | None]:
    if challenge.source_type not in {"manual", "material"}:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "source_type", "issue": "invalid"}])
    filled = [challenge.content_text is not None, challenge.content_num is not None, challenge.content_bool is not None]
    if sum(filled) > 1:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "content_text", "issue": "invalid"}])
    if challenge.source_type == "material" and challenge.material_id is None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "material_id", "issue": "required"}])
    if challenge.source_type == "manual" and challenge.material_id is not None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "material_id", "issue": "invalid"}])
    number = _quantize(challenge.content_num) if challenge.content_num is not None else None
    unit = _optional(challenge.unit, "unit", 16)
    return challenge.content_text, number, challenge.content_bool, unit


def _upsert_assertion(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    challenge: ChallengeStatement,
    excerpt: str,
    content_text: str | None,
    content_num: Decimal | None,
    content_bool: bool | None,
    unit: str | None,
) -> tuple[SourceAssertion, bool]:
    if challenge.source_type == "material":
        _owned_material(db, item, challenge.material_id)
    key = _dedupe_key(item, challenge, excerpt, content_text, content_num, content_bool, unit)
    found = assertion_by_dedupe(db, key)
    if found is not None:
        return found, False
    now = _now()
    condition = _optional(challenge.condition_label, "condition_label", 200)
    row = SourceAssertion(
        item_id=item.id,
        source_type=challenge.source_type,
        material_id=challenge.material_id,
        excerpt=excerpt,
        locator=challenge.locator,
        content_text=content_text,
        content_num=content_num,
        content_bool=content_bool,
        unit=unit,
        condition_label=condition,
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        dedupe_key=key,
        created_at=now,
    )
    try:
        with db.begin_nested():
            add(db, row)
            return row, True
    except IntegrityError as exc:
        _detach(db, row)
        if _constraint_name(exc) != _DEDUPE_UNIQUE:
            raise
    found = assertion_by_dedupe(db, key)
    if found is None:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    return found, False


def _open_difference(db: Session, item: InformationItem, now: datetime) -> tuple[DifferenceRecord, bool]:
    existing = lock_open_difference(db, item.id)
    if existing is not None:
        return existing, False
    row = DifferenceRecord(
        item_id=item.id,
        status="open",
        opened_at=now,
        created_at=now,
    )
    try:
        with db.begin_nested():
            add(db, row)
            # P-4: opening a difference is a comparison-visible state change.
            item.updated_at = now
            return row, True
    except IntegrityError as exc:
        _detach(db, row)
        if _constraint_name(exc) != _OPEN_UNIQUE:
            raise
    winner = lock_open_difference(db, item.id)
    if winner is None:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    return winner, False


def _ensure_link(
    db: Session,
    record: DifferenceRecord,
    item_id: uuid.UUID,
    assertion_id: uuid.UUID,
    role: str,
    now: datetime,
) -> bool:
    if link_for(db, record.id, assertion_id) is not None:
        return False
    add(
        db,
        DifferenceRecordAssertion(
            difference_id=record.id,
            item_id=item_id,
            assertion_id=assertion_id,
            role=role,
            added_at=now,
        ),
    )
    return True


def _repeat_or_reject(db: Session, item: InformationItem, record: DifferenceRecord, outcome: str) -> ResolveResult:
    expected = _RESOLVED.get(outcome)
    if expected is None or record.resolution_type != expected:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    siblings = _stored_siblings(db, item.id, record.id) if outcome == "split" else None
    return _result(db, item, record, siblings)


def _adopt(db: Session, item: InformationItem, record: DifferenceRecord) -> SourceAssertion:
    from app.modules.archive.item_repo import difference_links

    chosen: DifferenceRecordAssertion | None = None
    for link in difference_links(db, record.id):
        if link.role == "challenger":
            chosen = link
            break
    if chosen is None:
        for link in difference_links(db, record.id):
            if link.role == "additional":
                chosen = link
                break
    if chosen is None:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    assertion = db.get(SourceAssertion, chosen.assertion_id)
    if assertion is None or assertion.item_id != item.id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    item.value_text = assertion.content_text
    item.value_num = assertion.content_num
    item.value_bool = assertion.content_bool
    item.unit = assertion.unit
    item.baseline_value_text = assertion.content_text
    item.baseline_value_num = assertion.content_num
    item.baseline_value_bool = assertion.content_bool
    item.baseline_assertion_id = assertion.id
    item.confirmed_at = _now()
    return assertion


def _split(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    record: DifferenceRecord,
    labels: list[str],
    now: datetime,
) -> list[InformationItem]:
    sibling_labels = labels
    if item.condition_label is None:
        if len(labels) < 2:
            raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "conditions", "issue": "invalid"}])
        item.condition_label = labels[0]
        sibling_labels = labels[1:]
    if item.group_id is None:
        item.group_id = uuid.uuid4()
    siblings: list[InformationItem] = []
    for label in sibling_labels:
        sibling = InformationItem(
            property_id=item.property_id,
            item_code=item.item_code,
            name=item.name,
            category=item.category,
            nature=item.nature,
            unit=item.unit,
            condition_label=label,
            group_id=item.group_id,
            value_text=item.value_text,
            value_num=item.value_num,
            value_bool=item.value_bool,
            confirm_status="pending",
            version=1,
            created_at=now,
            updated_at=now,
        )
        add(db, sibling)
        _history(
            db,
            sibling,
            event_type="condition_split",
            user_id=user.id,
            before=None,
            after=_snapshot(sibling, None),
            before_status=None,
            after_status="pending",
            assertion_id=None,
            now=now,
            difference_id=record.id,
        )
        siblings.append(sibling)
    _history(
        db,
        item,
        event_type="condition_split",
        user_id=user.id,
        before=_snapshot(item, None),
        after=_snapshot(item, None),
        before_status="confirmed",
        after_status="confirmed",
        assertion_id=item.baseline_assertion_id,
        now=now,
        difference_id=record.id,
        reason=_SIBLING_PREFIX + ",".join(str(row.id) for row in siblings),
    )
    return siblings


def _stored_siblings(db: Session, item_id: uuid.UUID, difference_id: uuid.UUID) -> list[InformationItem]:
    rows: list[InformationItem] = []
    for entry in history_for(db, item_id):
        if entry.event_type != "condition_split" or entry.related_difference_id != difference_id:
            continue
        if not entry.reason or not entry.reason.startswith(_SIBLING_PREFIX):
            continue
        for part in entry.reason.removeprefix(_SIBLING_PREFIX).split(","):
            if not part:
                continue
            found = db.get(InformationItem, uuid.UUID(part))
            if found is not None:
                rows.append(found)
    return rows


def _result(
    db: Session,
    item: InformationItem,
    record: DifferenceRecord,
    siblings: list[InformationItem] | None,
) -> ResolveResult:
    difference = _difference_dto(db, item, record)
    items = [_one(db, row) for row in siblings] if siblings else None
    return ResolveResult(difference=difference, item=_one(db, item), sibling_items=items)


def _labels(conditions: list[str] | None) -> list[str]:
    if not conditions:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "conditions", "issue": "required"}])
    labels: list[str] = []
    for raw in conditions:
        label = raw.strip()
        if not label or len(label) > 200:
            raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "conditions", "issue": "invalid"}])
        labels.append(label)
    return labels


def _owned_material(db: Session, item: InformationItem, material_id: uuid.UUID | None) -> None:
    material = get_material(db, material_id) if material_id is not None else None
    plan_id = property_plan(db, item.property_id)
    if material is None or material.deleted_at is not None or material.plan_id != plan_id:
        raise AppError("OVERREACH", _MISSING)


def _dedupe_key(
    item: InformationItem,
    challenge: ChallengeStatement,
    excerpt: str,
    content_text: str | None,
    content_num: Decimal | None,
    content_bool: bool | None,
    unit: str | None,
) -> str:
    if content_text is not None:
        content = content_text
    elif content_num is not None:
        content = format(content_num, "f")
    elif content_bool is not None:
        content = "true" if content_bool else "false"
    else:
        content = ""
    raw = "\n".join(
        [
            str(item.property_id),
            str(item.id),
            item.item_code or "",
            challenge.source_type,
            str(challenge.material_id or "manual"),
            excerpt,
            content,
            unit or "",
            json.dumps(challenge.locator or {}, sort_keys=True, ensure_ascii=False, default=str),
            challenge.condition_label or "",
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _detach(db: Session, row: object) -> None:
    if db.object_session(row) is not None:
        db.expunge(row)


def _constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    if diag is None:
        return None
    return getattr(diag, "constraint_name", None)


def _note(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > 4000:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "note", "issue": "invalid"}])
    return text


def _required(value: str, field: str, limit: int) -> str:
    text = value.strip()
    if not text:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "required"}])
    if len(text) > limit:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    return text


def _optional(value: str | None, field: str, limit: int) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > limit:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    return text


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(_FOUR)


def _now() -> datetime:
    return datetime.now(timezone.utc)
