"""Fake-provider tests for the isolated real-LLM E2E budget harness.

Every test uses an in-memory client. No DNS/HTTP request, no API key and no
database connection is made.
"""

from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import pytest

from app.core.settings import Settings
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.llm import (
    FAILURE_BUDGET,
    FAILURE_CONFIG,
    FAILURE_FORBIDDEN,
    FAILURE_SCHEMA,
    FAILURE_TIMEOUT,
    FAILURE_UNAUTHORIZED,
    AgentContext,
    ModelCallError,
)
from tests.e2e.harness import (
    FIXED_MODEL,
    MAX_INPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    BudgetExceeded,
    BudgetState,
    BudgetedClient,
    BudgetedCompletion,
    E2EConfig,
    E2EConfigError,
    build_completion,
    estimate_input_tokens,
    load_e2e_config,
    prepare_single_attempt_job,
    verify_database_target,
)

_DATABASE_URL = (
    "postgresql+psycopg://rentmate_app:change-me@127.0.0.1:1/rentmate_llm_e2e"
)
_ADMIN_DATABASE_URL = (
    "postgresql+psycopg://rentmate_migrator:change-me@127.0.0.1:1/rentmate_llm_e2e"
)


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


def _response(content: str = "", *, prompt_tokens: int = 3, completion_tokens: int = 4) -> object:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content or json.dumps(_payload(), ensure_ascii=False)))],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        ),
    )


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


class _StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(str(status_code))
        self.status_code = status_code


class _Client:
    def __init__(self, responses: list[object]) -> None:
        self.chat = SimpleNamespace(completions=_Completions(responses))


def _config(**overrides: object) -> E2EConfig:
    values: dict[str, object] = {
        "database_url": _DATABASE_URL,
        "admin_database_url": _ADMIN_DATABASE_URL,
        "database_name": "rentmate_llm_e2e",
        "api_key": "e2e-test-key",
    }
    values.update(overrides)
    return E2EConfig(**values)  # type: ignore[arg-type]


def _state(config: E2EConfig | None = None) -> BudgetState:
    settings = config or _config()
    return BudgetState(
        max_requests=settings.max_requests,
        max_input_tokens=settings.max_input_tokens,
        max_output_tokens=settings.max_output_tokens,
    )


def _context(text: str = "月租金4500元") -> AgentContext:
    return AgentContext(task_type="extract_material", text=text)


def _settings(config: E2EConfig | None = None) -> Settings:
    item = config or _config()
    return Settings(
        _env_file=None,
        database_url=item.database_url,
        database_url_migrator=item.admin_database_url,
        llm_enabled=True,
        llm_api_key=item.api_key,
        llm_base_url="https://api.deepseek.com",
        llm_model=FIXED_MODEL,
    )


def test_three_session_requests_are_allowed_and_output_is_capped() -> None:
    config = _config()
    state = _state(config)
    inner = _Client([_response(), _response(), _response()])
    completion = build_completion(config, state, inner_client=inner)

    for index in range(3):
        state.begin_job(f"job-{index}")
        result = completion.complete(_context(), repair_error=None, timeout_seconds=120)
        assert result["candidates"]
        assert state.requests_used == index + 1
        assert inner.chat.completions.calls[-1]["max_tokens"] == MAX_OUTPUT_TOKENS

    assert len(inner.chat.completions.calls) == 3
    assert state.job_calls == 1


def test_fourth_request_is_rejected_before_the_wrapped_client_is_called() -> None:
    config = _config()
    state = _state(config)
    inner = _Client([_response(), _response(), _response()])
    completion = build_completion(config, state, inner_client=inner)

    for index in range(3):
        state.begin_job(f"job-{index}")
        completion.complete(_context(), repair_error=None, timeout_seconds=120)

    state.begin_job("job-4")
    with pytest.raises(ModelCallError) as caught:
        completion.complete(_context(), repair_error=None, timeout_seconds=120)

    assert caught.value.code == FAILURE_CONFIG
    assert len(inner.chat.completions.calls) == 3
    assert state.requests_used == 3


