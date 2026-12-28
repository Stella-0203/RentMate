"""DeepSeek OpenAI-compatible adapter for the model-call port.

The adapter sends one Chat Completions request, converts the returned JSON text
to a mapping, and classifies transport errors. It does not validate the
MaterialCandidates schema; AgentGateway owns that step.
"""

import json
import time
from collections.abc import Mapping
from typing import Any

import httpx

from app.core.settings import Settings
from app.modules.agent.llm import (
    AgentContext,
    FAILURE_CONFIG,
    FAILURE_FORBIDDEN,
    FAILURE_RATE_LIMITED,
    FAILURE_SCHEMA,
    FAILURE_SERVER,
    FAILURE_TIMEOUT,
    FAILURE_UNAUTHORIZED,
    ModelCallError,
    ModelOutput,
    SCHEMA_EMPTY_CONTENT,
    SCHEMA_INVALID_JSON,
    SCHEMA_NOT_OBJECT,
    SCHEMA_OUTPUT_TRUNCATED,
)
from app.shared.ai_store import (
    DEFAULT_BASE_URL,
    is_synthetic_test_key,
    validate_base_url,
)

_DEFAULT_BASE_URL = DEFAULT_BASE_URL
# These values are part of the formal request, not an E2E-only wrapper. The
# B3.9 validation showed that DeepSeek Thinking Mode must be off and that a
# medium material needs a 4096-token output cap to avoid truncation.
MODEL_MAX_TOKENS = 4096
THINKING_DISABLED = {"type": "disabled"}
_JSON_SYSTEM_MESSAGE = (
    "你是 RentMate 的结构化信息抽取器。只输出一个 json 对象；"
    "不要输出 Markdown 代码围栏、解释文字或额外字段。"
)
_REPAIR_PREFIX = (
    "上一次响应未通过校验。请只返回一个 json 对象；"
    "不要输出 Markdown 代码围栏、解释文字或额外字段。"
)


