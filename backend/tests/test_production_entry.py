"""Production entry/config isolation tests (no real database required)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.settings import Settings
from app.production import create_production_app, load_production_settings, main

_ENV_KEYS = (
    "DATABASE_URL",
    "DATABASE_URL_MIGRATOR",
    "DATABASE_URL_APP",
    "STORAGE_DIR",
    "ALLOWED_ORIGINS",
    "APP_ENV",
    "LLM_ENABLED",
    "LLM_API_KEY",
    "LLM_MODEL",
    "FRONTEND_DIST_DIR",
)


def _make_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><html><body><div id="app">PROD_INDEX</div></body></html>',
        encoding="utf-8",
    )
    (assets / "index-abc123.js").write_text("console.log('prod')\n", encoding="utf-8")
    (dist / "favicon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8"
    )
    return dist


def _write_env_file(
    tmp_path: Path,
    dist: Path | None,
    *,
    extra_lines: tuple[str, ...] = (),
) -> Path:
    lines = [
        "APP_ENV=local",
        "DATABASE_URL=postgresql+psycopg://rentmate_app:change-me@127.0.0.1:1/rentmate_unavailable",
        "STORAGE_DIR=" + (tmp_path / "prod-storage").as_posix(),
        "ALLOWED_ORIGINS=http://127.0.0.1:8000",
        "LLM_ENABLED=false",
    ]
    if dist is not None:
        lines.append("FRONTEND_DIST_DIR=" + dist.as_posix())
    lines.extend(extra_lines)
    env_file = tmp_path / "production.env"
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return env_file


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_production_loader_never_reads_repository_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    # The repository root has a .env with development DB settings; the
    # production loader must still fail closed when no explicit config exists.
    with pytest.raises(RuntimeError, match="never reads the repository root .env"):
        load_production_settings()


def test_production_loader_reads_only_explicit_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    dist = _make_dist(tmp_path)
    env_file = _write_env_file(tmp_path, dist)
    settings = load_production_settings(env_file)
    assert settings.app_env == "production"
    assert settings.is_production is True
    assert settings.database_url.endswith("@127.0.0.1:1/rentmate_unavailable")
    assert settings.storage_path == tmp_path / "prod-storage"
    assert settings.frontend_dist_path == dist.resolve()
    assert settings.llm_enabled is False


def test_production_loader_rejects_missing_env_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_production_settings(tmp_path / "missing.env")


def test_production_loader_rejects_llm_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    dist = _make_dist(tmp_path)
    env_file = _write_env_file(tmp_path, dist, extra_lines=("LLM_ENABLED=true",))
    with pytest.raises(RuntimeError, match="LLM_ENABLED=true"):
        load_production_settings(env_file)


def test_production_entry_requires_frontend_dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    env_file = _write_env_file(tmp_path, tmp_path / "missing-dist")
    with pytest.raises(RuntimeError, match="frontend production assets are unavailable"):
        create_production_app(env_file=env_file)


def test_production_app_serves_index_assets_and_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    dist = _make_dist(tmp_path)
    env_file = _write_env_file(tmp_path, dist)
    app = create_production_app(env_file=env_file)
    assert app.state.frontend_static is not None
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        index = client.get("/auth")
        assert index.status_code == 200
        assert "PROD_INDEX" in index.text
        asset = client.get("/assets/index-abc123.js")
        assert asset.status_code == 200
        assert "javascript" in asset.headers["content-type"]
        livez = client.get("/livez")
        assert livez.status_code == 200
        missing_api = client.get("/api/v1/missing")
        assert missing_api.status_code == 404
        assert missing_api.json()["code"] == "NOT_FOUND"


def test_production_web_dir_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    default_dist = _make_dist(tmp_path)
    env_file = _write_env_file(tmp_path, default_dist)
    other = tmp_path / "standalone-web"
    (other / "assets").mkdir(parents=True)
    (other / "index.html").write_text("STANDALONE_WEB_INDEX", encoding="utf-8")
    (other / "assets" / "app.js").write_text("app", encoding="utf-8")
    app = create_production_app(env_file=env_file, web_dir=other)
    with TestClient(app) as client:
        response = client.get("/plans")
        assert response.status_code == 200
        assert "STANDALONE_WEB_INDEX" in response.text


def test_relative_frontend_dist_resolves_from_repository_root() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        frontend_dist_dir="web-dist",
    )
    repo_root = Path(__file__).resolve().parents[2]
    assert settings.frontend_dist_path == (repo_root / "web-dist").resolve()


def test_production_main_fails_closed_without_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _clear_env(monkeypatch)
    exit_code = main(["--port", "8000"])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "RentMate production startup failed" in captured.err
    assert "never reads the repository root .env" in captured.err


def test_production_main_rejects_invalid_port(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["--port", "0"])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "invalid port" in captured.err
