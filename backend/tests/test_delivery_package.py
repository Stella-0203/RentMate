"""P4.1 delivery tooling tests: version source, package whitelist/ZIP/manifest,
Check.bat optional-AI diagnostics and install-root relocation.

Pure unit tests (no Docker, no database, no real model calls).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
import uuid
import zipfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]


def _load_module(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, _REPO / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bc = _load_module("rentmate_build_candidate_p41", "scripts/personal/build_candidate.py")
rp = _load_module("rentmate_personal_p41", "scripts/personal/rentmate_personal.py")


def _fake_dist(tmp_path: Path, name: str = "fake-dist") -> Path:
    dist = tmp_path / name
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><script type="module" src="/assets/index-abc.js"></script>'
        '<link rel="stylesheet" href="/assets/index-abc.css">'
        '<link rel="icon" href="/favicon.svg">',
        encoding="utf-8",
    )
    (dist / "favicon.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")
    (assets / "index-abc.js").write_text("console.log('ok')\n", encoding="utf-8")
    (assets / "index-abc.css").write_text("body{color:#000}\n", encoding="utf-8")
    return dist


def test_product_version_sources_are_unified() -> None:
    from app.application import product_version

    version = (_REPO / "VERSION").read_text(encoding="utf-8").strip()
    assert version == "1.0.0"
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
    assert product_version() == version
    pyproject = (_REPO / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{version}"' in pyproject
    package = json.loads((_REPO / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert package["version"] == version
    lock = json.loads((_REPO / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["version"] == version
    assert lock["packages"][""]["version"] == version
    # Database migration and prompt versions stay independent of the product version.
    assert bc._migration_head(_REPO) == "0018_ai_task_authorization"
    assert bc._prompt_version(_REPO) == "agent4.6"
    assert bc._api_openapi_version(_REPO) == "1.0.0"


def test_release_build_is_reproducible_and_has_manifest_sha_and_clean_whitelist(tmp_path: Path) -> None:
    out = tmp_path / "release-out"
    result = bc.build_release(out, _fake_dist(tmp_path), verify_reproducible=True)
    root = "RentMate-1.0.0-Windows-x64"
    assert result.package_name == root
    assert result.version == "1.0.0"
    assert result.package_dir == out / root
    assert result.zip_path == out / f"{root}.zip"
    assert result.sha256_path == out / f"{root}.zip.sha256"
    digest = hashlib.sha256(result.zip_path.read_bytes()).hexdigest()
    assert digest == result.sha256
    assert result.sha256_path.read_text(encoding="utf-8") == f"{digest}  {root}.zip\n"

    with zipfile.ZipFile(result.zip_path) as archive:
        names = archive.namelist()
        assert names
        assert all(name.startswith(root + "/") for name in names)
        assert len(names) == len(set(names))
        assert f"{root}/frontend/dist/index.html" in names
        assert f"{root}/release-manifest.json" in names
        assert f"{root}/release-info.json" in names
        assert all("\\" not in name and ".." not in name.split("/") for name in names)
        assert all("requirements-dev.lock.txt" not in name for name in names)

    manifest = json.loads((result.package_dir / "release-manifest.json").read_text(encoding="utf-8"))
    listed = {item["path"] for item in manifest["files"]}
    assert manifest["file_count"] == len(manifest["files"])
    assert result.file_count == manifest["file_count"] + 1  # manifest itself is not self-hashed
    assert result.total_bytes == manifest["total_bytes"] + (result.package_dir / "release-manifest.json").stat().st_size
    assert "release-manifest.json" not in listed
    assert "VERSION" in listed
    assert "请先阅读.txt" in listed
    assert "docs/Windows安装指南.md" in listed
    assert "backend/alembic/versions/0018_ai_task_authorization.py" in listed
    assert "backend/app/modules/agent/prompts/extract_material.md" in listed
    assert not any(
        path.startswith("_review/")
        or "/tests/" in path
        or "__pycache__" in path
        or path.endswith((".pyc", ".pyo", ".map", ".log", ".dump", ".dpapi"))
        or path.endswith("/.env")
        or path == ".env"
        for path in listed
    )
    assert not any(item["path"] == "backend/requirements-dev.lock.txt" for item in manifest["files"])

    info = json.loads((result.package_dir / "release-info.json").read_text(encoding="utf-8"))
    assert info["product"] == "RentMate"
    assert info["version"] == "1.0.0"
    assert info["database_migration_head"] == "0018_ai_task_authorization"
    assert info["prompt_version"] == "agent4.6"
    assert info["api_openapi_version"] == "1.0.0"
    assert info["release_status"] == "delivery-candidate-unreleased"
    assert result.release_status == "delivery-candidate-unreleased"


def test_formal_release_build_marks_status_and_exact_source_commit(tmp_path: Path) -> None:
    out = tmp_path / "formal-out"
    result = bc.build_release(out, _fake_dist(tmp_path), verify_reproducible=True, formal_release=True)
    assert result.release_status == "formal-release"
    info = json.loads((result.package_dir / "release-info.json").read_text(encoding="utf-8"))
    assert info["product"] == "RentMate"
    assert info["package"] == "RentMate-1.0.0-Windows-x64"
    assert info["version"] == "1.0.0"
    assert info["platform"] == "windows-x64"
    assert info["release_status"] == "formal-release"
    assert info["api_contract"] == "v1"
    assert info["api_openapi_version"] == "1.0.0"
    assert info["database_migration_head"] == "0018_ai_task_authorization"
    assert info["prompt_version"] == "agent4.6"
    assert re.fullmatch(r"[0-9a-f]{40}", info["source_git_commit"])

    # Candidate builds stay explicitly unreleased and are never marked formal.
    candidate_out = tmp_path / "candidate-out"
    candidate = bc.build_release(candidate_out, _fake_dist(tmp_path, "fake-dist-candidate"))
    assert candidate.release_status == "delivery-candidate-unreleased"
    candidate_info = json.loads(
        (candidate.package_dir / "release-info.json").read_text(encoding="utf-8")
    )
    assert candidate_info["release_status"] == "delivery-candidate-unreleased"


def test_formal_release_flag_requires_release_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    rc = bc.main(["--output", str(out), "--dist", str(_fake_dist(tmp_path)), "--formal-release"])
    assert rc == 1
    assert "--formal-release requires --release" in capsys.readouterr().err
    assert not out.exists()


def test_release_build_fails_cleanly_without_partial_artifacts(tmp_path: Path) -> None:
    non_empty = tmp_path / "non-empty"
    non_empty.mkdir()
    (non_empty / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(bc.BuildError, match="must be empty"):
        bc.build_release(non_empty, _fake_dist(tmp_path))
    assert (non_empty / "keep.txt").is_file()
    assert sorted(p.name for p in non_empty.iterdir()) == ["keep.txt"]

    bad_dist = tmp_path / "bad-dist"
    bad_dist.mkdir()
    (bad_dist / "index.html").write_text("<html>no assets</html>", encoding="utf-8")
    out = tmp_path / "failed-out"
    with pytest.raises(bc.BuildError):
        bc.build_release(out, bad_dist)
    assert out.is_dir()
    assert list(out.iterdir()) == []


def _identity() -> "rp.Identity":
    return rp.Identity(
        profile="personal",
        compose_project="rentmate-personal",
        db_container="rentmate-personal-db",
        db_volume="rentmate-personal-pgdata",
        db_name="rentmate_personal",
        db_port=55432,
        owner_label="rentmate-personal",
        app_preferred_port=8000,
    )


def _relocation_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, "rp.Identity", dict]:
    home = tmp_path / "personal home"
    (home / "uploads").mkdir(parents=True)
    old_root = tmp_path / "old program"
    new_root = tmp_path / "新 目录" / "app root"
    new_dist = new_root / "frontend" / "dist"
    assets = new_dist / "assets"
    assets.mkdir(parents=True)
    (new_dist / "index.html").write_text(
        '<!doctype html><script type="module" src="/assets/index-abc.js"></script>',
        encoding="utf-8",
    )
    (assets / "index-abc.js").write_text("console.log('ok')\n", encoding="utf-8")
    monkeypatch.setattr(rp, "APP_ROOT", new_root)
    monkeypatch.setattr(rp, "FRONTEND_DIST", new_dist)
    identity = _identity()
    personal = rp.render_personal_env(identity, home, "app-secret", "migrator-secret")
    personal["FRONTEND_DIST_DIR"] = (old_root / "frontend" / "dist").as_posix()
    rp.write_text_atomic(rp.personal_env_path(home), rp.render_env(personal, list(personal)))
    compose = rp.render_compose_env(identity, "admin-secret")
    rp.write_text_atomic(rp.compose_env_path(home), rp.render_env(compose))
    state = rp.state_payload(
        identity,
        docker_info={"docker_context": "desktop-linux", "docker_engine_id": "engine-1"},
        status="installed",
    )
    state["app_root"] = str(old_root)
    state["frontend_dist"] = str(old_root / "frontend" / "dist")
    rp.write_text_atomic(rp.install_state_path(home), json.dumps(state))
    (home / "uploads" / "keep.txt").write_text("data", encoding="utf-8")
    return home, old_root, new_dist, identity, state


def test_relocate_program_root_updates_only_path_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, _old_root, new_dist, identity, state = _relocation_fixture(tmp_path, monkeypatch)
    original_personal = rp.parse_env_file(rp.personal_env_path(home))
    original_compose = rp.parse_env_file(rp.compose_env_path(home))
    updated = rp._relocate_program_root(home, identity, state)
    assert updated["app_root"] == str(rp.APP_ROOT)
    assert updated["frontend_dist"] == str(rp.FRONTEND_DIST)
    personal = rp.parse_env_file(rp.personal_env_path(home))
    assert personal["FRONTEND_DIST_DIR"] == new_dist.resolve().as_posix()
    assert personal["DATABASE_URL"] == original_personal["DATABASE_URL"]
    assert personal["DATABASE_URL_MIGRATOR"] == original_personal["DATABASE_URL_MIGRATOR"]
    assert personal["STORAGE_DIR"] == original_personal["STORAGE_DIR"]
    assert rp.parse_env_file(rp.compose_env_path(home)) == original_compose
    assert json.loads(rp.install_state_path(home).read_text(encoding="utf-8"))["app_root"] == str(rp.APP_ROOT)
    assert (home / "uploads" / "keep.txt").read_text(encoding="utf-8") == "data"


def test_relocate_program_root_rejects_inconsistent_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, _old_root, _new_dist, identity, state = _relocation_fixture(tmp_path, monkeypatch)
    personal = rp.parse_env_file(rp.personal_env_path(home))
    personal["FRONTEND_DIST_DIR"] = "D:/somewhere/else/dist"
    rp.write_text_atomic(rp.personal_env_path(home), rp.render_env(personal, list(personal)))
    before = rp.personal_env_path(home).read_text(encoding="utf-8")
    with pytest.raises(rp.UserError, match="不一致"):
        rp._relocate_program_root(home, identity, state)
    assert rp.personal_env_path(home).read_text(encoding="utf-8") == before


def test_check_ai_diagnostics_treats_unconfigured_as_optional_and_warns_on_binding_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rp._AI_STORE_MODULE = None
    store = rp.load_ai_store_module()
    identity = _identity()
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)

    failures: list[str] = []
    warnings: list[str] = []
    summary = rp.check_ai_diagnostics(home, identity, failures, warnings, False, False, None, None)
    out = capsys.readouterr().out
    assert summary == "未启用"
    assert "可选功能，不影响基础应用" in out
    assert failures == []
    assert warnings == []

    config_dir = store.config_dir_from_home(home)
    settings = store.new_ai_settings(
        enabled=True,
        key_configured=False,
        bound_user_id=str(uuid.uuid4()),
    )
    store.write_ai_settings(config_dir, settings)
    failures = []
    warnings = []
    summary = rp.check_ai_diagnostics(home, identity, failures, warnings, False, True, "binding_invalid", "cleanup")
    out = capsys.readouterr().out
    assert summary == "已启用"
    assert failures == []  # warning only: base app stays exit-code-compatible
    assert any("binding_invalid" in item for item in warnings)
    assert "处理建议" in out
    assert "binding_invalid" in out
    assert "API Key" in out
