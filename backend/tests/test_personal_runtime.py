"""Personal Windows runtime orchestrator unit tests (no Docker/database needed)."""

from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

import pytest

from app.core.settings import load_settings_from_file
from app.production import load_production_settings

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "personal" / "rentmate_personal.py"
_spec = importlib.util.spec_from_file_location("rentmate_personal", _SCRIPT)
assert _spec is not None and _spec.loader is not None
rp = importlib.util.module_from_spec(_spec)
sys.modules["rentmate_personal"] = rp
_spec.loader.exec_module(rp)


def _fake_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "frontend-dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><script type="module" src="/assets/index-abc.js"></script>',
        encoding="utf-8",
    )
    (assets / "index-abc.js").write_text("console.log('ok')\n", encoding="utf-8")
    return dist


def test_python_runtime_validation() -> None:
    rp.validate_python_runtime((3, 12), 64)
    with pytest.raises(rp.UserError, match="Python 3.12"):
        rp.validate_python_runtime((3, 13), 64)
    with pytest.raises(rp.UserError, match="64-bit"):
        rp.validate_python_runtime((3, 12), 32)


def test_identity_defaults_and_profile_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("RENTMATE_PROFILE", "RENTMATE_DB_PORT", "RENTMATE_APP_PORT"):
        monkeypatch.delenv(key, raising=False)
    identity = rp.build_default_identity()
    assert identity.profile == "personal"
    assert identity.compose_project == "rentmate-personal"
    assert identity.db_container == "rentmate-personal-db"
    assert identity.db_volume == "rentmate-personal-pgdata"
    assert identity.db_name == "rentmate_personal"
    assert identity.db_port == 55432
    assert identity.app_preferred_port == 8000

    monkeypatch.setenv("RENTMATE_PROFILE", "p2verify")
    monkeypatch.setenv("RENTMATE_DB_PORT", "55433")
    isolated = rp.build_default_identity()
    assert isolated.compose_project == "rentmate-personal-p2verify"
    assert isolated.db_container == "rentmate-personal-p2verify-db"
    assert isolated.db_volume == "rentmate-personal-p2verify-pgdata"
    assert isolated.db_name == "rentmate_personal_p2verify"
    assert isolated.db_port == 55433

    monkeypatch.delenv("RENTMATE_DB_PORT")
    with pytest.raises(rp.UserError, match="RENTMATE_DB_PORT"):
        rp.build_default_identity()
    monkeypatch.setenv("RENTMATE_PROFILE", "bad profile!")
    monkeypatch.setenv("RENTMATE_DB_PORT", "55433")
    with pytest.raises(rp.UserError, match="RENTMATE_PROFILE"):
        rp.build_default_identity()
    monkeypatch.setenv("RENTMATE_PROFILE", "personal")
    monkeypatch.setenv("RENTMATE_DB_PORT", "5432")
    with pytest.raises(rp.UserError, match="5432"):
        rp.build_default_identity()


def test_clean_child_env_removes_inherited_config_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://evil@127.0.0.1/rentmate")
    monkeypatch.setenv("DATABASE_URL_MIGRATOR", "postgresql+psycopg://evil@127.0.0.1/rentmate_test")
    monkeypatch.setenv("STORAGE_DIR", "C:/dev/uploads")
    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_API_KEY", "should-not-leak")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://evil.test")
    monkeypatch.setenv("RENTMATE_ALEMBIC_ENV_FILE", "C:/dev/.env")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "rentmate")
    monkeypatch.setenv("SAFE_MARKER", "kept")
    env = rp.clean_child_env({"RENTMATE_ALEMBIC_ENV_FILE": "C:/personal/personal.env"})
    for forbidden in (
        "DATABASE_URL",
        "DATABASE_URL_MIGRATOR",
        "STORAGE_DIR",
        "LLM_ENABLED",
        "LLM_API_KEY",
        "ALLOWED_ORIGINS",
        "COMPOSE_PROJECT_NAME",
    ):
        assert forbidden not in env
    assert env["SAFE_MARKER"] == "kept"
    assert env["RENTMATE_ALEMBIC_ENV_FILE"].endswith("personal.env")


