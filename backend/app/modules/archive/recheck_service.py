"""Recheck entry and the four disposition outcomes.

Callers own the transaction. Entry does not open a difference. ITEM-07 split
confirms both submitted items and does not call the difference split path.
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.modules.archive.difference_service import _open_difference
from app.modules.archive.item_models import InformationItem, SourceAssertion
from app.modules.archive.item_repo import add, assertion_by_dedupe, assertions_for, history_for, item_owner, lock_item
from app.modules.archive.item_schemas import ItemDTO, RecheckPayload, RecheckResult, RecheckSide
from app.modules.archive.items_service import (
    _history,
    _json_number,
    _locked,
    _now,
    _one,
    _quantize,
    _snapshot,
)
from app.modules.identity.schemas import CurrentUser
from app.shared.errors import AppError

_MISSING = "资源不存在"
_INVALID = "请求参数不正确"
_ILLEGAL = "当前状态不允许该操作"
_OUTCOMES = frozenset({"keep", "adopt", "split", "uncertain"})
_SIBLING_PREFIX = "siblings:"


@dataclass(frozen=True)
class SourceRevision:
    """Full replacement statement for one existing assertion.

    Compare every content field with that assertion. Leave a field empty only
    when the revised statement itself has no such value. ``disappeared`` records
    an assertion that went away without deleting its source carrier.
    """

    assertion_id: uuid.UUID
    content_text: str | None = None
    content_num: Decimal | None = None
    content_bool: bool | None = None
    unit: str | None = None
    condition_label: str | None = None
    excerpt: str | None = None
    disappeared: bool = False
    communication_version_id: uuid.UUID | None = None
    viewing_observation_id: uuid.UUID | None = None


def apply_source_revision(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
    revision: SourceRevision,
) -> ItemDTO:
    """Apply one source revision. Confirmed substantive changes enter recheck."""

    item = _owned_item(db, user, item_id)
    current = _assertion_on_item(db, item, revision.assertion_id)
    text_value, number, flag, unit, condition = _revision_content(revision)
    if not revision.disappeared and not _changed(current, text_value, number, flag, unit, condition):
        _revised(
            db,
            user,
            item,
            current,
            _snapshot(item, revision.excerpt if revision.excerpt is not None else current.excerpt),
            current.id,
        )
        return _one(db, item)
    if revision.disappeared:
        return _disappeared(db, user, item, current)
    successor = _successor(db, user, item, current, revision, text_value, number, flag, unit, condition)
    if _already_entered(db, item, successor.id):
        return _one(db, item)
    before = _snapshot(item, current.excerpt)
    after = _statement_snapshot(successor)
    if item.confirm_status in {"confirmed", "recheck"}:
        _enter(db, user, item, before, after, successor.id)
    elif item.confirm_status == "pending":
        _refresh_candidate(db, user, item, successor, before, after)
    else:
        _revised(db, user, item, current, after, successor.id)
    return _one(db, item)


def resolve_recheck(
    db: Session,
    user: CurrentUser,
    item_id: uuid.UUID,
    outcome: str,
    version: int,
    payload: RecheckPayload | None = None,
) -> RecheckResult:
    """Dispose of one recheck item. The same outcome again does not write twice."""

    if outcome not in _OUTCOMES:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "outcome", "issue": "invalid"}])
    _note(payload.note if payload is not None else None)
    item = _locked(db, user, item_id, version)
    finished = _finished_outcome(db, item)
    if finished is not None:
        if finished != outcome:
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
        return _finished_result(db, item, finished)
    if item.confirm_status != "recheck":
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    if outcome == "keep":
        _keep(db, user, item)
    elif outcome == "adopt":
        _adopt(db, user, item, payload)
    elif outcome == "split":
        _split_recheck(db, user, item, payload)
    else:
        _uncertain(db, user, item)
    return _finished_result(db, item, outcome)


def _owned_item(db: Session, user: CurrentUser, item_id: uuid.UUID) -> InformationItem:
    if item_owner(db, item_id) != user.id:
        raise AppError("OVERREACH", _MISSING)
    item = lock_item(db, item_id)
    if item is None:
        raise AppError("OVERREACH", _MISSING)
    return item


def _assertion_on_item(db: Session, item: InformationItem, assertion_id: uuid.UUID) -> SourceAssertion:
    found = db.get(SourceAssertion, assertion_id)
    if found is None or found.item_id != item.id:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "assertion_id", "issue": "invalid"}])
    return found


def _revision_content(
    revision: SourceRevision,
) -> tuple[str | None, Decimal | None, bool | None, str | None, str | None]:
    if revision.disappeared:
        return None, None, None, None, None
    filled = [
        revision.content_text is not None,
        revision.content_num is not None,
        revision.content_bool is not None,
    ]
    if sum(filled) > 1:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "content_text", "issue": "invalid"}])
    number = _quantize(revision.content_num) if revision.content_num is not None else None
    text_value = revision.content_text
    if text_value is not None and len(text_value) > 20000:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "content_text", "issue": "invalid"}])
    return text_value, number, revision.content_bool, _blank(revision.unit, "unit", 16), _blank(
        revision.condition_label, "condition_label", 200
    )


def _changed(
    current: SourceAssertion,
    text_value: str | None,
    number: Decimal | None,
    flag: bool | None,
    unit: str | None,
    condition: str | None,
) -> bool:
    return not (
        current.content_text == text_value
        and _same_number(current.content_num, number)
        and current.content_bool is flag
        and current.unit == unit
        and current.condition_label == condition
    )


def _successor(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    current: SourceAssertion,
    revision: SourceRevision,
    text_value: str | None,
    number: Decimal | None,
    flag: bool | None,
    unit: str | None,
    condition: str | None,
) -> SourceAssertion:
    material_id, communication_id, viewing_id = _carrier(current, revision)
    excerpt = revision.excerpt if revision.excerpt is not None else _excerpt(text_value, number, flag)
    if current.source_type != "manual" and not excerpt:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "excerpt", "issue": "required"}])
    key = _revision_key(
        item,
        current,
        excerpt or "",
        text_value,
        number,
        flag,
        unit,
        condition,
        material_id,
        communication_id,
        viewing_id,
    )
    found = assertion_by_dedupe(db, key)
    if found is not None:
        return found
    now = _now()
    row = SourceAssertion(
        item_id=item.id,
        source_type=current.source_type,
        material_id=material_id,
        communication_version_id=communication_id,
        viewing_observation_id=viewing_id,
        excerpt=excerpt,
        content_text=text_value,
        content_num=number,
        content_bool=flag,
        unit=unit,
        condition_label=condition,
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        revision_of=current.id,
        dedupe_key=key,
        created_at=now,
    )
    add(db, row)
    return row


def _carrier(
    current: SourceAssertion,
    revision: SourceRevision,
) -> tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    communication_id = revision.communication_version_id
    viewing_id = revision.viewing_observation_id
    if communication_id is not None and current.source_type != "communication":
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "communication_version_id", "issue": "invalid"}],
        )
    if viewing_id is not None and current.source_type != "viewing_observation":
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "viewing_observation_id", "issue": "invalid"}],
        )
    if communication_id is None:
        communication_id = current.communication_version_id
    if viewing_id is None:
        viewing_id = current.viewing_observation_id
    return current.material_id, communication_id, viewing_id


def _already_entered(db: Session, item: InformationItem, assertion_id: uuid.UUID) -> bool:
    if item.confirm_status != "recheck":
        return False
    for row in reversed(history_for(db, item.id)):
        if row.event_type == "recheck_entered":
            return row.related_assertion_id == assertion_id
    return False


def _already_disappeared(db: Session, item: InformationItem, assertion_id: uuid.UUID) -> bool:
    """True when the latest recheck entry is this assertion's disappearance."""

    if item.confirm_status != "recheck":
        return False
    for row in reversed(history_for(db, item.id)):
        if row.event_type != "recheck_entered":
            continue
        if row.related_assertion_id != assertion_id:
            return False
        after = row.after_value or {}
        return all(
            after.get(key) is None
            for key in ("excerpt", "value_text", "value_number", "value_bool", "value_unit")
        )
    return False


