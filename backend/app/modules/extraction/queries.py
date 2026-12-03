"""Current-round queries over persisted jobs and claims.

M07-A's ClaimRoundQuery stays the pure decision function; this module only
loads real AgentJob rows and delegates the selection to it.
"""

import uuid

from sqlalchemy.orm import Session

from app.modules.agent.models import AgentJob
from app.modules.archive import items_service as archive_items
from app.modules.communication.queries import CommunicationQuery
from app.modules.extraction.alignment import (
    AlignmentClaim,
    AlignmentItem,
    ClaimAligner,
    derive_claim_eligibility,
)
from app.modules.extraction.domain import ClaimRoundQuery, ClaimSource, JobRound
from app.modules.extraction.models import ExtractedClaim
from app.modules.extraction.repo import (
    claims_for_communication_record,
    claims_for_job,
    claims_for_viewing_record,
    jobs_for_source,
)
from app.modules.extraction.schemas import (
    ClaimAlignmentView,
    ClaimEligibilityView,
    ClaimPage,
    ClaimView,
)
from app.modules.identity.schemas import CurrentUser
from app.modules.viewing.queries import ViewingQuery
from app.shared.errors import AppError

_TASK_TYPE = {
    "communication": "extract_commitments",
    "viewing_observation": "organize_observation",
}
_TARGET_TYPE = {
    "communication": "communication_version",
    "viewing_observation": "viewing_record",
}
_DISPOSITIONS = frozenset(
    {"pending", "archived", "issue_created", "issue_linked", "kept", "ignored"}
)


class ClaimQuery:
    @staticmethod
    def current_job(db: Session, source: ClaimSource) -> JobRound | None:
        """Load real jobs for this source, then use the M07-A pure rule."""

        task_type = _TASK_TYPE[source.source_type]
        target_type = _TARGET_TYPE[source.source_type]
        target_id = source.current_version_id if source.source_type == "communication" else source.source_id
        rows = jobs_for_source(
            db,
            task_type=task_type,
            target_type=target_type,
            target_id=target_id,
        )
        rounds = [
            JobRound(
                id=row.id,
                property_id=source.property_id,
                task_type=row.task_type,
                target_type=row.target_type,
                target_id=row.target_id,
                status=row.status,
                created_at=row.created_at,
                finished_at=row.finished_at,
            )
            for row in rows
        ]
        return ClaimRoundQuery.current_job(source, rounds)

    @staticmethod
    def current_claims(db: Session, source: ClaimSource) -> list[ExtractedClaim]:
        job = ClaimQuery.current_job(db, source)
        if job is None:
            return []
        return claims_for_job(db, job.id)

    @staticmethod
    def eligibility_for_claim(
        db: Session,
        user: CurrentUser,
        claim: ExtractedClaim,
    ) -> ClaimEligibilityView:
        """Read the Claim's Item status through M04 and derive D-100."""

        item_status = None
        if claim.disposition == "archived" and claim.resulting_item_id is not None:
            try:
                item = archive_items.get_item(db, user, claim.resulting_item_id)
                item_status = item.confirm_status
            except AppError:
                item_status = None
        return derive_claim_eligibility(
            claim_id=claim.id,
            disposition=claim.disposition,
            claim_type=claim.claim_type,
            resulting_item_id=claim.resulting_item_id,
            item_status=item_status,
        )

    @staticmethod
    def alignment_for_claim(
        db: Session,
        user: CurrentUser,
        claim: ExtractedClaim,
    ) -> ClaimAlignmentView:
        """Read-only M07-D1 alignment; never writes or persists an association."""

        eligibility = ClaimQuery.eligibility_for_claim(db, user, claim)
        source_id = claim.communication_version_id or claim.viewing_observation_id
        if source_id is None:
            raise AppError("VALIDATION_FAILED", "请求参数不正确")
        snapshot = AlignmentClaim(
            claim_id=claim.id,
            property_id=claim.property_id,
            source_kind=claim.source_type,
            source_id=source_id,
            content=claim.content,
            target_item_code=claim.target_item_code,
            target_item_name=claim.target_item_name,
            condition_label=claim.condition_label,
        )
        if eligibility.participation == "none":
            return ClaimAligner.align(snapshot, [], eligibility)
        values = archive_items.effective_values(db, user, [claim.property_id])
        items = [
            AlignmentItem(
                item_id=item.id,
                property_id=item.property_id,
                item_code=item.item_code,
                name=item.name,
                category=item.category,
                nature=item.nature,
                value_type=item.value_type,
                value_text=item.value_text,
                value_number=item.value_number,
                value_bool=item.value_bool,
                condition_label=item.condition_label,
                confirm_status=item.confirm_status,
                has_open_difference=item.has_open_difference,
            )
            for item in values
        ]
        return ClaimAligner.align(snapshot, items, eligibility)

    @staticmethod
    def communication_page(
        db: Session,
        user: CurrentUser,
        record_id: uuid.UUID,
        *,
        disposition: str | None = None,
        job_id: uuid.UUID | None = None,
        include_history: bool = False,
        version_id: uuid.UUID | None = None,
    ) -> ClaimPage:
        """Claim list for one communication record.

        Default is the current version's current successful round. History is
        explicitly requested; a version id selects one historical version.
        """

        _check_disposition(disposition)
        current = CommunicationQuery.get_current_version(db, user.id, record_id)
        source = ClaimSource(
            source_type="communication",
            property_id=current.property_id,
            source_id=record_id,
            current_version_id=current.id,
        )
        current_job = ClaimQuery.current_job(db, source)
        if version_id is not None:
            version = CommunicationQuery.get_version(
                db, user.id, version_id, record_id=record_id
            )
            claims = [
                claim
                for claim in claims_for_communication_record(db, record_id)
                if claim.communication_version_id == version.id
            ]
            claims.reverse()
        elif include_history:
            claims = claims_for_communication_record(db, record_id)
            claims.reverse()
        else:
            claims = claims_for_job(db, current_job.id) if current_job is not None else []
        return _page(
            db,
            user,
            claims,
            current_job,
            property_id=current.property_id,
            disposition=disposition,
            job_id=job_id,
        )

    @staticmethod
    def viewing_page(
        db: Session,
        user: CurrentUser,
        record_id: uuid.UUID,
        *,
        disposition: str | None = None,
        job_id: uuid.UUID | None = None,
        include_history: bool = False,
    ) -> ClaimPage:
        """Claim list for one viewing record; history is opt-in."""

        _check_disposition(disposition)
        context = ViewingQuery.get_record_context(db, user.id, record_id)
        source = ClaimSource(
            source_type="viewing_observation",
            property_id=context.property_id,
            source_id=record_id,
        )
        current_job = ClaimQuery.current_job(db, source)
        if include_history:
            claims = claims_for_viewing_record(db, record_id)
            claims.reverse()
        else:
            claims = claims_for_job(db, current_job.id) if current_job is not None else []
        return _page(
            db,
            user,
            claims,
            current_job,
            property_id=context.property_id,
            disposition=disposition,
            job_id=job_id,
        )