def test_render_validate_config_and_effective_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "personal home"
    (home / "uploads").mkdir(parents=True)
    dist = _fake_dist(tmp_path)
    monkeypatch.setattr(rp, "FRONTEND_DIST", dist)
    identity = rp.Identity(
        profile="personal",
        compose_project="rentmate-personal",
        db_container="rentmate-personal-db",
        db_volume="rentmate-personal-pgdata",
        db_name="rentmate_personal",
        db_port=55432,
        owner_label="rentmate-personal",
        app_preferred_port=8000,
    )
    env = rp.render_personal_env(identity, home, "app-secret", "migrator-secret")
    assert env["APP_ENV"] == "production"
    assert env["LLM_ENABLED"] == "false"
    assert env["ALLOW_REGISTER"] == "true"
    assert env["COOKIE_SECURE"] == "false"
    assert env["DATABASE_URL"].startswith("postgresql+psycopg://rentmate_app:app-secret@127.0.0.1:55432/rentmate_personal")
    rp.validate_config(env, identity, home)

    bad = dict(env)
    bad["DATABASE_URL"] = bad["DATABASE_URL"].replace("rentmate_personal", "rentmate_test")
    with pytest.raises(rp.UserError, match="forbidden database"):
        rp.validate_config(bad, identity, home)

    bad = dict(env)
    bad["DATABASE_URL"] = bad["DATABASE_URL"].replace("127.0.0.1:55432", "127.0.0.1:5432")
    with pytest.raises(rp.UserError, match="127.0.0.1:55432"):
        rp.validate_config(bad, identity, home)

    bad = dict(env)
    bad["LLM_ENABLED"] = "true"
    with pytest.raises(rp.UserError, match="LLM_ENABLED"):
        rp.validate_config(bad, identity, home)

    bad = dict(env)
    bad["STORAGE_DIR"] = str(tmp_path / "outside-uploads")
    with pytest.raises(rp.UserError, match="STORAGE_DIR"):
        rp.validate_config(bad, identity, home)

    bad = dict(env)
    bad["APP_ENV"] = "local"
    with pytest.raises(rp.UserError, match="APP_ENV must be production"):
        rp.validate_config(bad, identity, home)

    bad = dict(env)
    bad["ALLOWED_ORIGINS"] = ""
    with pytest.raises(rp.UserError, match="missing keys"):
        rp.validate_config(bad, identity, home)

    (home / "runtime").mkdir(parents=True)
    effective = rp.write_effective_env(home, env, 8012)
    parsed = rp.parse_env_file(effective)
    assert parsed["ALLOWED_ORIGINS"] == "http://127.0.0.1:8012,http://localhost:8012"
    assert parsed["LLM_ENABLED"] == "false"
    assert parsed["DATABASE_URL"] == env["DATABASE_URL"]


def test_effective_env_quotes_paths_with_spaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "个人 运行 测试" / "home"
    (home / "uploads").mkdir(parents=True)
    (home / "runtime").mkdir(parents=True)
    dist = _fake_dist(tmp_path)
    monkeypatch.setattr(rp, "FRONTEND_DIST", dist)
    identity = rp.build_default_identity()
    personal = rp.render_personal_env(identity, home, "app-secret", "migrator-secret")
    path = rp.write_effective_env(home, personal, 8000)
    raw = path.read_text(encoding="utf-8")
    assert '"' in raw  # spaces in path are quoted for dotenv
    parsed = rp.parse_env_file(path)
    assert Path(parsed["STORAGE_DIR"]) == (home / "uploads").resolve()


def test_compose_config_validation() -> None:
    identity = rp.Identity(
        profile="p2verify",
        compose_project="rentmate-personal-p2verify",
        db_container="rentmate-personal-p2verify-db",
        db_volume="rentmate-personal-p2verify-pgdata",
        db_name="rentmate_personal_p2verify",
        db_port=55433,
        owner_label="rentmate-personal-p2verify",
        app_preferred_port=8000,
    )
    compose = rp.render_compose_env(identity, "admin-secret")
    rp.validate_compose_config(compose, identity)
    bad = dict(compose)
    bad["RENTMATE_DB_CONTAINER"] = "rentmate-db"
    with pytest.raises(rp.UserError, match="does not match"):
        rp.validate_compose_config(bad, identity)


def test_static_assets_validation(tmp_path: Path) -> None:
    dist = _fake_dist(tmp_path)
    assert rp.validate_static_assets(dist) == []
    (dist / "assets" / "index-abc.js").unlink()
    problems = rp.validate_static_assets(dist)
    assert any("missing asset" in problem for problem in problems)
    assert rp.validate_static_assets(tmp_path / "missing") != []
    empty = tmp_path / "empty-dist"
    empty.mkdir()
    assert rp.validate_static_assets(empty) != []


def test_choose_app_port_skips_busy_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        busy = sock.getsockname()[1]
        selected = rp.choose_app_port(busy, db_port=0, scan=10)
        assert selected != busy
        assert not rp.port_in_use(selected)


def _ephemeral_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_probe_port_free_listening_and_bound_but_not_listening() -> None:
    free_port = _ephemeral_free_port()
    free_probe = rp.probe_port(free_port)
    assert free_probe.state == rp.PORT_STATE_FREE
    assert free_probe.available
    assert not rp.port_in_use(free_port)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listening = listener.getsockname()[1]
        probe = rp.probe_port(listening)
        assert probe.state == rp.PORT_STATE_IN_USE
        assert not probe.available
        assert rp.port_in_use(listening)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        bound_only = holder.getsockname()[1]
        probe = rp.probe_port(bound_only)
        assert probe.state == rp.PORT_STATE_IN_USE
        assert not probe.available
        assert rp.port_in_use(bound_only)


