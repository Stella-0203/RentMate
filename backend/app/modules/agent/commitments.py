"""extract_commitments handler. The communication source and model are injected.

This module does not commit. The success callback writes only agent_jobs.result_json.
Field names on the fake source belong to this test double, not to an M06 contract.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.modules.agent.execution import HandlerResult
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.llm import AgentContext
from app.modules.agent.models import AgentJob
from app.modules.agent.prompting import compose_context_text
from app.modules.agent.schemas import Claims

_TARGET_INVALID = "target invalid"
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
    """Read one communication version. Missing versions return None."""

    def load(self, version_id: uuid.UUID) -> CommunicationVersionContext | None: ...


class FakeCommunicationSource:
    """In-memory communication versions. This is not an M06 service."""

    def __init__(self, versions: Mapping[uuid.UUID, CommunicationVersionContext]) -> None:
        self._versions = dict(versions)

    def load(self, version_id: uuid.UUID) -> CommunicationVersionContext | None:
        return self._versions.get(version_id)


def make_extract_commitments_handler(source: CommunicationSource, gateway: AgentGateway):
    """Read one fake communication version, then call the injected gateway."""

    def handle(
        job: ClaimedJob,
        payload: Mapping[str, Any],
        _source_text: str,
        _renew: object,
    ) -> HandlerResult:
        version_id = _agreed_version_id(job, payload)
        if version_id is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        loaded = source.load(version_id)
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
                text=compose_context_text("extract_commitments", _caller_text(loaded)),
            )
        )
        if not result.ok or not isinstance(result.output, Claims):
            code = result.failure or "server_error"
            return HandlerResult(action="failure", error_code=code, last_error=code)
        return HandlerResult(action="success", output=result.output, evidence_text=evidence)

    return handle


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


def _caller_text(loaded: CommunicationVersionContext) -> str:
    lines = ["沟通版本全文", loaded.version_text, "来源定位"]
    for item in loaded.locators:
        lines.append(f"label={item.label} detail={item.detail}")
    lines.append("物业现有值")
    for item in loaded.value_summaries:
        lines.append(f"name={item.name} summary={item.summary}")
    return "\n".join(lines)