def test_second_call_in_the_same_job_is_rejected_before_network() -> None:
    config = _config()
    state = _state(config)
    inner = _Client([_response(), _response()])
    completion = build_completion(config, state, inner_client=inner)

    state.begin_job("job-one")
    completion.complete(_context(), repair_error=None, timeout_seconds=120)
    with pytest.raises(ModelCallError) as caught:
        completion.complete(_context(), repair_error=None, timeout_seconds=120)

    assert caught.value.code == FAILURE_CONFIG
    assert len(inner.chat.completions.calls) == 1
    assert state.requests_used == 1


def test_input_over_eight_thousand_estimated_tokens_is_rejected_before_network() -> None:
    config = _config()
    state = _state(config)
    inner = _Client([_response()])
    completion = build_completion(config, state, inner_client=inner)
    context = _context("x" * (MAX_INPUT_TOKENS + 1))

    state.begin_job("job-large")
    with pytest.raises(ModelCallError) as caught:
        completion.complete(context, repair_error=None, timeout_seconds=120)

    assert caught.value.code == FAILURE_CONFIG
    assert inner.chat.completions.calls == []
    assert state.requests_used == 0


def test_requested_output_over_cap_is_rejected_before_network() -> None:
    state = _state()
    inner = _Client([_response()])
    client = BudgetedClient(inner, state)
    state.begin_job("job-output")

    with pytest.raises(BudgetExceeded):
        client.chat.completions.create(
            model=FIXED_MODEL,
            messages=[{"role": "user", "content": "x"}],
            max_tokens=MAX_OUTPUT_TOKENS + 1,
        )

    assert inner.chat.completions.calls == []
    assert state.requests_used == 0


def test_provider_output_over_the_budget_is_detected() -> None:
    state = _state()
    inner = _Client([_response(completion_tokens=MAX_OUTPUT_TOKENS + 1)])
    client = BudgetedCompletion(inner, state)
    state.begin_job("job-provider-over-output")

    with pytest.raises(BudgetExceeded):
        client.chat.completions.create(
            model=FIXED_MODEL,
            messages=[{"role": "user", "content": "x"}],
        )

    assert state.requests_used == 1
    assert len(inner.chat.completions.calls) == 1


def test_default_output_cap_is_sent_to_the_provider() -> None:
    state = _state()
    inner = _Client([_response()])
    client = BudgetedClient(inner, state)
    state.begin_job("job-default-output")

    client.chat.completions.create(
        model=FIXED_MODEL,
        messages=[{"role": "user", "content": "x"}],
    )

    assert inner.chat.completions.calls[0]["max_tokens"] == MAX_OUTPUT_TOKENS


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError(), FAILURE_TIMEOUT),
        (_StatusError(401), FAILURE_UNAUTHORIZED),
        (_StatusError(403), FAILURE_FORBIDDEN),
    ],
)
def test_transport_failure_never_causes_an_automatic_second_gateway_call(
    error: Exception, code: str
) -> None:
    config = _config()
    state = _state(config)
    inner = _Client([error])
    completion = build_completion(config, state, inner_client=inner)
    gateway = AgentGateway(_settings(config), completion)
    state.begin_job("job-failure")

    result = gateway.execute(_context(), renew=lambda: True)

    assert result.ok is False
    assert result.failure == code
    assert len(inner.chat.completions.calls) == 1
    assert state.requests_used == 1