def test_connect_probe_classifies_windows_error_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSocket:
        def __init__(self, rc: int) -> None:
            self.rc = rc

        def bind(self, _address: tuple[str, int]) -> None:
            pass

        def getsockname(self) -> tuple[str, int]:
            return ("127.0.0.1", 54321)

        def getpeername(self) -> tuple[str, int]:
            return ("127.0.0.1", 12345)

        def settimeout(self, _timeout: float) -> None:
            pass

        def connect_ex(self, _address: tuple[str, int]) -> int:
            return self.rc

        def close(self) -> None:
            pass

    for rc, expected in (
        (0, "listening"),
        (10013, "restricted"),
        (10061, "refused"),
        (10035, "inconclusive"),
    ):
        monkeypatch.setattr(rp.socket, "socket", lambda *a, _rc=rc, **k: FakeSocket(_rc))
        state, detail = rp._connect_probe(socket.AF_INET, "127.0.0.1", 12345)
        assert state == expected, detail


def test_connect_probe_10013_never_marks_busy_port_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        busy = listener.getsockname()[1]
        monkeypatch.setattr(
            rp, "_connect_probe", lambda family, host, port: ("restricted", f"{host}: simulated WinError 10013")
        )
        probe = rp.probe_port(busy)
        assert probe.state == rp.PORT_STATE_IN_USE
        assert not probe.available
        assert rp.port_in_use(busy)
        selected = rp.choose_app_port(busy, db_port=0, scan=10)
        assert selected != busy


def test_bind_permission_denied_is_not_treated_as_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rp, "_connect_probe", lambda family, host, port: ("refused", f"{host}: refused"))
    monkeypatch.setattr(
        rp, "_exclusive_bind_probe", lambda host, family, port: ("restricted", f"{host}: simulated WinError 10013")
    )
    probe = rp.probe_port(55437)
    assert probe.state == rp.PORT_STATE_RESTRICTED
    assert not probe.available
    assert rp.port_in_use(55437)
    with pytest.raises(rp.UserError, match="no free application port"):
        rp.choose_app_port(55437, db_port=0, scan=5)


def test_exclusive_bind_probe_maps_busy_and_denied_errors() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        busy = listener.getsockname()[1]
        state, detail = rp._exclusive_bind_probe("127.0.0.1", socket.AF_INET, busy)
        assert state == "in_use"
        assert "already bound" in detail

    import errno as errno_mod

    busy_code = 10048 if sys.platform == "win32" else errno_mod.EADDRINUSE
    denied_code = 10013 if sys.platform == "win32" else errno_mod.EACCES

    class FakeSock:
        def __init__(self, code: int) -> None:
            self.code = code

        def setsockopt(self, *_args: object) -> None:
            pass

        def bind(self, _address: tuple[str, int]) -> None:
            exc = OSError(self.code, "simulated")
            try:
                exc.winerror = self.code  # type: ignore[attr-defined]
            except Exception:
                pass
            raise exc

        def listen(self, _backlog: int) -> None:
            pass

        def close(self) -> None:
            pass

    original = rp.socket.socket
    try:
        rp.socket.socket = lambda *a, _code=busy_code, **k: FakeSock(_code)  # type: ignore[assignment]
        state, _ = rp._exclusive_bind_probe("127.0.0.1", socket.AF_INET, 55437)
        assert state == "in_use"
        rp.socket.socket = lambda *a, _code=denied_code, **k: FakeSock(_code)  # type: ignore[assignment]
        state, _ = rp._exclusive_bind_probe("127.0.0.1", socket.AF_INET, 55437)
        assert state == "restricted"
    finally:
        rp.socket.socket = original  # type: ignore[assignment]


def test_probe_port_works_when_ipv6_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    free_port = _ephemeral_free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        busy = listener.getsockname()[1]
        real_socket = socket.socket

        def ipv4_only(family: int = socket.AF_INET, *args: object, **kwargs: object) -> socket.socket:
            if family == socket.AF_INET6:
                raise OSError(10047, "Address family not supported")
            return real_socket(family, *args, **kwargs)

        monkeypatch.setattr(rp.socket, "socket", ipv4_only)
        assert rp.probe_port(free_port).state == rp.PORT_STATE_FREE
        assert rp.probe_port(busy).state == rp.PORT_STATE_IN_USE


def test_choose_app_port_never_returns_db_port_or_busy_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        busy = listener.getsockname()[1]
        db_port = busy + 1 if busy < 65530 else busy - 1
        selected = rp.choose_app_port(busy, db_port=db_port, scan=10)
        assert selected not in {busy, db_port}
        assert not rp.port_in_use(selected)

    monkeypatch_probe = lambda port: rp.PortProbe(port, rp.PORT_STATE_IN_USE, "simulated busy")
    original_probe = rp.probe_port
    try:
        rp.probe_port = monkeypatch_probe  # type: ignore[assignment]
        with pytest.raises(rp.UserError, match="no free application port"):
            rp.choose_app_port(55437, db_port=0, scan=5)
    finally:
        rp.probe_port = original_probe  # type: ignore[assignment]


def test_wait_port_released_requires_verified_free_port() -> None:
    free_port = _ephemeral_free_port()
    assert rp.wait_port_released(free_port, timeout=1.0) is True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        busy = listener.getsockname()[1]
        assert rp.wait_port_released(busy, timeout=0.3) is False


