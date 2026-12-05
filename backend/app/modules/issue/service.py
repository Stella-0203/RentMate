"""Issue business rules as pure functions (no database access).

M09 contract rules expressible without a database:

1. status transitions (contract §2.8, TC-ISS-01): tracking -> resolved,
   tracking -> closed_unresolved, resolved -> tracking (reopen). resolved ->
   closed_unresolved is forbidden with 409 because 关闭≠解决 (D-49);
   closed_unresolved has no documented exit.
2. timestamp mirror (phase-4 §3.7.1 CHECKs): resolved_at set iff resolved,
   closed_at set iff closed_unresolved, both NULL while tracking — the tier-2
   orchestrator applies this inside the status-update transaction (reopening
   clears resolved_at).
3. duplicate link protection (phase-4 §3.7.2 UNIQUE(issue_id,target_type,
   target_id)): one issue may reference the same target once (409).
4. "open" = tracking only (M03 overview open_issue_count and M10 read this).

Boundary (01 doc §4.9): status changes here never touch information items —
the API must not modify M04 data, and this module never calls it.
"""

from uuid import UUID

from app.modules.issue.schemas import IssueStatus, LinkTargetType


class IssueRuleError(Exception):
    """A change the contract does not allow. The API layer maps this to
    409 STATE_ILLEGAL (ERROR_CODE_V1 §2)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


_ALLOWED_TRANSITIONS = {
    (IssueStatus.TRACKING, IssueStatus.RESOLVED),
    (IssueStatus.TRACKING, IssueStatus.CLOSED_UNRESOLVED),
    (IssueStatus.RESOLVED, IssueStatus.TRACKING),
}


def check_status_transition(current: IssueStatus, requested: IssueStatus) -> None:
    """Validate a PATCH {status}. Same-status PATCH is a no-op; anything
    outside the allowed set raises 409 STATE_ILLEGAL."""
    if current is requested:
        return
    if (current, requested) in _ALLOWED_TRANSITIONS:
        return
    if current is IssueStatus.RESOLVED and requested is IssueStatus.CLOSED_UNRESOLVED:
        raise IssueRuleError(
            "resolved cannot be changed to closed_unresolved: closing is not resolving (D-49)"
        )
    raise IssueRuleError(f"{current.value} -> {requested.value} is not a documented transition")


def timestamp_targets(status: IssueStatus) -> tuple[bool, bool]:
    """(resolved_at must be set, closed_at must be set) for a status.

    Mirrors the phase-4 §3.7.1 CHECKs: resolved_at non-null iff resolved,
    closed_at non-null iff closed_unresolved, both NULL while tracking.
    """
    return (
        status is IssueStatus.RESOLVED,
        status is IssueStatus.CLOSED_UNRESOLVED,
    )


def check_link_not_duplicate(
    existing: set[tuple[LinkTargetType, UUID]],
    candidate_type: LinkTargetType,
    candidate_id: UUID,
) -> None:
    """Reject linking the same (target_type, target_id) twice to one issue
    (phase-4 UNIQUE(issue_id,target_type,target_id))."""
    if (candidate_type, candidate_id) in existing:
        raise IssueRuleError("this target is already linked to the issue")


def is_open(status: IssueStatus) -> bool:
    """'未处理' = tracking only. M03's overview open_issue_count and M10's
    comparison read this definition (M09 spec §9)."""
    return status is IssueStatus.TRACKING


# ---------------------------------------------------------------------------
# Transaction orchestration (layer 2). Pure rules above stay untouched;
# everything below composes them with repo calls and owns no SQL of its own.
# ---------------------------------------------------------------------------

import uuid
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.issue import repo
from app.modules.issue.models import Issue
from app.modules.issue.schemas import IssueCreate, IssueStatus, IssueUpdate, LinkCreate, LogCreate
from app.shared.errors import AppError

_MISSING = "资源不存在"


def _overreach() -> AppError:
    return AppError("OVERREACH", _MISSING)


def _owned_property(db: Session, property_id: uuid.UUID, user_id: uuid.UUID):
    from app.modules.planning.models import RentalPlan
    from app.modules.property.models import Property
    from sqlalchemy import select

    row = db.scalar(
        select(Property)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(Property.id == property_id, RentalPlan.user_id == user_id)
    )
    if row is None:
        raise _overreach()
    return row


def _owned_issue(db: Session, issue_id: uuid.UUID, user_id: uuid.UUID) -> Issue:
    row = repo.get_owned_issue(db, issue_id, user_id)
    if row is None:
        raise _overreach()
    return row


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_issue(
    db: Session,
    user_id: uuid.UUID,
    property_id: uuid.UUID,
    payload: IssueCreate,
    *,
    origin: str = "manual",
) -> Issue:
    """ISSUE-02: user-created issues always start tracking with origin=manual."""
    property_row = _owned_property(db, property_id, user_id)
    return repo.insert_issue(
        db,
        property_row.id,
        title=payload.title,
        description=payload.description,
        origin=origin,
        created_by=user_id,
    )


def list_issues(
    db: Session,
    property_id: uuid.UUID,
    user_id: uuid.UUID,
    page: int,
    size: int,
    status: IssueStatus | None = None,
):
    """ISSUE-01: validate optional status, then hand the filter to repo."""
    _owned_property(db, property_id, user_id)
    return repo.list_issues(db, property_id, page, size, status.value if status else None)


def get_issue(db: Session, issue_id: uuid.UUID, user_id: uuid.UUID) -> Issue:
    return _owned_issue(db, issue_id, user_id)


def update_status(db: Session, issue_id: uuid.UUID, user_id: uuid.UUID, payload: IssueUpdate) -> Issue:
    """ISSUE-04: validate transition, mirror timestamps, write a log atomically."""
    _owned_issue(db, issue_id, user_id)
    row = repo.get_issue_for_update(db, issue_id)
    if row is None:
        raise _overreach()
    current = IssueStatus(row.status)
    requested = payload.status
    try:
        check_status_transition(current, requested)
    except IssueRuleError as exc:
        raise AppError("STATE_ILLEGAL", exc.message) from exc
    if current is requested:
        return row
    set_resolved, set_closed = timestamp_targets(requested)
    now = _now()
    repo.apply_status(
        db,
        row,
        status=requested.value,
        resolved_at=now if set_resolved else None,
        closed_at=now if set_closed else None,
    )
    repo.insert_log(
        db,
        row.id,
        content=f"状态变更为 {requested.value}",
        actor_user_id=user_id,
    )
    return row


def append_log(db: Session, issue_id: uuid.UUID, user_id: uuid.UUID, payload: LogCreate):
    """ISSUE-05: append-only log; no UPDATE/DELETE path exists."""
    _owned_issue(db, issue_id, user_id)
    return repo.insert_log(
        db, issue_id, content=payload.content, actor_user_id=user_id
    )


def add_link(db: Session, issue_id: uuid.UUID, user_id: uuid.UUID, payload: LinkCreate):
    """ISSUE-06: validate duplicate + target existence + same-property ownership."""
    issue = _owned_issue(db, issue_id, user_id)
    existing = {
        (LinkTargetType(row.target_type), row.target_id) for row in repo.list_links(db, issue_id)
    }
    try:
        check_link_not_duplicate(existing, payload.target_type, payload.target_id)
    except IssueRuleError as exc:
        raise AppError("STATE_ILLEGAL", exc.message) from exc
    _validate_target(db, issue, user_id, payload.target_type, payload.target_id)
    try:
        return repo.insert_link(
            db,
            issue_id,
            target_type=payload.target_type.value,
            target_id=payload.target_id,
        )
    except IntegrityError as exc:
        raise AppError("STATE_ILLEGAL", "该引用已存在") from exc



def add_claim_link(
    db: Session,
    issue_id: uuid.UUID,
    user_id: uuid.UUID,
    claim_id: uuid.UUID,
    property_id: uuid.UUID,
):
    """Trusted M07 link: the caller has already validated the Claim and its round.

    M09 still owns the issue/link checks: issue ownership, same property, and
    duplicate link protection. This function is internal; the public add_link
    path continues to fail closed for extracted_claim until M07 exposes it.
    """

    issue = _owned_issue(db, issue_id, user_id)
    if issue.property_id != property_id:
        raise _cross_scope()
    existing = {
        (LinkTargetType(row.target_type), row.target_id)
        for row in repo.list_links(db, issue_id)
    }
    try:
        check_link_not_duplicate(
            existing, LinkTargetType.EXTRACTED_CLAIM, claim_id
        )
    except IssueRuleError as exc:
        raise AppError("STATE_ILLEGAL", exc.message) from exc
    try:
        return repo.insert_link(
            db,
            issue_id,
            target_type=LinkTargetType.EXTRACTED_CLAIM.value,
            target_id=claim_id,
        )
    except IntegrityError as exc:
        raise AppError("STATE_ILLEGAL", "该引用已存在") from exc


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "资源不存在")


def _cross_scope() -> AppError:
    """ERROR_CODE_V1 §2: VALIDATION_FAILED is 422 for a rejected field value.

    M09_issue.md §7/§8 calls cross-property links 422; ERROR_CODE_V1 keeps
    OVERREACH(404) only for resources that belong to another user.
    """
    return AppError(
        "VALIDATION_FAILED",
        "依据对象与当前问题不在同一房源/计划",
        details=[{"field": "target_id", "issue": "cross_scope"}],
    )


def _validate_target(
    db: Session,
    issue: Issue,
    user_id: uuid.UUID,
    target_type: LinkTargetType,
    target_id: uuid.UUID,
) -> None:
    """Check target existence and same-property ownership (where possible).

    ERROR_CODE_V1 §2:
    - genuinely missing target -> NOT_FOUND(404);
    - target exists but belongs to another user -> OVERREACH(404);
    - target belongs to this user but is in another property/plan -> 422.
    """
    from sqlalchemy import select

    from app.modules.archive.item_models import InformationItem
    from app.modules.archive.models import Material
    from app.modules.planning.models import RentalPlan
    from app.modules.property.models import Property

    if target_type is LinkTargetType.INFORMATION_ITEM:
        row = db.scalar(select(InformationItem).where(InformationItem.id == target_id))
        if row is None:
            raise _not_found()
        # Raises OVERREACH if the target property belongs to another user.
        _owned_property(db, row.property_id, user_id)
        if row.property_id != issue.property_id:
            raise _cross_scope()
        return
    if target_type is LinkTargetType.MATERIAL:
        # materials has plan_id, not property_id: compare through the owning plan.
        row = db.scalar(
            select(Material).where(Material.id == target_id, Material.deleted_at.is_(None))
        )
        if row is None:
            raise _not_found()
        plan = db.scalar(
            select(RentalPlan).where(
                RentalPlan.id == row.plan_id,
                RentalPlan.user_id == user_id,
            )
        )
        if plan is None:
            raise _overreach()
        issue_plan_id = db.scalar(
            select(Property.plan_id).where(Property.id == issue.property_id)
        )
        if row.plan_id != issue_plan_id:
            raise _cross_scope()
        return
    if target_type is LinkTargetType.VIEWING_RECORD:
        from app.modules.viewing.models import ViewingRecord

        row = db.scalar(select(ViewingRecord).where(ViewingRecord.id == target_id))
        if row is None:
            raise _not_found()
        _owned_property(db, row.property_id, user_id)
        if row.property_id != issue.property_id:
            raise _cross_scope()
        return
    # extracted_claim / verification_item have no tables until M07/M08. Fail
    # closed with the existing 422 validation envelope; replace with real
    # target validation when those modules land.
    raise AppError(
        "VALIDATION_FAILED",
        "请求参数不正确",
        details=[{"field": "target_type", "issue": "not_supported"}],
    )


class IssueQuery:
    """Read-only issue queries for other modules."""

    @staticmethod
    def open_count(db, property_id: UUID, user_id: UUID) -> int:
        """Return the tracking issue count for an owned property.

        The caller owns the transaction; this query never writes or commits.
        """

        _owned_property(db, property_id, user_id)
        return repo.count_open(db, property_id)
