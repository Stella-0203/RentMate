"""P3.2-A local AI settings, DPAPI secrets and ConfigureAI helper tests.

Synthetic fake keys only; no real model service or credential is used.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.shared import ai_store as store

_SYNTHETIC_KEY = "sk-synthetic-p32a-test-key-not-real"
_REPO = Path(__file__).resolve().parents[2]


def _load_configure_ai():
    path = _REPO / "scripts" / "personal" / "configure_ai.py"
    spec = importlib.util.spec_from_file_location("rentmate_configure_ai_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_base_url_validation_rejects_embedded_credentials_and_query() -> None:
    assert store.validate_base_url("https://api.deepseek.com")
    assert store.validate_base_url("https://api.deepseek.com/")
    # Formal policy rejects plain HTTP, unknown hosts, alternate ports/paths,
    # embedded credentials, queries and fragments.
    assert not store.validate_base_url("http://127.0.0.1:12345")
    assert not store.validate_base_url("http://api.deepseek.com")
    assert not store.validate_base_url("https://api.deepseek.com:443")
    assert not store.validate_base_url("https://api.deepseek.com/v1")
    assert not store.validate_base_url("https://api.deepseek.com.evil.example")
    assert not store.validate_base_url("https://evil.example")
    assert not store.validate_base_url("http://localhost:12345")
    assert not store.validate_base_url("")
    assert not store.validate_base_url("ftp://example.com")
    assert not store.validate_base_url("https://user:pass@example.com")
    assert not store.validate_base_url("https://api.deepseek.com?x=1")
    assert not store.validate_base_url("https://api.deepseek.com#frag")
    assert not store.validate_base_url("not a url")
    # Explicit test-only loopback allowance is separate and strict.
    assert store.validate_base_url("http://127.0.0.1:55442", allow_mock=True)
    assert store.validate_base_url("http://127.0.0.1:55442/", allow_mock=True)
    assert not store.validate_base_url("http://127.0.0.1", allow_mock=True)
    assert not store.validate_base_url("http://localhost:55442", allow_mock=True)
    assert not store.validate_base_url("https://127.0.0.1:55442", allow_mock=True)
    assert not store.validate_base_url("http://127.0.0.1:55442/chat", allow_mock=True)
    assert not store.validate_base_url("http://127.0.0.1:55442?x=1", allow_mock=True)
    assert not store.validate_base_url("http://127.0.0.2:55442", allow_mock=True)
    assert store.is_synthetic_test_key("sk-synthetic-p32a-test-key")
    assert not store.is_synthetic_test_key("sk-real-looking-key")
    assert not store.is_synthetic_test_key("sk-synthetic-")
    assert not store.is_synthetic_test_key("sk-synthetic-key with space")


def test_settings_file_contains_no_secret_material_and_roundtrips(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    settings = store.new_ai_settings(
        enabled=True,
        model="deepseek-flash",
        key_configured=True,
        max_calls_per_job=1,
    )
    store.write_ai_settings(config_dir, settings)
    raw = (config_dir / "ai-settings.json").read_text(encoding="utf-8")
    assert _SYNTHETIC_KEY not in raw
    loaded = store.read_ai_settings(config_dir)
    assert loaded == settings
    assert store.read_api_key(tmp_path / "secrets" / "ai-secrets.dpapi") is None


def test_settings_corruption_fails_closed(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "ai-settings.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(store.AiStoreError) as raised:
        store.read_ai_settings(config_dir)
    assert raised.value.code == "ai_settings_corrupt"

    bad = store.new_ai_settings().to_dict()
    bad["base_url"] = "https://user:pass@example.com"
    (config_dir / "ai-settings.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(store.AiStoreError) as raised:
        store.read_ai_settings(config_dir)
    assert raised.value.code == "ai_settings_corrupt"

    mock_url = store.new_ai_settings().to_dict()
    mock_url["base_url"] = "http://127.0.0.1:55442"
    (config_dir / "ai-settings.json").write_text(json.dumps(mock_url), encoding="utf-8")
    with pytest.raises(store.AiStoreError) as raised:
        store.read_ai_settings(config_dir)
    assert raised.value.code == "ai_settings_corrupt"

    missing = tmp_path / "missing-config"
    assert store.read_ai_settings(missing) is None


@pytest.mark.skipif(not store.dpapi_available(), reason="Windows DPAPI is unavailable")
def test_dpapi_roundtrip_never_writes_plaintext_and_detects_corruption(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    secrets_file = store.secrets_path(config_dir)
    blob = store.new_secrets_blob(api_key=_SYNTHETIC_KEY)
    store.save_secrets(secrets_file, blob)

    encrypted = secrets_file.read_bytes()
    assert _SYNTHETIC_KEY.encode() not in encrypted
    assert _SYNTHETIC_KEY not in encrypted.decode("latin-1", errors="ignore")
    loaded = store.load_secrets(secrets_file)
    assert loaded["api_key"] == _SYNTHETIC_KEY
    assert len(loaded["installation_secret"]) >= 64
    assert store.read_api_key(secrets_file) == _SYNTHETIC_KEY

    digest = hashlib.sha256(secrets_file.read_bytes()).hexdigest()
    assert len(digest) == 64

    tampered = bytearray(secrets_file.read_bytes())
    tampered[-1] ^= 0xFF
    secrets_file.write_bytes(bytes(tampered))
    with pytest.raises(store.AiStoreError) as raised:
        store.load_secrets(secrets_file)
    assert raised.value.code in {"secrets_unreadable", "secrets_corrupt"}

    secrets_file.write_bytes(b"")
    with pytest.raises(store.AiStoreError) as raised:
        store.load_secrets(secrets_file)
    assert raised.value.code == "secrets_corrupt"

    with pytest.raises(store.AiStoreError) as raised:
        store.load_secrets(tmp_path / "absent.dpapi")
    assert raised.value.code == "secrets_missing"


def test_explicit_secrets_dir_overrides_home_default(tmp_path: Path) -> None:
    config_dir = tmp_path / "home" / "config"
    custom = tmp_path / "custom-secrets"
    assert store.secrets_path(config_dir) == tmp_path / "home" / "secrets" / "ai-secrets.dpapi"
    assert store.secrets_path(config_dir, custom) == custom / "ai-secrets.dpapi"
    assert store.secrets_path(config_dir, "") == tmp_path / "home" / "secrets" / "ai-secrets.dpapi"


def test_configure_ai_binding_code_and_local_api_base_helpers(tmp_path: Path) -> None:
    module = _load_configure_ai()
    assert module.normalize_binding_code("abcd-efgh-jklm") == "ABCDEFGHJKLM"
    assert module.normalize_binding_code(" abcd efgh jklm ") == "ABCDEFGHJKLM"
    assert module.validate_binding_code("ABCD-EFGH-JKLM") is None
    assert module.validate_binding_code("abcd efgh jklm") is None
    assert module.validate_binding_code("ABCD-EFGH-JKL") is not None
    assert module.validate_binding_code("ABCD-EFGH-JKL0") is not None

    home = tmp_path / "home"
    runtime = home / "runtime"
    runtime.mkdir(parents=True)
    assert module.resolve_home() == (
        Path(module.os.environ["LOCALAPPDATA"]) / "RentMate"
        if module.os.environ.get("LOCALAPPDATA")
        else Path.home() / "AppData" / "Local" / "RentMate"
    ).resolve()

    with pytest.raises(RuntimeError, match="Start.bat"):
        module.read_local_api_base(home)
    (runtime / "app-state.json").write_text(
        json.dumps({"url": "http://127.0.0.1:55441"}), encoding="utf-8"
    )
    assert module.read_local_api_base(home) == "http://127.0.0.1:55441"
    (runtime / "app-state.json").write_text(
        json.dumps({"url": "http://evil.example:8000"}), encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="无效"):
        module.read_local_api_base(home)
    (runtime / "app-state.json").write_text("not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="不可读取"):
        module.read_local_api_base(home)

def test_configure_ai_test_connection_rejects_disallowed_urls_and_redirects_without_forwarding(
    tmp_path: Path,
) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    module = _load_configure_ai()
    received: list[dict[str, object]] = []
    redirect_target_hits: list[dict[str, object]] = []
    state = {"redirect": False}

    class TargetHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            redirect_target_hits.append(
                {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "body": self.rfile.read(length).decode("utf-8"),
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"choices": [{"message": {"content": "OK"}}]}')

        def log_message(self, *_args: object) -> None:
            return

    class MainHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8")
            received.append(
                {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "body": body,
                }
            )
            if state["redirect"]:
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target_port}/steal")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"choices": [{"message": {"content": "OK"}}]}')

        def log_message(self, *_args: object) -> None:
            return

    target = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
    target_port = target.server_address[1]
    main = ThreadingHTTPServer(("127.0.0.1", 0), MainHandler)
    main_port = main.server_address[1]
    threads = [
        threading.Thread(target=target.serve_forever, daemon=True),
        threading.Thread(target=main.serve_forever, daemon=True),
    ]
    for thread in threads:
        thread.start()
    try:
        local_url = f"http://127.0.0.1:{main_port}"
        synthetic_key = "sk-synthetic-p32a-connection-test"
        # Formal/default validation forbids loopback before any request is sent.
        ok, message = module.test_connection_request(
            base_url=local_url,
            model="deepseek-flash",
            api_key=synthetic_key,
        )
        assert ok is False and received == []
        assert "服务地址" in message
        # Other disallowed addresses are rejected before any network access.
        for bad in (
            "https://evil.example",
            "http://api.deepseek.com",
            "https://api.deepseek.com.evil.example",
            "http://localhost:55442",
            "http://127.0.0.1:55442/v1",
        ):
            ok, _ = module.test_connection_request(
                base_url=bad,
                model="deepseek-flash",
                api_key=synthetic_key,
                allow_mock=True,
            )
            assert ok is False
        assert received == []

        # Explicit mock test mode accepts loopback only with a synthetic key.
        ok, message = module.test_connection_request(
            base_url=local_url,
            model="deepseek-flash",
            api_key="sk-real-looking-but-forbidden",
            allow_mock=True,
        )
        assert ok is False and "合成" in message and received == []
        ok, message = module.test_connection_request(
            base_url=local_url,
            model="deepseek-flash",
            api_key=synthetic_key,
            allow_mock=True,
        )
        assert ok is True and "连接成功" in message
        assert len(received) == 1
        assert received[0]["path"] == "/chat/completions"
        assert received[0]["authorization"] == f"Bearer {synthetic_key}"
        assert "Reply with OK." in str(received[0]["body"])

        # A 3xx redirect is refused and must not forward credentials/body.
        state["redirect"] = True
        ok, message = module.test_connection_request(
            base_url=local_url,
            model="deepseek-flash",
            api_key=synthetic_key,
            allow_mock=True,
        )
        assert ok is False
        assert len(received) == 2
        assert redirect_target_hits == []
    finally:
        main.shutdown()
        target.shutdown()
        main.server_close()
        target.server_close()