def test_schema_failure_does_not_trigger_a_second_real_request() -> None:
    config = _config()
    state = _state(config)
    inner = _Client(["not json", _response()])
    completion = build_completion(config, state, inner_client=inner)
    gateway = AgentGateway(_settings(config), completion)
    state.begin_job("job-schema")

    result = gateway.execute(_context(), renew=lambda: True)

    assert result.ok is False
    # The invalid JSON stays the primary reason; the exhausted per-job budget
    # is recorded as the boundary that blocked the repair call. No second
    # request may reach the provider.
    assert result.failure == FAILURE_SCHEMA
    assert result.primary_failure == FAILURE_SCHEMA
    assert result.repair_blocked_by == FAILURE_BUDGET
    assert result.repair_blocked_by_budget is True
    # The fixture passes a bare string as the provider response, so the
    # adapter sees no assistant content and classifies it as empty_content.
    assert result.json_parse_status == "empty_content"
    assert result.empty_content is True
    assert len(inner.chat.completions.calls) == 1
    assert state.requests_used == 1


def test_new_gateway_and_new_job_do_not_reset_the_session_counter() -> None:
    config = _config()
    state = _state(config)
    first_inner = _Client([_response(), _response(), _response()])
    first = build_completion(config, state, inner_client=first_inner)
    for index in range(3):
        state.begin_job(f"job-{index}")
        first.complete(_context(), repair_error=None, timeout_seconds=120)

    second_inner = _Client([_response()])
    second = build_completion(config, state, inner_client=second_inner)
    second_gateway = AgentGateway(_settings(config), second)
    state.begin_job("job-new")

    result = second_gateway.execute(_context(), renew=lambda: True)

    assert result.ok is False
    assert result.failure == FAILURE_CONFIG
    assert second_inner.chat.completions.calls == []
    assert state.requests_used == 3


def test_missing_e2e_config_fails_closed_even_if_dev_variables_exist() -> None:
    with pytest.raises(E2EConfigError):
        load_e2e_config({})

    with pytest.raises(E2EConfigError) as caught:
        load_e2e_config(
            {
                "LLM_API_KEY": "dev-key",
                "DATABASE_URL": "postgresql+psycopg://rentmate:change-me@127.0.0.1/rentmate",
            }
        )
    assert "RENTMATE_E2E_PROVIDER" in str(caught.value)


def _valid_env() -> dict[str, str]:
    return {
        "RENTMATE_E2E_PROVIDER": "deepseek",
        "RENTMATE_E2E_MODEL": "deepseek-flash",
        "RENTMATE_E2E_DATABASE_NAME": "rentmate_llm_e2e",
        "RENTMATE_E2E_DATABASE_URL": _DATABASE_URL,
        "RENTMATE_E2E_ADMIN_DATABASE_URL": _ADMIN_DATABASE_URL,
        "RENTMATE_E2E_API_KEY": "e2e-key",
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("RENTMATE_E2E_PROVIDER", "openai"),
        ("RENTMATE_E2E_MODEL", "deepseek-chat"),
        ("RENTMATE_E2E_DATABASE_NAME", "rentmate"),
        ("RENTMATE_E2E_MAX_REQUESTS", "4"),
        ("RENTMATE_E2E_MAX_INPUT_TOKENS", "8001"),
        ("RENTMATE_E2E_MAX_OUTPUT_TOKENS", "4097"),
    ],
)
def test_unsafe_or_over_cap_configuration_is_rejected(key: str, value: str) -> None:
    env = _valid_env()
    env[key] = value
    with pytest.raises(E2EConfigError):
        load_e2e_config(env)


def test_missing_e2e_key_does_not_fall_back_to_llm_key() -> None:
    env = _valid_env()
    env.pop("RENTMATE_E2E_API_KEY")
    env["LLM_API_KEY"] = "dev-key"
    with pytest.raises(E2EConfigError) as caught:
        load_e2e_config(env)
    assert "RENTMATE_E2E_API_KEY" in str(caught.value)


def test_e2e_database_url_must_match_the_declared_database() -> None:
    env = _valid_env()
    env["RENTMATE_E2E_DATABASE_URL"] = (
        "postgresql+psycopg://rentmate_app:change-me@127.0.0.1:1/rentmate_test"
    )
    with pytest.raises(E2EConfigError):
        load_e2e_config(env)


