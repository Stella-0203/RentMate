"""extract_material handler. The model is injected. This module does not commit."""

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.execution import HandlerResult, Renew, failure_detail
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.jobs import ClaimedJob, load_job_payload
from app.modules.agent.llm import AgentContext
from app.modules.agent.prompting import compose_context_text
from app.modules.agent.schemas import MaterialCandidates
from app.modules.archive.context import build_context
from app.modules.archive.item_schemas import EffectiveValueView, ExtractContext
from app.modules.archive.items_service import (
    MaterialPersistResult,
    mark_extraction_failed,
    persist_material_candidates,
)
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


def make_extract_material_handler(
    factory: sessionmaker[Session],
    gateway: AgentGateway,
):
    """Build the handler. It reads M04 context, then calls the injected gateway."""

    def handle(
        job: ClaimedJob,
        payload: Mapping[str, Any],
        _source_text: str,
        _renew: Renew,
    ) -> HandlerResult:
        material_id = _agreed_material_id(job, payload)
        if material_id is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        property_id = _payload_property_id(payload)
        if property_id is False:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        context = _read_context(factory, job.user_id, material_id, property_id)
        if context is None or not context.text_present or not context.text:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        if len(context.property_ids) != 1:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        prompted = compose_context_text("extract_material", caller_text(context))
        result = gateway.execute(
            AgentContext(task_type="extract_material", text=prompted),
            renew=_renew,
            job=job,
        )
        if not result.ok or result.output is None:
            code = result.failure or "server_error"
            return HandlerResult(
                action="failure",
                error_code=code,
                last_error=_failure_detail(result, code),
                retryable=result.retryable,
                **_audit(result),
            )
        return HandlerResult(
            action="success",
            output=result.output,
            evidence_text=context.text,
            **_audit(result),
        )

    return handle


def _failure_detail(result: object, code: str) -> str:
    """Backward-compatible wrapper around the shared content-free detail."""

    return failure_detail(result, code)


def caller_text(context: ExtractContext) -> str:
    """Assemble the caller-supplied slots after the prompt.

    The material body is repeated here only as model input. The handler passes
    the original body back as ``evidence_text`` so prompt text, catalog entries,
    and existing values never become evidence.
    """

    lines = [
        "材料全文",
        context.text or "",
        "来源定位",
        f"material_type={context.material_type}",
        f"title={context.title}",
        f"mime_type={context.mime_type or ''}",
        f"origin={context.origin}",
        f"truncated={'true' if context.truncated else 'false'}",
        f"total_characters={context.total_characters}",
        f"provided_characters={context.provided_characters}",
        "信息项目录",
    ]
    for entry in context.catalog:
        lines.append(
            " ".join(
                (
                    f"item_code={entry.item_code or ''}",
                    f"name={entry.name}",
                    f"category={entry.category}",
                    f"nature={entry.nature}",
                    f"value_type={entry.value_type}",
                )
            )
        )
    lines.append("房源已有值")
    for item in context.values:
        lines.append(_value_line(item))
    return "\n".join(lines)


def _value_line(item: EffectiveValueView) -> str:
    return " ".join(
        (
            f"item_code={item.item_code or ''}",
            f"name={item.name}",
            f"category={item.category}",
            f"nature={item.nature}",
            f"value_type={item.value_type}",
            f"value_text={item.value_text or ''}",
            f"value_number={_number_text(item.value_number)}",
            f"value_bool={_bool_text(item.value_bool)}",
            f"value_unit={item.value_unit or ''}",
            f"condition_label={item.condition_label or ''}",
            f"confirm_status={item.confirm_status}",
            f"has_open_difference={'true' if item.has_open_difference else 'false'}",
            f"effective={'true' if item.effective else 'false'}",
        )
    )


def _number_text(value: float | None) -> str:
    return "" if value is None else str(value)


def _bool_text(value: bool | None) -> str:
    return "" if value is None else ("true" if value else "false")


def persist_extracted_candidates(
    db: Session, job: ClaimedJob, output: object
) -> MaterialPersistResult:
    """Write the filtered candidates. The caller owns the transaction."""

    if not isinstance(output, MaterialCandidates):
        raise RuntimeError("extract callback expected material candidates")
    user = _current_user(db, job.user_id)
    if user is None:
        raise AppError("OVERREACH", "资源不存在")
    payload = load_job_payload(db, job.id)
    property_id = _payload_property_id(payload)
    if property_id is False:
        raise AppError("VALIDATION_FAILED", "请求参数不正确")
    context = build_context(db, user, job.target_id, property_id=property_id)
    if not context.text_present or len(context.property_ids) != 1:
        raise AppError("OVERREACH", "资源不存在")
    return persist_material_candidates(
        db,
        user,
        job.id,
        job.target_id,
        context.property_ids[0],
        output.candidates,
    )


def mark_terminal_extraction_failure(db: Session, job: ClaimedJob) -> None:
    """Mark the material only when it is still one parsed, linked source.

    A missing, deleted, or unlinked material is left unchanged. The caller
    commits this write with the terminal job update.
    """

    user = _current_user(db, job.user_id)
    if user is None:
        return
    try:
        payload = load_job_payload(db, job.id)
        property_id = _payload_property_id(payload)
        if property_id is False:
            return
        context = build_context(db, user, job.target_id, property_id=property_id)
    except AppError:
        return
    if not context.text_present or len(context.property_ids) != 1:
        return
    mark_extraction_failed(db, job.target_id, job.id)


def _payload_property_id(payload: Mapping[str, Any]) -> uuid.UUID | None | bool:
    """None means legacy/no selection; False means a malformed payload."""

    if "property_id" not in payload or payload["property_id"] is None:
        return None
    raw = payload["property_id"]
    if not isinstance(raw, str):
        return False
    try:
        return uuid.UUID(raw)
    except ValueError:
        return False


def _agreed_material_id(job: ClaimedJob, payload: Mapping[str, Any]) -> uuid.UUID | None:
    if job.task_type != "extract_material" or job.target_type != "material":
        return None
    if "material_id" not in payload:
        return job.target_id
    raw = payload.get("material_id")
    if not isinstance(raw, str):
        return None
    try:
        parsed = uuid.UUID(raw)
    except ValueError:
        return None
    if parsed != job.target_id:
        return None
    return parsed


def _read_context(
    factory: sessionmaker[Session],
    user_id: uuid.UUID,
    material_id: uuid.UUID,
    property_id: uuid.UUID | None = None,
) -> ExtractContext | None:
    session = factory()
    try:
        user = _current_user(session, user_id)
        if user is None:
            session.rollback()
            return None
        try:
            context = build_context(session, user, material_id, property_id=property_id)
        except AppError:
            session.rollback()
            return None
        session.rollback()
        return context
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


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
