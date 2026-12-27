"""AgentGateway: the LlmPort adapter for the four current tasks.

Config errors and transport errors are classified here. This module does not
claim jobs, write candidates, or read stored materials. Excerpt checks live in
``evidence`` and are not applied here.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.core.settings import Settings
from app.modules.agent.budget import (
    CallBudget,
    ModelCallBudget,
    ModelCallBudgetError,
)
from app.modules.agent.llm import (
    CALL_TIMEOUT_SECONDS,
    FAILURE_CONFIG,
    FAILURE_INPUT_TOO_LARGE,
    FAILURE_SCHEMA,
    FAILURE_SERVER,
    FAILURE_UNSUPPORTED,
    MAX_CONTEXT_CHARS,
    RETRYABLE,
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
            raw = self._complete(
                context, _JSON_REPAIR_NOTE, renew, audits, budget, job=job
            )
            if isinstance(raw, AgentResult):
                return raw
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
        raw_count = _raw_candidate_count(context.task_type, raw)
        try:
            parsed = model.model_validate(raw)
        except ValidationError as exc:
            if repaired:
                return _schema_failure(audits, raw_count)
            raw = self._complete(
                context, _schema_note(exc), renew, audits, budget, job=job
            )
            if isinstance(raw, AgentResult):
                return raw
            raw_count = _raw_candidate_count(context.task_type, raw)
            try:
                parsed = model.model_validate(raw)
            except ValidationError:
                return _schema_failure(audits, raw_count)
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
            return AgentResult(
                ok=False,
                retryable=retryable,
                failure=code,
                candidates=(),
                output=None,
                truncated=exc.truncated,
                empty_content=exc.empty_content,
                finish_reason=exc.finish_reason,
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
            **metadata,
        )
    return _schema_failure(audits, raw_candidate_count)


def _schema_failure(
    audits: Sequence[_Audit] = (),
    raw_candidate_count: int | None = None,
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
        **_metadata(audits, None),
    )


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


def _schema_note(exc: ValidationError) -> str:
    parts: list[str] = []
    for item in exc.errors():
        loc = ".".join(str(part) for part in item.get("loc", ()))
        parts.append(f"{loc}: {item.get('msg', 'invalid')}")
    return "; ".join(parts)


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
