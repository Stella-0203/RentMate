"""M08 verification persistence operations. Callers own the transaction.

These helpers do not commit, do not validate ownership, and do not perform
M04/M07/M11 cross-module reads or writes. Service code loads/locks rows and
calls these helpers inside its own transaction.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import import_all_models
from app.modules.verification.constants import VERIFICATION_ITEM_CODES
from app.modules.verification.models import VerificationItem, VerificationTask

import_all_models()


def task_by_id(db: Session, task_id: uuid.UUID) -> VerificationTask | None:
    return db.get(VerificationTask, task_id)


def task_by_id_for_update(db: Session, task_id: uuid.UUID) -> VerificationTask | None:
    return db.scalar(
        select(VerificationTask)
        .where(VerificationTask.id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def list_tasks_for_property(
    db: Session, property_id: uuid.UUID
) -> list[VerificationTask]:
    return list(
        db.scalars(
            select(VerificationTask)
            .where(VerificationTask.property_id == property_id)
            .order_by(VerificationTask.created_at.desc(), VerificationTask.id.desc())
        )
    )


def unfinished_task_for_material(
    db: Session,
    material_id: uuid.UUID,
    *,
    exclude_task_id: uuid.UUID | None = None,
) -> VerificationTask | None:
    query = select(VerificationTask).where(
        VerificationTask.contract_material_id == material_id,
        VerificationTask.completed_at.is_(None),
        VerificationTask.closed_at.is_(None),
    )
    if exclude_task_id is not None:
        query = query.where(VerificationTask.id != exclude_task_id)
    return db.scalar(
        query.order_by(VerificationTask.created_at.asc(), VerificationTask.id.asc()).limit(1)
    )


def insert_task(db: Session, task: VerificationTask) -> VerificationTask:
    db.add(task)
    db.flush()
    return task


def insert_items(db: Session, items: list[VerificationItem]) -> None:
    db.add_all(items)
    db.flush()


def items_for_task(db: Session, task_id: uuid.UUID) -> list[VerificationItem]:
    rows = list(
        db.scalars(
            select(VerificationItem)
            .where(VerificationItem.task_id == task_id)
            .order_by(VerificationItem.created_at.asc(), VerificationItem.id.asc())
        )
    )
    order = {code: index for index, code in enumerate(VERIFICATION_ITEM_CODES)}
    rows.sort(key=lambda item: order.get(item.item_code, len(order)))
    return rows


def item_by_id(db: Session, item_id: uuid.UUID) -> VerificationItem | None:
    return db.get(VerificationItem, item_id)


def item_by_id_for_update(
    db: Session, item_id: uuid.UUID
) -> VerificationItem | None:
    return db.scalar(
        select(VerificationItem)
        .where(VerificationItem.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def count_items(db: Session, task_id: uuid.UUID) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(VerificationItem)
            .where(VerificationItem.task_id == task_id)
        )
        or 0
    )


def update_agent_result(
    db: Session,
    item_id: uuid.UUID,
    *,
    found: bool,
    excerpt: str | None,
    locator: dict[str, Any] | None,
    text_match: str | None,
    now: datetime,
) -> int:
    """Write Agent output only while the item is still pending.

    Returns the affected row count. A terminal item is left untouched; the
    caller decides whether that is a no-op or a race to report.
    """

    result = db.execute(
        update(VerificationItem)
        .where(
            VerificationItem.id == item_id,
            VerificationItem.disposition == "pending",
        )
        .values(
            found=found,
            excerpt=excerpt,
            locator=locator,
            text_match=text_match,
            updated_at=now,
        )
    )
    return int(result.rowcount or 0)


def update_disposition(
    db: Session,
    item_id: uuid.UUID,
    *,
    disposition: str,
    manual_excerpt: str | None,
    disposition_note: str | None,
    disposed_by: uuid.UUID,
    disposed_at: datetime,
    text_match: str | None,
    now: datetime,
) -> int:
    result = db.execute(
        update(VerificationItem)
        .where(VerificationItem.id == item_id)
        .values(
            disposition=disposition,
            manual_excerpt=manual_excerpt,
            disposition_note=disposition_note,
            disposed_by=disposed_by,
            disposed_at=disposed_at,
            text_match=text_match,
            updated_at=now,
        )
    )
    return int(result.rowcount or 0)


def set_archive_link(
    db: Session,
    item_id: uuid.UUID,
    *,
    archive_link_status: str,
    archive_item_id: uuid.UUID | None,
    archive_value_snapshot: dict[str, Any] | None,
    text_match: str | None,
    now: datetime,
) -> int:
    result = db.execute(
        update(VerificationItem)
        .where(
            VerificationItem.id == item_id,
            VerificationItem.disposition == "pending",
        )
        .values(
            archive_link_status=archive_link_status,
            archive_item_id=archive_item_id,
            archive_value_snapshot=archive_value_snapshot,
            text_match=text_match,
            updated_at=now,
        )
    )
    return int(result.rowcount or 0)


def complete_task(db: Session, task_id: uuid.UUID, now: datetime) -> int:
    result = db.execute(
        update(VerificationTask)
        .where(
            VerificationTask.id == task_id,
            VerificationTask.completed_at.is_(None),
            VerificationTask.closed_at.is_(None),
        )
        .values(completed_at=now)
    )
    return int(result.rowcount or 0)


def close_task(
    db: Session,
    task_id: uuid.UUID,
    reason: str,
    now: datetime,
) -> int:
    result = db.execute(
        update(VerificationTask)
        .where(
            VerificationTask.id == task_id,
            VerificationTask.completed_at.is_(None),
            VerificationTask.closed_at.is_(None),
        )
        .values(closed_at=now, closed_reason=reason)
    )
    return int(result.rowcount or 0)
