"""Pure D-100 eligibility and D-102 Claim alignment rules.

This module performs no I/O and never decides that a Claim is associated with an
Item. The query adapter in ``queries.py`` supplies Claim/Item snapshots.
"""

import re
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal, Sequence

from app.modules.extraction.schemas import (
    AlignmentCandidate,
    ClaimAlignmentView,
    ClaimEligibilityView,
)

_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")
_TRUE = frozenset({"true", "是", "yes"})
_FALSE = frozenset({"false", "否", "no"})
_EXCLUDED_HINT = "档案信息待确认，无法对照"


@dataclass(frozen=True)
class AlignmentClaim:
    claim_id: uuid.UUID
    property_id: uuid.UUID
    source_kind: Literal["communication", "viewing_observation"]
    source_id: uuid.UUID
    content: str
    target_item_code: str | None
    target_item_name: str | None
    condition_label: str | None


@dataclass(frozen=True)
class AlignmentItem:
    item_id: uuid.UUID
    property_id: uuid.UUID
    item_code: str | None
    name: str
    category: str
    nature: str
    value_type: str
    value_text: str | None
    value_number: float | None
    value_bool: bool | None
    condition_label: str | None
    confirm_status: str
    has_open_difference: bool


def normalize_text(value: str | None) -> str:
    """Whitespace/case normalization used for exact, non-fuzzy comparison."""

    if value is None:
        return ""
    return " ".join(value.split()).casefold()


def target_key(
    code: str | None,
    name: str | None,
    condition_label: str | None,
) -> tuple[str, str, str] | None:
    """Stable claim target identity for source-revision matching.

    A formal code wins. Without a code, an exact normalized name is required.
    A missing target hint returns None; callers must fail closed rather than
    guessing from content.
    """

    normalized_condition = normalize_text(condition_label)
    normalized_code = normalize_text(code)
    if normalized_code:
        return ("code", normalized_code, normalized_condition)
    normalized_name = normalize_text(name)
    if normalized_name:
        return ("name", normalized_name, normalized_condition)
    return None


def derive_claim_eligibility(
    *,
    claim_id: uuid.UUID,
    disposition: str,
    claim_type: str,
    resulting_item_id: uuid.UUID | None,
    item_status: str | None,
) -> ClaimEligibilityView:
    """D-100 derivation. Incomplete/invalid states fail closed to ``none``."""

    if disposition == "archived":
        if resulting_item_id is None:
            return _eligibility(claim_id, "none", False, "missing_item")
        if item_status == "confirmed":
            return _eligibility(claim_id, "archive", True, "item_confirmed")
        if item_status == "excluded":
            return _eligibility(
                claim_id,
                "none",
                False,
                "item_excluded",
                excluded_hint=True,
                display_hint=_EXCLUDED_HINT,
            )
        if item_status == "pending":
            return _eligibility(claim_id, "none", False, "item_pending")
        if item_status == "recheck":
            return _eligibility(claim_id, "none", False, "item_recheck")
        if item_status is None:
            return _eligibility(claim_id, "none", False, "item_missing")
        return _eligibility(claim_id, "none", False, "item_status_invalid")

    if disposition == "kept":
        if claim_type == "commitment":
            return _eligibility(claim_id, "communication_claim", True, "kept_commitment")
        if claim_type in {"condition", "open_question"}:
            return _eligibility(claim_id, "none", False, "kept_non_commitment")
        return _eligibility(claim_id, "none", False, "claim_type_invalid")

    if disposition in {"issue_created", "issue_linked", "ignored", "pending"}:
        return _eligibility(claim_id, "none", False, f"disposition_{disposition}")

    return _eligibility(claim_id, "none", False, "disposition_invalid")


