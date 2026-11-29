"""Layer-1 unit tests for issue rules and schemas (no database).

Expectations from API_CONTRACT_V1 §2.8 (transition text) and §3.10 (DTO),
ENUM_DICTIONARY_V1 §9, phase-4 §3.7, the M09 module spec, and TC-ISS-01 in
03_测试方案与用例 §7.7.
"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.issue.schemas import (
    IssueCreate,
    IssueStatus,
    IssueUpdate,
    LinkCreate,
    LinkTargetType,
    LogCreate,
)
from app.modules.issue.service import (
    IssueRuleError,
    check_link_not_duplicate,
    check_status_transition,
    is_open,
    timestamp_targets,
)


# --- status transitions (contract §2.8 / TC-ISS-01) --------------------------


def test_tracking_to_resolved_is_allowed() -> None:
    check_status_transition(IssueStatus.TRACKING, IssueStatus.RESOLVED)


def test_tracking_to_closed_unresolved_is_allowed() -> None:
    check_status_transition(IssueStatus.TRACKING, IssueStatus.CLOSED_UNRESOLVED)


def test_resolved_reopens_to_tracking() -> None:
    check_status_transition(IssueStatus.RESOLVED, IssueStatus.TRACKING)


def test_resolved_cannot_become_closed_unresolved() -> None:
    # The D-49 core: closing is not resolving.
    with pytest.raises(IssueRuleError):
        check_status_transition(IssueStatus.RESOLVED, IssueStatus.CLOSED_UNRESOLVED)


def test_closed_unresolved_has_no_documented_exit() -> None:
    for target in IssueStatus:
        if target is not IssueStatus.CLOSED_UNRESOLVED:
            with pytest.raises(IssueRuleError):
                check_status_transition(IssueStatus.CLOSED_UNRESOLVED, target)


def test_same_status_patch_is_a_no_op() -> None:
    for status in IssueStatus:
        check_status_transition(status, status)


# --- timestamp mirror (phase-4 §3.7.1 CHECKs) --------------------------------


def test_tracking_clears_both_timestamps() -> None:
    # Also covers reopen: after resolved -> tracking both are NULL again.
    assert timestamp_targets(IssueStatus.TRACKING) == (False, False)


def test_resolved_sets_only_resolved_at() -> None:
    assert timestamp_targets(IssueStatus.RESOLVED) == (True, False)


def test_closed_unresolved_sets_only_closed_at() -> None:
    assert timestamp_targets(IssueStatus.CLOSED_UNRESOLVED) == (False, True)


# --- open issues (M03 overview / M10 comparison read this) -------------------


def test_only_tracking_counts_as_open() -> None:
    assert is_open(IssueStatus.TRACKING)
    assert not is_open(IssueStatus.RESOLVED)
    assert not is_open(IssueStatus.CLOSED_UNRESOLVED)


# --- duplicate links (phase-4 §3.7.2 UNIQUE) ---------------------------------


def test_same_target_cannot_be_linked_twice() -> None:
    target = (LinkTargetType.MATERIAL, uuid4())
    with pytest.raises(IssueRuleError):
        check_link_not_duplicate({target}, target[0], target[1])


def test_different_type_or_id_is_a_new_link() -> None:
    target = (LinkTargetType.MATERIAL, uuid4())
    check_link_not_duplicate({target}, LinkTargetType.MATERIAL, uuid4())
    check_link_not_duplicate({target}, LinkTargetType.EXTRACTED_CLAIM, target[1])


# --- schemas (422 paths) ------------------------------------------------------


def test_create_requires_title() -> None:
    with pytest.raises(ValidationError):
        IssueCreate(title="")
    with pytest.raises(ValidationError):
        IssueCreate(title="x" * 201)  # phase-4 column varchar(200)


def test_create_body_has_no_priority_or_origin() -> None:
    # Contract §3.10: priority is not on the API (field-audit item); origin
    # is server-managed.
    assert set(IssueCreate.model_fields) == {"title", "description"}


def test_update_body_is_status_only() -> None:
    # M09 spec §4: PATCH 仅 {status}.
    assert set(IssueUpdate.model_fields) == {"status"}


def test_update_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        IssueUpdate(status="closed")  # type: ignore[arg-type]


def test_link_rejects_claim_as_storage_code() -> None:
    # ENUM_DICTIONARY_V1 §9: the storage code is extracted_claim, NOT claim.
    with pytest.raises(ValidationError):
        LinkCreate(target_type="claim", target_id=uuid4())  # type: ignore[arg-type]


def test_link_accepts_all_five_documented_targets() -> None:
    for target_type in LinkTargetType:
        link = LinkCreate(target_type=target_type, target_id=uuid4())
        assert link.target_type is target_type


def test_log_content_must_not_be_empty() -> None:
    with pytest.raises(ValidationError):
        LogCreate(content="")
