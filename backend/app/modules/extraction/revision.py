"""M07-D2 explicit same-target source revision.

M07 only revises an archived Item when the current communication version
contains an explicit Claim with the same reliable target key and a different
text/enum value. The absence of a target in a new extraction is *not* evidence
that the target disappeared: extraction can be incomplete, and M07 must not
convert an Agent omission into a user fact.

M07 never writes Item/Assertion/baseline/history directly. It calls M04's
existing ``apply_source_revision`` inside the caller's transaction.
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.modules.archive import items_service as archive_items
from app.modules.archive.recheck_service import SourceRevision, apply_source_revision
from app.modules.extraction import repo
from app.modules.extraction.alignment import (
    derive_claim_eligibility,
    normalize_text,
    target_key,
)
from app.modules.extraction.models import ExtractedClaim
from app.modules.identity.schemas import CurrentUser
from app.shared.errors import AppError


def reconcile_communication_revision(
    db: Session,
    user: CurrentUser,
    *,
    job_id: uuid.UUID,
    record_id: uuid.UUID,
    current_version_id: uuid.UUID,
    new_claims: Sequence[ExtractedClaim],
) -> int:
    """Apply explicit same-target content revisions for the current version.

    Returns the number of M04 revisions attempted. Missing, ambiguous,
    untargeted, or non-identified new claims are ignored; this function never
    infers a disappearance or retraction from what the Agent did not extract.
    """

    old_claims = [
        claim
        for claim in repo.claims_for_communication_record(db, record_id)
        if claim.agent_job_id != job_id
        and claim.disposition == "archived"
        and claim.resulting_item_id is not None
        and claim.communication_version_id is not None
        and claim.communication_version_id != current_version_id
    ]
    if not old_claims:
        return 0

    new_by_key: dict[tuple[str, str, str], list[ExtractedClaim]] = defaultdict(list)
    for claim in new_claims:
        key = target_key(claim.target_item_code, claim.target_item_name, claim.condition_label)
        if key is not None:
            new_by_key[key].append(claim)

    applied = 0
    for old in old_claims:
        old_key = target_key(old.target_item_code, old.target_item_name, old.condition_label)
        if old_key is None:
            # No reliable target identity: fail closed, never use text similarity.
            continue

        new_matches = new_by_key.get(old_key, [])
        if len(new_matches) != 1:
            # Absent target: no disappearance inference. Multiple candidates:
            # ambiguous target, do not choose one.
            continue

        item = _old_item(db, user, old)
        if item is None:
            continue

        if item.value_type not in {"text", "enum"}:
            # No reliable typed Claim value for number/boolean revisions.
            continue

        new = new_matches[0]
        if normalize_text(new.content) == normalize_text(item.value_text):
            continue

        baseline = _old_baseline(old, item)
        if baseline is None:
            continue

        apply_source_revision(
            db,
            user,
            item.id,
            SourceRevision(
                assertion_id=baseline.id,
                content_text=new.content,
                unit=item.value_unit,
                condition_label=new.condition_label,
                excerpt=new.excerpt,
                communication_version_id=current_version_id,
            ),
        )
        applied += 1
    return applied


def _old_item(
    db: Session,
    user: CurrentUser,
    old: ExtractedClaim,
):
    try:
        item = archive_items.get_item(db, user, old.resulting_item_id)
    except AppError:
        return None
    if item.property_id != old.property_id:
        return None
    # D-100: only a confirmed Item has archive identity. Excluded/recheck/pending
    # are skipped rather than silently treated as current facts.
    eligibility = derive_claim_eligibility(
        claim_id=old.id,
        disposition=old.disposition,
        claim_type=old.claim_type,
        resulting_item_id=old.resulting_item_id,
        item_status=item.confirm_status,
    )
    if eligibility.participation != "archive":
        return None
    return item


def _old_baseline(old: ExtractedClaim, item) -> object | None:
    """Find the Item baseline assertion carried by this old Claim's version."""

    for assertion in item.assertions:
        if not assertion.is_baseline:
            continue
        if assertion.source_type != "communication":
            continue
        if assertion.carrier_id != old.communication_version_id:
            continue
        return assertion
    return None
