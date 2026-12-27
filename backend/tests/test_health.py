from pathlib import Path
import time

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


def test_healthz_probe_is_bounded_when_database_is_down(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        started = time.monotonic()
        response = client.get("/healthz")
        elapsed = time.monotonic() - started
    assert response.status_code == 503
    assert elapsed < 5.0


def test_livez_does_not_touch_the_database(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        response = client.get("/livez")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_openapi_exposes_registered_routes(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    paths = app.openapi()["paths"]
    assert set(paths) == {
        "/healthz",
        "/livez",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
        "/api/v1/plans",
        "/api/v1/plans/{plan_id}",
        "/api/v1/plans/{plan_id}/requirements",
        "/api/v1/requirements/{rid}",
        "/api/v1/plans/{plan_id}/properties",
        "/api/v1/plans/{plan_id}/comparisons",
        "/api/v1/comparisons/{cid}",
        "/api/v1/comparisons/{cid}/properties",
        "/api/v1/comparisons/{cid}/properties/{property_id}",
        "/api/v1/comparisons/{cid}/generate",
        "/api/v1/comparisons/{cid}/results",
        "/api/v1/results/{rid}",
        "/api/v1/properties/{pid}",
        "/api/v1/properties/{pid}/overview",
        "/api/v1/properties/{pid}/materials",
        "/api/v1/materials/{mid}",
        "/api/v1/materials/{mid}/content",
        "/api/v1/materials/{mid}/impact",
        "/api/v1/materials/{mid}/claims",
        "/api/v1/materials/{mid}/extract",
        "/api/v1/materials/{mid}/links",
        "/api/v1/materials/{mid}/links/{target_type}/{target_id}",
        "/api/v1/properties/{pid}/communications",
        "/api/v1/communications/{cid}",
        "/api/v1/communications/{cid}/versions",
        "/api/v1/communications/{cid}/claims",
        "/api/v1/claims/{clid}/dispose",
        "/api/v1/properties/{pid}/issues",
        "/api/v1/issues/{iid}",
        "/api/v1/issues/{iid}/logs",
        "/api/v1/issues/{iid}/links",
        "/api/v1/properties/{pid}/items",
        "/api/v1/items/{iid}",
        "/api/v1/items/{iid}/confirm",
        "/api/v1/items/{iid}/exclude",
        "/api/v1/items/{iid}/restore",
        "/api/v1/items/{iid}/recheck",
        "/api/v1/items/{iid}/history",
        "/api/v1/items/{iid}/differences",
        "/api/v1/differences/{did}/resolve",
        "/api/v1/properties/{pid}/viewings",
        "/api/v1/viewings/{vid}",
        "/api/v1/viewings/{vid}/observations",
        "/api/v1/viewings/{vid}/organize",
        "/api/v1/viewings/{vid}/claims",
        "/api/v1/properties/{pid}/verifications",
        "/api/v1/verifications/{vid}",
        "/api/v1/verifications/{vid}/recheck",
        "/api/v1/verification-items/{viid}",
        "/api/v1/verification-items/{viid}/disposition",
        "/api/v1/verification-items/{viid}/archive-link",
        "/api/v1/admin/overview",
        "/api/v1/admin/jobs",
        "/api/v1/jobs/{job_id}",
        "/api/v1/jobs",
        "/api/v1/jobs/{job_id}/authorize",
        "/api/v1/ai/status",
        "/api/v1/ai/binding-codes",
        "/api/v1/ai/bind",
    }
    assert set(paths["/api/v1/admin/overview"]) == {"get"}
    assert set(paths["/api/v1/admin/jobs"]) == {"get"}
    assert {"get", "post"} <= set(paths["/api/v1/properties/{pid}/communications"])
    assert "get" in paths["/api/v1/communications/{cid}"]
    assert "post" in paths["/api/v1/communications/{cid}/versions"]
    assert {"get", "post"} <= set(paths["/api/v1/properties/{pid}/issues"])
    assert {"get", "patch"} <= set(paths["/api/v1/issues/{iid}"])
    assert "post" in paths["/api/v1/issues/{iid}/logs"]
    assert "post" in paths["/api/v1/issues/{iid}/links"]
    communication_claims = paths["/api/v1/communications/{cid}/claims"]["get"]
    assert {"disposition", "job_id", "include_history", "version_id"} <= {
        parameter["name"] for parameter in communication_claims.get("parameters", [])
    }
    viewing_claims = paths["/api/v1/viewings/{vid}/claims"]["get"]
    assert {"disposition", "job_id", "include_history"} <= {
        parameter["name"] for parameter in viewing_claims.get("parameters", [])
    }
    assert (
        communication_claims["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ClaimPage"
    )
    assert {"get", "post"} <= set(paths["/api/v1/properties/{pid}/verifications"])
    assert "get" in paths["/api/v1/verifications/{vid}"]
    assert "get" in paths["/api/v1/verification-items/{viid}"]
    assert "post" in paths["/api/v1/verification-items/{viid}/disposition"]
    assert {"post", "delete"} <= set(paths["/api/v1/verification-items/{viid}/archive-link"])
    assert "post" in paths["/api/v1/verifications/{vid}/recheck"]
    assert "get" in paths["/api/v1/jobs/{job_id}"]
    assert "get" in paths["/api/v1/jobs"]
    assert {"get", "post"} <= set(paths["/api/v1/plans/{plan_id}/comparisons"])
    assert {"get", "patch"} <= set(paths["/api/v1/comparisons/{cid}"])
    assert "post" in paths["/api/v1/comparisons/{cid}/properties"]
    assert "delete" in paths["/api/v1/comparisons/{cid}/properties/{property_id}"]
    assert "post" in paths["/api/v1/comparisons/{cid}/generate"]
    assert "get" in paths["/api/v1/comparisons/{cid}/results"]
    assert "get" in paths["/api/v1/results/{rid}"]