def test_log_shows_bind_conflict(tmp_path: Path) -> None:
    log_path = tmp_path / "app.log"
    log_path.write_text("INFO: Started server process [1]\n", encoding="utf-8")
    assert not rp.log_shows_bind_conflict(log_path)
    log_path.write_text(
        "ERROR: [Errno 10048] error while attempting to bind on address ('127.0.0.1', 8001): "
        "only one usage of each socket address is normally permitted\n",
        encoding="utf-8",
    )
    assert rp.log_shows_bind_conflict(log_path)
    assert not rp.log_shows_bind_conflict(tmp_path / "missing.log")


def test_process_identity_and_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    info = rp.get_process_info(__import__("os").getpid())
    assert info is not None and info["pid"] == __import__("os").getpid()
    rp._SECRETS.clear()
    rp.register_secret("super-secret-password")
    text = rp.redact_text(
        "postgresql+psycopg://rentmate_app:super-secret-password@127.0.0.1:55432/db "
        "POSTGRES_PASSWORD=super-secret-password"
    )
    assert "super-secret-password" not in text
    assert "***" in text


def test_state_payload_has_no_credentials() -> None:
    identity = rp.build_default_identity()
    payload = rp.state_payload(identity)
    rendered = str(payload).lower()
    assert "password" not in rendered
    assert "secret" not in rendered
    assert payload["db_name"] == "rentmate_personal"
    assert payload["db_port"] == 55432