def _enter(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    before: dict[str, Any],
    after: dict[str, Any],
    assertion_id: uuid.UUID,
) -> None:
    now = _now()
    previous = item.confirm_status
    item.confirm_status = "recheck"
    item.version += 1
    item.updated_at = now
    _history(
        db,
        item,
        event_type="recheck_entered",
        user_id=user.id,
        before=before,
        after=after,
        before_status=previous,
        after_status="recheck",
        assertion_id=assertion_id,
        now=now,
    )


def _refresh_candidate(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    successor: SourceAssertion,
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    now = _now()
    item.value_text = successor.content_text
    item.value_num = successor.content_num
    item.value_bool = successor.content_bool
    item.unit = successor.unit
    if successor.condition_label is not None or item.group_id is None:
        item.condition_label = successor.condition_label
    item.version += 1
    item.updated_at = now
    _history(
        db,
        item,
        event_type="source_revised",
        user_id=user.id,
        before=before,
        after=after,
        before_status="pending",
        after_status="pending",
        assertion_id=successor.id,
        now=now,
    )


def _disappeared(db: Session, user: CurrentUser, item: InformationItem, current: SourceAssertion) -> ItemDTO:
    before = _snapshot(item, current.excerpt)
    after = _statement_snapshot(None)
    if item.confirm_status in {"confirmed", "recheck"}:
        if _already_disappeared(db, item, current.id):
            return _one(db, item)
        _enter(db, user, item, before, after, current.id)
    elif item.confirm_status == "pending":
        now = _now()
        item.value_text = None
        item.value_num = None
        item.value_bool = None
        item.version += 1
        item.updated_at = now
        _history(
            db,
            item,
            event_type="source_revised",
            user_id=user.id,
            before=before,
            after=after,
            before_status="pending",
            after_status="pending",
            assertion_id=current.id,
            now=now,
        )
    else:
        _revised(db, user, item, current, after, current.id)
    return _one(db, item)


def _revised(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    current: SourceAssertion,
    after: dict[str, Any],
    assertion_id: uuid.UUID,
) -> None:
    _history(
        db,
        item,
        event_type="source_revised",
        user_id=user.id,
        before=_snapshot(item, current.excerpt),
        after=after,
        before_status=item.confirm_status,
        after_status=item.confirm_status,
        assertion_id=assertion_id,
        now=_now(),
    )


def _keep(db: Session, user: CurrentUser, item: InformationItem) -> None:
    now = _now()
    before = _snapshot(item, _baseline(db, item).excerpt)
    item.confirm_status = "confirmed"
    item.confirmed_at = now
    item.version += 1
    item.updated_at = now
    _history(
        db,
        item,
        event_type="recheck_resolved",
        user_id=user.id,
        before=before,
        after=_snapshot(item, before.get("excerpt")),
        before_status="recheck",
        after_status="confirmed",
        assertion_id=item.baseline_assertion_id,
        now=now,
        reason="keep",
    )


def _adopt(db: Session, user: CurrentUser, item: InformationItem, payload: RecheckPayload | None) -> None:
    previous = _baseline(db, item)
    before = _snapshot(item, previous.excerpt)
    submitted = _payload_statement(payload)
    if submitted is None:
        chosen = _latest_revision(db, item.id)
        if chosen is None:
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
        text_value, number, flag = chosen.content_text, chosen.content_num, chosen.content_bool
        unit, condition = chosen.unit, chosen.condition_label
        adopted = chosen
    else:
        text_value, number, flag, unit, condition = submitted
        chosen = _latest_revision(db, item.id)
        if chosen is not None and _same_statement(chosen, text_value, number, flag, unit, condition, payload):
            adopted = chosen
            if payload is None or "value_unit" not in payload.model_fields_set:
                unit = chosen.unit
            if condition is None:
                condition = chosen.condition_label
        else:
            if payload is None or "value_unit" not in payload.model_fields_set:
                unit = item.unit
            adopted = _manual_acceptance(db, user, item, text_value, number, flag, unit, condition)
    _supersede(previous, adopted)
    now = _now()
    _write_baseline(item, text_value, number, flag, unit, condition, adopted.id, now)
    _history(
        db,
        item,
        event_type="recheck_resolved",
        user_id=user.id,
        before=before,
        after=_snapshot(item, adopted.excerpt),
        before_status="recheck",
        after_status="confirmed",
        assertion_id=adopted.id,
        now=now,
        reason="adopt",
    )


def _split_recheck(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    payload: RecheckPayload | None,
) -> None:
    if payload is None or payload.original is None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "original", "issue": "required"}])
    if payload.sibling is None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "sibling", "issue": "required"}])
    text_value, number, flag, unit, condition, _name = _side(payload.original, "original")
    if "value_unit" not in payload.original.model_fields_set:
        unit = item.unit
    sibling_side = _side(payload.sibling, "sibling")
    now = _now()
    before = _snapshot(item, _baseline(db, item).excerpt)
    accepted = _manual_acceptance(db, user, item, text_value, number, flag, unit, condition)
    _write_baseline(item, text_value, number, flag, unit, condition, accepted.id, now)
    if item.group_id is None:
        item.group_id = uuid.uuid4()
    sibling = _sibling_item(db, user, item, sibling_side, now)
    _history(
        db,
        item,
        event_type="recheck_resolved",
        user_id=user.id,
        before=before,
        after=_snapshot(item, accepted.excerpt),
        before_status="recheck",
        after_status="confirmed",
        assertion_id=accepted.id,
        now=now,
        reason="split",
    )
    _history(
        db,
        item,
        event_type="condition_split",
        user_id=user.id,
        before=before,
        after=_snapshot(item, accepted.excerpt),
        before_status="recheck",
        after_status="confirmed",
        assertion_id=accepted.id,
        now=now,
        reason=_SIBLING_PREFIX + str(sibling.id),
    )


