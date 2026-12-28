"""AgentGateway: the LlmPort adapter for the four current tasks.

Config errors and transport errors are classified here. This module does not
claim jobs, write candidates, or read stored materials. Excerpt checks live in
``evidence`` and are not applied here.
"""

import re
import time
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Annotated, Any, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError

from app.core.settings import Settings
from app.modules.agent.budget import (
    CallBudget,
    ModelCallBudget,
    ModelCallBudgetError,
)
from app.modules.agent.llm import (
    CALL_TIMEOUT_SECONDS,
    FAILURE_BUDGET,
    FAILURE_BUDGET_UNAVAILABLE,
    FAILURE_CONFIG,
    FAILURE_INPUT_TOO_LARGE,
    FAILURE_SCHEMA,
    FAILURE_SERVER,
    FAILURE_UNSUPPORTED,
    MAX_CONTEXT_CHARS,
    PARSE_FAILED,
    PARSE_NOT_ATTEMPTED,
    PARSE_OK,
    RETRYABLE,
    SCHEMA_EMPTY_CONTENT,
    SCHEMA_INVALID_JSON,
    SCHEMA_NOT_OBJECT,
    SCHEMA_OUTPUT_TRUNCATED,
    VALIDATION_FAILED,
    VALIDATION_NOT_RUN,
    VALIDATION_PASSED,
    AgentContext,
    AgentResult,
    ModelCallError,
    ModelCompletion,
    ModelOutput,
)
from app.modules.agent.prompting import PROMPT_VERSION
from app.modules.agent.schemas import Claims, ContractItems, MaterialCandidates
from app.shared.ai_store import (
    DEFAULT_BASE_URL,
    is_synthetic_test_key,
    validate_base_url,
)

_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "extract_material": MaterialCandidates,
    "organize_observation": Claims,
    "extract_commitments": Claims,
    "extract_contract_items": ContractItems,
}
_JSON_REPAIR_NOTE = (
    "上一次响应不是合法 JSON。请只返回一个 json 对象；"
    "不要输出 Markdown 代码围栏、解释文字或额外字段。"
)


@dataclass(frozen=True)
class _Audit:
    """One provider call's metadata, aggregated across a repair call."""

    model: str | None
    tokens_in: int | None
    tokens_out: int | None
    latency_ms: int
    finish_reason: str | None = None
    truncated: bool = False


