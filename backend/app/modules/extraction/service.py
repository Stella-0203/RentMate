"""M07 Claim persistence and M07-C disposition orchestration.

The caller owns the transaction. M07 writes extracted_claims only; archive
writes go through M04, issue writes through M09, and both stay in the caller's
transaction.
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.schemas import Claims
from app.modules.agent.models import AgentJob
from app.modules.archive import items_service as archive_items
from app.modules.archive.item_schemas import (
    ArchiveClaimInput,
    ArchiveClaimValue,
    ArchiveNewItem,
)
from app.modules.communication.queries import CommunicationQuery
from app.modules.extraction.alignment import derive_claim_eligibility
from app.modules.extraction.domain import ClaimSource
from app.modules.extraction.models import ExtractedClaim
from app.modules.extraction.queries import ClaimQuery
from app.modules.extraction.revision import reconcile_communication_revision
from app.modules.extraction.schemas import (
    ArchiveDisposeIn,
    ClaimDisposeOut,
    OtherDisposeIn,
)
from app.modules.extraction import repo
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.issue import service as issue_service
from app.modules.issue.schemas import IssueCreate
from app.modules.viewing.queries import ViewingQuery
from app.modules.viewing.service import get_viewing
from app.shared.errors import AppError

_INVALID = "请求参数不正确"


@dataclass(frozen=True)
class PersistResult:
    created: int
    skipped: int


@dataclass(frozen=True)
class SourceContext:
    source_type: Literal["communication", "viewing_observation"]
    property_id: uuid.UUID
    carrier_id: uuid.UUID
    observation_ids: frozenset[uuid.UUID] | None
    record_id: uuid.UUID | None = None
    current_version_id: uuid.UUID | None = None
    is_current: bool = False


@dataclass(frozen=True)
class _Prepared:
    claim_type: str
    content: str
    content_hash: str
    excerpt: str
    locator: dict[str, Any] | None
    confidence: Decimal | None
    uncertainty_note: str | None
    target_item_code: str | None
    target_item_name: str | None
    condition_label: str | None
    communication_version_id: uuid.UUID | None
    viewing_observation_id: uuid.UUID | None


def persist_from_job(db: Session, job: ClaimedJob, output: object) -> PersistResult:
    """Persist one job's filtered Claims in the caller's transaction."""
    if not isinstance(output, Claims):
        raise RuntimeError("claim persistence expected Claims")
    context = _source_context(db, job)
    prepared = [_prepare(claim, context) for claim in output.claims]

    created = 0
    skipped = 0
    for item in prepared:
        if repo.claim_by_job_hash(db, job.id, item.content_hash) is not None:
            skipped += 1
            continue
        row = ExtractedClaim(
            property_id=context.property_id,
            source_type=context.source_type,
            communication_version_id=item.communication_version_id,
            viewing_observation_id=item.viewing_observation_id,
            claim_type=item.claim_type,
            content=item.content,
            original_content=None,
            excerpt=item.excerpt,
            locator=item.locator,
            confidence=item.confidence,
            uncertainty_note=item.uncertainty_note,
            target_item_code=item.target_item_code,
            target_item_name=item.target_item_name,
            condition_label=item.condition_label,
            disposition="pending",
            agent_job_id=job.id,
            content_hash=item.content_hash,
            dedupe_key=None,
        )
        nested = db.begin_nested()
        try:
            repo.add_claim(db, row)
            nested.commit()
            created += 1
        except IntegrityError:
            nested.rollback()
            if repo.claim_by_job_hash(db, job.id, item.content_hash) is None:
                raise
            skipped += 1

    if (
        context.source_type == "communication"
        and context.is_current
        and context.record_id is not None
        and context.current_version_id is not None
    ):
        user = _current_user(db, job.user_id)
        reconcile_communication_revision(
            db,
            user,
            job_id=job.id,
            record_id=context.record_id,
            current_version_id=context.current_version_id,
            new_claims=repo.claims_for_job(db, job.id),
        )
    return PersistResult(created, skipped)


# The frozen M07 callback name. Python code may use either spelling.
persistFromJob = persist_from_job


_ACTION_DISPOSITION = {
    "create_issue": "issue_created",
    "link_issue": "issue_linked",
    "keep": "kept",
    "ignore": "ignored",
}
_HISTORICAL = "历史提取轮次只读"
_ILLEGAL = "当前状态不允许该操作"


def dispose(
    db: Session,
    user: CurrentUser,
    claim_id: uuid.UUID,
    payload: object,
) -> ClaimDisposeOut:
    """M07-C dispose. The caller owns the transaction; this never commits."""
    claim = _lock_claim_for_disposition(db, user, claim_id)
    if isinstance(payload, ArchiveDisposeIn):
        _dispose_archive(db, user, claim, payload)
    elif isinstance(payload, OtherDisposeIn):
        _dispose_other(db, user, claim, payload)
    else:
        raise AppError("VALIDATION_FAILED", _INVALID)
    return _claim_out(db, user, claim)


def _lock_claim_for_disposition(
    db: Session,
    user: CurrentUser,
    claim_id: uuid.UUID,
) -> ExtractedClaim:
    initial = repo.get_owned_claim(db, claim_id, user.id)
    if initial is None:
        raise AppError("OVERREACH", "资源不存在")

    source = _resolve_source(db, user, initial, for_update=True)
    claim = repo.claim_for_update(db, claim_id)
    if claim is None:
        raise AppError("OVERREACH", "资源不存在")
    if (
        claim.property_id != initial.property_id
        or claim.source_type != initial.source_type
        or claim.communication_version_id != initial.communication_version_id
        or claim.viewing_observation_id != initial.viewing_observation_id
    ):
        raise AppError("STATE_ILLEGAL", _HISTORICAL)
    if claim.property_id != source.property_id:
        raise AppError("STATE_ILLEGAL", _HISTORICAL)

    current = ClaimQuery.current_job(db, source)
    if current is None or claim.agent_job_id != current.id:
        raise AppError("STATE_ILLEGAL", _HISTORICAL)
    return claim


def _resolve_source(
    db: Session,
    user: CurrentUser,
    claim: ExtractedClaim,
    *,
    for_update: bool,
) -> ClaimSource:
    if claim.source_type == "communication":
        version_id = claim.communication_version_id
        if version_id is None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        version = CommunicationQuery.get_version(db, user.id, version_id)
        if version.property_id != claim.property_id:
            raise AppError("OVERREACH", "资源不存在")
        current = CommunicationQuery.get_current_version(
            db, user.id, version.record_id, for_update=for_update
        )
        if current.property_id != claim.property_id:
            raise AppError("OVERREACH", "资源不存在")
        if current.id != version_id:
            raise AppError("STATE_ILLEGAL", _HISTORICAL)
        return ClaimSource(
            source_type="communication",
            property_id=current.property_id,
            source_id=current.record_id,
            current_version_id=current.id,
        )

    if claim.source_type == "viewing_observation":
        observation_id = claim.viewing_observation_id
        if observation_id is None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        context = ViewingQuery.get_observation_context(
            db, user.id, observation_id, for_update=for_update
        )
        if context.property_id != claim.property_id:
            raise AppError("OVERREACH", "资源不存在")
        return ClaimSource(
            source_type="viewing_observation",
            property_id=context.property_id,
            source_id=context.viewing_record_id,
        )

    raise AppError("VALIDATION_FAILED", _INVALID)


def _dispose_archive(
    db: Session,
    user: CurrentUser,
    claim: ExtractedClaim,
    payload: ArchiveDisposeIn,
) -> None:
    if claim.disposition == "archived":
        if claim.resulting_assertion_id is None:
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
        if payload.content is not None and payload.content != claim.content:
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
        _call_archive(db, user, claim, payload)
        return
    if claim.disposition != "pending":
        raise AppError("STATE_ILLEGAL", _ILLEGAL)

    result = _call_archive(db, user, claim, payload)
    _apply_content(claim, payload.content)
    now = _now()
    claim.resulting_item_id = result.item.id
    claim.resulting_assertion_id = result.assertion_id
    claim.resulting_issue_id = None
    claim.disposition = "archived"
    claim.disposed_by = user.id
    claim.disposed_at = now
    claim.updated_at = now


def _call_archive(
    db: Session,
    user: CurrentUser,
    claim: ExtractedClaim,
    payload: ArchiveDisposeIn,
) -> object:
    expected = payload.expected_item_version
    if payload.target_item_id is not None and expected is None:
        item = archive_items.get_item(db, user, payload.target_item_id)
        expected = item.version

    new_item = None
    if payload.new_item is not None:
        new_item = ArchiveNewItem(**payload.new_item.model_dump())
    archive_payload = ArchiveClaimInput(
        claim_id=claim.id,
        property_id=claim.property_id,
        source_type=claim.source_type,
        communication_version_id=claim.communication_version_id,
        viewing_observation_id=claim.viewing_observation_id,
        claim_type=claim.claim_type,
        content=claim.content,
        excerpt=claim.excerpt,
        locator=claim.locator,
        condition_label=None if new_item is not None else claim.condition_label,
        target_item_id=payload.target_item_id,
        new_item=new_item,
        final_value=ArchiveClaimValue(**payload.value.model_dump()),
        expected_item_version=expected,
        confirm_replace=payload.confirm_replace,
        asserted_by=user.id,
    )
    return archive_items.archive_claim(db, user, archive_payload)


def _dispose_other(
    db: Session,
    user: CurrentUser,
    claim: ExtractedClaim,
    payload: OtherDisposeIn,
) -> None:
    target_disposition = _ACTION_DISPOSITION[payload.action]
    if claim.disposition != "pending":
        if claim.disposition != target_disposition:
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
        if payload.content is not None and payload.content != claim.content:
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
        if payload.action == "link_issue" and payload.issue_id != claim.resulting_issue_id:
            raise AppError("STATE_ILLEGAL", _ILLEGAL)
        return

    if payload.action == "create_issue":
        try:
            issue = issue_service.create_issue(
                db,
                user.id,
                claim.property_id,
                IssueCreate(
                    title=payload.content if payload.content is not None else claim.content,
                    description=claim.excerpt,
                ),
                origin="claim",
            )
        except ValidationError as exc:
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "content", "issue": "invalid"}],
            ) from exc
        # Same transaction as Issue creation and Claim disposition: any failure
        # here rolls back the Issue, its evidence link and the Claim update.
        issue_service.add_claim_link(
            db, issue.id, user.id, claim.id, claim.property_id
        )
        resulting_issue_id = issue.id
    elif payload.action == "link_issue":
        if claim.source_type != "communication":
            raise AppError(
                "VALIDATION_FAILED",
                "看房条目不能关联问题",
                details=[{"field": "action", "issue": "invalid"}],
            )
        if payload.issue_id is None:
            raise AppError("VALIDATION_FAILED", _INVALID)
        issue_service.add_claim_link(
            db, payload.issue_id, user.id, claim.id, claim.property_id
        )
        resulting_issue_id = payload.issue_id
    else:
        resulting_issue_id = None

    _apply_content(claim, payload.content)
    now = _now()
    claim.resulting_item_id = None
    claim.resulting_assertion_id = None
    claim.resulting_issue_id = resulting_issue_id
    claim.disposition = target_disposition
    claim.disposed_by = user.id
    claim.disposed_at = now
    claim.updated_at = now


def _apply_content(claim: ExtractedClaim, content: str | None) -> None:
    if content is None or content == claim.content:
        return
    if claim.original_content is None:
        claim.original_content = claim.content
    claim.content = content
    claim.updated_at = _now()


def _claim_out(
    db: Session,
    user: CurrentUser,
    claim: ExtractedClaim,
) -> ClaimDisposeOut:
    item_status = None
    if claim.disposition == "archived" and claim.resulting_item_id is not None:
        try:
            item = archive_items.get_item(db, user, claim.resulting_item_id)
            item_status = item.confirm_status
        except AppError:
            item_status = None
    eligibility = derive_claim_eligibility(
        claim_id=claim.id,
        disposition=claim.disposition,
        claim_type=claim.claim_type,
        resulting_item_id=claim.resulting_item_id,
        item_status=item_status,
    )
    available = eligibility.available_for_verification
    source_id = claim.communication_version_id or claim.viewing_observation_id
    if source_id is None:
        raise AppError("STATE_ILLEGAL", _ILLEGAL)
    return ClaimDisposeOut(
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
        available_for_verification=available,
        target_item_code=claim.target_item_code,
        target_item_name=claim.target_item_name,
        condition_label=claim.condition_label,
        agent_job_id=claim.agent_job_id,
        created_at=claim.created_at,
        current_round=True,
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _source_context(db: Session, job: ClaimedJob) -> SourceContext:
    row = db.get(AgentJob, job.id)
    if row is None:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "job", "issue": "missing"}])
    if (
        row.user_id != job.user_id
        or row.task_type != job.task_type
        or row.target_type != job.target_type
        or row.target_id != job.target_id
    ):
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "job", "issue": "mismatch"}])
    payload = row.payload if isinstance(row.payload, dict) else {}

    if job.task_type == "extract_commitments":
        if job.target_type != "communication_version":
            raise AppError("VALIDATION_FAILED", _INVALID)
        _payload_id_matches(payload, "communication_version_id", job.target_id)
        view = CommunicationQuery.get_version(db, job.user_id, job.target_id)
        current = CommunicationQuery.get_current_version(
            db, job.user_id, view.record_id, for_update=True
        )
        if current.property_id != view.property_id:
            raise AppError("OVERREACH", "资源不存在")
        return SourceContext(
            source_type="communication",
            property_id=view.property_id,
            carrier_id=view.id,
            observation_ids=None,
            record_id=view.record_id,
            current_version_id=current.id,
            is_current=current.id == view.id,
        )

    if job.task_type == "organize_observation":
        if job.target_type != "viewing_record":
            raise AppError("VALIDATION_FAILED", _INVALID)
        _payload_id_matches(payload, "viewing_record_id", job.target_id)
        user = _current_user(db, job.user_id)
        ViewingQuery.lock_record(db, job.user_id, job.target_id)
        record = get_viewing(db, user, job.target_id)
        return SourceContext(
            source_type="viewing_observation",
            property_id=record.property_id,
            carrier_id=record.id,
            observation_ids=frozenset(observation.id for observation in record.observations),
        )

    raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "task_type", "issue": "invalid"}])


def _payload_id_matches(payload: dict[str, Any], key: str, expected: uuid.UUID) -> None:
    """Validate a present payload id; an absent id uses the job target."""
    if key not in payload or payload[key] is None:
        return
    try:
        supplied = uuid.UUID(str(payload[key]))
    except (TypeError, ValueError, AttributeError) as exc:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": key, "issue": "invalid"}]) from exc
    if supplied != expected:
        raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": key, "issue": "mismatch"}])


def _current_user(db: Session, user_id: uuid.UUID) -> CurrentUser:
    row = db.get(User, user_id)
    if row is None:
        raise AppError("OVERREACH", "资源不存在")
    return CurrentUser(
        id=row.id,
        email=row.email,
        display_name=row.display_name,
        role=row.role,
        created_at=row.created_at,
    )


def _prepare(claim: object, context: SourceContext) -> _Prepared:
    claim_type = str(getattr(claim, "claim_type", ""))
    content = str(getattr(claim, "content", ""))
    excerpt = str(getattr(claim, "excerpt", ""))
    if not claim_type or not content or not excerpt:
        raise AppError("VALIDATION_FAILED", _INVALID)

    observation_id = getattr(claim, "source_observation_id", None)
    if context.source_type == "communication":
        if observation_id is not None:
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "source_observation_id", "issue": "invalid"}],
            )
        communication_id = context.carrier_id
        viewing_id = None
    else:
        if not isinstance(observation_id, uuid.UUID) or observation_id not in context.observation_ids:
            raise AppError(
                "VALIDATION_FAILED",
                _INVALID,
                details=[{"field": "source_observation_id", "issue": "invalid"}],
            )
        communication_id = None
        viewing_id = observation_id

    locator = getattr(claim, "locator", None)
    if locator is not None and hasattr(locator, "model_dump"):
        locator = locator.model_dump(mode="json")
    elif not isinstance(locator, dict):
        locator = None

    confidence_value = getattr(claim, "confidence", None)
    confidence = None
    if confidence_value is not None:
        confidence = Decimal(str(confidence_value))
        if not confidence.is_finite() or confidence < 0 or confidence > 1:
            raise AppError("VALIDATION_FAILED", _INVALID, details=[{"field": "confidence", "issue": "invalid"}])

    return _Prepared(
        claim_type=claim_type,
        content=content,
        content_hash=_content_hash(claim_type, content),
        excerpt=excerpt,
        locator=locator,
        confidence=confidence,
        uncertainty_note=getattr(claim, "uncertainty_note", None),
        target_item_code=getattr(claim, "target_item_code", None),
        target_item_name=getattr(claim, "target_item_name", None),
        condition_label=getattr(claim, "condition_label", None),
        communication_version_id=communication_id,
        viewing_observation_id=viewing_id,
    )


def _content_hash(claim_type: str, content: str) -> str:
    normalized = " ".join(content.split())
    return hashlib.sha256(f"{claim_type}\0{normalized}".encode("utf-8")).hexdigest()