def _uncertain(db: Session, user: CurrentUser, item: InformationItem) -> None:
    now = _now()
    record, created = _open_difference(db, item, now)
    if not created:
        return
    before = _snapshot(item, _baseline(db, item).excerpt)
    _history(
        db,
        item,
        event_type="difference_opened",
        user_id=user.id,
        before=before,
        after=before,
        before_status="recheck",
        after_status="recheck",
        assertion_id=None,
        now=now,
        difference_id=record.id,
    )


def _sibling_item(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    side: tuple[str | None, Decimal | None, bool | None, str | None, str | None, str | None],
    now: datetime,
) -> InformationItem:
    text_value, number, flag, unit, condition, name = side
    sibling = InformationItem(
        property_id=item.property_id,
        item_code=item.item_code,
        name=name or item.name,
        category=item.category,
        nature=item.nature,
        unit=unit,
        condition_label=condition,
        group_id=item.group_id,
        value_text=text_value,
        value_num=number,
        value_bool=flag,
        confirm_status="pending",
        version=1,
        created_at=now,
        updated_at=now,
    )
    add(db, sibling)
    _history(
        db,
        sibling,
        event_type="created",
        user_id=user.id,
        before=None,
        after=_snapshot(sibling, None),
        before_status=None,
        after_status="pending",
        assertion_id=None,
        now=now,
    )
    accepted = _manual_acceptance(db, user, sibling, text_value, number, flag, unit, condition)
    sibling.baseline_value_text = text_value
    sibling.baseline_value_num = number
    sibling.baseline_value_bool = flag
    sibling.baseline_assertion_id = accepted.id
    sibling.confirm_status = "confirmed"
    sibling.confirmed_at = now
    sibling.updated_at = now
    db.flush()
    _history(
        db,
        sibling,
        event_type="confirmed",
        user_id=user.id,
        before=_snapshot(sibling, None),
        after=_snapshot(sibling, accepted.excerpt),
        before_status="pending",
        after_status="confirmed",
        assertion_id=accepted.id,
        now=now,
    )
    return sibling


