"""DeepSeek adapter and first-invalid-JSON repair behavior. No network, no DB."""

import json
import sys
import types
from types import SimpleNamespace

import pytest

from app.core.settings import Settings
from app.modules.agent.deepseek import DeepSeekCompletion
from app.modules.agent.gateway import AgentGateway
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

_DATABASE_URL = "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate"


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL,
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="test-model",
    )


def _context() -> AgentContext:
    return AgentContext(task_type="extract_material", text="材料里写月租金4500元")


def _candidate() -> dict[str, object]:
    return {
        "target_item_code": "rent_monthly",
        "name": "月租金",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": "月租金4500元",
        "locator": {"page": 1, "char_start": 0, "char_end": 8},
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }


def _payload() -> dict[str, object]:
    return {"candidates": [_candidate()]}


def _response(content: str | None) -> object:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class _Completions:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _Client:
    def __init__(self, responses: list[object]) -> None:
        self.chat = SimpleNamespace(completions=_Completions(responses))


def _adapter(responses: list[object]) -> tuple[DeepSeekCompletion, _Client]:
    client = _Client(responses)
    return DeepSeekCompletion(_settings(), client), client


def test_complete_sends_json_mode_and_returns_mapping() -> None:
    adapter, client = _adapter([_response(json.dumps(_payload(), ensure_ascii=False))])

    result = adapter.complete(_context(), repair_error=None, timeout_seconds=120)

    assert result == _payload()
    call = client.chat.completions.calls[0]
    assert call["model"] == "test-model"
    assert call["response_format"] == {"type": "json_object"}
    assert call["temperature"] == 0
    assert call["timeout"] == 120
    messages = call["messages"]
    assert messages[0]["role"] == "system"
    assert "json" in messages[0]["content"].lower()
    assert messages[1] == {"role": "user", "content": _context().text}


def test_repair_error_is_added_to_the_second_request() -> None:
    adapter, client = _adapter([_response(json.dumps(_payload(), ensure_ascii=False))])

    adapter.complete(
        _context(),
        repair_error="candidates.0.name: Field required",
        timeout_seconds=120,
    )

    messages = client.chat.completions.calls[0]["messages"]
    assert len(messages) == 3
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user"
    assert messages[2]["role"] == "user"
    assert "candidates.0.name" in messages[2]["content"]
    assert "json" in messages[2]["content"].lower()


@pytest.mark.parametrize("content", [None, "", "[]", "null", "not json"])
def test_invalid_json_raises_schema_error(content: str | None) -> None:
    adapter, _client = _adapter([_response(content)])

    with pytest.raises(ModelCallError) as caught:
        adapter.complete(_context(), repair_error=None, timeout_seconds=120)

    assert caught.value.code == FAILURE_SCHEMA


def test_markdown_fence_is_stripped_before_json_decode() -> None:
    fenced = "```json\n" + json.dumps(_payload(), ensure_ascii=False) + "\n```"
    adapter, _client = _adapter([_response(fenced)])

    assert adapter.complete(_context(), repair_error=None, timeout_seconds=120) == _payload()


class _StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(str(status_code))
        self.status_code = status_code


class APIConnectionError(Exception):
    """Name matches the OpenAI SDK connection error class."""


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError(), FAILURE_TIMEOUT),
        (_StatusError(429), FAILURE_RATE_LIMITED),
        (_StatusError(401), FAILURE_UNAUTHORIZED),
        (_StatusError(403), FAILURE_FORBIDDEN),
        (_StatusError(400), FAILURE_CONFIG),
        (_StatusError(500), FAILURE_SERVER),
        (APIConnectionError(), FAILURE_SERVER),
    ],
)
def test_transport_errors_are_mapped(error: Exception, code: str) -> None:
    adapter, _client = _adapter([error])

    with pytest.raises(ModelCallError) as caught:
        adapter.complete(_context(), repair_error=None, timeout_seconds=120)

    assert caught.value.code == code


def test_default_client_disables_sdk_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _FakeOpenAI:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_FakeOpenAI))
    adapter = DeepSeekCompletion(_settings())

    client = adapter._build_client()

    assert isinstance(client, _FakeOpenAI)
    assert captured == {
        "api_key": "test-key",
        "base_url": "https://api.deepseek.com",
        "max_retries": 0,
    }


def test_client_build_failure_is_config(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FailingOpenAI:
        def __init__(self, **_kwargs: object) -> None:
            raise RuntimeError("bad client configuration")

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_FailingOpenAI))
    adapter = DeepSeekCompletion(_settings())

    with pytest.raises(ModelCallError) as caught:
        adapter._build_client()

    assert caught.value.code == FAILURE_CONFIG



def test_gateway_repairs_first_invalid_json_once() -> None:
    adapter, client = _adapter(
        [
            _response("not json"),
            _response(json.dumps(_payload(), ensure_ascii=False)),
        ]
    )
    gateway = AgentGateway(_settings(), adapter)

    result = gateway.execute(_context())

    assert result.ok is True
    assert result.failure is None
    calls = client.chat.completions.calls
    assert len(calls) == 2
    assert calls[0]["messages"][1] == {"role": "user", "content": _context().text}
    assert calls[1]["messages"][1] == {"role": "user", "content": _context().text}
    repair_message = calls[1]["messages"][2]["content"]
    assert "json" in repair_message.lower()


def test_gateway_stops_after_second_invalid_json() -> None:
    adapter, client = _adapter([_response("not json"), _response("still not json")])
    gateway = AgentGateway(_settings(), adapter)

    result = gateway.execute(_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.retryable is True
    assert len(client.chat.completions.calls) == 2
