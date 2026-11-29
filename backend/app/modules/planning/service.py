"""Planning business rules as pure functions (no database access).

Layer-1 unit-testable per 03_测试方案与用例 §3 (rules without a database).
Database orchestration (repo.py, transaction wiring) lands with migration
batch 0002 together with the requirements table.

Error mapping: RequirementRuleError -> HTTP 409 STATE_ILLEGAL
(ERROR_CODE_V1 §2); field validation lives in schemas.py and maps to 422.
"""

from app.modules.planning.schemas import RequirementStatus


class RequirementRuleError(Exception):
    """A requirement state change that the contract does not allow.

    The API layer catches this and answers 409 STATE_ILLEGAL.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def check_requirement_editable(status: RequirementStatus) -> None:
    """Any modification of a deleted requirement is illegal (01 doc §4.2: 409)."""
    if status is RequirementStatus.DELETED:
        raise RequirementRuleError("deleted requirement cannot be modified")


def check_status_transition(
    current: RequirementStatus, requested: RequirementStatus | None
) -> None:
    """Validate a PATCH status change. Contract §2.2 REQ-03.

    Allowed: no status field (plain modification), active -> shelved, or the
    same status repeated. Everything else is rejected:
    - shelved -> active: shelving is one-way this sprint (409);
    - shelved -> deleted / active -> deleted: deletion goes through
      DELETE /requirements/{rid} (REQ-04), never PATCH.
    """
    check_requirement_editable(current)
    if requested is None or requested is current:
        return
    if current is RequirementStatus.ACTIVE and requested is RequirementStatus.SHELVED:
        return
    if current is RequirementStatus.SHELVED and requested is RequirementStatus.ACTIVE:
        raise RequirementRuleError("shelved requirement cannot be reactivated")
    raise RequirementRuleError(
        "use DELETE /requirements/{rid} for deletion, not PATCH"
    )


def is_effective(status: RequirementStatus) -> bool:
    """Whether a requirement feeds NEW checklists and comparisons.

    M02 spec §7: shelved and deleted are excluded from new generations while
    historical results are never rewritten (TC-REQ-02).
    """
    return status is RequirementStatus.ACTIVE