def _manual_acceptance(
    db: Session,
    user: CurrentUser,
    item: InformationItem,
    text_value: str | None,
    number: Decimal | None,
    flag: bool | None,
    unit: str | None,
    condition: str | None,
) -> SourceAssertion:
    now = _now()
    excerpt = _excerpt(text_value, number, flag)
    row = SourceAssertion(
        item_id=item.id,
        source_type="manual",
        excerpt=excerpt,
        content_text=text_value,
        content_num=number,
        content_bool=flag,
        unit=unit,
        condition_label=condition,
        source_status="available",
        asserted_at=now,
        asserted_by=user.id,
        created_at=now,
    )
    add(db, row)
    return row


def _write_baseline(
    item: InformationItem,
    text_value: str | None,
    number: Decimal | None,
    flag: bool | None,
    unit: str | None,
    condition: str | None,
    assertion_id: uuid.UUID,
    now: datetime,
) -> None:
    item.value_text = text_value
    item.value_num = number
    item.value_bool = flag
    item.baseline_value_text = text_value
    item.baseline_value_num = number
    item.baseline_value_bool = flag
    item.unit = unit
    if condition is not None:
        item.condition_label = condition
    item.baseline_assertion_id = assertion_id
    item.confirm_status = "confirmed"
    item.confirmed_at = now
    item.version += 1
    item.updated_at = now


