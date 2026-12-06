"""Fake-provider tests for the W2 three-material session guards.

No test in this module opens a network connection, reads the project ``.env``
or touches a database. The real isolated-database dry-run is a separate manual
entry (``python -m tests.e2e.real_deepseek_e2e --dry-run``).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.core.settings import Settings
from app.modules.agent.execution import ExecutionStatus
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.llm import FAILURE_CONFIG, AgentContext
from app.modules.agent.schemas import MaterialCandidates
from tests.e2e import real_deepseek_e2e
from tests.e2e.fixtures import MATERIALS, SAMPLE_ONE, SAMPLE_THREE, SAMPLE_TWO
from tests.e2e.harness import (
    DEV_KEY_REUSE_FLAG,
    KEY_SOURCE_DEV_REUSE,
    BudgetState,
    BudgetedCompletion,
    E2EConfig,
    E2EConfigError,
    QueuedJobRow,
    build_completion,
    choose_claim_target,
    load_e2e_config,
    load_e2e_config_reusing_dev_key,
    write_evidence,
)
from tests.e2e.provider_capture import CapturingClient, ProviderCapture
from tests.e2e.session import build_evidence

_DATABASE_URL = "postgresql+psycopg://rentmate_app:change-me@127.0.0.1:1/rentmate_llm_e2e"
_ADMIN_DATABASE_URL = "postgresql+psycopg://rentmate_migrator:change-me@127.0.0.1:1/rentmate_llm_e2e"


def _valid_env(*, with_key: bool = True) -> dict[str, str]:
    env = {
        "RENTMATE_E2E_PROVIDER": "deepseek",
        "RENTMATE_E2E_MODEL": "deepseek-flash",
        "RENTMATE_E2E_DATABASE_NAME": "rentmate_llm_e2e",
        "RENTMATE_E2E_DATABASE_URL": _DATABASE_URL,
        "RENTMATE_E2E_ADMIN_DATABASE_URL": _ADMIN_DATABASE_URL,
    }
    if with_key:
        env["RENTMATE_E2E_API_KEY"] = "e2e-key"
    return env


def _config() -> E2EConfig:
    return E2EConfig(
        database_url=_DATABASE_URL,
        admin_database_url=_ADMIN_DATABASE_URL,
        database_name="rentmate_llm_e2e",
        api_key="e2e-test-key",
    )


def _settings(api_key: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL,
        database_url_migrator=_ADMIN_DATABASE_URL,
        llm_enabled=True,
        llm_api_key=api_key,
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-flash",
    )


def _response(content: str, *, prompt_tokens: int = 3, completion_tokens: int = 4) -> object:
    return SimpleNamespace(
        id="resp-1",
        model="deepseek-flash",
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


class _Completions:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return self.responses.pop(0)


class _Client:
    def __init__(self, responses: list[object]) -> None:
        self.chat = SimpleNamespace(completions=_Completions(responses))


# --- 1. explicit local-key entry -------------------------------------------


def test_local_key_requires_the_explicit_opt_in_flag() -> None:
    with pytest.raises(E2EConfigError) as caught:
        load_e2e_config_reusing_dev_key(
            _valid_env(with_key=False),
            dev_settings=_settings("local-secret"),
        )
    assert DEV_KEY_REUSE_FLAG in str(caught.value)


def test_local_key_is_read_only_after_opt_in_and_never_in_repr() -> None:
    env = _valid_env(with_key=False)
    env[DEV_KEY_REUSE_FLAG] = "1"

    config = load_e2e_config_reusing_dev_key(env, dev_settings=_settings("local-secret"))

    assert config.api_key == "local-secret"
    assert config.key_source == KEY_SOURCE_DEV_REUSE
    assert "local-secret" not in repr(config)
    assert "RENTMATE_E2E_API_KEY" not in env


def test_local_key_missing_in_development_settings_is_refused() -> None:
    env = _valid_env(with_key=False)
    env[DEV_KEY_REUSE_FLAG] = "1"
    with pytest.raises(E2EConfigError):
        load_e2e_config_reusing_dev_key(env, dev_settings=_settings(""))


def test_ordinary_loader_never_constructs_settings_or_reads_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbidden() -> Settings:  # pragma: no cover - must not run
        raise AssertionError("load_e2e_config must not read .env or Settings")

    monkeypatch.setattr("tests.e2e.harness.Settings", _forbidden)

    config = load_e2e_config(_valid_env())

    assert config.key_source == "e2e"
    assert config.api_key == "e2e-key"


def test_ordinary_loader_does_not_fall_back_to_llm_key() -> None:
    env = _valid_env(with_key=False)
    env["LLM_API_KEY"] = "dev-key"
    with pytest.raises(E2EConfigError) as caught:
        load_e2e_config(env)
    assert "RENTMATE_E2E_API_KEY" in str(caught.value)


def test_dry_run_config_never_reads_the_local_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbidden() -> Settings:  # pragma: no cover - must not run
        raise AssertionError("--dry-run must not read .env or Settings")

    monkeypatch.setattr("tests.e2e.harness.Settings", _forbidden)

    config = real_deepseek_e2e.resolve_config(
        _valid_env(with_key=False),
        use_local_key=False,
        dry_run=True,
    )

    assert config.api_key == "dry-run-no-provider-call"


def test_cli_flag_is_explicit_and_conflicts_with_dry_run() -> None:
    assert real_deepseek_e2e.parse_args([]).use_local_llm_key is False
    assert real_deepseek_e2e.parse_args(["--use-local-llm-key"]).use_local_llm_key is True
    with pytest.raises(SystemExit):
        real_deepseek_e2e.parse_args(["--dry-run", "--use-local-llm-key"])


def test_use_local_key_sets_the_internal_flag_without_mutating_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    sentinel = object()

    def _fake(env: dict[str, str], **_kwargs: object) -> object:
        captured["flag"] = env.get(DEV_KEY_REUSE_FLAG)
        captured["original_flag"] = _valid_env(with_key=False).get(DEV_KEY_REUSE_FLAG)
        return sentinel

    monkeypatch.setattr(real_deepseek_e2e, "load_e2e_config_reusing_dev_key", _fake)
    env = _valid_env(with_key=False)

    result = real_deepseek_e2e.resolve_config(env, use_local_key=True, dry_run=False)

    assert result is sentinel
    assert captured["flag"] == "1"
    assert captured["original_flag"] is None
    assert DEV_KEY_REUSE_FLAG not in env


# --- 2. shared session budget ----------------------------------------------


def test_three_material_jobs_share_one_budget_and_fourth_is_pre_network() -> None:
    config = _config()
    state = BudgetState(
        max_requests=config.max_requests,
        max_input_tokens=config.max_input_tokens,
        max_output_tokens=config.max_output_tokens,
    )
    inner = _Client([_response('{"candidates": []}') for _ in range(3)])
    completion = build_completion(config, state, inner_client=inner)
    context = AgentContext(task_type="extract_material", text="合成材料")

    for index in range(3):
        state.begin_job(f"material-{index}")
        completion.complete(context, repair_error=None, timeout_seconds=120)
        assert state.requests_used == index + 1

    assert len(inner.chat.completions.calls) == 3

    gateway = AgentGateway(_settings("e2e-test-key"), completion)
    state.begin_job("material-4")
    result = gateway.execute(context, renew=lambda: True)

    assert result.ok is False
    assert result.failure == FAILURE_CONFIG
    assert len(inner.chat.completions.calls) == 3
    assert state.requests_used == 3


def test_budgeted_client_is_still_wrapped_when_a_capture_proxy_is_added() -> None:
    state = BudgetState()
    state.begin_job("job-1")
    inner = _Client([_response('{"candidates": []}')])
    completion = build_completion(
        _config(),
        state,
        inner_client=CapturingClient(inner, ProviderCapture(), state),
    )

    completion.complete(
        AgentContext(task_type="extract_material", text="合成材料"),
        repair_error=None,
        timeout_seconds=120,
    )

    assert len(inner.chat.completions.calls) == 1
    assert state.requests_used == 1


# --- 3. deterministic job target -------------------------------------------


def _row(job_id: uuid.UUID, second: int) -> QueuedJobRow:
    return QueuedJobRow(
        id=job_id,
        created_at=datetime(2026, 12, 6, 0, 0, second, tzinfo=timezone.utc),
    )


def test_claim_target_accepts_only_the_requested_oldest_job() -> None:
    expected = uuid.uuid4()
    other = uuid.uuid4()

    choose_claim_target([_row(expected, 1)], expected)

    with pytest.raises(E2EConfigError):
        choose_claim_target([_row(other, 1)], expected)
    with pytest.raises(E2EConfigError):
        choose_claim_target([_row(other, 1), _row(expected, 2)], expected)
    with pytest.raises(E2EConfigError):
        choose_claim_target([], expected)


def test_claim_target_refuses_an_ambiguous_created_at_tie() -> None:
    expected = uuid.uuid4()
    with pytest.raises(E2EConfigError):
        choose_claim_target([_row(expected, 1), _row(uuid.uuid4(), 1)], expected)


# --- 4. raw output / parsed output / business result correlation ------------


def test_capture_records_raw_content_usage_and_job_scope() -> None:
    capture = ProviderCapture()
    state = BudgetState()
    state.begin_job("material-1")
    client = CapturingClient(
        _Client([_response('{"candidates": []}', prompt_tokens=11, completion_tokens=7)]),
        capture,
        state,
    )

    client.chat.completions.create(
        model="deepseek-flash",
        messages=[{"role": "user", "content": "合成材料"}],
        max_tokens=2048,
    )

    recorded = capture.for_job("material-1")
    assert len(recorded) == 1
    assert recorded[0]["content"] == '{"candidates": []}'
    assert recorded[0]["job_id"] == "material-1"
    assert recorded[0]["prompt_tokens"] == 11
    assert recorded[0]["completion_tokens"] == 7
    assert recorded[0]["max_tokens"] == 2048
    assert recorded[0]["messages_sha256"]
    assert capture.for_job("material-2") == []


def test_evidence_correlates_raw_parsed_persisted_and_dropped() -> None:
    job_id = uuid.uuid4()
    material_id = uuid.uuid4()
    evidence = build_evidence(
        job_id=job_id,
        material_id=material_id,
        expected={"key": "simple"},
        status=ExecutionStatus("succeeded", dropped=2),
        job={"target_id": str(material_id)},
        model_calls=[{"ok": True, "output": {"candidates": []}}],
        raw_calls=[{"content": '{"candidates": []}', "job_id": str(job_id)}],
        persisted={"assertion_count": 0},
        budget={"requests_used": 1},
    )

    assert evidence["job_id"] == str(job_id)
    assert evidence["material_id"] == str(material_id)
    assert evidence["outcome"] == "succeeded"
    assert evidence["dropped"] == 2
    assert evidence["model_calls"] == 1
    assert evidence["raw_provider_calls"][0]["content"] == '{"candidates": []}'
    assert evidence["parsed_model_calls"][0]["ok"] is True
    assert evidence["persisted"]["assertion_count"] == 0
    assert evidence["budget"]["requests_used"] == 1


def test_evidence_writer_refuses_to_persist_the_api_key(tmp_path) -> None:
    target = tmp_path / "evidence.json"
    with pytest.raises(E2EConfigError):
        write_evidence(target, {"api_key": "sk-secret"}, secret="sk-secret")
    assert target.exists() is False


# --- 5. dry-run samples are schema-valid and evidence-quotable -------------


@pytest.mark.parametrize("material", MATERIALS, ids=[item.key for item in MATERIALS])
def test_dry_run_output_is_schema_valid_and_quotes_the_source(material) -> None:
    response = real_deepseek_e2e._dry_response(material.key, 1)
    payload = json.loads(response.choices[0].message.content)
    parsed = MaterialCandidates.model_validate(payload)

    for candidate in parsed.candidates:
        assert candidate.excerpt in material.text


def test_dry_run_keeps_the_ambiguous_material_empty() -> None:
    response = real_deepseek_e2e._dry_response(SAMPLE_THREE.key, 3)
    payload = json.loads(response.choices[0].message.content)
    assert payload == {"candidates": []}


def test_samples_cover_simple_medium_and_ambiguous() -> None:
    assert [item.key for item in MATERIALS] == ["simple", "medium", "ambiguous"]
    assert "4500" in SAMPLE_ONE.text
    assert "5200" in SAMPLE_TWO.text
    assert "大概五千左右" in SAMPLE_THREE.text
