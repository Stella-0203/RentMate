"""extract_contract_items handler. The contract source and model are injected.

This module does not commit, and it does not write verification tables.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.modules.agent.execution import HandlerResult, Renew, failure_detail
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.llm import AgentContext
from app.modules.agent.prompting import compose_context_text
from app.modules.agent.schemas import ContractItem, ContractItems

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


_MISMATCH = "contract items do not match the formal definitions"


@dataclass(frozen=True)
class ContractItemDefinition:
    """One formal verification item supplied to the model."""

    item_code: str
    name: str
    description: str


@dataclass(frozen=True)
class ContractValueHint:
    """An existing value the model may use to look, not as contract evidence."""

    name: str
    value: str


@dataclass(frozen=True)
class ContractTaskContext:
    """Read model for one verification task. Field names belong to this fake source."""

    contract_text: str
    definitions: tuple[ContractItemDefinition, ...]
    value_hints: tuple[ContractValueHint, ...]


class ContractSource(Protocol):
    """Read one verification task for a user. Missing/foreign tasks return None."""

    def load(
        self,
        user_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> ContractTaskContext | None: ...


class ContractCallback(Protocol):
    """Receive checked items. The caller owns the transaction and does not commit."""

    def __call__(self, db: Session, job: ClaimedJob, items: ContractItems) -> None: ...


FORMAL_CONTRACT_DEFINITIONS: tuple[ContractItemDefinition, ...] = (
    ContractItemDefinition("rent", "租金", "合同约定的租金金额或计算方式。"),
    ContractItemDefinition("deposit", "押金", "合同约定的押金数额及支付条件。"),
    ContractItemDefinition("payment_cycle", "支付周期", "租金的支付周期和支付时间。"),
    ContractItemDefinition("other_fees", "其他费用", "租金和押金以外需要支付的费用。"),
    ContractItemDefinition("lease_term", "租期", "租赁起止时间或租期长度。"),
    ContractItemDefinition("handover", "交付条件", "房屋交付时的条件和标准。"),
    ContractItemDefinition("repair", "维修责任", "维修责任的归属和范围。"),
    ContractItemDefinition("usage_limit", "使用限制", "房屋使用方式或用途限制。"),
    ContractItemDefinition("early_exit", "退租条件", "提前解除合同或退租的条件。"),
    ContractItemDefinition("deposit_refund", "押金退还", "押金退还的条件和方式。"),
)


class FakeContractSource:
    """In-memory verification tasks. This is not an M08 service."""

    def __init__(self, tasks: Mapping[uuid.UUID, ContractTaskContext]) -> None:
        self._tasks = dict(tasks)

    def load(
        self,
        _user_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> ContractTaskContext | None:
        return self._tasks.get(task_id)


def contract_task(
    contract_text: str,
    value_hints: tuple[ContractValueHint, ...] = (),
) -> ContractTaskContext:
    """Build a task context that carries the formal ten definitions."""

    return ContractTaskContext(contract_text, FORMAL_CONTRACT_DEFINITIONS, value_hints)


def make_extract_contract_items_handler(source: ContractSource, gateway: AgentGateway):
    """Read one fake verification task, then call the injected gateway."""

    def handle(
        job: ClaimedJob,
        payload: Mapping[str, Any],
        _source_text: str,
        _renew: Renew,
    ) -> HandlerResult:
        task_id = _agreed_task_id(job, payload)
        if task_id is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        loaded = source.load(job.user_id, task_id)
        if loaded is None:
            return HandlerResult(action="cancel", last_error=_TARGET_INVALID)
        evidence = loaded.contract_text
        if not evidence.strip():
            return HandlerResult(
                action="success",
                output=_unfound_items(),
                evidence_text=evidence,
            )
        result = gateway.execute(
            AgentContext(
                task_type="extract_contract_items",
                text=compose_context_text(
                    "extract_contract_items", model_text(loaded)
                ),
            ),
            renew=_renew,
            job=job,
        )
        if not result.ok or not isinstance(result.output, ContractItems):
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
            output=result.output,
            evidence_text=evidence,
            **_audit(result),
        )

    return handle


def bind_contract_callback(callback: ContractCallback):
    """Check the formal ten items after L2, then call the fake callback."""

    def deliver(db: Session, job: ClaimedJob, output: object) -> None:
        if not isinstance(output, ContractItems) or not _matches_formal_definitions(output):
            raise RuntimeError(_MISMATCH)
        callback(db, job, output)

    return deliver


def _agreed_task_id(job: ClaimedJob, payload: Mapping[str, Any]) -> uuid.UUID | None:
    if job.task_type != "extract_contract_items" or job.target_type != "verification_task":
        return None
    if "verification_task_id" not in payload:
        return job.target_id
    raw = payload.get("verification_task_id")
    if not isinstance(raw, str):
        return None
    try:
        parsed = uuid.UUID(raw)
    except ValueError:
        return None
    if parsed != job.target_id:
        return None
    return parsed


def _unfound_items() -> ContractItems:
    return ContractItems(
        items=[ContractItem(item_code=item.item_code, found=False) for item in FORMAL_CONTRACT_DEFINITIONS]
    )


def _matches_formal_definitions(items: ContractItems) -> bool:
    found = tuple(item.item_code for item in items.items)
    expected = tuple(item.item_code for item in FORMAL_CONTRACT_DEFINITIONS)
    return found == expected


def model_text(loaded: ContractTaskContext) -> str:
    lines = ["合同原文", loaded.contract_text, "核验项目"]
    for item in loaded.definitions:
        lines.append(f"item_code={item.item_code} name={item.name} description={item.description}")
    lines.append("已有信息值")
    for hint in loaded.value_hints:
        lines.append(f"name={hint.name} value={hint.value}")
    return "\n".join(lines)


# Backward-compatible private alias used by existing callers/tests.
_model_text = model_text