def _supersede(previous: SourceAssertion, adopted: SourceAssertion) -> None:
    if previous.id == adopted.id:
        return
    if previous.superseded_by is not None and previous.superseded_by != adopted.id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    previous.superseded_by = adopted.id


def _payload_statement(
    payload: RecheckPayload | None,
) -> tuple[str | None, Decimal | None, bool | None, str | None, str | None] | None:
    if payload is None or not _has_value(payload):
        return None
    text_value, number, flag = _exclusive(
        payload.value_text,
        payload.value_number,
        payload.value_bool,
        "value_text",
    )
    return (
        text_value,
        number,
        flag,
        _blank(payload.value_unit, "value_unit", 16),
        _blank(payload.condition_label, "condition_label", 200),
    )


def _same_statement(
    chosen: SourceAssertion,
    text_value: str | None,
    number: Decimal | None,
    flag: bool | None,
    unit: str | None,
    condition: str | None,
    payload: RecheckPayload | None,
) -> bool:
    if chosen.content_text != text_value or not _same_number(chosen.content_num, number) or chosen.content_bool is not flag:
        return False
    if payload is not None and "value_unit" in payload.model_fields_set and chosen.unit != unit:
        return False
    if condition is not None and chosen.condition_label != condition:
        return False
    return True


def _latest_revision(db: Session, item_id: uuid.UUID) -> SourceAssertion | None:
    rows = [row for row in assertions_for(db, item_id) if row.revision_of is not None and row.source_status == "available"]
    return rows[-1] if rows else None


def _side(
    side: RecheckSide,
    field: str,
) -> tuple[str | None, Decimal | None, bool | None, str | None, str | None, str | None]:
    condition = _required(side.condition_label, "condition_label", 200)
    if not _has_value(side):
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "required"}])
    text_value, number, flag = _exclusive(side.value_text, side.value_number, side.value_bool, field)
    name = _blank(getattr(side, "name", None), "name", 120)
    return text_value, number, flag, _blank(side.value_unit, "value_unit", 16), condition, name


def _finished_outcome(db: Session, item: InformationItem) -> str | None:
    if item.confirm_status != "confirmed":
        return None
    outcome = None
    for row in history_for(db, item.id):
        if row.event_type == "recheck_entered":
            outcome = None
        elif row.event_type == "recheck_resolved" and row.reason in {"keep", "adopt", "split"}:
            outcome = row.reason
    return outcome


def _finished_result(db: Session, item: InformationItem, outcome: str) -> RecheckResult:
    items = [_one(db, item)]
    if outcome == "split":
        items.extend(_one(db, row) for row in _stored_siblings(db, item.id))
    return RecheckResult(items=items)