class DeepSeekCompletion:
    """One synchronous DeepSeek Chat Completions call per invocation."""

    def __init__(
        self,
        settings: Settings,
        client: Any | None = None,
        *,
        allow_mock_base_url: bool = False,
    ) -> None:
        self._settings = settings
        self._client = client
        self._allow_mock_base_url = allow_mock_base_url

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        endpoint_error = self._endpoint_error()
        if endpoint_error is not None:
            raise ModelCallError(endpoint_error)
        client = self._client
        if client is None:
            client = self._build_client()
            self._client = client
        started = time.perf_counter()
        try:
            response = self._create(client, context, repair_error, timeout_seconds)
        except ModelCallError as exc:
            # The provider was not reached (client/config) or the transport
            # failed. Preserve any metadata an inner client already attached;
            # otherwise usage stays unknown and only the latency is added.
            raise ModelCallError(
                exc.code,
                tokens_in=exc.tokens_in,
                tokens_out=exc.tokens_out,
                latency_ms=exc.latency_ms
                if exc.latency_ms is not None
                else _elapsed_ms(started),
                truncated=exc.truncated,
                empty_content=exc.empty_content,
                finish_reason=exc.finish_reason,
                schema_error=exc.schema_error,
            ) from exc
        latency_ms = _elapsed_ms(started)
        tokens_in, tokens_out = _usage(response)
        finish_reason = _finish_reason(response)
        content = _content_text(response)

        if finish_reason == "length":
            # The provider stopped because max_tokens was reached. The body is
            # partial or empty; it must never be treated as a valid result and
            # must not trigger the JSON repair call.
            raise ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency_ms,
                truncated=True,
                empty_content=not (content and content.strip()),
                finish_reason=finish_reason,
                schema_error=SCHEMA_OUTPUT_TRUNCATED,
            )
        if content is None or not content.strip():
            raise ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency_ms,
                empty_content=True,
                finish_reason=finish_reason,
                schema_error=SCHEMA_EMPTY_CONTENT,
            )
        try:
            payload = _json_object(content)
        except ModelCallError as exc:
            raise ModelCallError(
                exc.code,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency_ms,
                finish_reason=finish_reason,
                schema_error=exc.schema_error,
            ) from exc
        return ModelOutput(
            payload,
            model=self._settings.llm_model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            finish_reason=finish_reason,
        )

    def _create(
        self,
        client: Any,
        context: AgentContext,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Any:
        messages: list[dict[str, str]] = [
            {"role": "system", "content": _JSON_SYSTEM_MESSAGE},
            {"role": "user", "content": context.text},
        ]
        if repair_error:
            messages.append(
                {
                    "role": "user",
                    "content": f"{_REPAIR_PREFIX}\n校验信息：{repair_error}",
                }
            )
        try:
            return client.chat.completions.create(
                model=self._settings.llm_model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0,
                max_tokens=MODEL_MAX_TOKENS,
                extra_body={"thinking": THINKING_DISABLED},
                timeout=timeout_seconds,
            )
        except ModelCallError:
            raise
        except Exception as exc:
            raise ModelCallError(_classify_error(exc)) from exc

    def _endpoint_error(self) -> str | None:
        base_url = self._base_url()
        if not validate_base_url(
            base_url, allow_mock=self._allow_mock_base_url
        ):
            return FAILURE_CONFIG
        if self._allow_mock_base_url and not is_synthetic_test_key(
            self._settings.llm_api_key.strip()
        ):
            return FAILURE_CONFIG
        return None

    def _build_client(self) -> Any:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise ModelCallError(FAILURE_CONFIG) from exc
        http_client: httpx.Client | None = None
        try:
            # Never forward credentials/body through an HTTP redirect to an
            # unapproved host. A 3xx response is classified as config failure.
            http_client = httpx.Client(
                follow_redirects=False,
                trust_env=not self._allow_mock_base_url,
            )
            return OpenAI(
                api_key=self._settings.llm_api_key,
                base_url=self._base_url(),
                max_retries=0,
                http_client=http_client,
            )
        except Exception as exc:
            if http_client is not None:
                try:
                    http_client.close()
                except Exception:
                    pass
            raise ModelCallError(FAILURE_CONFIG) from exc

    def _base_url(self) -> str:
        return (self._settings.llm_base_url.strip() or _DEFAULT_BASE_URL).rstrip("/")


def _usage(response: Any) -> tuple[int | None, int | None]:
    usage = getattr(response, "usage", None)
    prompt_tokens = getattr(usage, "prompt_tokens", None)
    completion_tokens = getattr(usage, "completion_tokens", None)
    return (
        prompt_tokens if isinstance(prompt_tokens, int) else None,
        completion_tokens if isinstance(completion_tokens, int) else None,
    )


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _finish_reason(response: Any) -> str | None:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return None
    value = getattr(choices[0], "finish_reason", None)
    return value if isinstance(value, str) else None


def _content_text(response: Any) -> str | None:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return None
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else None


def _json_object(content: str) -> dict[str, Any]:
    text = _strip_code_fence(content.strip())
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ModelCallError(FAILURE_SCHEMA, schema_error=SCHEMA_INVALID_JSON) from exc
    if not isinstance(payload, dict):
        raise ModelCallError(FAILURE_SCHEMA, schema_error=SCHEMA_NOT_OBJECT)
    return payload


def _strip_code_fence(text: str) -> str:
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _classify_error(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__.lower()
    if isinstance(exc, TimeoutError) or "timeout" in name:
        return FAILURE_TIMEOUT
    if status == 429 or "ratelimit" in name or "rate_limit" in name:
        return FAILURE_RATE_LIMITED
    if status == 401 or "authentication" in name or "unauthorized" in name:
        return FAILURE_UNAUTHORIZED
    if status == 403 or "permission" in name or "forbidden" in name:
        return FAILURE_FORBIDDEN
    if status in (301, 302, 303, 307, 308):
        return FAILURE_CONFIG
    if status in (400, 404, 422):
        return FAILURE_CONFIG
    if isinstance(status, int) and 500 <= status < 600:
        return FAILURE_SERVER
    if "connection" in name:
        return FAILURE_SERVER
    return FAILURE_SERVER
