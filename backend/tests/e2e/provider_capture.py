"""Provider-response capture for the isolated W2 real-material E2E run.

The production adapter is unchanged. This proxy sits *inside* the budget
wrapper: ``BudgetedCompletion`` calls it only after the pre-flight budget check,
so a captured call is always a request that was actually sent. It records the
raw assistant content, the finish reason and the provider usage, keyed by the
job scope that was active at call time.

Only synthetic materials are used in this session; the captured content and the
prompt hash are written to the local evidence file, never to the database. The
API key is never captured or written.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from tests.e2e.harness import FIXED_BASE_URL, E2EConfig, BudgetState


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _content_of(response: Any) -> str | None:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return None
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else None


def _finish_reason(response: Any) -> str | None:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return None
    value = getattr(choices[0], "finish_reason", None)
    return value if isinstance(value, str) else None


def _usage(response: Any) -> tuple[int | None, int | None, int | None]:
    usage = getattr(response, "usage", None)
    return (
        _int_or_none(getattr(usage, "prompt_tokens", None)),
        _int_or_none(getattr(usage, "completion_tokens", None)),
        _int_or_none(getattr(usage, "total_tokens", None)),
    )


def _messages_digest(messages: Any) -> str | None:
    if not isinstance(messages, list):
        return None
    try:
        serialized = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ProviderCall:
    """One captured provider response, already shaped for JSON evidence."""

    index: int
    job_id: str | None
    model: str | None
    response_id: str | None
    content: str | None
    finish_reason: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    max_tokens: int | None
    input_characters: int | None
    messages_sha256: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "job_id": self.job_id,
            "model": self.model,
            "response_id": self.response_id,
            "content": self.content,
            "finish_reason": self.finish_reason,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "max_tokens": self.max_tokens,
            "input_characters": self.input_characters,
            "messages_sha256": self.messages_sha256,
        }


@dataclass
class ProviderCapture:
    """In-memory raw-response capture shared by every job in one session."""

    calls: list[ProviderCall] = field(default_factory=list)

    def record(
        self,
        *,
        job_id: str | None,
        response: Any,
        max_tokens: int | None,
        messages: Any,
    ) -> ProviderCall:
        prompt_tokens, completion_tokens, total_tokens = _usage(response)
        serialized = None
        if isinstance(messages, list):
            try:
                serialized = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
            except (TypeError, ValueError):
                serialized = None
        call = ProviderCall(
            index=len(self.calls) + 1,
            job_id=job_id,
            model=getattr(response, "model", None),
            response_id=getattr(response, "id", None),
            content=_content_of(response),
            finish_reason=_finish_reason(response),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            max_tokens=max_tokens,
            input_characters=len(serialized) if serialized is not None else None,
            messages_sha256=_messages_digest(messages),
        )
        self.calls.append(call)
        return call

    def for_job(self, job_id: str) -> list[dict[str, Any]]:
        return [call.as_dict() for call in self.calls if call.job_id == job_id]

    def as_list(self) -> list[dict[str, Any]]:
        return [call.as_dict() for call in self.calls]

    def summary(self) -> dict[str, Any]:
        return {
            "calls": len(self.calls),
            "by_job": {
                job_id: sum(1 for call in self.calls if call.job_id == job_id)
                for job_id in sorted({call.job_id for call in self.calls if call.job_id})
            },
            "prompt_tokens": sum(call.prompt_tokens or 0 for call in self.calls),
            "completion_tokens": sum(call.completion_tokens or 0 for call in self.calls),
        }


class CapturingClient:
    """OpenAI-client-shaped proxy that records the provider response body."""

    def __init__(self, inner: Any, capture: ProviderCapture, state: BudgetState) -> None:
        self._inner = inner
        self._capture = capture
        self._state = state
        self.chat = SimpleNamespace(completions=_CapturingCompletions(inner, capture, state))


class _CapturingCompletions:
    def __init__(self, inner: Any, capture: ProviderCapture, state: BudgetState) -> None:
        self._inner = inner
        self._capture = capture
        self._state = state

    def create(self, **kwargs: Any) -> Any:
        response = self._inner.chat.completions.create(**kwargs)
        requested = kwargs.get("max_tokens")
        self._capture.record(
            job_id=self._state.current_job_id,
            response=response,
            max_tokens=requested if isinstance(requested, int) else None,
            messages=kwargs.get("messages"),
        )
        return response


def build_capturing_openai_client(
    config: E2EConfig,
    capture: ProviderCapture,
    state: BudgetState,
) -> CapturingClient:
    """Construct the real SDK client with retries disabled, then wrap it."""

    from openai import OpenAI

    inner = OpenAI(
        api_key=config.api_key,
        base_url=FIXED_BASE_URL,
        max_retries=0,
    )
    return CapturingClient(inner, capture, state)
