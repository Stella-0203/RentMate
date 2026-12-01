"""AgentGateway: the LlmPort adapter for the four current tasks.

Config errors and transport errors are classified here. This module does not
claim jobs, write candidates, or read stored materials. Excerpt checks live in
``evidence`` and are not applied here.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ValidationError

from app.core.settings import Settings
from app.modules.agent.llm import (
    CALL_TIMEOUT_SECONDS,
    FAILURE_CONFIG,
    FAILURE_SCHEMA,
    FAILURE_SERVER,
    FAILURE_UNSUPPORTED,
    RETRYABLE,
    AgentContext,
    AgentResult,
    ModelCallError,
    ModelCompletion,
)
from app.modules.agent.schemas import Claims, ContractItems, MaterialCandidates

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


class AgentGateway:
    """Check configuration, call the injected model once, and allow one schema repair."""

    def __init__(self, settings: Settings, model: ModelCompletion) -> None:
        self._settings = settings
        self._model = model

    def execute(self, context: AgentContext) -> AgentResult:
        blocked = self._blocked(context)
        if blocked is not None:
            return blocked
        model = _OUTPUT_MODELS[context.task_type]
        raw = self._complete(context, None)
        if isinstance(raw, AgentResult):
            if raw.failure != FAILURE_SCHEMA:
                return raw
            raw = self._complete(context, _JSON_REPAIR_NOTE)
            if isinstance(raw, AgentResult):
                return raw
            return self._validate(context, model, raw, repaired=True)
        return self._validate(context, model, raw, repaired=False)

    def _validate(
        self,
        context: AgentContext,
        model: type[BaseModel],
        raw: Mapping[str, Any],
        *,
        repaired: bool,
    ) -> AgentResult:
        try:
            parsed = model.model_validate(raw)
        except ValidationError as exc:
            if repaired:
                return _schema_failure()
            raw = self._complete(context, _schema_note(exc))
            if isinstance(raw, AgentResult):
                return raw
            try:
                parsed = model.model_validate(raw)
            except ValidationError:
                return _schema_failure()
        return _accepted(parsed)

    def _blocked(self, context: AgentContext) -> AgentResult | None:
        if context.task_type not in _OUTPUT_MODELS:
            return AgentResult(
                ok=False,
                retryable=RETRYABLE[FAILURE_UNSUPPORTED],
                failure=FAILURE_UNSUPPORTED,
                candidates=(),
                output=None,
            )
        if not self._settings.llm_enabled:
            return _config_failure()
        if not self._settings.llm_api_key.strip() or not self._settings.llm_model.strip():
            return _config_failure()
        return None

    def _complete(self, context: AgentContext, repair_error: str | None) -> Mapping[str, Any] | AgentResult:
        try:
            return self._model.complete(
                context,
                repair_error=repair_error,
                timeout_seconds=CALL_TIMEOUT_SECONDS,
            )
        except ModelCallError as exc:
            code = exc.code if exc.code in RETRYABLE else FAILURE_SERVER
            return AgentResult(
                ok=False,
                retryable=RETRYABLE[code],
                failure=code,
                candidates=(),
                output=None,
            )
        except Exception:
            return AgentResult(
                ok=False,
                retryable=RETRYABLE[FAILURE_SERVER],
                failure=FAILURE_SERVER,
                candidates=(),
                output=None,
            )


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


def _accepted(parsed: BaseModel) -> AgentResult:
    if isinstance(parsed, MaterialCandidates):
        return AgentResult(
            ok=True,
            retryable=False,
            failure=None,
            candidates=tuple(parsed.candidates),
            output=parsed,
        )
    if isinstance(parsed, (Claims, ContractItems)):
        return AgentResult(
            ok=True,
            retryable=False,
            failure=None,
            candidates=(),
            output=parsed,
        )
    return _schema_failure()


def _schema_failure() -> AgentResult:
    return AgentResult(
        ok=False,
        retryable=RETRYABLE[FAILURE_SCHEMA],
        failure=FAILURE_SCHEMA,
        candidates=(),
        output=None,
    )


def _config_failure() -> AgentResult:
    return AgentResult(
        ok=False,
        retryable=RETRYABLE[FAILURE_CONFIG],
        failure=FAILURE_CONFIG,
        candidates=(),
        output=None,
    )


def _schema_note(exc: ValidationError) -> str:
    parts: list[str] = []
    for item in exc.errors():
        loc = ".".join(str(part) for part in item.get("loc", ()))
        parts.append(f"{loc}: {item.get('msg', 'invalid')}")
    return "; ".join(parts)
