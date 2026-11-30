from app.core.settings import Settings
from app.modules.agent.jobs import get_handler, registered_task_types
from app.worker_main import describe_worker, register_worker_handlers, worker_database_url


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
