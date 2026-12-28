"""ConfigureAI first-use, corrupt-config protection, key update/clear GUI tests.

Synthetic keys only; binding uses a local loopback HTTP stub, never a real model
or external network. All state lives under pytest's temporary directory.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("tkinter")

from app.shared import ai_store as store  # noqa: E402

_REPO = Path(__file__).resolve().parents[2]
_KEY_1 = "sk-synthetic-p32b-r1-first-key"
_KEY_2 = "sk-synthetic-p32b-r1-updated-key"
_BIND_CODE = "ABCD-EFGH-JKLM"
_BOUND_ID = "11111111-1111-4111-8111-111111111111"


def _load_configure_ai() -> ModuleType:
    path = _REPO / "scripts" / "personal" / "configure_ai.py"
    spec = importlib.util.spec_from_file_location("rentmate_configure_ai_r1_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def configure_ai() -> ModuleType:
    return _load_configure_ai()


@pytest.fixture(scope="module")
def tk_base():
    import tkinter as tk

    try:
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Tk display unavailable: {type(exc).__name__}")
    root.withdraw()
    try:
        yield root
    finally:
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture()
def tk_root(tk_base):
    import tkinter as tk

    root = tk.Toplevel(tk_base)
    root.withdraw()
    try:
        yield root
    finally:
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass


class _Dialogs:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.askyesno_answers: list[bool] = []
        self.asked: list[str] = []

    def ask(self, _title: str, message: str, **_kwargs: object) -> bool:
        self.asked.append(message)
        return self.askyesno_answers.pop(0) if self.askyesno_answers else True


@pytest.fixture()
def dialogs(monkeypatch: pytest.MonkeyPatch) -> _Dialogs:
    import tkinter.messagebox

    capture = _Dialogs()
    monkeypatch.setattr(
        tkinter.messagebox,
        "showwarning",
        lambda _title, message, **_kwargs: capture.warnings.append(str(message)),
    )
    monkeypatch.setattr(tkinter.messagebox, "askyesno", capture.ask)
    return capture


class _BindServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def _handler(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:  # noqa: BLE001
                    body = {}
                owner.requests.append(
                    {
                        "path": self.path,
                        "body": body,
                        "origin": self.headers.get("Origin"),
                    }
                )
                if self.path != "/api/v1/ai/bind":
                    self.send_response(404)
                    self.end_headers()
                    return
                payload = {
                    "installation_id": body.get("installation_id"),
                    "bound_user": {
                        "id": _BOUND_ID,
                        "email": "synthetic-r1@example.test",
                        "display_name": "Synthetic R1",
                    },
                    "bound_at": "2026-12-28T00:00:00+00:00",
                    "rebound": False,
                }
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, *_args: object) -> None:
                return

        return Handler


@pytest.fixture()
def bind_server():
    server = _BindServer()
    try:
        yield server
    finally:
        server.close()


def _pump(root, app, predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.02)
    root.update()
    return bool(predicate())


def _home_with_api(tmp_path: Path, server: _BindServer) -> Path:
    home = tmp_path / "home"
    runtime = home / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "app-state.json").write_text(
        json.dumps({"url": server.base_url}), encoding="utf-8"
    )
    return home


def _settings_raw(home: Path) -> dict[str, object]:
    return json.loads((home / "config" / "ai-settings.json").read_text(encoding="utf-8"))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bound_status_text(app) -> str:
    return app.bound_status_var.get()


def test_first_save_then_bind_and_reopen(
    configure_ai, tmp_path: Path, bind_server: _BindServer, tk_base, tk_root, dialogs: _Dialogs
) -> None:
    home = _home_with_api(tmp_path, bind_server)
    assert not (home / "config").exists()
    assert not (home / "secrets").exists()

    app = configure_ai.ConfigureAIApp(tk_root, home)
    tk_root.update()
    assert app.settings is None
    assert "尚未配置" in app.status_var.get()
    app.key_var.set(_KEY_1)
    app.enabled_var.set(True)
    app.save_button.invoke()
    tk_root.update()

    assert dialogs.warnings == []
    assert app.settings is not None
    settings_file = home / "config" / "ai-settings.json"
    secrets_file = home / "secrets" / "ai-secrets.dpapi"
    assert settings_file.is_file() and secrets_file.is_file()
    settings = store.read_ai_settings(home / "config")
    assert settings is not None
    assert settings.enabled is True
    assert settings.key_configured is True
    assert settings.provider == "deepseek"
    assert settings.base_url == "https://api.deepseek.com"
    assert settings.bound_user_id is None
    uuid.UUID(settings.installation_id)
    uuid.UUID(settings.config_generation)
    raw_settings = _settings_raw(home)
    assert _KEY_1 not in json.dumps(raw_settings)
    assert store.read_api_key(secrets_file) == _KEY_1
    assert settings.secrets_digest == _digest(secrets_file)
    blob = store.load_secrets(secrets_file)
    assert len(str(blob["installation_secret"])) >= 64
    assert app.key_var.get() == ""
    assert "下一步" in app.status_var.get()
    assert "绑定账号" in app.status_var.get()
    installation_id = settings.installation_id
    installation_secret = blob["installation_secret"]
    generation_1 = settings.config_generation

    # Reopen the window from disk: saved key/config persist and are not echoed.
    app._on_close()
    tk_root2 = __import__("tkinter").Toplevel(tk_base)
    tk_root2.withdraw()
    try:
        reopened = configure_ai.ConfigureAIApp(tk_root2, home)
        tk_root2.update()
        assert reopened.settings is not None
        assert reopened.settings.key_configured is True
        assert reopened.key_var.get() == ""
        assert "已保存" in reopened.key_status_var.get()
        assert "尚未绑定" in reopened.bound_status_var.get()
        assert reopened.enabled_var.get() is True

        reopened.bind_code_var.set(_BIND_CODE)
        reopened.bind_button.invoke()
        assert _pump(
            tk_root2,
            reopened,
            lambda: reopened.settings is not None
            and reopened.settings.bound_user_id is not None
            and not reopened._busy,
        )
        assert dialogs.warnings == []
        assert len(bind_server.requests) == 1
        bind_body = bind_server.requests[0]["body"]
        assert isinstance(bind_body, dict)
        assert bind_body["installation_id"] == installation_id
        assert bind_body["installation_secret"] == installation_secret
        assert bind_body["code"] == "ABCDEFGHJKLM"
        bound = store.read_ai_settings(home / "config")
        assert bound is not None
        assert bound.bound_user_id == _BOUND_ID
        assert bound.bound_email == "synthetic-r1@example.test"
        assert bound.installation_id == installation_id
        assert bound.config_generation != generation_1
        assert "Synthetic R1" in _bound_status_text(reopened)
        assert "账号绑定成功" in reopened.status_var.get()
        assert _KEY_1 not in settings_file.read_text(encoding="utf-8")
    finally:
        try:
            tk_root2.destroy()
        except Exception:  # noqa: BLE001
            pass


def test_first_bind_then_save_and_reopen(
    configure_ai, tmp_path: Path, bind_server: _BindServer, tk_base, tk_root, dialogs: _Dialogs
) -> None:
    home = _home_with_api(tmp_path, bind_server)
    app = configure_ai.ConfigureAIApp(tk_root, home)
    tk_root.update()
    app.bind_code_var.set(_BIND_CODE)
    app.bind_button.invoke()
    assert _pump(
        tk_root,
        app,
        lambda: app.settings is not None
        and app.settings.bound_user_id is not None
        and not app._busy,
    )
    assert dialogs.warnings == []
    settings = store.read_ai_settings(home / "config")
    secrets_file = home / "secrets" / "ai-secrets.dpapi"
    assert settings is not None
    assert settings.bound_user_id == _BOUND_ID
    assert settings.key_configured is False
    assert settings.enabled is False
    assert secrets_file.is_file()
    blob = store.load_secrets(secrets_file)
    assert blob["api_key"] is None
    installation_id = settings.installation_id
    installation_secret = blob["installation_secret"]
    generation_1 = settings.config_generation
    assert "下一步" in app.status_var.get()
    assert "API Key" in app.status_var.get()
    assert "Synthetic R1" in _bound_status_text(app)

    app.key_var.set(_KEY_1)
    app.save_button.invoke()
    tk_root.update()
    assert dialogs.warnings == []
    saved = store.read_ai_settings(home / "config")
    assert saved is not None
    assert saved.key_configured is True
    assert saved.enabled is False
    assert saved.bound_user_id == _BOUND_ID
    assert saved.installation_id == installation_id
    assert saved.config_generation != generation_1
    assert saved.secrets_digest == _digest(secrets_file)
    blob_after = store.load_secrets(secrets_file)
    assert blob_after["api_key"] == _KEY_1
    assert blob_after["installation_secret"] == installation_secret
    assert app.key_var.get() == ""
    assert "配置已保存" in app.status_var.get()
    assert "账号已绑定" in app.status_var.get()
    assert _KEY_1 not in (home / "config" / "ai-settings.json").read_text(encoding="utf-8")

    app._on_close()
    tk_root2 = __import__("tkinter").Toplevel(tk_base)
    tk_root2.withdraw()
    try:
        reopened = configure_ai.ConfigureAIApp(tk_root2, home)
        tk_root2.update()
        assert reopened.settings is not None
        assert reopened.settings.key_configured is True
        assert reopened.settings.bound_user_id == _BOUND_ID
        assert "已保存" in reopened.key_status_var.get()
        assert "synthetic-r1@example.test" in reopened.bound_status_var.get()
        assert reopened.key_var.get() == ""
    finally:
        try:
            tk_root2.destroy()
        except Exception:  # noqa: BLE001
            pass


def test_corrupt_settings_are_never_overwritten(
    configure_ai, tmp_path: Path, bind_server: _BindServer, tk_root, dialogs: _Dialogs
) -> None:
    home = _home_with_api(tmp_path, bind_server)
    config_dir = home / "config"
    secrets_dir = home / "secrets"
    config_dir.mkdir(parents=True)
    secrets_dir.mkdir(parents=True)
    settings_file = config_dir / "ai-settings.json"
    secrets_file = secrets_dir / "ai-secrets.dpapi"
    settings_file.write_text("{broken-settings", encoding="utf-8")
    secrets_file.write_bytes(b"existing-identity-bytes")
    settings_before = settings_file.read_bytes()
    secrets_before = secrets_file.read_bytes()

    app = configure_ai.ConfigureAIApp(tk_root, home)
    tk_root.update()
    assert app.settings is None
    assert app.settings_error is not None
    assert "损坏" in app.status_var.get()
    assert "不会自动覆盖" in app.key_status_var.get()

    app.key_var.set(_KEY_1)
    app.save_button.invoke()
    tk_root.update()
    assert dialogs.warnings
    assert "损坏" in dialogs.warnings[-1]
    assert "未覆盖" in dialogs.warnings[-1]
    assert settings_file.read_bytes() == settings_before
    assert secrets_file.read_bytes() == secrets_before
    assert sorted(p.name for p in config_dir.iterdir()) == ["ai-settings.json"]
    assert sorted(p.name for p in secrets_dir.iterdir()) == ["ai-secrets.dpapi"]
    assert tk_root.winfo_exists() == 1

    app.bind_code_var.set(_BIND_CODE)
    app.bind_button.invoke()
    tk_root.update()
    assert "损坏" in dialogs.warnings[-1]
    assert bind_server.requests == []


def test_missing_settings_with_existing_secrets_is_protected(
    configure_ai, tmp_path: Path, bind_server: _BindServer, tk_root, dialogs: _Dialogs
) -> None:
    home = _home_with_api(tmp_path, bind_server)
    secrets_dir = home / "secrets"
    secrets_dir.mkdir(parents=True)
    secrets_file = secrets_dir / "ai-secrets.dpapi"
    secrets_file.write_bytes(b"existing-identity-bytes")
    before = secrets_file.read_bytes()

    app = configure_ai.ConfigureAIApp(tk_root, home)
    tk_root.update()
    assert app.settings is None
    assert app.secrets_state == "corrupt"
    assert "不完整" in app.status_var.get()
    app.key_var.set(_KEY_1)
    app.save_button.invoke()
    tk_root.update()
    assert dialogs.warnings
    assert "配置文件缺失" in dialogs.warnings[-1]
    assert secrets_file.read_bytes() == before
    assert not (home / "config" / "ai-settings.json").exists()


def test_corrupt_secrets_require_confirmation_before_identity_reset(
    configure_ai, tmp_path: Path, tk_root, dialogs: _Dialogs
) -> None:
    home = tmp_path / "home"
    config_dir = home / "config"
    secrets_dir = home / "secrets"
    config_dir.mkdir(parents=True)
    secrets_dir.mkdir(parents=True)
    old_settings = store.new_ai_settings(
        enabled=True,
        model="deepseek-flash",
        key_configured=True,
        secrets_digest="a" * 64,
        bound_user_id=_BOUND_ID,
        bound_email="synthetic-r1@example.test",
        bound_display_name="Synthetic R1",
        bound_at="2026-12-28T00:00:00+00:00",
    )
    store.write_ai_settings(config_dir, old_settings)
    settings_file = config_dir / "ai-settings.json"
    secrets_file = secrets_dir / "ai-secrets.dpapi"
    secrets_file.write_bytes(b"corrupt-secrets-bytes")
    settings_before = settings_file.read_bytes()
    secrets_before = secrets_file.read_bytes()

    app = configure_ai.ConfigureAIApp(tk_root, home)
    tk_root.update()
    assert app.settings is not None
    assert app.secrets_state == "corrupt"

    app.key_var.set(_KEY_1)
    dialogs.askyesno_answers.append(False)
    app.save_button.invoke()
    tk_root.update()
    assert "已取消保存" in app.status_var.get()
    assert settings_file.read_bytes() == settings_before
    assert secrets_file.read_bytes() == secrets_before
    assert dialogs.warnings == []

    dialogs.askyesno_answers.append(True)
    app.save_button.invoke()
    tk_root.update()
    assert dialogs.warnings == []
    assert len(dialogs.asked) == 2
    reset = store.read_ai_settings(config_dir)
    assert reset is not None
    assert reset.installation_id != old_settings.installation_id
    assert reset.bound_user_id is None
    assert reset.enabled is False
    assert reset.key_configured is True
    assert reset.secrets_digest == _digest(secrets_file)
    assert store.read_api_key(secrets_file) == _KEY_1
    assert "重置安装身份" in app.status_var.get()
    assert "重新绑定" in app.status_var.get()


def test_key_update_and_clear_preserve_identity_and_binding(
    configure_ai, tmp_path: Path, bind_server: _BindServer, tk_base, tk_root, dialogs: _Dialogs
) -> None:
    home = _home_with_api(tmp_path, bind_server)
    app = configure_ai.ConfigureAIApp(tk_root, home)
    tk_root.update()
    app.key_var.set(_KEY_1)
    app.enabled_var.set(True)
    app.save_button.invoke()
    tk_root.update()
    app.bind_code_var.set(_BIND_CODE)
    app.bind_button.invoke()
    assert _pump(
        tk_root,
        app,
        lambda: app.settings is not None
        and app.settings.bound_user_id is not None
        and not app._busy,
    )
    settings = store.read_ai_settings(home / "config")
    assert settings is not None
    secrets_file = home / "secrets" / "ai-secrets.dpapi"
    blob_before = store.load_secrets(secrets_file)
    installation_id = settings.installation_id
    bound_user = settings.bound_user_id
    generation_1 = settings.config_generation

    app.key_var.set(_KEY_2)
    app.update_button.invoke()
    tk_root.update()
    assert dialogs.warnings == []
    updated = store.read_ai_settings(home / "config")
    assert updated is not None
    assert updated.key_configured is True
    assert updated.enabled is True
    assert updated.installation_id == installation_id
    assert updated.bound_user_id == bound_user
    assert updated.config_generation != generation_1
    blob_updated = store.load_secrets(secrets_file)
    assert blob_updated["api_key"] == _KEY_2
    assert blob_updated["installation_secret"] == blob_before["installation_secret"]
    assert _KEY_1 not in secrets_file.read_bytes().decode("latin-1", errors="ignore")
    assert _KEY_2 not in secrets_file.read_bytes().decode("latin-1", errors="ignore")
    assert _KEY_2 not in (home / "config" / "ai-settings.json").read_text(encoding="utf-8")
    assert "已更新" in app.status_var.get()

    dialogs.askyesno_answers.append(True)
    app.clear_button.invoke()
    tk_root.update()
    assert dialogs.warnings == []
    cleared = store.read_ai_settings(home / "config")
    assert cleared is not None
    assert cleared.key_configured is False
    assert cleared.enabled is False
    assert cleared.installation_id == installation_id
    assert cleared.bound_user_id == bound_user
    assert cleared.config_generation != updated.config_generation
    blob_cleared = store.load_secrets(secrets_file)
    assert blob_cleared["api_key"] is None
    assert blob_cleared["installation_secret"] == blob_before["installation_secret"]
    assert "已清除" in app.status_var.get()
    assert app.enabled_var.get() is False

    app._on_close()
    tk_root2 = __import__("tkinter").Toplevel(tk_base)
    tk_root2.withdraw()
    try:
        reopened = configure_ai.ConfigureAIApp(tk_root2, home)
        tk_root2.update()
        assert reopened.settings is not None
        assert reopened.settings.key_configured is False
        assert reopened.settings.bound_user_id == bound_user
        assert "未配置" in reopened.key_status_var.get()
        assert "synthetic-r1@example.test" in reopened.bound_status_var.get()
    finally:
        try:
            tk_root2.destroy()
        except Exception:  # noqa: BLE001
            pass


def test_clear_key_refuses_corrupt_secrets_without_overwriting(
    configure_ai, tmp_path: Path, tk_root, dialogs: _Dialogs
) -> None:
    home = tmp_path / "home"
    config_dir = home / "config"
    secrets_dir = home / "secrets"
    config_dir.mkdir(parents=True)
    secrets_dir.mkdir(parents=True)
    settings = store.new_ai_settings(
        enabled=True,
        model="deepseek-flash",
        key_configured=True,
        secrets_digest="b" * 64,
        bound_user_id=_BOUND_ID,
        bound_email="synthetic-r1@example.test",
        bound_display_name="Synthetic R1",
        bound_at="2026-12-28T00:00:00+00:00",
    )
    store.write_ai_settings(config_dir, settings)
    settings_file = config_dir / "ai-settings.json"
    secrets_file = secrets_dir / "ai-secrets.dpapi"
    secrets_file.write_bytes(b"corrupt-secrets-bytes")
    settings_before = settings_file.read_bytes()
    secrets_before = secrets_file.read_bytes()

    app = configure_ai.ConfigureAIApp(tk_root, home)
    tk_root.update()
    assert "密钥数据损坏" in app.status_var.get()
    dialogs.askyesno_answers.append(True)
    app.clear_button.invoke()
    tk_root.update()
    assert dialogs.warnings
    assert "未清除密钥" in dialogs.warnings[-1]
    assert settings_file.read_bytes() == settings_before
    assert secrets_file.read_bytes() == secrets_before
    assert store.read_ai_settings(config_dir) == settings
