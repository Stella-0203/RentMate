"""organize_observation handler. The model is injected. This module does not commit."""

import uuid
from collections.abc import Mapping
from typing import Any, Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.execution import HandlerResult, Renew, failure_detail
from app.modules.agent.evidence import resolve_locator
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.llm import AgentContext
from app.modules.agent.prompting import compose_context_text
from app.modules.agent.schemas import CandidateLocator, Claims
from app.domain.constants import FORMAL_ITEM_CATALOG
from app.modules.archive.item_schemas import EffectiveValueView
from app.modules.archive.items_service import effective_values
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.viewing.schemas import ViewingDTO
from app.modules.viewing.service import get_viewing
from app.shared.errors import AppError

_TARGET_INVALID = "target invalid"


def _audit(result: object) -> dict[str, object]:
    return {
        "model": getattr(result, "model", None),
        "prompt_version": getattr(result, "prompt_version", None),
        "tokens_in": getattr(result, "tokens_in", None),
        "tokens_out": getattr(result, "tokens_out", None),
        "latency_ms": getattr(result, "latency_ms", None),
        "finish_reason": getattr(result, "finish_reason", None),
        "truncated": getattr(result, "truncated", False),
        "empty_content": getattr(result, "empty_content", False),
        "raw_candidate_count": getattr(result, "raw_candidate_count", None),
        "schema_candidate_count": getattr(result, "schema_candidate_count", None),
        "schema_error": getattr(result, "schema_error", None),
        "schema_error_count": getattr(result, "schema_error_count", None),
        "primary_failure": getattr(result, "primary_failure", None),
        "repair_blocked_by": getattr(result, "repair_blocked_by", None),
        "repair_blocked_by_budget": getattr(result, "repair_blocked_by_budget", False),
        "repair_attempted": getattr(result, "repair_attempted", False),
        "json_parse_status": getattr(result, "json_parse_status", None),
        "schema_validation_status": getattr(result, "schema_validation_status", None),
    }


class OrganizeCallback(Protocol):
    """Receive filtered claims. The caller owns the transaction and does not commit."""

    def __call__(self, db: Session, user: CurrentUser, job: ClaimedJob, claims: Claims) -> None: ...


def make_organize_observation_handler(
    factory: sessionmaker[Session],
    gateway: AgentGateway,
):
    """Read one viewing through M05, then call the injected gateway."""

    def handle(
        job: ClaimedJob,
        payload: Mapping[str, Any],
        _source_text: str,
        _renew: Renew,
    ) -> HandlerResult:
        viewing_id = _agreed_viewing_id(job, payload)
        if viewing_id is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        loaded = _read_viewing(factory, job.user_id, viewing_id)
        if loaded is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        record, values = loaded
        evidence = _observation_text(record)
        if not record.observations:
            return HandlerResult(action="success", output=Claims(claims=[]), evidence_text=evidence)
        result = gateway.execute(
            AgentContext(
                task_type="organize_observation",
                text=compose_context_text(
                    "organize_observation", model_text(record, values)
                ),
            ),
            renew=_renew,
            job=job,
        )
        if not result.ok or not isinstance(result.output, Claims):
            code = result.failure or "server_error"
            return HandlerResult(
                action="failure",
                error_code=code,
                last_error=failure_detail(result, code),
                retryable=result.retryable,
                **_audit(result),
            )
        return HandlerResult(
            action="success",
            output=_with_observation_sources(record, result.output),
            evidence_text=evidence,
            locators_verified=True,
            **_audit(result),
        )

    return handle


