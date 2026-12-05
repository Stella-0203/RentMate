"""Pure D-100/D-102 tests; no database or writes."""

import uuid

import pytest

from app.modules.extraction.alignment import (
    AlignmentClaim,
    AlignmentItem,
    ClaimAligner,
    derive_claim_eligibility,
    normalize_text,
)

PROPERTY = uuid.uuid4()
CLAIM = uuid.uuid4()
SOURCE = uuid.uuid4()


def _item(
    *,
    item_id: uuid.UUID | None = None,
    item_code: str | None = "rent_monthly",
    name: str = "月租金",
    value_type: str = "number",
    value_text: str | None = None,
    value_number: float | None = 4200,
    value_bool: bool | None = None,
    condition: str | None = None,
    status: str = "confirmed",
    open_difference: bool = False,
) -> AlignmentItem:
    return AlignmentItem(
        item_id=item_id or uuid.uuid4(),
        property_id=PROPERTY,
        item_code=item_code,
        name=name,
        category="cost",
        nature="fact",
        value_type=value_type,
        value_text=value_text,
        value_number=value_number,
        value_bool=value_bool,
        condition_label=condition,
        confirm_status=status,
        has_open_difference=open_difference,
    )


def _claim(
    *,
    code: str | None = "rent_monthly",
    name: str | None = None,
    condition: str | None = None,
    content: str = "4200",
) -> AlignmentClaim:
    return AlignmentClaim(
        claim_id=CLAIM,
        property_id=PROPERTY,
        source_kind="communication",
        source_id=SOURCE,
        content=content,
        target_item_code=code,
        target_item_name=name,
        condition_label=condition,
    )


def _eligibility(
    disposition: str = "archived",
    claim_type: str = "commitment",
    resulting_item_id: uuid.UUID | None = None,
    item_status: str | None = "confirmed",
):
    return derive_claim_eligibility(
        claim_id=CLAIM,
        disposition=disposition,
        claim_type=claim_type,
        resulting_item_id=resulting_item_id or uuid.uuid4(),
        item_status=item_status,
    )


def test_archived_confirmed_is_archive_identity() -> None:
    eligibility = _eligibility()
    assert eligibility.participation == "archive"
    assert eligibility.available_for_verification is True
    assert eligibility.reason == "item_confirmed"
    assert eligibility.excluded_hint is False


def test_normalize_text_trims_collapses_casefolds_and_keeps_internal_space() -> None:
    assert normalize_text(None) == ""
    assert normalize_text("  含  物业费 \n") == "含 物业费"
    assert normalize_text("含 物业费") == "含 物业费"
    assert normalize_text("含\t物业费") == "含 物业费"
    assert normalize_text("含物业费") == "含物业费"
    assert normalize_text("Rent Included") == "rent included"
    assert normalize_text("RENT INCLUDED") == "rent included"
    # The presence of an internal space is significant.
    assert normalize_text("含 物业费") != normalize_text("含物业费")


def test_kept_commitment_is_communication_claim() -> None:
    eligibility = _eligibility(disposition="kept", claim_type="commitment")
    assert eligibility.participation == "communication_claim"
    assert eligibility.available_for_verification is True
    assert eligibility.reason == "kept_commitment"


@pytest.mark.parametrize(
    ("disposition", "claim_type"),
    [
        ("kept", "condition"),
        ("issue_created", "commitment"),
        ("issue_linked", "commitment"),
        ("ignored", "commitment"),
        ("pending", "commitment"),
    ],
)
def test_other_dispositions_are_not_eligible(disposition: str, claim_type: str) -> None:
    eligibility = _eligibility(disposition=disposition, claim_type=claim_type)
    assert eligibility.participation == "none"
    assert eligibility.available_for_verification is False


def test_excluded_archived_has_explicit_hint_and_no_eligibility() -> None:
    eligibility = _eligibility(item_status="excluded")
    assert eligibility.participation == "none"
    assert eligibility.available_for_verification is False
    assert eligibility.excluded_hint is True
    assert eligibility.display_hint == "档案信息待确认，无法对照"


def test_incomplete_and_invalid_states_fail_closed() -> None:
    for status in ("pending", "recheck", "missing", "unknown"):
        eligibility = _eligibility(item_status=None if status == "missing" else status)
        assert eligibility.participation == "none"
    missing = derive_claim_eligibility(
        claim_id=CLAIM,
        disposition="archived",
        claim_type="commitment",
        resulting_item_id=None,
        item_status="confirmed",
    )
    assert missing.participation == "none"
    invalid = _eligibility(disposition="unknown")
    assert invalid.participation == "none"


def test_code_match_is_matched_and_explained() -> None:
    item = _item()
    result = ClaimAligner.align(_claim(), [item], _eligibility())
    assert result.status == "matched"
    assert result.suggested_item_id == item.item_id
    assert result.candidates[0].match_reasons == ["code_exact", "content_exact"]
    assert result.candidates[0].eligible_for_archive is True


