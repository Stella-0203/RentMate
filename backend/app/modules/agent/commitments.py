"""extract_commitments handler. The communication source and model are injected.

This module does not commit. Production uses M06CommunicationSource; the fake
source remains test-only. Field names on the fake source belong to that test
double, not to an M06 contract.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.execution import HandlerResult, Renew, failure_detail
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.llm import AgentContext
from app.modules.agent.models import AgentJob
from app.modules.agent.prompting import compose_context_text
from app.modules.agent.schemas import Claims
from app.domain.constants import FORMAL_ITEM_CATALOG
from app.modules.archive.items_service import effective_values
from app.modules.communication.queries import CommunicationQuery
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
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
_VERSION_KEY = "communication_version_id"


@dataclass(frozen=True)
class CommunicationLocator:
    """Source location supplied to the model. This is not an M06 field."""

    label: str
    detail: str


@dataclass(frozen=True)
class CommunicationValueSummary:
    """Existing property value supplied as a relation hint, not as evidence."""

    name: str
    summary: str


@dataclass(frozen=True)
class CommunicationVersionContext:
    """Read model for one communication version."""

    version_text: str
    locators: tuple[CommunicationLocator, ...]
    value_summaries: tuple[CommunicationValueSummary, ...]


class CommunicationSource(Protocol):
    """Read one communication version for a user. Missing/foreign versions return None."""

    def load(
        self,
        user_id: uuid.UUID,
        version_id: uuid.UUID,
    ) -> CommunicationVersionContext | None: ...


class FakeCommunicationSource:
    """In-memory communication versions. Test-only; not a production source."""

    def __init__(self, versions: Mapping[uuid.UUID, CommunicationVersionContext]) -> None:
        self._versions = dict(versions)

    def load(
        self,
        _user_id: uuid.UUID,
        version_id: uuid.UUID,
    ) -> CommunicationVersionContext | None:
        return self._versions.get(version_id)


def load_communication_context(
    db: Session,
    user: CurrentUser,
    version_id: uuid.UUID,
) -> CommunicationVersionContext | None:
    """Read one immutable owned communication version and its value hints."""

    try:
        view = CommunicationQuery.get_version(db, user.id, version_id)
        summaries = tuple(
            CommunicationValueSummary(item.name, _value_summary(item))
            for item in effective_values(db, user, [view.property_id])
        )
    except AppError:
        return None
    return CommunicationVersionContext(view.content, (), summaries)


class M06CommunicationSource:
    """Production source backed by M06's ownership-checked version query."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    def load(
        self,
        user_id: uuid.UUID,
        version_id: uuid.UUID,
    ) -> CommunicationVersionContext | None:
        session = self._factory()
        try:
            user_row = session.get(User, user_id)
            if user_row is None:
                session.rollback()
                return None
            user = CurrentUser(
                id=user_row.id,
                email=user_row.email,
                display_name=user_row.display_name,
                role=user_row.role,
                created_at=user_row.created_at,
            )
            loaded = load_communication_context(session, user, version_id)
            session.rollback()
            return loaded
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def _value_summary(item: object) -> str:
    if getattr(item, "value_text", None) is not None:
        value = str(item.value_text)
    elif getattr(item, "value_number", None) is not None:
        value = str(item.value_number)
    elif getattr(item, "value_bool", None) is not None:
        value = "是" if item.value_bool else "否"
    else:
        value = "无值"
    parts = [value]
    if getattr(item, "value_unit", None):
        parts.append(str(item.value_unit))
    if getattr(item, "condition_label", None):
        parts.append(f"（{item.condition_label}）")
    parts.append(f"status={item.confirm_status}")
    return " ".join(parts)


def make_extract_commitments_handler(source: CommunicationSource, gateway: AgentGateway):
    """Read one fake communication version, then call the injected gateway."""

    def handle(
        job: ClaimedJob,
        payload: Mapping[str, Any],
        _source_text: str,
        _renew: Renew,
    ) -> HandlerResult:
        version_id = _agreed_version_id(job, payload)
        if version_id is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        loaded = source.load(job.user_id, version_id)
        if loaded is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        evidence = loaded.version_text
        if not evidence.strip():
            return HandlerResult(
                action="success",
                output=Claims(claims=[]),
                evidence_text=evidence,
            )
        result = gateway.execute(
            AgentContext(
                task_type="extract_commitments",
                text=compose_context_text("extract_commitments", caller_text(loaded)),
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
            output=_without_observation_sources(result.output),
            evidence_text=evidence,
            **_audit(result),
        )

    return handle


def _without_observation_sources(claims: Claims) -> Claims:
    """Communication claims never carry a viewing observation id."""
    return Claims(
        claims=[
            claim.model_copy(update={"source_observation_id": None})
            for claim in claims.claims
        ]
    )


def save_commitment_result(db: Session, job: ClaimedJob, output: object) -> None:
    """Store the filtered claims on this job. The caller owns the transaction.

    ``output`` is the value the execution framework passes after L2. This
    function does not commit and does not write a business table.
    """

    if not isinstance(output, Claims):
        raise RuntimeError("commitment callback expected claims")
    row = db.get(AgentJob, job.id)
    if row is None:
        raise RuntimeError("commitment job was not found")
    row.result_json = output.model_dump(mode="json")
    db.flush()


def _agreed_version_id(job: ClaimedJob, payload: Mapping[str, Any]) -> uuid.UUID | None:
    if job.task_type != "extract_commitments" or job.target_type != "communication_version":
        return None
    if _VERSION_KEY not in payload:
        return job.target_id
    raw = payload.get(_VERSION_KEY)
    if not isinstance(raw, str):
        return None
    try:
        parsed = uuid.UUID(raw)
    except ValueError:
        return None
    if parsed != job.target_id:
        return None
    return parsed


def caller_text(loaded: CommunicationVersionContext) -> str:
    lines = ["沟通版本全文", loaded.version_text, "来源定位"]
    for item in loaded.locators:
        lines.append(f"label={item.label} detail={item.detail}")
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
    lines.append("物业现有值")
    for item in loaded.value_summaries:
        lines.append(f"name={item.name} summary={item.summary}")
    return "\n".join(lines)
