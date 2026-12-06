from datetime import datetime, timezone

import pytest

from app.core.settings import Settings
from app.modules.agent.deepseek import DeepSeekCompletion
from app.modules.agent.jobs import clear_handlers, get_handler, registered_task_types
from app.worker_main import (
    _worker_id,
    build_model_completion,
    describe_worker,
    ensure_extract_handler,
    register_agent_handlers,
    register_worker_handlers,
    run_worker_round,
    worker_database_url,
)


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        "llm_enabled": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_worker_reports_idle_without_inventing_session_ttl() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        llm_enabled=False,
    )
    text = describe_worker(settings)
    assert "no job handlers registered" in text
    assert "llm_enabled=False" in text
    assert "session_absolute_ttl_seconds=unset" in text
    assert "session_idle_ttl_seconds=unset" in text
    assert "prompt_version=agent4.5" in text
    assert "llm_max_calls_per_job=1" in text


def test_worker_prompt_version_is_agent45() -> None:
    from app.modules.agent.prompting import PROMPT_VERSION

    assert PROMPT_VERSION == "agent4.5"
    described = describe_worker(
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
            llm_enabled=False,
        )
    )
    assert "prompt_version=agent4.5" in described
    assert "prompt_version=agent4.2" not in described


def test_worker_instance_id_is_unique_even_when_pid_is_reused() -> None:
    # Containers commonly run every replica as PID 1. The lease identity must
    # therefore come from the process instance, not the numeric PID.
    first = _worker_id()
    second = _worker_id()
    assert first.startswith("worker-")
    assert second.startswith("worker-")
    assert first != second
    assert len(first) <= 64
    assert len(second) <= 64


def test_worker_database_url_ignores_migrator() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://app:change-me@127.0.0.1:5432/rentmate",
        database_url_migrator="postgresql+psycopg://migrator:change-me@127.0.0.1:5432/rentmate",
    )
    chosen = worker_database_url(settings)
    assert chosen == settings.database_url
    assert "migrator" not in chosen


def test_worker_startup_registers_cleanup_handler() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
    )
    register_worker_handlers(settings)
    assert registered_task_types() == ("cleanup_material_file",)
    handler = get_handler("cleanup_material_file")
    assert handler is not None
    assert handler({"material_id": "m-1", "storage_key": None}) is None


def test_worker_disables_extraction_without_llm() -> None:
    settings = _settings(llm_enabled=False, llm_api_key="", llm_model="")

    assert build_model_completion(settings) is None
    register_worker_handlers(settings)
    assert register_agent_handlers(None, settings, None) is False  # type: ignore[arg-type]
    assert registered_task_types() == ("cleanup_material_file",)


def test_worker_rejects_enabled_llm_without_key() -> None:
    settings = _settings(llm_enabled=True, llm_api_key="", llm_model="test-model")

    with pytest.raises(RuntimeError, match="LLM_API_KEY"):
        build_model_completion(settings)


def test_worker_rejects_enabled_llm_without_model() -> None:
    settings = _settings(llm_enabled=True, llm_api_key="test-key", llm_model="")

    with pytest.raises(RuntimeError, match="LLM_MODEL"):
        build_model_completion(settings)


def test_worker_rejects_enabled_llm_without_provider() -> None:
    settings = _settings(
        llm_enabled=True,
        llm_provider="",
        llm_api_key="test-key",
        llm_model="test-model",
    )

    with pytest.raises(RuntimeError, match="LLM_PROVIDER"):
        build_model_completion(settings)


def test_worker_rejects_unsupported_provider() -> None:
    settings = _settings(
        llm_enabled=True,
        llm_provider="unsupported-provider",
        llm_api_key="test-key",
        llm_model="test-model",
    )

    with pytest.raises(RuntimeError, match="LLM_PROVIDER"):
        build_model_completion(settings)


def test_worker_startup_requires_extract_handler() -> None:
    clear_handlers()
    ensure_extract_handler(None)

    with pytest.raises(RuntimeError, match="extract_material"):
        ensure_extract_handler(object())  # type: ignore[arg-type]


def test_worker_config_errors_do_not_echo_the_api_key() -> None:
    settings = _settings(
        llm_enabled=True,
        llm_api_key="super-secret-key",
        llm_model="",
    )

    with pytest.raises(RuntimeError) as raised:
        build_model_completion(settings)
    assert "super-secret-key" not in str(raised.value)
    assert "super-secret-key" not in describe_worker(settings)
    assert "llm_api_key_present=True" in describe_worker(settings)


def test_worker_reports_extract_handler_absence_when_llm_is_disabled() -> None:
    settings = _settings(llm_enabled=False, llm_api_key="", llm_model="")
    register_worker_handlers(settings)
    register_agent_handlers(None, settings, None)  # type: ignore[arg-type]

    described = describe_worker(settings)
    assert "extract_material_registered=false" in described
    assert "llm_enabled=False" in described
    assert "cleanup_material_file" in described


def test_worker_registers_extract_handler_when_model_is_configured() -> None:
    settings = _settings(
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="test-model",
    )

    model = build_model_completion(settings)
    register_worker_handlers(settings)

    assert isinstance(model, DeepSeekCompletion)
    assert register_agent_handlers(None, settings, model) is True  # type: ignore[arg-type]
    assert set(registered_task_types()) == {
        "cleanup_material_file",
        "extract_material",
        "extract_commitments",
        "organize_observation",
        "extract_contract_items",
    }


def test_worker_round_runs_cleanup_and_extract_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []

    def fake_cleanup(*args: object, **kwargs: object) -> None:
        calls.append(("cleanup", args[3] if len(args) > 3 else kwargs.get("task_types")))

    def fake_extract(*args: object, **kwargs: object) -> None:
        calls.append(("extract", None))

    def fake_claim(*args: object, **kwargs: object) -> None:
        calls.append(("claim", kwargs.get("callback")))

    monkeypatch.setattr("app.worker_main.run_iteration", fake_cleanup)
    monkeypatch.setattr("app.worker_main.run_extract_iteration", fake_extract)
    monkeypatch.setattr("app.worker_main.run_claim_iteration", fake_claim)

    callback = object()
    run_worker_round(
        None,  # type: ignore[arg-type]
        "worker-test",
        datetime.now(timezone.utc),
        claim_callback=callback,  # type: ignore[arg-type]
    )

    assert calls == [
        ("cleanup", ("cleanup_material_file",)),
        ("extract", None),
        ("claim", callback),
    ]
