"""M09 data access. Callers own the transaction.

Ownership is enforced through properties -> rental_plans.user_id. Links and
logs are INSERT/SELECT only; there is deliberately no UPDATE/DELETE helper.
"""

import uuid
from datetime import datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.modules.issue.models import Issue, IssueLink, IssueLog
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property


def list_issues(
    db: Session,
    property_id: uuid.UUID,
    page: int,
    size: int,
    status: str | None = None,
) -> tuple[list[Issue], int]:
    """ISSUE-01: optional status filter, 'tracking' first by default.

    M09 spec §4: 支持 status 过滤；默认按"未处理优先"排序. The tracking-first
    key is a boolean sort (tracking=0, others=1); within each group rows stay
    newest-first so the ordering is deterministic.
    """
    filters = [Issue.property_id == property_id]
    if status is not None:
        filters.append(Issue.status == status)
    base = (
        select(Issue)
        .where(*filters)
        .order_by(
            case((Issue.status == "tracking", 0), else_=1),
            Issue.created_at.desc(),
            Issue.id,
        )
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(db.scalars(base.offset((page - 1) * size).limit(size)))
    return rows, total


def get_owned_issue(
    db: Session, issue_id: uuid.UUID, user_id: uuid.UUID
) -> Issue | None:
    return db.scalar(
        select(Issue)
        .join(Property, Property.id == Issue.property_id)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(Issue.id == issue_id, RentalPlan.user_id == user_id)
    )


def get_issue_for_update(db: Session, issue_id: uuid.UUID) -> Issue | None:
    return db.scalar(
        select(Issue)
        .where(Issue.id == issue_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def insert_issue(
    db: Session,
    property_id: uuid.UUID,
    *,
    title: str,
    description: str | None,
    origin: str,
    created_by: uuid.UUID,
) -> Issue:
    row = Issue(
        property_id=property_id,
        title=title,
        description=description,
        origin=origin,
        created_by=created_by,
        status="tracking",
    )
    db.add(row)
    db.flush()
    return row


def apply_status(
    db: Session,
    row: Issue,
    *,
    status: str,
    resolved_at: datetime | None,
    closed_at: datetime | None,
) -> Issue:
    row.status = status
    row.resolved_at = resolved_at
    row.closed_at = closed_at
    db.flush()
    return row


def list_links(db: Session, issue_id: uuid.UUID) -> list[IssueLink]:
    return list(
        db.scalars(
            select(IssueLink)
            .where(IssueLink.issue_id == issue_id)
            .order_by(IssueLink.id)
        )
    )


def insert_link(
    db: Session,
    issue_id: uuid.UUID,
    *,
    target_type: str,
    target_id: uuid.UUID,
) -> IssueLink:
    row = IssueLink(issue_id=issue_id, target_type=target_type, target_id=target_id)
    db.add(row)
    db.flush()
    return row


def list_logs(db: Session, issue_id: uuid.UUID) -> list[IssueLog]:
    return list(
        db.scalars(
            select(IssueLog)
            .where(IssueLog.issue_id == issue_id)
            .order_by(IssueLog.created_at.asc(), IssueLog.id)
        )
    )


def insert_log(
    db: Session,
    issue_id: uuid.UUID,
    *,
    content: str,
    actor_user_id: uuid.UUID | None,
) -> IssueLog:
    row = IssueLog(issue_id=issue_id, content=content, actor_user_id=actor_user_id)
    db.add(row)
    db.flush()
    return row


def count_open(db: Session, property_id: uuid.UUID) -> int:
    """Only 'tracking' counts as open (M09 spec §9)."""
    return db.scalar(
        select(func.count())
        .select_from(Issue)
        .where(Issue.property_id == property_id, Issue.status == "tracking")
    ) or 0