def _stored_siblings(db: Session, item_id: uuid.UUID) -> list[InformationItem]:
    """Siblings written for the latest split resolution, not earlier recheck cycles."""

    latest: list[InformationItem] = []
    collecting = False
    for entry in history_for(db, item_id):
        if entry.event_type == "recheck_entered":
            collecting = False
            continue
        if entry.event_type == "recheck_resolved":
            collecting = entry.reason == "split"
            if collecting:
                latest = []
            continue
        if not collecting or entry.event_type != "condition_split" or entry.related_difference_id is not None:
            continue
        if not entry.reason or not entry.reason.startswith(_SIBLING_PREFIX):
            continue
        found = db.get(InformationItem, uuid.UUID(entry.reason.removeprefix(_SIBLING_PREFIX)))
        if found is not None:
            latest.append(found)
    return latest


def _baseline(db: Session, item: InformationItem) -> SourceAssertion:
    found = db.get(SourceAssertion, item.baseline_assertion_id)
    if found is None or found.item_id != item.id:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    return found


def _has_value(value: RecheckPayload | RecheckSide) -> bool:
    return value.value_text is not None or value.value_number is not None or value.value_bool is not None


def _exclusive(
    text_value: str | None,
    number: Decimal | None,
    flag: bool | None,
    field: str,
) -> tuple[str | None, Decimal | None, bool | None]:
    if sum(part is not None for part in (text_value, number, flag)) > 1:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    if text_value is not None and len(text_value) > 20000:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    quantized = _quantize(number) if number is not None else None
    return text_value, quantized, flag


def _statement_snapshot(assertion: SourceAssertion | None) -> dict[str, Any]:
    if assertion is None:
        return {
            "excerpt": None,
            "value_text": None,
            "value_number": None,
            "value_bool": None,
            "value_unit": None,
        }
    return {
        "excerpt": assertion.excerpt,
        "value_text": assertion.content_text,
        "value_number": _json_number(assertion.content_num),
        "value_bool": assertion.content_bool,
        "value_unit": assertion.unit,
    }


def _revision_key(
    item: InformationItem,
    current: SourceAssertion,
    excerpt: str,
    text_value: str | None,
    number: Decimal | None,
    flag: bool | None,
    unit: str | None,
    condition: str | None,
    material_id: uuid.UUID | None,
    communication_id: uuid.UUID | None,
    viewing_id: uuid.UUID | None,
) -> str:
    if text_value is not None:
        content = text_value
    elif number is not None:
        content = format(number, "f")
    elif flag is not None:
        content = "true" if flag else "false"
    else:
        content = ""
    raw = "\n".join(
        [
            str(item.id),
            str(current.id),
            current.source_type,
            str(material_id or ""),
            str(communication_id or ""),
            str(viewing_id or ""),
            excerpt,
            content,
            unit or "",
            condition or "",
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _same_number(left: Decimal | None, right: Decimal | None) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return Decimal(left) == Decimal(right)


def _excerpt(text_value: str | None, number: Decimal | None, flag: bool | None) -> str | None:
    if text_value:
        return text_value
    if number is not None:
        rendered = _json_number(number)
        if rendered is None:
            return None
        if rendered == int(rendered):
            return str(int(rendered))
        return format(rendered, "f").rstrip("0").rstrip(".")
    if flag is not None:
        return "true" if flag else "false"
    return None


def _note(value: str | None) -> None:
    if value is not None and len(value.strip()) > 4000:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "note", "issue": "invalid"}])


def _required(value: str | None, field: str, limit: int) -> str:
    if value is None or not value.strip():
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "required"}])
    text_value = value.strip()
    if len(text_value) > limit:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    return text_value


def _blank(value: str | None, field: str, limit: int) -> str | None:
    if value is None:
        return None
    text_value = value.strip()
    if not text_value:
        return None
    if len(text_value) > limit:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": field, "issue": "invalid"}])
    return text_value