class ClaimAligner:
    """D-102 suggestion engine. It never writes or picks an association."""

    @staticmethod
    def align(
        claim: AlignmentClaim,
        items: Sequence[AlignmentItem],
        eligibility: ClaimEligibilityView,
    ) -> ClaimAlignmentView:
        if eligibility.participation == "none":
            return ClaimAlignmentView(
                claim_id=claim.claim_id,
                source_kind=claim.source_kind,
                source_id=claim.source_id,
                eligibility=eligibility,
                status="not_eligible",
                candidates=[],
                reason=eligibility.reason,
            )

        candidates = [
            item
            for item in items
            if item.property_id == claim.property_id and item.confirm_status != "excluded"
        ]
        code = normalize_text(claim.target_item_code)
        name = normalize_text(claim.target_item_name)
        condition = normalize_text(claim.condition_label)

        if code:
            matching = [item for item in candidates if normalize_text(item.item_code) == code]
            if not matching:
                return _alignment(claim, eligibility, "no_match", [], "target_code_not_found")
            exact = [item for item in matching if normalize_text(item.condition_label) == condition]
            if not exact:
                return _alignment(
                    claim,
                    eligibility,
                    "candidates",
                    _candidates(claim, matching, content_only=False),
                    "condition_mismatch",
                )
            if len(exact) > 1:
                return _alignment(
                    claim,
                    eligibility,
                    "ambiguous",
                    _candidates(claim, exact, content_only=False),
                    "multiple_candidates",
                )
            return _alignment(
                claim,
                eligibility,
                "matched",
                _candidates(claim, exact, content_only=False),
                None,
                suggested_item_id=exact[0].item_id,
            )

        if name:
            matching = [item for item in candidates if normalize_text(item.name) == name]
            if not matching:
                return _alignment(claim, eligibility, "no_match", [], "target_name_not_found")
            exact = [item for item in matching if normalize_text(item.condition_label) == condition]
            if not exact:
                return _alignment(
                    claim,
                    eligibility,
                    "candidates",
                    _candidates(claim, matching, content_only=False),
                    "condition_mismatch",
                )
            if len(exact) > 1:
                return _alignment(
                    claim,
                    eligibility,
                    "ambiguous",
                    _candidates(claim, exact, content_only=False),
                    "multiple_candidates",
                )
            return _alignment(
                claim,
                eligibility,
                "matched",
                _candidates(claim, exact, content_only=False),
                None,
                suggested_item_id=exact[0].item_id,
            )

        content_matches = []
        for item in candidates:
            matched = _content_matches(claim.content, item)
            if matched:
                content_matches.append(item)
        if not content_matches:
            return _alignment(claim, eligibility, "no_match", [], "no_target_hint")
        if len(content_matches) > 1:
            return _alignment(
                claim,
                eligibility,
                "ambiguous",
                _candidates(claim, content_matches, content_only=True),
                "multiple_content_candidates",
            )
        return _alignment(
            claim,
            eligibility,
            "candidates",
            _candidates(claim, content_matches, content_only=True),
            "content_only",
        )


def _eligibility(
    claim_id: uuid.UUID,
    participation: Literal["archive", "communication_claim", "none"],
    available: bool,
    reason: str,
    *,
    excluded_hint: bool = False,
    display_hint: str | None = None,
) -> ClaimEligibilityView:
    return ClaimEligibilityView(
        claim_id=claim_id,
        participation=participation,
        available_for_verification=available,
        excluded_hint=excluded_hint,
        reason=reason,
        display_hint=display_hint,
    )


def _alignment(
    claim: AlignmentClaim,
    eligibility: ClaimEligibilityView,
    status: Literal["matched", "candidates", "ambiguous", "no_match", "not_eligible"],
    candidates: list[AlignmentCandidate],
    reason: str | None,
    *,
    suggested_item_id: uuid.UUID | None = None,
) -> ClaimAlignmentView:
    return ClaimAlignmentView(
        claim_id=claim.claim_id,
        source_kind=claim.source_kind,
        source_id=claim.source_id,
        eligibility=eligibility,
        status=status,
        candidates=candidates,
        suggested_item_id=suggested_item_id,
        reason=reason,
    )


def _candidates(
    claim: AlignmentClaim,
    items: Sequence[AlignmentItem],
    *,
    content_only: bool,
) -> list[AlignmentCandidate]:
    result: list[AlignmentCandidate] = []
    condition = normalize_text(claim.condition_label)
    code = normalize_text(claim.target_item_code)
    name = normalize_text(claim.target_item_name)
    for item in items:
        reasons: list[str] = []
        if code and normalize_text(item.item_code) == code:
            reasons.append("code_exact")
        if name and normalize_text(item.name) == name:
            reasons.append("name_exact")
        if normalize_text(item.condition_label) != condition and (code or name):
            reasons.append("condition_mismatch")
        content_match = _content_matches(claim.content, item)
        if content_match:
            reasons.append("content_exact")
        if content_only:
            reasons.append("content_only")
        result.append(
            AlignmentCandidate(
                item_id=item.item_id,
                item_code=item.item_code,
                name=item.name,
                category=item.category,
                nature=item.nature,
                value_type=item.value_type,
                condition_label=item.condition_label,
                confirm_status=item.confirm_status,
                has_open_difference=item.has_open_difference,
                match_reasons=reasons,
                content_match=content_match,
                eligible_for_archive=(
                    item.confirm_status in {"pending", "confirmed"}
                    and not item.has_open_difference
                ),
            )
        )
    return result


def _content_matches(claim_content: str, item: AlignmentItem) -> bool | None:
    """Exact normalized comparison; no fuzzy/text similarity fallback."""

    claim_text = normalize_text(claim_content)
    if not claim_text:
        return False
    if item.value_type == "number":
        number = _parse_number(claim_text)
        if number is None or item.value_number is None:
            return False
        return Decimal(str(item.value_number)).quantize(Decimal("0.0001")) == number
    if item.value_type == "boolean":
        if item.value_bool is None:
            return False
        if claim_text in _TRUE:
            return item.value_bool is True
        if claim_text in _FALSE:
            return item.value_bool is False
        return False
    if item.value_text is None:
        return False
    return normalize_text(item.value_text) == claim_text


def _parse_number(value: str) -> Decimal | None:
    if not _NUMBER.fullmatch(value):
        return None
    try:
        return Decimal(value).quantize(Decimal("0.0001"))
    except (InvalidOperation, ValueError):
        return None