def test_single_attempt_setup_only_updates_a_queued_job() -> None:
    class _Result:
        rowcount = 1

    class _Session:
        def __init__(self) -> None:
            self.statement = ""
            self.params: dict[str, object] = {}

        def execute(self, statement: object, params: dict[str, object]) -> _Result:
            self.statement = str(statement)
            self.params = params
            return _Result()

    session = _Session()
    prepare_single_attempt_job(session, "job-1")

    assert "max_attempts = 1" in session.statement
    assert "status = 'queued'" in session.statement
    assert session.params == {"job_id": "job-1"}


class _FakeResult:
    def __init__(self, *, mapping: dict[str, object] | None = None, scalar: object = None) -> None:
        self._mapping = mapping
        self._scalar = scalar

    def mappings(self):
        result = self

        class _Mappings:
            def one(self):
                return result._mapping

        return _Mappings()

    def scalar_one(self):
        return self._scalar


class _FakeConnection:
    def __init__(self, *, app: bool, values: dict[str, object]) -> None:
        self._app = app
        self._values = values

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, *_args, **_kwargs):
        if self._app:
            return _FakeResult(mapping=self._values)
        if "current_database" in str(statement):
            return _FakeResult(scalar=self._values["db"])
        return _FakeResult(scalar=self._values["revision"])


class _FakeEngine:
    def __init__(self, *, app: bool, values: dict[str, object]) -> None:
        self._app = app
        self._values = values

    def connect(self):
        return _FakeConnection(app=self._app, values=self._values)

    def dispose(self) -> None:
        pass


def _patch_engines(monkeypatch: pytest.MonkeyPatch, *, db: str, role: str, revision: str, superuser: bool) -> None:
    app_values = {"db": db, "role": role, "is_superuser": superuser}
    admin_values = {"db": db, "revision": revision}
    engines = [
        _FakeEngine(app=True, values=app_values),
        _FakeEngine(app=False, values=admin_values),
    ]
    monkeypatch.setattr("tests.e2e.harness.create_engine", lambda *_a, **_k: engines.pop(0))


def test_database_target_validation_is_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config()

    _patch_engines(
        monkeypatch,
        db="rentmate_llm_e2e",
        role="rentmate_app",
        revision="0018_ai_task_authorization",
        superuser=False,
    )
    assert verify_database_target(config)["database"] == "rentmate_llm_e2e"

    _patch_engines(
        monkeypatch,
        db="rentmate",
        role="rentmate_app",
        revision="0018_ai_task_authorization",
        superuser=False,
    )
    with pytest.raises(E2EConfigError):
        verify_database_target(config)

    _patch_engines(
        monkeypatch,
        db="rentmate_llm_e2e",
        role="rentmate",
        revision="0018_ai_task_authorization",
        superuser=True,
    )
    with pytest.raises(E2EConfigError):
        verify_database_target(config)

    _patch_engines(
        monkeypatch,
        db="rentmate_llm_e2e",
        role="rentmate_app",
        revision="0016_role_grants",
        superuser=False,
    )
    with pytest.raises(E2EConfigError):
        verify_database_target(config)


def test_e2e_sdk_client_is_built_with_retries_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _FakeOpenAI:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setitem(
        sys.modules,
        "openai",
        types.SimpleNamespace(OpenAI=_FakeOpenAI),
    )
    build_completion(_config(), _state())

    assert captured["max_retries"] == 0
    assert captured["base_url"] == "https://api.deepseek.com"
    assert captured["api_key"] == "e2e-test-key"


def test_budget_state_cannot_exceed_the_configured_e2e_limits() -> None:
    with pytest.raises(E2EConfigError):
        build_completion(_config(max_requests=2), BudgetState(max_requests=3))


def test_estimate_is_a_conservative_upper_bound_not_character_count() -> None:
    messages = [{"role": "user", "content": "月租金4500元"}]
    estimate = estimate_input_tokens(messages)
    assert estimate >= len("月租金4500元".encode("utf-8"))
    assert estimate > len("月租金4500元")