def _check_disposition(disposition: str | None) -> None:
    if disposition is not None and disposition not in _DISPOSITIONS:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "disposition", "issue": "invalid"}],
        )


def _page(
    db: Session,
    user: CurrentUser,
    claims: list[ExtractedClaim],
    current_job: JobRound | None,
    *,
    property_id: uuid.UUID,
    disposition: str | None,
    job_id: uuid.UUID | None,
) -> ClaimPage:
    selected = [
        claim
        for claim in claims
        if claim.property_id == property_id
        and (disposition is None or claim.disposition == disposition)
        and (job_id is None or claim.agent_job_id == job_id)
    ]
    return ClaimPage(
        items=[
            _claim_view(db, user, claim, current_job) for claim in selected
        ],
        total=len(selected),
        current_job_id=current_job.id if current_job is not None else None,
    )


def _claim_view(
    db: Session,
    user: CurrentUser,
    claim: ExtractedClaim,
    current_job: JobRound | None,
) -> ClaimView:
    eligibility = ClaimQuery.eligibility_for_claim(db, user, claim)
    source_id = claim.communication_version_id or claim.viewing_observation_id
    if source_id is None:
        raise AppError("STATE_ILLEGAL", "历史提取轮次只读")
    return ClaimView(
        id=claim.id,
        property_id=claim.property_id,
        claim_type=claim.claim_type,
        content=claim.content,
        excerpt=claim.excerpt,
        content_modified=claim.original_content is not None,
        disposition=claim.disposition,
        source_kind=claim.source_type,
        source_id=source_id,
        resulting_item_id=claim.resulting_item_id,
        resulting_issue_id=claim.resulting_issue_id,
        available_for_verification=eligibility.available_for_verification,
        target_item_code=claim.target_item_code,
        target_item_name=claim.target_item_name,
        condition_label=claim.condition_label,
        agent_job_id=claim.agent_job_id,
        created_at=claim.created_at,
        current_round=bool(current_job is not None and claim.agent_job_id == current_job.id),
    )