class AgentGateway:
    """Check configuration, call the injected model once, and allow one schema repair."""

    def __init__(
        self,
        settings: Settings,
        model: ModelCompletion,
        *,
        budget_factory: Callable[[Any], CallBudget] | None = None,
        allow_mock_base_url: bool = False,
        request_guard: Callable[[AgentContext, Any], str | None] | None = None,
    ) -> None:
        self._settings = settings
        self._model = model
        self._budget_factory = budget_factory
        self._allow_mock_base_url = allow_mock_base_url
        self._request_guard = request_guard

    def execute(
        self,
        context: AgentContext,
        *,
        renew: Callable[[], bool] | None = None,
        job: Any | None = None,
    ) -> AgentResult:
        blocked = self._blocked(context)
        if blocked is not None:
            return blocked
        budget = self._budget_for(job)
        model = _OUTPUT_MODELS[context.task_type]
        audits: list[_Audit] = []
        raw = self._complete(context, None, renew, audits, budget, job=job)
        if isinstance(raw, AgentResult):
            # A truncated provider response is a schema failure for the public
            # API, but it is non-retryable: the repair call would repeat the
            # same output-cap failure. Only a retryable schema failure may be
            # repaired once, and the repair itself must pass the same budget.
            if raw.failure != FAILURE_SCHEMA or not raw.retryable:
                return raw
            primary_failure = raw
            raw = self._complete(
                context, _JSON_REPAIR_NOTE, renew, audits, budget, job=job
            )
            if isinstance(raw, AgentResult):
                if raw.failure == FAILURE_SCHEMA:
                    # The repair call itself returned invalid JSON/empty
                    # output. The schema failure is the last attempt, not a
                    # refused repair.
                    return replace(raw, repair_attempted=True)
                return _with_primary_failure(raw, primary_failure)
            return self._validate(
                context,
                model,
                raw,
                repaired=True,
                renew=renew,
                audits=audits,
                budget=budget,
                job=job,
            )
        return self._validate(
            context,
            model,
            raw,
            repaired=False,
            renew=renew,
            audits=audits,
            budget=budget,
            job=job,
        )

    def _budget_for(self, job: Any | None) -> CallBudget:
        """Use the Job-scoped persistent budget in the Worker; otherwise bound one call."""

        if job is not None and self._budget_factory is not None:
            return self._budget_factory(job)
        return ModelCallBudget(self._settings.llm_max_calls_per_job)

    def _validate(
        self,
        context: AgentContext,
        model: type[BaseModel],
        raw: Mapping[str, Any],
        *,
        repaired: bool,
        renew: Callable[[], bool] | None,
        audits: list[_Audit],
        budget: CallBudget,
        job: Any | None = None,
    ) -> AgentResult:
        payload = _normalize_claim_payload(context.task_type, raw)
        raw_count = _raw_candidate_count(context.task_type, payload)
        try:
            parsed = model.model_validate(payload)
        except ValidationError as exc:
            schema_error, schema_error_count = _validation_details(exc, model)
            failure = _schema_failure(
                audits,
                raw_count,
                schema_error=schema_error,
                schema_error_count=schema_error_count,
                repair_attempted=repaired,
            )
            if repaired:
                return failure
            raw = self._complete(
                context, _schema_note(exc, model), renew, audits, budget, job=job
            )
            if isinstance(raw, AgentResult):
                if raw.failure == FAILURE_SCHEMA:
                    return replace(raw, repair_attempted=True)
                return _with_primary_failure(raw, failure)
            payload = _normalize_claim_payload(context.task_type, raw)
            raw_count = _raw_candidate_count(context.task_type, payload)
            try:
                parsed = model.model_validate(payload)
            except ValidationError as retry_exc:
                schema_error, schema_error_count = _validation_details(retry_exc, model)
                return _schema_failure(
                    audits,
                    raw_count,
                    schema_error=schema_error,
                    schema_error_count=schema_error_count,
                    repair_attempted=True,
                )
        return _accepted(parsed, audits, raw_count)

    def _blocked(self, context: AgentContext) -> AgentResult | None:
        if context.task_type not in _OUTPUT_MODELS:
            return AgentResult(
                ok=False,
                retryable=RETRYABLE[FAILURE_UNSUPPORTED],
                failure=FAILURE_UNSUPPORTED,
                candidates=(),
                output=None,
                model=self._settings.llm_model,
                prompt_version=PROMPT_VERSION,
            )
        if not self._settings.llm_enabled:
            return _config_failure(self._settings.llm_model)
        if not self._settings.llm_api_key.strip() or not self._settings.llm_model.strip():
            return _config_failure(self._settings.llm_model)
        base_url = self._settings.llm_base_url.strip() or DEFAULT_BASE_URL
        if not validate_base_url(base_url, allow_mock=self._allow_mock_base_url):
            return _config_failure(self._settings.llm_model)
        if self._allow_mock_base_url and not is_synthetic_test_key(
            self._settings.llm_api_key.strip()
        ):
            return _config_failure(self._settings.llm_model)
        if len(context.text) > MAX_CONTEXT_CHARS:
            return AgentResult(
                ok=False,
                retryable=False,
                failure=FAILURE_INPUT_TOO_LARGE,
                candidates=(),
                output=None,
                model=self._settings.llm_model,
                prompt_version=PROMPT_VERSION,
            )
        return None

    def _complete(
        self,
        context: AgentContext,
        repair_error: str | None,
        renew: Callable[[], bool] | None,
        audits: list[_Audit],
        budget: CallBudget,
        *,
        job: Any | None = None,
    ) -> Mapping[str, Any] | AgentResult:
        if not _renew_ok(renew):
            return _lease_failure(audits, self._settings.llm_model)
        if self._request_guard is not None:
            try:
                blocked = self._request_guard(context, job)
            except Exception:
                blocked = "authorization_invalid"
            if blocked:
                # Final pre-request check must not spend budget or call the
                # provider. The handler persists this non-retryable failure.
                return AgentResult(
                    ok=False,
                    retryable=False,
                    failure=blocked,
                    candidates=(),
                    output=None,
                    **_metadata(audits, self._settings.llm_model),
                )
        try:
            budget.reserve()
        except ModelCallBudgetError as exc:
            # No provider request may follow a refused reservation. The code
            # is non-retryable; a later Job attempt sees the persisted count.
            return _budget_failure(exc.code, audits)
        started = time.perf_counter()
        try:
            raw = self._model.complete(
                context,
                repair_error=repair_error,
                timeout_seconds=CALL_TIMEOUT_SECONDS,
            )
        except ModelCallError as exc:
            latency = (
                exc.latency_ms
                if exc.latency_ms is not None
                else _elapsed_ms(started)
            )
            code = exc.code if exc.code in RETRYABLE else FAILURE_SERVER
            retryable = RETRYABLE[code]
            if exc.truncated:
                retryable = False
            # Keep the provider usage/latency of a failed call. A failure
            # before the provider answered has none of them and must stay
            # unknown instead of being reported as zero.
            if (
                exc.latency_ms is not None
                or exc.tokens_in is not None
                or exc.tokens_out is not None
            ):
                audits.append(
                    _Audit(
                        model=self._settings.llm_model,
                        tokens_in=exc.tokens_in,
                        tokens_out=exc.tokens_out,
                        latency_ms=latency,
                        finish_reason=exc.finish_reason,
                        truncated=exc.truncated,
                    )
                )
            parse_status = (
                _parse_status(exc.schema_error)
                if code == FAILURE_SCHEMA
                else PARSE_NOT_ATTEMPTED
            )
            validation_status = (
                VALIDATION_NOT_RUN if code == FAILURE_SCHEMA else None
            )
            return AgentResult(
                ok=False,
                retryable=retryable,
                failure=code,
                candidates=(),
                output=None,
                truncated=exc.truncated,
                empty_content=exc.empty_content,
                finish_reason=exc.finish_reason,
                schema_error=exc.schema_error,
                json_parse_status=parse_status,
                schema_validation_status=validation_status,
                **_metadata(audits, self._settings.llm_model),
            )
        except Exception:
            latency = _elapsed_ms(started)
            return AgentResult(
                ok=False,
                retryable=RETRYABLE[FAILURE_SERVER],
                failure=FAILURE_SERVER,
                candidates=(),
                output=None,
                model=self._settings.llm_model,
                prompt_version=PROMPT_VERSION,
                latency_ms=latency,
                json_parse_status=PARSE_NOT_ATTEMPTED,
            )
        latency = _elapsed_ms(started)
        audits.append(
            _Audit(
                model=getattr(raw, "model", None) or self._settings.llm_model,
                tokens_in=getattr(raw, "tokens_in", None),
                tokens_out=getattr(raw, "tokens_out", None),
                latency_ms=latency,
                finish_reason=getattr(raw, "finish_reason", None),
            )
        )
        if not _renew_ok(renew):
            return _lease_failure(audits, self._settings.llm_model)
        return raw


