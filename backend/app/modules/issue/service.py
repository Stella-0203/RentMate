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
