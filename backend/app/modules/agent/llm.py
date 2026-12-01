"""Model-call port for the four current agent tasks.

The context carries only the task type and text supplied by the caller.
This module does not read the database, material tables, or file storage.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from app.modules.agent.schemas import Claims, ContractItems, MaterialCandidate, MaterialCandidates

# Stage 6: one model call stays under the five-minute lease. Stage 2 uses 120 seconds.
CALL_TIMEOUT_SECONDS = 120

EXTRACT_MATERIAL = "extract_material"

FAILURE_TIMEOUT = "timeout"
FAILURE_RATE_LIMITED = "rate_limited"
FAILURE_SERVER = "server_error"
FAILURE_UNAUTHORIZED = "unauthorized"
FAILURE_FORBIDDEN = "forbidden"
FAILURE_CONFIG = "config"
FAILURE_SCHEMA = "schema"
FAILURE_UNSUPPORTED = "unsupported_task"

# Stable classification. Schema failure is a failed result and stays retryable
# for the job policy in stage 2 §6.5.5; this module does not write job status.
RETRYABLE = {
    FAILURE_TIMEOUT: True,
    FAILURE_RATE_LIMITED: True,
    FAILURE_SERVER: True,
    FAILURE_UNAUTHORIZED: False,
    FAILURE_FORBIDDEN: False,
    FAILURE_CONFIG: False,
    FAILURE_SCHEMA: True,
    FAILURE_UNSUPPORTED: False,
}


@dataclass(frozen=True)
class AgentContext:
    """Caller-supplied model input. No database identifiers and no file keys."""

    task_type: str
    text: str


ValidatedOutput = MaterialCandidates | Claims | ContractItems


@dataclass(frozen=True)
class AgentResult:
    """Outcome of one gateway call. ``failure`` is a stable code, not a payload.

    ``candidates`` remains the material list so existing callers keep working.
    ``output`` is the schema object for every supported task, including materials.
    """

    ok: bool
    retryable: bool
    failure: str | None
    candidates: tuple[MaterialCandidate, ...]
    output: ValidatedOutput | None = None


class ModelCallError(Exception):
    """Transport failure raised by a model completion. The message is the code only."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class LlmPort(Protocol):
    """Stage-5 signature: AgentContext in, AgentResult out. Task type sits on the context."""

    def execute(self, context: AgentContext) -> AgentResult: ...


class ModelCompletion(Protocol):
    """Injected completion used by the gateway. A fake must not open a network connection."""

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, Any]: ...


def failed(code: str) -> AgentResult:
    return AgentResult(ok=False, retryable=RETRYABLE[code], failure=code, candidates=(), output=None)