class FakeMaterialModel:
    """Scripted completion with no network access.

    Each step is either a mapping for the model payload or a ``ModelCallError``.
    """

    def __init__(self, steps: Sequence[Mapping[str, Any] | ModelCallError]) -> None:
        self._steps = list(steps)
        self.calls: list[tuple[str | None, float]] = []

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        self.calls.append((repair_error, timeout_seconds))
        if not self._steps:
            raise ModelCallError(FAILURE_SERVER)
        step = self._steps.pop(0)
        if isinstance(step, ModelCallError):
            raise step
        return step


def _renew_ok(renew: Callable[[], bool] | None) -> bool:
    if renew is None:
        return True
    try:
        return bool(renew())
    except Exception:
        return False


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _metadata(audits: Sequence[_Audit], model: str | None) -> dict[str, Any]:
    if not audits:
        return {
            "model": model,
            "prompt_version": PROMPT_VERSION,
            "tokens_in": None,
            "tokens_out": None,
            "latency_ms": None,
        }
    tokens_in = [item.tokens_in for item in audits if item.tokens_in is not None]
    tokens_out = [item.tokens_out for item in audits if item.tokens_out is not None]
    return {
        "model": audits[-1].model or model,
        "prompt_version": PROMPT_VERSION,
        "tokens_in": sum(tokens_in) if tokens_in else None,
        "tokens_out": sum(tokens_out) if tokens_out else None,
        "latency_ms": sum(item.latency_ms for item in audits),
    }


