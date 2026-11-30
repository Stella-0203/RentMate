"""AgentGateway: the LlmPort adapter for extract_material.

Config errors and transport errors are classified here. This module does not
claim jobs, write candidates, or read stored materials.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from app.core.settings import Settings
from app.modules.agent.llm import (
    CALL_TIMEOUT_SECONDS,
    EXTRACT_MATERIAL,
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
from app.modules.agent.schemas import MaterialCandidates


class AgentGateway:
    """Check configuration, call the injected model once, and allow one schema repair."""

    def __init__(self, settings: Settings, model: ModelCompletion) -> None:
        self._settings = settings
        self._model = model

    def execute(self, context: AgentContext) -> AgentResult:
        blocked = self._blocked(context)
        if blocked is not None:
            return blocked
        raw = self._complete(context, None)
        if isinstance(raw, AgentResult):
            return raw
        try:
            parsed = MaterialCandidates.model_validate(raw)
        except ValidationError as exc:
            raw = self._complete(context, _schema_note(exc))
            if isinstance(raw, AgentResult):
                return raw
            try:
                parsed = MaterialCandidates.model_validate(raw)
            except ValidationError:
                return AgentResult(
                    ok=False,
                    retryable=RETRYABLE[FAILURE_SCHEMA],
                    failure=FAILURE_SCHEMA,
                    candidates=(),
                )
        return AgentResult(
            ok=True,
            retryable=False,
            failure=None,
            candidates=tuple(parsed.candidates),
        )

    def _blocked(self, context: AgentContext) -> AgentResult | None:
        if context.task_type != EXTRACT_MATERIAL:
            return AgentResult(
                ok=False,
                retryable=RETRYABLE[FAILURE_UNSUPPORTED],
                failure=FAILURE_UNSUPPORTED,
                candidates=(),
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
            )
        except Exception:
            return AgentResult(
                ok=False,
                retryable=RETRYABLE[FAILURE_SERVER],
                failure=FAILURE_SERVER,
                candidates=(),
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


def _config_failure() -> AgentResult:
    return AgentResult(
        ok=False,
        retryable=RETRYABLE[FAILURE_CONFIG],
        failure=FAILURE_CONFIG,
        candidates=(),
    )


def _schema_note(exc: ValidationError) -> str:
    parts: list[str] = []
    for item in exc.errors():
        loc = ".".join(str(part) for part in item.get("loc", ()))
        parts.append(f"{loc}: {item.get('msg', 'invalid')}")
    return "; ".join(parts)
