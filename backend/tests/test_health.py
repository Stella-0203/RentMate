from pathlib import Path

from fastapi.testclient import TestClient

from app.core.settings import Settings
from app.main import create_app


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:1/rentmate",
        storage_dir=str(tmp_path / "uploads"),
        llm_enabled=False,
    )


def test_healthz_responds_when_database_is_down(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"] == {"database": "error", "storage": "ok"}


def test_openapi_exposes_only_the_health_route(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    assert set(app.openapi()["paths"]) == {
        "/healthz",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
    }