def _accepted(
    parsed: BaseModel,
    audits: Sequence[_Audit],
    raw_candidate_count: int | None = None,
) -> AgentResult:
    metadata = _metadata(audits, None)
    finish_reason = audits[-1].finish_reason if audits else None
    truncated = any(item.truncated for item in audits)
    schema_candidate_count = _schema_candidate_count(parsed)
    if isinstance(parsed, MaterialCandidates):
        return AgentResult(
            ok=True,
            retryable=False,
            failure=None,
            candidates=tuple(parsed.candidates),
            output=parsed,
            finish_reason=finish_reason,
            truncated=truncated,
            raw_candidate_count=raw_candidate_count,
            schema_candidate_count=schema_candidate_count,
            json_parse_status=PARSE_OK,
            schema_validation_status=VALIDATION_PASSED,
            schema_error_count=0,
            **metadata,
        )
    if isinstance(parsed, (Claims, ContractItems)):
        return AgentResult(
            ok=True,
            retryable=False,
            failure=None,
            candidates=(),
            output=parsed,
            finish_reason=finish_reason,
            truncated=truncated,
            raw_candidate_count=raw_candidate_count,
            schema_candidate_count=schema_candidate_count,
            json_parse_status=PARSE_OK,
            schema_validation_status=VALIDATION_PASSED,
            schema_error_count=0,
            **metadata,
        )
    return _schema_failure(audits, raw_candidate_count)


def _schema_failure(
    audits: Sequence[_Audit] = (),
    raw_candidate_count: int | None = None,
    *,
    schema_error: str | None = None,
    schema_error_count: int | None = None,
    repair_attempted: bool = False,
) -> AgentResult:
    return AgentResult(
        ok=False,
        retryable=RETRYABLE[FAILURE_SCHEMA],
        failure=FAILURE_SCHEMA,
        candidates=(),
        output=None,
        finish_reason=audits[-1].finish_reason if audits else None,
        truncated=any(item.truncated for item in audits),
        raw_candidate_count=raw_candidate_count,
        schema_candidate_count=None,
        schema_error=schema_error,
        schema_error_count=schema_error_count,
        repair_attempted=repair_attempted,
        json_parse_status=PARSE_OK,
        schema_validation_status=VALIDATION_FAILED,
        **_metadata(audits, None),
    )


def _with_primary_failure(blocked: AgentResult, primary: AgentResult) -> AgentResult:
    """Keep the first invalid response visible when its repair was refused.

    A hard boundary (normally the per-Job call budget) prevents the repair
    call. The provider was never called again. When the boundary is the call
    budget, the primary failure (invalid JSON / Schema) becomes the terminal
    code and the boundary is recorded in ``repair_blocked_by``. Other
    boundaries (authorization, transport) keep their own terminal code, but the
    primary failure is still attached for diagnosis.
    """

    budget_blocked = blocked.failure in {FAILURE_BUDGET, FAILURE_BUDGET_UNAVAILABLE}
    return AgentResult(
        ok=False,
        retryable=False if budget_blocked else blocked.retryable,
        failure=primary.failure if budget_blocked else blocked.failure,
        candidates=(),
        output=None,
        model=blocked.model or primary.model,
        prompt_version=blocked.prompt_version or primary.prompt_version,
        tokens_in=blocked.tokens_in,
        tokens_out=blocked.tokens_out,
        latency_ms=blocked.latency_ms,
        truncated=primary.truncated or blocked.truncated,
        empty_content=primary.empty_content or blocked.empty_content,
        finish_reason=(
            primary.finish_reason
            if primary.finish_reason is not None
            else blocked.finish_reason
        ),
        raw_candidate_count=primary.raw_candidate_count,
        schema_candidate_count=None,
        schema_error=primary.schema_error,
        primary_failure=primary.failure,
        repair_blocked_by=blocked.failure,
        json_parse_status=primary.json_parse_status,
        schema_validation_status=primary.schema_validation_status,
        schema_error_count=primary.schema_error_count,
        repair_attempted=True,
        repair_blocked_by_budget=budget_blocked,
    )