def test_load_settings_from_file_is_authoritative_over_process_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "personal.env"
    env_file.write_text(
        "\n".join(
            [
                "APP_ENV=production",
                "DATABASE_URL=postgresql+psycopg://rentmate_app:filepass@127.0.0.1:55433/rentmate_personal_p2verify",
                "DATABASE_URL_MIGRATOR=postgresql+psycopg://rentmate_migrator:filepass2@127.0.0.1:55433/rentmate_personal_p2verify",
                "STORAGE_DIR=" + (tmp_path / "uploads").as_posix(),
                "FRONTEND_DIST_DIR=" + _fake_dist(tmp_path).as_posix(),
                "ALLOWED_ORIGINS=http://127.0.0.1:8000",
                "ALLOW_REGISTER=true",
                "COOKIE_SECURE=false",
                "LLM_ENABLED=false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://rentmate_app:envpass@127.0.0.1:5432/rentmate")
    monkeypatch.setenv("DATABASE_URL_MIGRATOR", "postgresql+psycopg://rentmate_migrator:envpass2@127.0.0.1:5432/rentmate")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://evil.test")
    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_API_KEY", "env-key")
    monkeypatch.setenv("APP_ENV", "local")
    settings = load_settings_from_file(env_file)
    assert settings.database_url.endswith("@127.0.0.1:55433/rentmate_personal_p2verify")
    assert settings.database_url_migrator is not None and "55433" in settings.database_url_migrator
    assert settings.allowed_origins == "http://127.0.0.1:8000"
    assert settings.llm_enabled is False
    assert settings.llm_api_key == ""
    assert settings.is_production is True
    production = load_production_settings(env_file)
    assert production.database_url == settings.database_url
    assert production.llm_enabled is False
    with pytest.raises(FileNotFoundError):
        load_settings_from_file(tmp_path / "missing.env")


def _valid_state(home: Path, info: dict, *, port: int = 8123) -> dict:
    return {
        "schema": 2,
        "status": "running",
        "pid": info["pid"],
        "create_time": info["create_time"],
        "python_path": info["exe"],
        "home": str(home),
        "app_root": str(rp.APP_ROOT),
        "port": port,
        "url": f"http://127.0.0.1:{port}",
    }


def test_verify_app_state_rejects_foreign_pid_path_and_invalid_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    info = rp.get_process_info(os.getpid())
    assert info is not None
    monkeypatch.setattr(rp, "venv_python_path", lambda _home: Path(info["exe"]))
    base = _valid_state(tmp_path, info)
    assert rp.verify_app_state(base, tmp_path)[0] == "running"

    assert rp.verify_app_state(dict(base, create_time=int(info["create_time"]) + 1), tmp_path)[0] == "mismatch"
    assert rp.verify_app_state(dict(base, python_path="C:/other/python.exe"), tmp_path)[0] == "mismatch"
    assert rp.verify_app_state(dict(base, home=str(tmp_path / "other-home")), tmp_path)[0] == "mismatch"
    assert rp.verify_app_state(dict(base, app_root=str(tmp_path / "other-root")), tmp_path)[0] == "mismatch"
    assert rp.verify_app_state(dict(base, url="http://127.0.0.1:9999"), tmp_path)[0] == "corrupt"
    assert rp.verify_app_state(dict(base, url="http://evil.test:8123"), tmp_path)[0] == "corrupt"
    assert rp.verify_app_state(dict(base, port=0), tmp_path)[0] == "corrupt"
    assert rp.verify_app_state(dict(base, status="weird"), tmp_path)[0] == "corrupt"
    assert rp.verify_app_state({"pid": 1}, tmp_path)[0] == "corrupt"
    assert rp.verify_app_state(dict(base, pid=2**31 - 1), tmp_path)[0] == "stopped"

    monkeypatch.setattr(
        rp, "get_process_info", lambda _pid: {"pid": info["pid"], "exe": "C:/other.exe", "create_time": info["create_time"]}
    )
    assert rp.verify_app_state(base, tmp_path)[0] == "mismatch"
    monkeypatch.setattr(rp, "get_process_info", lambda _pid: {"pid": info["pid"], "exe": info["exe"], "create_time": info["create_time"] + 1})
    assert rp.verify_app_state(base, tmp_path)[0] == "mismatch"


def test_resource_labels_must_match_owner_and_project() -> None:
    identity = rp.Identity(
        profile="p2verify",
        compose_project="rentmate-personal-p2verify",
        db_container="rentmate-personal-p2verify-db",
        db_volume="rentmate-personal-p2verify-pgdata",
        db_name="rentmate_personal_p2verify",
        db_port=55433,
        owner_label="rentmate-personal-p2verify",
        app_preferred_port=8000,
    )
    good_container = {
        "managed": "true",
        "owner": identity.owner_label,
        "profile": identity.profile,
        "project": identity.compose_project,
    }
    good_volume = {"managed": "true", "owner": identity.owner_label, "profile": identity.profile}
    assert rp.labels_match(good_container, identity, "container")
    assert rp.labels_match(good_volume, identity, "volume")
    assert not rp.labels_match(dict(good_container, owner="someone-else"), identity, "container")
    assert not rp.labels_match(dict(good_container, project="rentmate"), identity, "container")
    assert not rp.labels_match(dict(good_volume, managed="false"), identity, "volume")


def _identity(profile: str = "p2verify") -> "rp.Identity":
    return rp.Identity(
        profile=profile,
        compose_project=f"rentmate-personal-{profile}",
        db_container=f"rentmate-personal-{profile}-db",
        db_volume=f"rentmate-personal-{profile}-pgdata",
        db_name=f"rentmate_personal_{profile}",
        db_port=55433,
        owner_label=f"rentmate-personal-{profile}",
        app_preferred_port=8000,
    )


def _volume(identity: "rp.Identity") -> dict:
    return {"managed": "true", "owner": identity.owner_label, "profile": identity.profile}


def _container(identity: "rp.Identity", *, mounts: list | None = None) -> dict:
    if mounts is None:
        mounts = [
            {
                "type": "volume",
                "name": identity.db_volume,
                "destination": rp.EXPECTED_VOLUME_DESTINATION,
            }
        ]
    return {
        "status": "exited",
        "managed": "true",
        "owner": identity.owner_label,
        "profile": identity.profile,
        "project": identity.compose_project,
        "mounts": mounts,
    }


def _state(identity: "rp.Identity", status: str | None = "installed", schema: int = 2) -> dict:
    data = {
        "schema": schema,
        "profile": identity.profile,
        "compose_project": identity.compose_project,
        "db_container": identity.db_container,
        "db_volume": identity.db_volume,
        "db_name": identity.db_name,
        "db_port": identity.db_port,
        "owner_label": identity.owner_label,
        "app_preferred_port": identity.app_preferred_port,
    }
    if status is not None:
        data["status"] = status
    return data


def test_volume_mount_exact_match_not_substring() -> None:
    identity = _identity()
    assert rp.has_expected_volume_mount(_container(identity), identity)
    wrong_name = _container(
        identity,
        mounts=[{"type": "volume", "name": identity.db_volume + "-extra", "destination": rp.EXPECTED_VOLUME_DESTINATION}],
    )
    assert not rp.has_expected_volume_mount(wrong_name, identity)
    wrong_dest = _container(
        identity,
        mounts=[{"type": "volume", "name": identity.db_volume, "destination": "/var/lib/postgresql/data/sub"}],
    )
    assert not rp.has_expected_volume_mount(wrong_dest, identity)
    bind_mount = _container(
        identity,
        mounts=[{"type": "bind", "name": identity.db_volume, "destination": rp.EXPECTED_VOLUME_DESTINATION}],
    )
    assert not rp.has_expected_volume_mount(bind_mount, identity)
    assert not rp.has_expected_volume_mount(_container(identity, mounts=[]), identity)


def test_install_status_and_resource_classification() -> None:
    identity = _identity()
    container = _container(identity)
    volume = _volume(identity)

    assert rp.install_status(_state(identity, "installing")) == "installing"
    assert rp.install_status(_state(identity, "installed")) == "installed"
    assert rp.install_status(_state(identity, None, schema=1)) == "legacy"
    with pytest.raises(rp.UserError):
        rp.install_status(_state(identity, "unknown"))

    assert rp.classify_install_resources(_state(identity, "installed"), identity, container, volume) == "complete"
    assert (
        rp.classify_install_resources(_state(identity, "installed"), identity, None, volume)
        == "recover_container"
    )
    with pytest.raises(rp.UserError, match="missing"):
        rp.classify_install_resources(_state(identity, "installed"), identity, None, None)
    with pytest.raises(rp.UserError, match="missing"):
        rp.classify_install_resources(_state(identity, "installed"), identity, container, None)
    assert rp.classify_install_resources(_state(identity, "installing"), identity, None, None) == "resume_install"
    assert rp.classify_install_resources(_state(identity, "installing"), identity, container, volume) == "resume_install"
    with pytest.raises(rp.UserError, match="missing"):
        rp.classify_install_resources(_state(identity, "installing"), identity, container, None)
    assert rp.classify_install_resources(_state(identity, None, schema=1), identity, container, volume) == "complete"
    assert rp.classify_install_resources(_state(identity, None, schema=1), identity, None, volume) == "recover_container"
    with pytest.raises(rp.UserError, match="legacy"):
        rp.classify_install_resources(_state(identity, None, schema=1), identity, None, None)
    with pytest.raises(rp.UserError, match="ownership labels"):
        rp.classify_install_resources(
            _state(identity, "installed"), identity, dict(container, owner="other"), volume
        )
    with pytest.raises(rp.UserError, match="ownership labels"):
        rp.classify_install_resources(
            _state(identity, "installed"), identity, container, dict(volume, profile="other")
        )
    with pytest.raises(rp.UserError, match="does not mount"):
        rp.classify_install_resources(
            _state(identity, "installed"),
            identity,
            _container(identity, mounts=[{"type": "volume", "name": identity.db_volume + "-x", "destination": "/var/lib/postgresql/data"}]),
            volume,
        )


def test_docker_identity_change_is_detected() -> None:
    identity = _identity()
    state = dict(_state(identity), docker_context="desktop-linux", docker_engine_id="engine-abc")
    same = {"docker_context": "desktop-linux", "docker_engine_id": "engine-abc"}
    assert rp.check_recorded_docker_identity(state, same) == same
    with pytest.raises(rp.UserError, match="Engine identity changed"):
        rp.check_recorded_docker_identity(state, {"docker_context": "desktop-linux", "docker_engine_id": "engine-other"})
    with pytest.raises(rp.UserError, match="context changed"):
        rp.check_recorded_docker_identity(state, {"docker_context": "default", "docker_engine_id": "engine-abc"})
    legacy = _state(identity, None, schema=1)
    assert rp.check_recorded_docker_identity(legacy, same) == same


def test_docker_inspect_missing_vs_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    assert rp._is_no_such_docker_object("Error: No such container: rentmate-personal-x-db")
    assert rp._is_no_such_docker_object("Error response from daemon: get x: no such volume")
    assert not rp._is_no_such_docker_object("permission denied while trying to connect")
    assert not rp._is_no_such_docker_object("Cannot connect to the Docker daemon")

    class Result:
        def __init__(self, code: int, stdout: str = "", stderr: str = "") -> None:
            self.returncode = code
            self.stdout = stdout
            self.stderr = stderr

    monkeypatch.setattr(rp.shutil, "which", lambda name: "docker")
    monkeypatch.setattr(rp.subprocess, "run", lambda *a, **k: Result(1, stderr="No such volume: x"))
    assert rp.inspect_volume("x") is None
    monkeypatch.setattr(
        rp.subprocess, "run", lambda *a, **k: Result(1, stderr="permission denied while trying to connect")
    )
    with pytest.raises(rp.UserError, match="unavailable or changed"):
        rp.inspect_volume("x")
    with pytest.raises(rp.UserError, match="unavailable or changed"):
        rp.inspect_container("x")


def test_install_completion_marker_only_after_verification(tmp_path: Path) -> None:
    identity = _identity()
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    docker_info = {"docker_context": "desktop-linux", "docker_engine_id": "engine-abc"}
    initial = rp.state_payload(identity, docker_info=docker_info, status="installing")
    assert initial["schema"] == rp.INSTALL_STATE_SCHEMA
    assert initial["status"] == "installing"
    assert initial["completed_at"] is None
    (home / "config" / "install.json").write_text(__import__("json").dumps(initial), encoding="utf-8")
    assert rp.install_status(rp.load_install_state(home)) == "installing"
    created = initial["created_at"]
    rp.record_install_completed(home, identity, docker_info)
    loaded = rp.load_install_state(home)
    assert loaded["status"] == "installed"
    assert loaded["completed_at"]
    assert loaded["created_at"] == created
    assert loaded["docker_engine_id"] == "engine-abc"
    assert "password" not in str(loaded).lower()


def test_probe_instance_health_healthy_degraded_unresponsive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urls: list[str] = []

    def healthy(url: str, timeout: float = 3.0):
        urls.append(url)
        if url.endswith("/livez"):
            return 200, {"status": "ok"}
        return 200, {"status": "ok", "checks": {"database": "ok", "storage": "ok"}}

    monkeypatch.setattr(rp, "http_probe_json", healthy)
    result = rp.probe_instance_health(8123, livez_attempts=1, healthz_attempts=1)
    assert result["state"] == "healthy"
    assert urls == ["http://127.0.0.1:8123/livez", "http://127.0.0.1:8123/healthz"]

    def degraded(url: str, timeout: float = 3.0):
        if url.endswith("/livez"):
            return 200, {"status": "ok"}
        return 503, {"status": "degraded", "checks": {"database": "error", "storage": "ok"}}

    monkeypatch.setattr(rp, "http_probe_json", degraded)
    result = rp.probe_instance_health(8123, livez_attempts=1, healthz_attempts=1)
    assert result["state"] == "degraded"
    assert result["livez"] == 200 and result["healthz"] == 503
    assert result["checks"] == {"database": "error", "storage": "ok"}

    attempts = {"n": 0}

    def timeout_livez(url: str, timeout: float = 3.0):
        attempts["n"] += 1
        raise TimeoutError("timeout")

    monkeypatch.setattr(rp, "http_probe_json", timeout_livez)
    result = rp.probe_instance_health(8123, livez_attempts=2, livez_interval=0.01, healthz_attempts=1)
    assert result["state"] == "unresponsive"
    assert attempts["n"] == 2


def test_stop_managed_process_graceful_and_forced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = {"pid": 1234, "port": 8123}
    calls: list[tuple] = []
    monkeypatch.setattr(rp, "verify_app_state", lambda s, h: ("running", "ok"))
    monkeypatch.setattr(rp, "request_graceful_stop", lambda pid: (calls.append(("signal", pid)) or (True, "sent")))
    monkeypatch.setattr(rp, "wait_process_gone", lambda pid, timeout: True)
    monkeypatch.setattr(rp, "wait_port_released", lambda port, timeout: True)
    monkeypatch.setattr(rp, "force_terminate_verified", lambda pid: calls.append(("force", pid)))
    assert rp.stop_managed_process(state, tmp_path) == "graceful"
    assert calls == [("signal", 1234)]

    calls.clear()
    gone_results = iter([False, True])

    def fake_gone(pid: int, timeout: float) -> bool:
        return next(gone_results)

    monkeypatch.setattr(rp, "wait_process_gone", fake_gone)
    assert rp.stop_managed_process(state, tmp_path, graceful_timeout=0.01, force_timeout=0.01) == "forced"
    assert calls == [("signal", 1234), ("force", 1234)]

    # If identity changes during graceful wait, never force-terminate.
    calls.clear()
    monkeypatch.setattr(rp, "wait_process_gone", lambda pid, timeout: False)
    verify_results = iter([("running", "ok"), ("mismatch", "PID belongs to another process")])
    monkeypatch.setattr(rp, "verify_app_state", lambda s, h: next(verify_results))
    with pytest.raises(rp.UserError, match="identity changed"):
        rp.stop_managed_process(state, tmp_path)
    assert calls == [("signal", 1234)]


def test_lifecycle_lock_is_cross_process(tmp_path: Path) -> None:
    import subprocess
    import sys

    home = tmp_path / "lock-home"
    script_dir = _REPO_ROOT / "scripts" / "personal"
    holder_code = (
        "import sys, time; from pathlib import Path; "
        f"sys.path.insert(0, {str(script_dir)!r}); "
        "import rentmate_personal as rp; "
        "lock = rp.LifecycleLock(Path(sys.argv[1]), timeout=5); "
        "lock.__enter__(); print('locked', flush=True); "
        "time.sleep(2.0); lock.__exit__(None, None, None)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(home)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(_REPO_ROOT),
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line == "locked", proc.stderr.read() if proc.stderr else ""
        with pytest.raises(rp.UserError, match="already in progress"):
            with rp.LifecycleLock(home, timeout=0.3):
                pass
    finally:
        proc.wait(timeout=10)
    with rp.LifecycleLock(home, timeout=2.0):
        pass


def test_effective_env_excludes_migrator_and_sensitive_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "uploads").mkdir(parents=True)
    (home / "runtime").mkdir(parents=True)
    dist = _fake_dist(tmp_path)
    monkeypatch.setattr(rp, "FRONTEND_DIST", dist)
    identity = _identity()
    personal = rp.render_personal_env(identity, home, "app-secret", "migrator-secret")
    personal["LLM_API_KEY"] = "llm-super-secret"
    personal["LLM_PROVIDER"] = "deepseek"
    personal["RENTMATE_DB_ADMIN_PASSWORD"] = "admin-super-secret"
    path = rp.write_effective_env(home, personal, 8123)
    raw = path.read_text(encoding="utf-8")
    parsed = rp.parse_env_file(path)
    assert "DATABASE_URL_MIGRATOR" not in parsed
    assert "migrator-secret" not in raw
    assert "LLM_API_KEY" not in parsed
    assert "LLM_PROVIDER" not in parsed
    assert "llm-super-secret" not in raw
    assert "admin-super-secret" not in raw
    assert set(parsed) <= set(rp.API_EFFECTIVE_ENV_KEYS)
    assert parsed["DATABASE_URL"].startswith("postgresql+psycopg://rentmate_app:")
    assert parsed["APP_ENV"] == "production"
    assert parsed["LLM_ENABLED"] == "false"
    assert parsed["ALLOWED_ORIGINS"] == "http://127.0.0.1:8123,http://localhost:8123"
    settings = load_settings_from_file(path)
    assert settings.database_url_migrator is None
    assert settings.llm_api_key == ""
    assert settings.llm_enabled is False


def test_interrupted_install_resume_and_partial_config_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    identity = _identity("p2rtest")
    dist = _fake_dist(tmp_path)
    monkeypatch.setattr(rp, "FRONTEND_DIST", dist)
    docker_info = {"docker_context": "desktop-linux", "docker_engine_id": "engine-test"}
    captured: list[dict] = []

    def fake_initialize(_identity, personal):
        captured.append(personal)

    monkeypatch.setattr(rp, "docker_identity", lambda: docker_info)
    monkeypatch.setattr(rp, "inspect_container", lambda _name: None)
    monkeypatch.setattr(rp, "inspect_volume", lambda _name: None)
    monkeypatch.setattr(rp, "port_in_use", lambda _port: False)
    monkeypatch.setattr(rp, "ensure_venv_and_deps", lambda _home: "pip test")
    monkeypatch.setattr(rp, "up_database", lambda _identity, _compose: None)
    monkeypatch.setattr(rp, "initialize_roles_and_database", fake_initialize)
    monkeypatch.setattr(rp, "run_migrations", lambda _identity, _home: None)
    monkeypatch.setattr(
        rp,
        "verify_database_state",
        lambda _identity, _home: {
            "head": rp.EXPECTED_ALEMBIC_HEAD,
            "table_count": 29,
            "privileges": [True, True, True, False, False, False],
        },
    )

    def seed_installing(home: Path) -> None:
        (home / "config").mkdir(parents=True)
        (home / "config" / "install.json").write_text(
            json.dumps(rp.state_payload(identity, docker_info=docker_info, status="installing")),
            encoding="utf-8",
        )

    # Case 1: both config files missing after an interrupted install.
    home1 = tmp_path / "home-missing-both"
    seed_installing(home1)
    assert rp._cmd_install_locked(home1) == 0
    assert (home1 / "config" / "personal.env").is_file()
    assert (home1 / "config" / "compose.env").is_file()
    state1 = rp.load_install_state(home1)
    assert state1["status"] == "installed" and state1["completed_at"]
    assert captured and captured[-1]["DATABASE_URL_MIGRATOR"]

    # Case 2: personal.env exists, compose.env missing -> personal preserved.
    home2 = tmp_path / "home-missing-compose"
    seed_installing(home2)
    personal2 = rp.render_personal_env(identity, home2, "keep-app", "keep-migrator")
    original_personal = rp.render_env(personal2, list(personal2))
    (home2 / "config" / "personal.env").write_text(original_personal, encoding="utf-8")
    assert rp._cmd_install_locked(home2) == 0
    assert (home2 / "config" / "personal.env").read_text(encoding="utf-8") == original_personal
    assert (home2 / "config" / "compose.env").is_file()
    assert "app:keep-app" in captured[-1]["DATABASE_URL"]

    # Case 3: compose.env exists, personal.env missing -> compose preserved.
    home3 = tmp_path / "home-missing-personal"
    seed_installing(home3)
    compose3 = rp.render_compose_env(identity, "keep-admin")
    original_compose = rp.render_env(compose3)
    (home3 / "config" / "compose.env").write_text(original_compose, encoding="utf-8")
    assert rp._cmd_install_locked(home3) == 0
    assert (home3 / "config" / "compose.env").read_text(encoding="utf-8") == original_compose
    assert rp.parse_env_file(home3 / "config" / "personal.env")["DATABASE_URL"].startswith(
        "postgresql+psycopg://rentmate_app:"
    )

    # Case 4: both files exist but corrupted -> refuse without overwriting.
    home4 = tmp_path / "home-corrupt-config"
    seed_installing(home4)
    (home4 / "config" / "personal.env").write_text("BROKEN", encoding="utf-8")
    (home4 / "config" / "compose.env").write_text("BROKEN", encoding="utf-8")
    with pytest.raises(rp.UserError):
        rp._cmd_install_locked(home4)
    assert (home4 / "config" / "personal.env").read_text(encoding="utf-8") == "BROKEN"


def test_start_effective_env_only_app_role(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "uploads").mkdir(parents=True)
    (home / "runtime").mkdir(parents=True)
    dist = _fake_dist(tmp_path)
    monkeypatch.setattr(rp, "FRONTEND_DIST", dist)
    identity = _identity()
    personal = rp.render_personal_env(identity, home, "app-pw", "migrator-pw")
    path = rp.write_effective_env(home, personal, 8001)
    settings = load_settings_from_file(path)
    assert settings.database_url_migrator is None
    assert settings.database_url.startswith("postgresql+psycopg://rentmate_app:")
    assert "migrator-pw" not in path.read_text(encoding="utf-8")
