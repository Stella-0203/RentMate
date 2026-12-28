"""Model-call port for the four current agent tasks.

The context carries only the task type and text supplied by the caller.
This module does not read the database, material tables, or file storage.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from app.modules.agent.schemas import Claims, ContractItems, MaterialCandidate, MaterialCandidates

# Stage 6: one model call stays under the five-minute lease. Stage 2 uses 120 seconds.
CALL_TIMEOUT_SECONDS = 120
MAX_CONTEXT_CHARS = 64_000

EXTRACT_MATERIAL = "extract_material"

FAILURE_TIMEOUT = "timeout"
FAILURE_RATE_LIMITED = "rate_limited"
FAILURE_SERVER = "server_error"
FAILURE_UNAUTHORIZED = "unauthorized"
FAILURE_FORBIDDEN = "forbidden"
FAILURE_CONFIG = "config"
FAILURE_SCHEMA = "schema"
FAILURE_UNSUPPORTED = "unsupported_task"
FAILURE_BUDGET = "model_call_budget_exhausted"
FAILURE_BUDGET_UNAVAILABLE = "model_call_budget_unavailable"
FAILURE_INPUT_TOO_LARGE = "input_too_large"

# Safe, provider-content-free labels for the JSON/Schema boundary. They are
# written to AgentResult / audit logs so a failed validation can be attributed
# without persisting any model-generated text.
SCHEMA_INVALID_JSON = "invalid_json"
SCHEMA_NOT_OBJECT = "json_not_object"
SCHEMA_EMPTY_CONTENT = "empty_content"
SCHEMA_OUTPUT_TRUNCATED = "output_truncated"

# Safe status vocabulary for audit fields (never model text).
PARSE_OK = "ok"
PARSE_NOT_ATTEMPTED = "not_attempted"
PARSE_FAILED = "failed"
VALIDATION_PASSED = "passed"
VALIDATION_FAILED = "failed"
VALIDATION_NOT_RUN = "not_run"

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
    # The budget is a hard cost boundary. Neither an exhausted budget nor an
    # unavailable counter may lead to another provider request. The Worker may
    # retry the job, but the same persisted counter will still block the call.
    FAILURE_BUDGET: False,
    FAILURE_BUDGET_UNAVAILABLE: False,
    FAILURE_INPUT_TOO_LARGE: False,
}


@dataclass(frozen=True)
class AgentContext:
    """Caller-supplied model input. No database identifiers and no file keys."""

    task_type: str
    text: str


ValidatedOutput = MaterialCandidates | Claims | ContractItems


class ModelOutput(dict):
    """JSON payload plus provider metadata; a plain Mapping is still accepted.

    Subclassing dict keeps fake models and existing callers compatible while
    letting the gateway record the actual model name and token usage.
    """

    def __init__(
        self,
        payload: Mapping[str, Any],
        *,
        model: str | None,
        tokens_in: int | None,
        tokens_out: int | None,
        finish_reason: str | None = None,
    ) -> None:
        super().__init__(payload)
        self.model = model
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.finish_reason = finish_reason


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
    model: str | None = None
    prompt_version: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int | None = None
    # Provider-output classification. A truncated response is a schema failure
    # for the public API but must never trigger the JSON repair call.
    truncated: bool = False
    empty_content: bool = False
    finish_reason: str | None = None
    # Counts observed at the JSON/schema boundary. They make it possible to
    # distinguish a small model response from schema or evidence filtering.
    raw_candidate_count: int | None = None
    schema_candidate_count: int | None = None
    # Layered failure diagnostics. ``schema_error`` is a bounded summary of
    # field paths and error types (never model text). When an invalid first
    # response needs a repair call that a hard boundary refuses (for example
    # the per-Job call budget), ``failure`` stays the boundary code while
    # ``primary_failure`` and ``repair_blocked_by`` keep both layers visible.
    schema_error: str | None = None
    primary_failure: str | None = None
    repair_blocked_by: str | None = None
    # Explicit JSON/Schema boundary status for safe audit records.
    json_parse_status: str | None = None
    schema_validation_status: str | None = None
    schema_error_count: int | None = None
    repair_attempted: bool = False
    repair_blocked_by_budget: bool = False


class ModelCallError(Exception):
    """Transport failure raised by a model completion. The message is the code only.

    Provider usage and wall-clock latency are attached whenever the adapter has
    already received a response. They remain ``None`` when the call failed
    before the provider answered (for example a client/config failure), so
    callers can distinguish "unknown" from a real zero.
    """

    def __init__(
        self,
        code: str,
        *,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        latency_ms: int | None = None,
        truncated: bool = False,
        empty_content: bool = False,
        finish_reason: str | None = None,
        schema_error: str | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.latency_ms = latency_ms
        self.truncated = truncated
        self.empty_content = empty_content
        self.finish_reason = finish_reason
        self.schema_error = schema_error


class LlmPort(Protocol):
    """Stage-5 signature: AgentContext in, AgentResult out. Task type sits on the context."""

    def execute(
        self,
        context: AgentContext,
        *,
        renew: Callable[[], bool] | None = None,
    ) -> AgentResult: ...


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