def test_name_only_match_works_without_code() -> None:
    item = _item(item_code=None)
    claim = _claim(code=None, name="月租金")
    result = ClaimAligner.align(claim, [item], _eligibility())
    assert result.status == "matched"
    assert result.suggested_item_id == item.item_id
    assert "name_exact" in result.candidates[0].match_reasons


def test_content_only_returns_candidates_not_a_unique_decision() -> None:
    item = _item(item_code=None, name="租金", value_type="text", value_text="可谈", value_number=None)
    claim = _claim(code=None, name=None, content="可谈")
    result = ClaimAligner.align(claim, [item], _eligibility())
    assert result.status == "candidates"
    assert result.suggested_item_id is None
    assert result.reason == "content_only"
    assert result.candidates[0].content_match is True


def test_condition_exact_is_required_and_eligible_state_is_independent_of_match() -> None:
    item = _item(condition="整租")
    claim = _claim(condition="整租")
    matched = ClaimAligner.align(claim, [item], _eligibility())
    assert matched.status == "matched"
    assert matched.eligibility.participation == "archive"
    assert "condition_mismatch" not in matched.candidates[0].match_reasons

    no_match = ClaimAligner.align(
        _claim(code=None, name=None, content="完全不匹配"),
        [_item(item_code=None, name="别的")],
        _eligibility(),
    )
    assert no_match.status == "no_match"
    assert no_match.eligibility.participation == "archive"


def test_condition_mismatch_does_not_force_a_match() -> None:
    item = _item(condition="合租")
    claim = _claim(condition="整租")
    result = ClaimAligner.align(claim, [item], _eligibility())
    assert result.status == "candidates"
    assert result.suggested_item_id is None
    assert "condition_mismatch" in result.candidates[0].match_reasons


def test_multiple_content_candidates_are_ambiguous() -> None:
    first = _item(item_code=None, name="租金甲", value_type="text", value_text="可谈", value_number=None)
    second = _item(item_code=None, name="租金乙", value_type="text", value_text="可谈", value_number=None)
    result = ClaimAligner.align(
        _claim(code=None, name=None, content="可谈"), [first, second], _eligibility()
    )
    assert result.status == "ambiguous"
    assert result.suggested_item_id is None
    assert len(result.candidates) == 2


def test_multiple_same_target_candidates_are_ambiguous() -> None:
    first = _item()
    second = _item()
    result = ClaimAligner.align(_claim(), [first, second], _eligibility())
    assert result.status == "ambiguous"
    assert result.suggested_item_id is None
    assert len(result.candidates) == 2


def test_no_candidate_and_unknown_code_are_no_match() -> None:
    no_items = ClaimAligner.align(_claim(), [], _eligibility())
    assert no_items.status == "no_match"
    assert no_items.candidates == []
    unknown = ClaimAligner.align(_claim(code="not_in_catalog"), [_item()], _eligibility())
    assert unknown.status == "no_match"
    assert unknown.reason == "target_code_not_found"


def test_empty_hints_without_content_match_are_no_match() -> None:
    item = _item(value_type="text", value_text="其他", value_number=None)
    claim = _claim(code=None, name=None, content="没有匹配")
    result = ClaimAligner.align(claim, [item], _eligibility())
    assert result.status == "no_match"
    assert result.reason == "no_target_hint"


def test_ineligible_claim_does_not_enter_alignment() -> None:
    item = _item()
    eligibility = _eligibility(disposition="pending")
    result = ClaimAligner.align(_claim(), [item], eligibility)
    assert result.status == "not_eligible"
    assert result.candidates == []
    assert result.suggested_item_id is None


def test_excluded_archived_alignment_returns_pending_hint() -> None:
    result = ClaimAligner.align(
        _claim(), [_item(status="excluded")], _eligibility(item_status="excluded")
    )
    assert result.status == "not_eligible"
    assert result.eligibility.excluded_hint is True
    assert result.eligibility.display_hint == "档案信息待确认，无法对照"


def test_different_sources_do_not_share_a_revision_decision() -> None:
    item = _item()
    claim_a = _claim()
    claim_b = AlignmentClaim(
        claim_id=uuid.uuid4(),
        property_id=PROPERTY,
        source_kind="viewing_observation",
        source_id=uuid.uuid4(),
        content="4200",
        target_item_code="rent_monthly",
        target_item_name=None,
        condition_label=None,
    )
    a = ClaimAligner.align(claim_a, [item], _eligibility())
    b = ClaimAligner.align(claim_b, [item], _eligibility())
    assert a.source_kind == "communication"
    assert b.source_kind == "viewing_observation"
    assert a.source_id != b.source_id
    assert a.status == b.status == "matched"


def test_non_archive_eligible_item_is_not_archive_target() -> None:
    recheck = _item(status="recheck")
    open_diff = _item(status="confirmed", open_difference=True)
    result = ClaimAligner.align(_claim(), [recheck, open_diff], _eligibility())
    assert result.status == "ambiguous"
    assert all(not candidate.eligible_for_archive for candidate in result.candidates)