def _with_observation_sources(record: ViewingDTO, claims: Claims) -> Claims:
    """Attach the trusted observation matching each excerpt.

    The model output is never trusted for a source id. An excerpt that occurs
    in exactly one observation gets that id; no match or an ambiguous match
    leaves it None (M07 persistence rejects an unbound viewing claim).
    """
    attached = []
    for claim in claims.claims:
        excerpt = claim.excerpt.strip()
        matches = [
            observation
            for observation in record.observations
            if excerpt and excerpt in observation.content
        ]
        if len(matches) == 1:
            observation = matches[0]
            attached.append(
                claim.model_copy(
                    update={
                        "source_observation_id": observation.id,
                        "locator": resolve_locator(
                            claim.locator, observation.content, claim.excerpt
                        ),
                    }
                )
            )
        else:
            # No reliable single observation source: never keep model offsets.
            attached.append(
                claim.model_copy(
                    update={
                        "source_observation_id": None,
                        "locator": CandidateLocator(page=claim.locator.page),
                    }
                )
            )
    return Claims(claims=attached)


def bind_organize_callback(callback: OrganizeCallback):
    """Adapt the organize callback to the execution framework's result callback."""

    def deliver(db: Session, job: ClaimedJob, output: object) -> None:
        if not isinstance(output, Claims):
            raise RuntimeError("organize callback expected claims")
        user = _current_user(db, job.user_id)
        if user is None:
            raise AppError("OVERREACH", "资源不存在")
        callback(db, user, job, output)

    return deliver


def _agreed_viewing_id(job: ClaimedJob, payload: Mapping[str, Any]) -> uuid.UUID | None:
    if job.task_type != "organize_observation" or job.target_type != "viewing_record":
        return None
    if "viewing_record_id" not in payload:
        return job.target_id
    raw = payload.get("viewing_record_id")
    if not isinstance(raw, str):
        return None
    try:
        parsed = uuid.UUID(raw)
    except ValueError:
        return None
    if parsed != job.target_id:
        return None
    return parsed


def load_viewing_context(
    db: Session,
    user: CurrentUser,
    viewing_id: uuid.UUID,
) -> tuple[ViewingDTO, list[EffectiveValueView]] | None:
    """Read one owned viewing and its effective values without writing."""

    try:
        record = get_viewing(db, user, viewing_id)
        values = effective_values(db, user, [record.property_id])
    except AppError:
        return None
    return record, values


def _read_viewing(
    factory: sessionmaker[Session],
    user_id: uuid.UUID,
    viewing_id: uuid.UUID,
) -> tuple[ViewingDTO, list[EffectiveValueView]] | None:
    session = factory()
    try:
        user = _current_user(session, user_id)
        if user is None:
            session.rollback()
            return None
        loaded = load_viewing_context(session, user, viewing_id)
        session.rollback()
        return loaded
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _observation_text(record: ViewingDTO) -> str:
    return "\n".join(observation.content for observation in record.observations)


def model_text(record: ViewingDTO, values: list[EffectiveValueView]) -> str:
    """Model input without internal identifiers; source ids are bound after output."""

    lines = [
        "看房记录",
        f"remark: {record.remark or ''}",
        "观察",
    ]
    for observation in record.observations:
        lines.append(observation.content)
    lines.append("正式事项目录")
    for item in FORMAL_ITEM_CATALOG:
        lines.append(
            " ".join(
                (
                    f"item_code={item.item_code}",
                    f"name={item.name}",
                    f"category={item.category}",
                    f"nature={item.nature}",
                    f"value_type={item.value_type}",
                )
            )
        )
    lines.append("已有信息")
    for item in values:
        lines.append(
            " ".join(
                (
                    f"name={item.name}",
                    f"confirm_status={item.confirm_status}",
                    f"has_open_difference={item.has_open_difference}",
                    f"effective={item.effective}",
                    f"value_text={item.value_text or ''}",
                    f"category={item.category}",
                    f"nature={item.nature}",
                )
            )
        )
    return "\n".join(lines)


def _current_user(db: Session, user_id: uuid.UUID) -> CurrentUser | None:
    row = db.get(User, user_id)
    if row is None:
        return None
    return CurrentUser(
        id=row.id,
        email=row.email,
        display_name=row.display_name,
        role=row.role,
        created_at=row.created_at,
    )


# Backward-compatible private alias used by existing callers/tests.
_model_text = model_text
