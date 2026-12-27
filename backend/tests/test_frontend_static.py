"""Production static frontend hosting tests (no real database required)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.application import create_app
from app.core.settings import Settings

_ORIGIN = "http://testserver"
_MARKER = "RENTMATE_INDEX_MARKER"
_PLAN_ID = "9f8e7d6c-0000-4000-8000-000000000001"
_PROPERTY_ID = "20000000-0000-4000-8000-000000000001"
_COMPARISON_ID = "90000000-0000-4000-8000-000000000001"


def _make_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "web"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        f'<!doctype html><html><body><div id="app">{_MARKER}</div></body></html>',
        encoding="utf-8",
    )
    (assets / "index-abc123.js").write_text("console.log('rentmate')\n", encoding="utf-8")
    (assets / "index-abc123.css").write_text("body{color:#000}\n", encoding="utf-8")
    (assets / "icon-def456.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8"
    )
    (dist / "favicon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8"
    )
    # Root files that must never be reachable through the static frontend entry.
    (dist / ".env").write_text("SECRET=SHOULD_NOT_SERVE", encoding="utf-8")
    (dist / "secret.txt").write_text("SHOULD_NOT_SERVE", encoding="utf-8")
    return dist


def _settings(tmp_path: Path, dist: Path | None, *, app_env: str = "production", **overrides) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql+psycopg://rentmate:change-me@127.0.0.1:1/rentmate_unavailable",
        "storage_dir": str(tmp_path / "uploads"),
        "llm_enabled": False,
        "allowed_origins": _ORIGIN,
    }
    if dist is not None:
        values["frontend_dist_dir"] = str(dist)
    values.update(overrides)
    return Settings(_env_file=None, app_env=app_env, **values)


def _client(tmp_path: Path, dist: Path | None, **overrides) -> TestClient:
    return TestClient(
        create_app(_settings(tmp_path, dist, **overrides)),
        headers={"Origin": _ORIGIN},
    )


def test_index_and_spa_history_routes_return_html(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    pages = (
        "/",
        "/index.html",
        "/auth",
        "/plans",
        f"/plans/{_PLAN_ID}",
        f"/plans/{_PLAN_ID}/properties/{_PROPERTY_ID}",
        f"/plans/{_PLAN_ID}/comparisons/{_COMPARISON_ID}",
        "/admin",
        "/unavailable",
        "/some-client-side-unknown-page",
    )
    with _client(tmp_path, dist) as client:
        for path in pages:
            response = client.get(path)
            assert response.status_code == 200, path
            assert response.headers["content-type"].startswith("text/html"), path
            assert _MARKER in response.text, path
            cache = response.headers["cache-control"]
            assert "no-cache" in cache, path
            assert "max-age=31536000" not in cache, path
            assert response.headers["x-request-id"].startswith("req_"), path
        head = client.head("/plans")
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-type"].startswith("text/html")


def test_existing_assets_use_mime_types_and_immutable_cache(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    with _client(tmp_path, dist) as client:
        js = client.get("/assets/index-abc123.js")
        assert js.status_code == 200
        assert "javascript" in js.headers["content-type"]
        assert js.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert js.headers["x-content-type-options"] == "nosniff"
        assert "console.log('rentmate')" in js.text

        css = client.get("/assets/index-abc123.css")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")
        assert css.headers["cache-control"] == "public, max-age=31536000, immutable"

        svg = client.get("/assets/icon-def456.svg")
        assert svg.status_code == 200
        assert svg.headers["content-type"].startswith("image/svg+xml")

        favicon = client.get("/favicon.svg")
        assert favicon.status_code == 200
        assert favicon.headers["content-type"].startswith("image/svg+xml")
        assert "no-cache" in favicon.headers["cache-control"]


def test_missing_assets_return_404_not_index_html(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    with _client(tmp_path, dist) as client:
        for path in (
            "/assets/missing.js",
            "/assets/missing.css",
            "/assets/",
            "/assets/%2e%2e/index.html",
            "/missing.png",
            "/missing.js",
        ):
            response = client.get(path)
            assert response.status_code == 404, path
            assert "text/html" not in response.headers["content-type"], path
            assert _MARKER not in response.text, path
            assert response.json()["code"] == "NOT_FOUND", path


def test_unknown_api_paths_keep_api_error_semantics(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    with _client(tmp_path, dist) as client:
        get_response = client.get("/api/v1/does-not-exist")
        assert get_response.status_code == 404
        assert get_response.headers["content-type"].startswith("application/json")
        assert get_response.json()["code"] == "NOT_FOUND"
        assert _MARKER not in get_response.text

        post_response = client.post("/api/v1/does-not-exist", headers={"Origin": _ORIGIN})
        assert post_response.status_code == 404
        assert post_response.headers["content-type"].startswith("application/json")
        assert post_response.json()["code"] == "NOT_FOUND"

        api_root = client.get("/api")
        assert api_root.status_code == 404
        assert api_root.json()["code"] == "NOT_FOUND"


def test_health_livez_docs_and_openapi_are_preserved(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    with _client(tmp_path, dist) as client:
        livez = client.get("/livez")
        assert livez.status_code == 200
        assert livez.json() == {"status": "ok"}

        healthz = client.get("/healthz")
        assert healthz.status_code == 503
        assert healthz.json() == {
            "status": "degraded",
            "checks": {"database": "error", "storage": "ok"},
        }

        openapi = client.get("/openapi.json")
        assert openapi.status_code == 200
        assert openapi.headers["content-type"].startswith("application/json")
        paths = openapi.json()["paths"]
        assert "/api/v1/auth/login" in paths
        assert not any(path.startswith("/assets") for path in paths)
        assert "/{full_path:path}" not in paths

        docs = client.get("/docs")
        assert docs.status_code == 200
        assert "text/html" in docs.headers["content-type"]
        assert "swagger" in docs.text.lower()

        redoc = client.get("/redoc")
        assert redoc.status_code == 200
        assert "text/html" in redoc.headers["content-type"]


def test_unsafe_methods_never_fall_back_to_index_html(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    with _client(tmp_path, dist) as client:
        for method in ("post", "put", "patch", "delete"):
            response = getattr(client, method)("/plans", headers={"Origin": _ORIGIN})
            assert response.status_code == 404, method
            assert "text/html" not in response.headers["content-type"], method
            assert _MARKER not in response.text, method
        favicon_post = client.post("/favicon.svg", headers={"Origin": _ORIGIN})
        assert favicon_post.status_code == 405
        assert "text/html" not in favicon_post.headers["content-type"]
        assert _MARKER not in favicon_post.text


def test_private_and_project_paths_are_not_exposed(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    with _client(tmp_path, dist) as client:
        for path in (
            "/.env",
            "/.git/config",
            "/backend/pyproject.toml",
            "/frontend/package.json",
            "/data/uploads/whatever",
            "/mock/fixtures/auth_me.json",
            "/secret.txt",
            "/assets/%2e%2e/index.html",
        ):
            response = client.get(path)
            assert response.status_code == 404, path
            assert _MARKER not in response.text, path
            assert "SHOULD_NOT_SERVE" not in response.text, path


def test_origin_csrf_and_request_id_still_apply(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path)
    with _client(tmp_path, dist) as client:
        rejected = client.post(
            "/api/v1/auth/login",
            headers={"Origin": "http://evil.test"},
            json={"email": "a@example.com", "password": "x"},
        )
        assert rejected.status_code == 403
        assert rejected.headers["content-type"].startswith("application/json")
        assert rejected.json()["code"] == "CSRF_INVALID"
        assert rejected.headers["x-request-id"].startswith("req_")

    with TestClient(create_app(_settings(tmp_path, dist))) as bare_client:
        missing_origin = bare_client.post(
            "/api/v1/auth/login", json={"email": "a@example.com", "password": "x"}
        )
        assert missing_origin.status_code == 403
        assert missing_origin.json()["code"] == "CSRF_INVALID"
        assert missing_origin.headers["x-request-id"].startswith("req_")


def test_development_mode_without_dist_stays_api_only(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    app = create_app(_settings(tmp_path, missing, app_env="local"))
    assert app.state.frontend_static is None
    with TestClient(app, headers={"Origin": _ORIGIN}) as client:
        assert client.get("/livez").status_code == 200
        root = client.get("/")
        assert root.status_code == 404
        assert root.json()["code"] == "NOT_FOUND"
        plans = client.get("/plans")
        assert plans.status_code == 404
        assert plans.json()["code"] == "NOT_FOUND"
        paths = client.get("/openapi.json").json()["paths"]
        assert "/livez" in paths and "/api/v1/plans" in paths
        assert not any(path.startswith("/assets") for path in paths)


@pytest.mark.parametrize(
    "variant",
    [
        "missing",
        "missing-index",
        "missing-assets",
        "empty-assets",
        "repository-root",
        "frontend-source",
    ],
)
def test_production_mode_requires_valid_frontend_dist(tmp_path: Path, variant: str) -> None:
    if variant == "missing":
        dist = tmp_path / "missing-dist"
    elif variant == "missing-index":
        dist = tmp_path / "no-index"
        (dist / "assets").mkdir(parents=True)
        (dist / "assets" / "x.js").write_text("x", encoding="utf-8")
    elif variant == "missing-assets":
        dist = tmp_path / "no-assets"
        dist.mkdir()
        (dist / "index.html").write_text("index", encoding="utf-8")
    elif variant == "empty-assets":
        dist = tmp_path / "empty-assets"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("index", encoding="utf-8")
    elif variant == "repository-root":
        dist = Path(__file__).resolve().parents[2]
    else:
        dist = Path(__file__).resolve().parents[2] / "frontend"

    with pytest.raises(RuntimeError, match="frontend production assets are unavailable"):
        create_app(_settings(tmp_path, dist, app_env="production"))
