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


def test_openapi_exposes_registered_routes(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    assert set(app.openapi()["paths"]) == {
        "/healthz",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
        "/api/v1/properties/{pid}/materials",
        "/api/v1/materials/{mid}",
        "/api/v1/materials/{mid}/content",
        "/api/v1/materials/{mid}/impact",
        "/api/v1/materials/{mid}/extract",
        "/api/v1/materials/{mid}/links",
        "/api/v1/materials/{mid}/links/{target_type}/{target_id}",
        "/api/v1/properties/{pid}/items",
        "/api/v1/items/{iid}",
        "/api/v1/items/{iid}/confirm",
        "/api/v1/items/{iid}/exclude",
        "/api/v1/items/{iid}/restore",
        "/api/v1/items/{iid}/recheck",
        "/api/v1/items/{iid}/history",
        "/api/v1/items/{iid}/differences",
        "/api/v1/differences/{did}/resolve",
        # M02 planning
        "/api/v1/plans",
        "/api/v1/plans/{plan_id}",
        "/api/v1/plans/{plan_id}/requirements",
        "/api/v1/requirements/{requirement_id}",
        # M03 property
        "/api/v1/plans/{plan_id}/properties",
        "/api/v1/properties/{property_id}",
        "/api/v1/properties/{property_id}/overview",
        # M06 communication
        "/api/v1/properties/{property_id}/communications",
        "/api/v1/communications/{record_id}",
        "/api/v1/communications/{record_id}/versions",
        # M09 issue
        "/api/v1/properties/{property_id}/issues",
        "/api/v1/issues/{issue_id}",
        "/api/v1/issues/{issue_id}/logs",
        "/api/v1/issues/{issue_id}/links",
    }
