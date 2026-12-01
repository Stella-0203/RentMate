"""DeepSeek OpenAI-compatible adapter for the model-call port.

The adapter sends one Chat Completions request, converts the returned JSON text
to a mapping, and classifies transport errors. It does not validate the
MaterialCandidates schema; AgentGateway owns that step.
"""

import json
from collections.abc import Mapping
from typing import Any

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
)

_DEFAULT_BASE_URL = "https://api.deepseek.com"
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

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        client = self._client
        if client is None:
            client = self._build_client()
            self._client = client
        response = self._create(client, context, repair_error, timeout_seconds)
        return _json_object(_content_of(response))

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
                timeout=timeout_seconds,
            )
        except Exception as exc:
            raise ModelCallError(_classify_error(exc)) from exc

    def _build_client(self) -> Any:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise ModelCallError(FAILURE_CONFIG) from exc
        try:
            return OpenAI(
                api_key=self._settings.llm_api_key,
                base_url=self._base_url(),
                max_retries=0,
            )
        except Exception as exc:
            raise ModelCallError(FAILURE_CONFIG) from exc

    def _base_url(self) -> str:
        return (self._settings.llm_base_url.strip() or _DEFAULT_BASE_URL).rstrip("/")


def _content_of(response: Any) -> str:
    choices = getattr(response, "choices", None)
    if not choices:
        raise ModelCallError(FAILURE_SCHEMA)
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None)
    if not isinstance(content, str) or not content.strip():
        raise ModelCallError(FAILURE_SCHEMA)
    return content


def _json_object(content: str) -> dict[str, Any]:
    text = _strip_code_fence(content.strip())
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ModelCallError(FAILURE_SCHEMA) from exc
    if not isinstance(payload, dict):
        raise ModelCallError(FAILURE_SCHEMA)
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
    if status in (400, 404, 422):
        return FAILURE_CONFIG
    if isinstance(status, int) and 500 <= status < 600:
        return FAILURE_SERVER
    if "connection" in name:
        return FAILURE_SERVER
    return FAILURE_SERVER
