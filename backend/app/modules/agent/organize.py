"""organize_observation handler. The model is injected. This module does not commit."""

import uuid
from collections.abc import Mapping
from typing import Any, Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.execution import HandlerResult
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.llm import AgentContext
from app.modules.agent.schemas import Claims
from app.modules.archive.item_schemas import EffectiveValueView
from app.modules.archive.items_service import effective_values
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.viewing.schemas import ViewingDTO
from app.modules.viewing.service import get_viewing
from app.shared.errors import AppError

_TARGET_INVALID = "target invalid"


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
        _renew: object,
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
            AgentContext(task_type="organize_observation", text=_model_text(record, values))
        )
        if not result.ok or result.output is None:
            code = result.failure or "server_error"
            return HandlerResult(action="failure", error_code=code, last_error=code)
        return HandlerResult(action="success", output=result.output, evidence_text=evidence)

    return handle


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
        try:
            record = get_viewing(session, user, viewing_id)
            values = effective_values(session, user, [record.property_id])
        except AppError:
            session.rollback()
            return None
        session.rollback()
        return record, values
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _observation_text(record: ViewingDTO) -> str:
    return "\n".join(observation.content for observation in record.observations)


def _model_text(record: ViewingDTO, values: list[EffectiveValueView]) -> str:
    lines = [
        "看房记录",
        f"id: {record.id}",
        f"property_id: {record.property_id}",
        f"remark: {record.remark or ''}",
        "观察",
    ]
    for observation in record.observations:
        lines.append(f"observation_id: {observation.id}")
        lines.append(observation.content)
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