_EMPTY_LOCATOR: dict[str, None] = {"page": None, "char_start": None, "char_end": None}
_CLAIM_TASKS = frozenset({"extract_commitments", "organize_observation"})


def _normalize_claim_payload(task_type: str, raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """Normalize lossless structural empties for Claim payloads only.

    The Claim prompt asks for a locator object with ``page``/``char_start``/
    ``char_end``. A model that has no location may omit the key or send
    ``null``/``""``/``{}``. Those four forms all mean "no location known" and
    become the same all-``null`` CandidateLocator. The hash/offset is still
    recomputed deterministically from the excerpt by ``evidence``; the model
    never gains a way to assert a position. No other field is coerced:
    ``claim_type``, ``content``, ``excerpt`` and every other value stay strict,
    and unknown extra keys remain rejected by ``extra="forbid"``.
    """

    if task_type not in _CLAIM_TASKS:
        return raw
    claims = raw.get("claims")
    if not isinstance(claims, list):
        return raw
    changed = False
    normalized: list[Any] = []
    for item in claims:
        if isinstance(item, Mapping):
            entry = dict(item)
            if "locator" not in entry or entry.get("locator") in (None, "", {}):
                entry["locator"] = dict(_EMPTY_LOCATOR)
                changed = True
            if "uncertainty_note" in entry and entry.get("uncertainty_note") is None:
                entry["uncertainty_note"] = ""
                changed = True
            normalized.append(entry)
        else:
            normalized.append(item)
    if not changed:
        return raw
    result = dict(raw)
    result["claims"] = normalized
    return result


_MAX_VALIDATION_PATHS = 5
_MAX_SCHEMA_ERROR_CHARS = 240
_UNKNOWN_FIELD = "<unknown_field>"
_ERROR_TYPE_SAFE = re.compile(r"[^a-z0-9_]")


def _strip_annotation(annotation: Any) -> Any:
    """Remove Optional/Annotated wrappers while keeping the inner type."""

    while True:
        origin = get_origin(annotation)
        if origin is Annotated:
            annotation = get_args(annotation)[0]
            continue
        if origin is Union or origin is types.UnionType:
            options = [arg for arg in get_args(annotation) if arg is not type(None)]
            if len(options) == 1:
                annotation = options[0]
                continue
        return annotation


def _model_from_annotation(annotation: Any) -> type[BaseModel] | None:
    inner = _strip_annotation(annotation)
    if isinstance(inner, type) and issubclass(inner, BaseModel):
        return inner
    return None


def _sequence_item_annotation(annotation: Any) -> Any | None:
    inner = _strip_annotation(annotation)
    origin = get_origin(inner)
    if inner in (list, tuple, set, frozenset, Sequence) or origin in (
        list,
        tuple,
        set,
        frozenset,
        Sequence,
    ):
        args = get_args(inner)
        return args[0] if args else Any
    return None


def _sanitize_loc(
    loc: Sequence[Any], model: type[BaseModel] | None
) -> list[str | int]:
    """Keep only field names that exist in the validated Pydantic schema.

    Pydantic puts an unknown extra key directly into ``loc`` for an
    ``extra_forbidden`` error. Those names can come from model output or user
    material, so anything not declared in the schema is replaced with a fixed
    placeholder. Array indexes are preserved at their original positions.
    When no schema is supplied, only indexes are kept.
    """

    sanitized: list[str | int] = []
    current: Any = model
    for part in loc:
        if isinstance(part, int) and not isinstance(part, bool):
            sanitized.append(part)
            item = _sequence_item_annotation(current) if current is not None else None
            current = item if item is not None else None
            continue
        current_model = _model_from_annotation(current)
        if (
            isinstance(part, str)
            and current_model is not None
            and part in current_model.model_fields
        ):
            sanitized.append(part)
            current = current_model.model_fields[part].annotation
            continue
        sanitized.append(_UNKNOWN_FIELD)
        current = None
    return sanitized


def _format_loc(loc: Sequence[Any]) -> str:
    text = ""
    for part in loc:
        if isinstance(part, int) and not isinstance(part, bool):
            text += f"[{part}]"
        elif isinstance(part, str) and part:
            text += f".{part}" if text else part
        else:
            text += f".{_UNKNOWN_FIELD}" if text else _UNKNOWN_FIELD
    return text or "(root)"


def _safe_error_type(value: Any) -> str:
    return _ERROR_TYPE_SAFE.sub("_", str(value or "invalid").lower()) or "invalid"


def _validation_details(
    exc: ValidationError, model: type[BaseModel] | None = None
) -> tuple[str, int]:
    """Controlled field paths and Pydantic error types only; never input values.

    ``model`` scopes the path allowlist to the actual output schema. Unknown
    extra keys are reduced to ``<unknown_field>`` so arbitrary model-generated
    names cannot enter diagnostics or audit logs.
    """

    errors = exc.errors()
    parts: list[str] = []
    for item in errors[:_MAX_VALIDATION_PATHS]:
        loc = _format_loc(_sanitize_loc(item.get("loc", ()), model))
        error_type = _safe_error_type(item.get("type"))
        parts.append(f"{loc}:{error_type}")
    summary = "; ".join(parts)
    remaining = len(errors) - _MAX_VALIDATION_PATHS
    if remaining > 0:
        summary += f"; +{remaining} more"
    return summary[:_MAX_SCHEMA_ERROR_CHARS], len(errors)


def _parse_status(schema_error: str | None) -> str:
    if schema_error in {
        SCHEMA_INVALID_JSON,
        SCHEMA_NOT_OBJECT,
        SCHEMA_EMPTY_CONTENT,
        SCHEMA_OUTPUT_TRUNCATED,
    }:
        return schema_error
    return PARSE_FAILED


def _config_failure(model: str | None = None) -> AgentResult:
    return AgentResult(
        ok=False,
        retryable=RETRYABLE[FAILURE_CONFIG],
        failure=FAILURE_CONFIG,
        candidates=(),
        output=None,
        model=model,
        prompt_version=PROMPT_VERSION,
    )


def _lease_failure(audits: Sequence[_Audit], model: str | None) -> AgentResult:
    return AgentResult(
        ok=False,
        retryable=True,
        failure=FAILURE_SERVER,
        candidates=(),
        output=None,
        **_metadata(audits, model),
    )


def _budget_failure(code: str, audits: Sequence[_Audit]) -> AgentResult:
    """A refused reservation. It must never be retried inside this execution."""

    return AgentResult(
        ok=False,
        retryable=False,
        failure=code,
        candidates=(),
        output=None,
        **_metadata(audits, None),
    )


def _schema_note(
    exc: ValidationError, model: type[BaseModel] | None = None
) -> str:
    """Content-free repair hint: sanitized schema paths and fixed error types.

    Raw Pydantic messages can embed input values for some validators, and raw
    ``loc`` parts include unknown extra field names. The repair prompt uses
    only the same allowlisted summary as the audit record.
    """

    summary, _count = _validation_details(exc, model)
    return f"schema_validation_failed: {summary}"[:_MAX_SCHEMA_ERROR_CHARS]


_RAW_CANDIDATE_KEYS = {
    "extract_material": "candidates",
    "organize_observation": "claims",
    "extract_commitments": "claims",
    "extract_contract_items": "items",
}


def _raw_candidate_count(task_type: str, raw: Mapping[str, Any]) -> int | None:
    """Count the JSON list before schema validation, without touching content."""

    value = raw.get(_RAW_CANDIDATE_KEYS.get(task_type, ""))
    return len(value) if isinstance(value, list) else None


def _schema_candidate_count(parsed: BaseModel) -> int | None:
    if isinstance(parsed, MaterialCandidates):
        return len(parsed.candidates)
    if isinstance(parsed, Claims):
        return len(parsed.claims)
    if isinstance(parsed, ContractItems):
        return len(parsed.items)
    return None
