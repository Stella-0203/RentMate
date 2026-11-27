from app.core.settings import Settings
from app.worker_main import describe_worker, worker_database_url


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
