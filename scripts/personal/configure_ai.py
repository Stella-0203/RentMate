"""RentMate standalone Windows AI configuration tool (Tkinter/ttk).

Run via ConfigureAI.bat (or entry.ps1 configure-ai). Uses only the Python
standard library plus the stdlib-only backend/app/shared/ai_store.py module.
No Node.js/Vite/Electron/Qt dependency.
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
APP_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = APP_ROOT / "backend"
_AI_STORE_PATH = BACKEND_DIR / "app" / "shared" / "ai_store.py"


def _load_ai_store() -> Any:
    name = "rentmate_ai_store"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, _AI_STORE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("AI storage module is missing")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


store = _load_ai_store()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_home() -> Path:
    override = os.environ.get("RENTMATE_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return (base / "RentMate").resolve()


def read_local_api_base(home: Path) -> str:
    """Return the trusted local API base URL from runtime/app-state.json."""

    state_path = home / "runtime" / "app-state.json"
    if not state_path.is_file():
        raise RuntimeError("请先运行 Start.bat 启动 RentMate，并在网页登录要绑定的账号")
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("RentMate 运行状态文件不可读取，请先运行 Start.bat") from exc
    if not isinstance(state, dict):
        raise RuntimeError("RentMate 运行状态文件无效，请先运行 Start.bat")
    url = state.get("url")
    if not isinstance(url, str) or not url.strip():
        raise RuntimeError("未找到本机 RentMate 服务地址，请先运行 Start.bat")
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port is None
    ):
        raise RuntimeError("本机 RentMate 服务地址无效，请重新运行 Start.bat")
    return f"http://{parsed.hostname}:{parsed.port}"


def normalize_binding_code(raw: str) -> str:
    return "".join(ch for ch in raw.strip().upper() if ch not in {"-", " ", "\t"})


def validate_binding_code(raw: str) -> str | None:
    normalized = normalize_binding_code(raw)
    if len(normalized) != 12:
        return "请输入网页生成的 12 位绑定码（形如 ABCD-EFGH-JKLM）"
    if any(ch not in "ABCDEFGHJKLMNPQRSTUVWXYZ23456789" for ch in normalized):
        return "绑定码格式不正确，请核对网页上显示的绑定码"
    return None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so credentials and request bodies are never forwarded."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def api_opener(url: str) -> urllib.request.OpenerDirector:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    handlers: list[Any] = [_NoRedirectHandler()]
    if host in {"127.0.0.1", "localhost", "::1"}:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def post_bind(
    api_base: str,
    *,
    code: str,
    installation_id: str,
    installation_secret: str,
    confirm_rebind: bool,
) -> tuple[int, dict[str, Any]]:
    url = api_base.rstrip("/") + "/api/v1/ai/bind"
    payload = json.dumps(
        {
            "code": code,
            "installation_id": installation_id,
            "installation_secret": installation_secret,
            "confirm_rebind": confirm_rebind,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Origin": api_base.rstrip("/"),
            "Accept": "application/json",
        },
    )
    try:
        with api_opener(url).open(request, timeout=10) as response:
            raw = response.read(65536)
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                body = {}
            return int(response.status), body if isinstance(body, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read(65536)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}
        return int(exc.code), body if isinstance(body, dict) else {}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("无法连接本机 RentMate 服务，请确认已运行 Start.bat") from exc


def test_connection_request(
    *,
    base_url: str,
    model: str,
    api_key: str,
    allow_mock: bool = False,
) -> tuple[bool, str]:
    """Minimal paid probe request with no personal/business data. Safe errors only.

    Uses the same central URL policy as the managed Worker. The loopback mock
    endpoint is accepted only when ``allow_mock=True`` (test-only explicit
    parameter) and the key is an explicit synthetic test key.
    """

    if not store.validate_base_url(base_url, allow_mock=allow_mock):
        return False, "模型服务地址不受支持，请使用默认的 DeepSeek 服务地址"
    if allow_mock and not store.is_synthetic_test_key(api_key):
        return False, "测试模式仅允许合成测试密钥"
    url = base_url.rstrip("/") + "/chat/completions"
    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 8,
            "temperature": 0,
            "stream": False,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
    )
    try:
        with api_opener(url).open(request, timeout=15) as response:
            raw = response.read(65536)
            status = int(response.status)
            if status != 200:
                return False, "连接测试失败，请稍后重试"
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return False, "模型服务返回了无法识别的响应，请稍后重试"
            if not isinstance(body, dict) or not body.get("choices"):
                return False, "模型服务返回了无法识别的响应，请稍后重试"
            return True, "连接成功：模型服务可响应。"
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        if status in {401, 403}:
            return False, "API Key 无效或无权限，请检查密钥后重试"
        if status == 429:
            return False, "请求过于频繁，请稍后重试"
        if status in {400, 404, 422}:
            return False, "模型名称或服务配置不可用，请检查模型名称"
        if status >= 500:
            return False, "模型服务暂时不可用，请稍后重试"
        return False, "连接测试失败，请稍后重试"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
            return False, "网络连接超时，请检查网络后重试"
        return False, "网络连接失败，请检查网络后重试"


def _safe_feedback_error(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    if code == "secrets_unreadable":
        return "密钥数据损坏或无法解密，请重新保存 API Key"
    if code == "secrets_corrupt":
        return "密钥数据格式异常，请重新保存 API Key"
    if code == "dpapi_unavailable":
        return "当前系统不支持 Windows DPAPI，无法安全保存密钥"
    return "操作失败，请稍后重试"


class ConfigureAIApp:
    """Main Tkinter window. Network calls run in daemon worker threads."""

    TITLE = "RentMate · 智能识别设置"

    def __init__(
        self,
        root: Any,
        home: Path,
        *,
        test_mock_base_url: str | None = None,
    ) -> None:
        self.root = root
        self.home = home
        self.config_dir = store.config_dir_from_home(home)
        # Explicit test-only constructor override (never read from config or
        # environment and never persisted to ai-settings.json).
        self.test_mock_base_url = test_mock_base_url
        self.secrets_file = store.secrets_path(self.config_dir)
        self.settings: Any = None
        self.secrets_blob: dict[str, Any] | None = None
        self.secrets_state = "missing"
        self.settings_error: str | None = None
        self.secrets_error: str | None = None
        self._net_results: "queue.Queue[tuple[str, str, Any]]" = queue.Queue()
        self._busy = False
        self._closed = False
        self._poll_id: str | None = None
        self._buttons: list[Any] = []
        self._build_variables()
        self._build_ui()
        self._load_state()
        self._poll_id = self.root.after(100, self._poll_network)

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------
    def _build_variables(self) -> None:
        import tkinter as tk

        self.enabled_var = tk.BooleanVar(value=False)
        self.model_var = tk.StringVar(value=store.DEFAULT_MODEL)
        self.key_var = tk.StringVar(value="")
        self.bind_code_var = tk.StringVar(value="")
        self.key_status_var = tk.StringVar(value="密钥状态：未配置")
        self.bound_status_var = tk.StringVar(value="当前绑定账号：尚未绑定")
        self.notice_var = tk.StringVar(value="就绪")
        self.status_var = tk.StringVar(value="")

    def _load_state(self) -> None:
        self.settings = None
        self.secrets_blob = None
        self.secrets_state = "missing"
        self.settings_error = None
        self.secrets_error = None
        try:
            self.settings = store.read_ai_settings(self.config_dir)
        except Exception as exc:  # noqa: BLE001
            self.settings = None
            self.settings_error = getattr(exc, "code", type(exc).__name__)
            self.key_status_var.set("配置状态：智能识别配置文件损坏，请恢复备份；不会自动覆盖原配置")
            self.status_var.set(
                "智能识别配置文件损坏，未修改原有配置、安装身份及绑定信息；请恢复备份或联系管理员。"
            )
            self.notice_var.set("配置损坏")
            return
        self.secrets_state, self.secrets_blob, self.secrets_error = self._secret_state()
        if self.settings is None:
            if self.secrets_state != "missing":
                # An identity/credential file exists without settings: never treat
                # this as a blank first initialization or overwrite it silently.
                self.enabled_var.set(False)
                self.model_var.set(store.DEFAULT_MODEL)
                self.key_status_var.set("配置状态：检测到本地密钥/安装凭据，但配置文件缺失")
                self.bound_status_var.set("当前绑定账号：恢复配置后可见")
                self.status_var.set(
                    "检测到不完整的智能识别配置；为避免覆盖安装身份与绑定信息，未自动初始化。请恢复配置文件或联系管理员。"
                )
                self.notice_var.set("配置不完整")
                return
            self.enabled_var.set(False)
            self.model_var.set(store.DEFAULT_MODEL)
            self.key_status_var.set("密钥状态：未配置")
            self.bound_status_var.set("当前绑定账号：尚未绑定")
            self.status_var.set(
                "尚未配置智能识别；请填写 API Key 并点击「保存配置」，然后绑定 RentMate 账号。"
            )
            self.notice_var.set("未配置")
            return
        self.enabled_var.set(bool(self.settings.enabled))
        self.model_var.set(self.settings.model)
        self.notice_var.set("已启用" if self.settings.enabled else "已关闭")
        self._refresh_key_status()
        self._refresh_bound_status()
        if self.secrets_state == "corrupt":
            self.status_var.set(
                "配置已加载，但密钥数据损坏或无法读取；请填写新 API Key 并保存（将要求确认重建安装身份与账号绑定）。"
            )
        elif self.settings.key_configured and self.secrets_state == "missing":
            self.status_var.set("配置已加载，但密钥文件缺失；请重新保存 API Key。")
        elif not self.settings.key_configured:
            self.status_var.set("配置已加载；尚未保存 API Key，请填写并点击「保存配置」。")
        elif not self.settings.bound_user_id:
            self.status_var.set("配置已加载；尚未绑定 RentMate 账号，绑定前不会执行智能识别。")
        elif not self.settings.enabled:
            self.status_var.set("智能识别当前已关闭；保存或其他配置变化不会自动执行历史任务。")
        else:
            self.status_var.set("配置已加载。")

    def _secret_state(self) -> tuple[str, dict[str, Any] | None, str | None]:
        """Classify local secrets as missing, readable, or corrupt/unreadable."""

        if not self.secrets_file.is_file():
            return "missing", None, None
        try:
            return "ok", store.load_secrets(self.secrets_file), None
        except Exception as exc:  # noqa: BLE001
            return "corrupt", None, getattr(exc, "code", type(exc).__name__)

    def _refresh_key_status(self) -> None:
        if self.settings is None:
            self.key_status_var.set("密钥状态：未配置")
            return
        if not self.settings.key_configured:
            if self.secrets_error is not None:
                self.key_status_var.set(
                    f"密钥状态：密钥数据损坏或不可读取（{self.secrets_error}），请重新保存 API Key"
                )
            else:
                self.key_status_var.set("密钥状态：未配置")
            return
        try:
            if not self.secrets_file.is_file():
                raise store.AiStoreError("secrets_missing")
            digest = self._digest_secrets()
            if self.settings.secrets_digest is None or digest != self.settings.secrets_digest:
                raise store.AiStoreError("secrets_digest_mismatch")
            key = store.read_api_key(self.secrets_file)
            if key is None:
                raise store.AiStoreError("secrets_unreadable")
            self.key_status_var.set("密钥状态：已保存（已加密，不回显）")
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", type(exc).__name__)
            self.key_status_var.set(f"密钥状态：已保存但不可读取（{code}），请重新保存密钥")

    def _refresh_bound_status(self) -> None:
        if self.settings is not None and self.settings.bound_user_id:
            name = self.settings.bound_display_name or ""
            email = self.settings.bound_email or ""
            label = f"{name}（{email}）" if name and email else (email or name or "已绑定")
            self.bound_status_var.set(f"当前绑定账号：{label}")
        else:
            self.bound_status_var.set("当前绑定账号：尚未绑定")

    def _digest_secrets(self) -> str:
        import hashlib

        return hashlib.sha256(self.secrets_file.read_bytes()).hexdigest()

    def _fresh_identity(
        self,
        *,
        enabled: bool,
        model: str,
        api_key: str | None,
        base_url: str | None = None,
    ) -> None:
        _ = base_url
        key_text = api_key.strip() if isinstance(api_key, str) else ""
        key_value = key_text or None
        settings = store.new_ai_settings(
            enabled=enabled,
            model=model,
            key_configured=key_value is not None,
            base_url=store.DEFAULT_BASE_URL,
        )
        secrets_blob = store.new_secrets_blob(api_key=key_value)
        store.save_secrets(self.secrets_file, secrets_blob)
        settings = store.AiSettings(
            **{
                **settings.to_dict(),
                "secrets_digest": self._digest_secrets() if key_value is not None else None,
            }
        )
        store.write_ai_settings(self.config_dir, settings)
        self.settings = settings
        self.secrets_blob = secrets_blob
        self.settings_error = None
        self.secrets_error = None
        self.secrets_state = "ok"

    def _identity_reset_reason(self, new_key: str | None) -> str | None:
        """Describe a pending destructive recovery when secrets are damaged/lost."""

        if self.settings is None:
            return None
        key_text = new_key.strip() if isinstance(new_key, str) else ""
        if not key_text:
            return None
        state, blob, _error = self._secret_state()
        if state == "corrupt":
            return "密钥数据损坏或无法读取，重建安装身份并解除当前账号绑定后才能保存新密钥"
        if blob is None and self.settings.bound_user_id:
            return "绑定账号的本机密钥文件缺失，重建安装身份并解除当前账号绑定后才能保存新密钥"
        return None

    def _confirm_identity_reset(self, reason: str) -> bool:
        try:
            from tkinter import messagebox

            return bool(
                messagebox.askyesno(
                    self.TITLE,
                    f"{reason}。\n是否继续？继续将重建本机安装身份并解除当前账号绑定。",
                    parent=self.root,
                )
            )
        except Exception:  # noqa: BLE001
            return False

    def _save_success_message(self, kind: str) -> str:
        if kind == "reset_corrupt_secrets":
            return "密钥存储已损坏，已重置安装身份并解除账号绑定；下一步：请重新绑定 RentMate 账号。"
        if kind == "reset_missing_bound":
            return "密钥文件缺失，已重置安装身份并解除账号绑定；下一步：请重新绑定 RentMate 账号。"
        if self.settings is None:
            return "配置已保存。"
        if not self.settings.key_configured:
            return "配置已保存；下一步：请填写 API Key 并点击「保存配置」。"
        if not self.settings.bound_user_id:
            return (
                "配置已保存；下一步：请在网页生成绑定码并填写到「RentMate 账号绑定」，"
                "点击「绑定账号」（绑定前不会执行智能识别）。"
            )
        if not self.settings.enabled:
            return "配置已保存，账号已绑定；当前智能识别为关闭状态，勾选启用并保存后可按任务授权。"
        return "配置已保存，账号已绑定；下一步：可在业务页面选择任务并显式确认授权后调用模型。"

    def _save_secrets_and_settings(
        self,
        *,
        enabled: bool,
        model: str,
        new_key: str | None,
        keep_key: bool,
        confirm_identity_reset: bool = False,
    ) -> str:
        key_text = new_key.strip() if isinstance(new_key, str) else ""
        requested_key = key_text or None
        if self.settings is None:
            if (
                self.settings_error is not None
                or store.settings_path(self.config_dir).is_file()
            ):
                raise RuntimeError(
                    "智能识别配置文件损坏，未覆盖原有配置、安装身份及绑定信息；请恢复备份或联系管理员"
                )
            if self.secrets_file.is_file():
                raise RuntimeError(
                    "检测到已有本地密钥或安装凭据但配置文件缺失，为避免覆盖安装身份与绑定信息，未保存；请恢复配置文件或联系管理员"
                )
            if requested_key is None:
                raise RuntimeError("请输入 API Key")
            self._fresh_identity(enabled=enabled, model=model, api_key=requested_key)
            return "first_saved"
        secret_state, blob, _secret_error = self._secret_state()
        if secret_state == "corrupt":
            if requested_key is None:
                raise RuntimeError("密钥数据损坏或无法读取，请输入新 API Key 后重试")
            if not confirm_identity_reset:
                raise RuntimeError("密钥数据损坏；重建安装身份与账号绑定需要明确确认")
            self._fresh_identity(enabled=False, model=model, api_key=requested_key)
            return "reset_corrupt_secrets"
        if blob is None:
            if self.settings.bound_user_id:
                if requested_key is None:
                    raise RuntimeError("绑定账号的本机密钥文件缺失，请输入新 API Key 后重新绑定账号")
                if not confirm_identity_reset:
                    raise RuntimeError("密钥文件缺失；重建安装身份与账号绑定需要明确确认")
                self._fresh_identity(enabled=False, model=model, api_key=requested_key)
                return "reset_missing_bound"
            if requested_key is None:
                if keep_key or self.settings.key_configured:
                    raise RuntimeError("密钥数据缺失，请输入新 API Key 后重试")
                raise RuntimeError("请输入 API Key")
            blob = store.new_secrets_blob(api_key=None)
        api_key = blob.get("api_key")
        if requested_key is not None:
            api_key = requested_key
        api_key_text = api_key.strip() if isinstance(api_key, str) else ""
        if not api_key_text:
            raise RuntimeError("请输入 API Key")
        blob = {
            **blob,
            "api_key": api_key_text,
            "updated_at": _now_iso(),
        }
        store.save_secrets(self.secrets_file, blob)
        digest = self._digest_secrets()
        base = self.settings.to_dict()
        base.update(
            {
                "enabled": bool(enabled),
                "provider": store.DEFAULT_PROVIDER,
                "model": model,
                "base_url": store.DEFAULT_BASE_URL,
                "max_calls_per_job": min(
                    int(base.get("max_calls_per_job", store.DEFAULT_MAX_CALLS_PER_JOB)),
                    store.DEFAULT_MAX_CALLS_PER_JOB,
                ),
                "key_configured": True,
                "secrets_digest": digest,
                "config_generation": str(uuid.uuid4()),
                "updated_at": _now_iso(),
            }
        )
        settings = store.AiSettings.from_dict(base)
        store.write_ai_settings(self.config_dir, settings)
        self.settings = settings
        self.secrets_blob = {**blob, "api_key": api_key_text}
        self.settings_error = None
        self.secrets_error = None
        self.secrets_state = "ok"
        return "saved"

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.root.title(self.TITLE)
        screen_width = max(640, int(self.root.winfo_screenwidth()))
        screen_height = max(480, int(self.root.winfo_screenheight()))
        width = min(1040, max(760, screen_width - 60))
        height = min(860, max(560, screen_height - 100))
        pos_x = max(0, (screen_width - width) // 2)
        pos_y = max(10, (screen_height - height) // 2 - 20)
        self.root.geometry(f"{width}x{height}+{pos_x}+{pos_y}")
        self.root.minsize(min(920, width), min(720, height))
        self.root.resizable(True, True)
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except Exception:  # noqa: BLE001
            pass
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        outer = ttk.Frame(self.root, padding=14)
        outer.grid(row=0, column=0, sticky="nsew")
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        title = ttk.Label(
            outer,
            text="RentMate · 智能识别设置",
            font=("Microsoft YaHei UI", 14, "bold"),
        )
        title.grid(row=0, column=0, sticky="w")
        subtitle = ttk.Label(
            outer,
            text="配置 DeepSeek 模型并绑定一个 RentMate 普通用户账号。未配置或关闭时，基础功能仍可正常使用。",
            wraplength=980,
        )
        subtitle.grid(row=1, column=0, sticky="w", pady=(2, 8))

        # Scrollable content area; the status line and action buttons stay fixed at
        # the bottom so they remain fully visible at every DPI/window size.
        scroll_host = ttk.Frame(outer)
        scroll_host.grid(row=2, column=0, sticky="nsew")
        scroll_host.columnconfigure(0, weight=1)
        scroll_host.rowconfigure(0, weight=1)
        self._canvas = tk.Canvas(
            scroll_host,
            highlightthickness=0,
            borderwidth=0,
            background="#f8f9fb",
        )
        self._canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self._canvas.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self._canvas.configure(yscrollcommand=scrollbar.set)
        content = ttk.Frame(self._canvas, padding=(0, 0, 6, 0))
        content.columnconfigure(0, weight=1)
        self._content_window = self._canvas.create_window(
            (0, 0), window=content, anchor="nw"
        )

        def _on_content_configure(_event: object) -> None:
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))

        def _on_canvas_configure(event: tk.Event) -> None:
            self._canvas.itemconfigure(self._content_window, width=max(1, event.width))

        def _on_mousewheel(event: tk.Event) -> None:
            delta = getattr(event, "delta", 0)
            if delta:
                self._canvas.yview_scroll(int(-1 * (delta / 120)), "units")

        content.bind("<Configure>", _on_content_configure)
        self._canvas.bind("<Configure>", _on_canvas_configure)
        self.root.bind_all("<MouseWheel>", _on_mousewheel)
        row = 0

        status_frame = ttk.LabelFrame(content, text="智能识别状态", padding=10)
        status_frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        status_frame.columnconfigure(1, weight=1)
        ttk.Label(status_frame, text="当前状态：").grid(row=0, column=0, sticky="w")
        ttk.Label(status_frame, textvariable=self.notice_var).grid(row=0, column=1, sticky="w")
        ttk.Label(status_frame, textvariable=self.key_status_var).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(3, 0)
        )
        ttk.Label(status_frame, textvariable=self.bound_status_var).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(3, 0)
        )
        row += 1

        config_frame = ttk.LabelFrame(content, text="模型配置", padding=10)
        config_frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        config_frame.columnconfigure(1, weight=1)
        ttk.Checkbutton(
            config_frame,
            text="启用智能识别（仅在密钥、账号绑定与逐任务授权齐备后才可能调用模型）",
            variable=self.enabled_var,
        ).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(config_frame, text="模型供应商：").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Label(config_frame, text="DeepSeek（固定，当前仅支持该供应商）").grid(
            row=1, column=1, columnspan=2, sticky="w", pady=(8, 0)
        )
        ttk.Label(config_frame, text="模型名称：").grid(row=2, column=0, sticky="w", pady=(6, 0))
        model_entry = ttk.Entry(config_frame, textvariable=self.model_var, width=32)
        model_entry.grid(row=2, column=1, sticky="ew", pady=(6, 0))
        ttk.Label(config_frame, text="例如 deepseek-flash").grid(
            row=2, column=2, sticky="w", padx=(8, 0), pady=(6, 0)
        )
        ttk.Label(config_frame, text="API Key：").grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.key_entry = ttk.Entry(config_frame, textvariable=self.key_var, show="*", width=48)
        self.key_entry.grid(row=3, column=1, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Label(
            config_frame,
            text="留空表示保持已保存密钥不变；保存后不会回显实际密钥。",
            wraplength=920,
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(3, 0))
        ttk.Label(
            config_frame,
            text="单任务限制：每个任务最多调用模型 1 次，超时 120 秒，输出上限 4096 tokens。",
            wraplength=920,
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))
        row += 1

        bind_frame = ttk.LabelFrame(content, text="RentMate 账号绑定", padding=10)
        bind_frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        bind_frame.columnconfigure(1, weight=1)
        ttk.Label(
            bind_frame,
            text="在 RentMate 网页右上角账号菜单打开「智能识别绑定」，登录要绑定的普通用户账号并生成绑定码，然后填写到下方。",
            wraplength=940,
        ).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(bind_frame, text="绑定码：").grid(row=1, column=0, sticky="w", pady=(8, 0))
        bind_entry = ttk.Entry(bind_frame, textvariable=self.bind_code_var, width=24)
        bind_entry.grid(row=1, column=1, sticky="w", pady=(8, 0))
        self.bind_button = ttk.Button(bind_frame, text="绑定账号", command=self._on_bind_clicked)
        self.bind_button.grid(row=1, column=2, sticky="e", padx=(8, 0), pady=(8, 0))
        ttk.Label(
            bind_frame,
            text="一份本机配置只授权给一个 RentMate 普通用户账号；切换或重新绑定需再次确认。管理员账号不能绑定或代用户执行识别。",
            wraplength=940,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(5, 0))
        row += 1

        notice_frame = ttk.LabelFrame(content, text="费用与隐私提示", padding=10)
        notice_frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        notice_text = (
            "1. 智能识别使用 DeepSeek 外部模型服务；只有你主动确认的任务才会发送数据并可能产生 API 费用。\n"
            "2. 发送内容限于完成任务所需的材料、合同、沟通、看房观察及房源已有信息，不发送账号密码、Cookie、数据库连接信息或 API Key。\n"
            "3. Agent 输出只是待确认候选或核对摘录，不会自动确认档案，也不会作出合同法律效力或签约安全判断。\n"
            "4. API Key 使用 Windows 当前用户 DPAPI 加密保存在本机个人目录；清除密钥或关闭智能识别后，未执行授权不会自动消费。"
        )
        ttk.Label(notice_frame, text=notice_text, wraplength=940, justify="left").grid(
            row=0, column=0, sticky="w"
        )
        row += 1

        ttk.Label(
            outer,
            textvariable=self.status_var,
            wraplength=980,
            foreground="#1f4f8f",
        ).grid(row=3, column=0, sticky="w", pady=(8, 4))

        buttons = ttk.Frame(outer)
        buttons.grid(row=4, column=0, sticky="ew", pady=(2, 0))
        for col in range(6):
            buttons.columnconfigure(col, weight=1)
        self.save_button = ttk.Button(buttons, text="保存配置", command=self._on_save_clicked)
        self.test_button = ttk.Button(buttons, text="测试连接", command=self._on_test_clicked)
        self.update_button = ttk.Button(buttons, text="更新密钥", command=self._on_update_key_clicked)
        self.clear_button = ttk.Button(buttons, text="清除密钥", command=self._on_clear_key_clicked)
        self.disable_button = ttk.Button(buttons, text="关闭智能识别", command=self._on_disable_clicked)
        self.close_button = ttk.Button(buttons, text="关闭窗口", command=self._on_close)
        self._buttons = [
            self.bind_button,
            self.save_button,
            self.test_button,
            self.update_button,
            self.clear_button,
            self.disable_button,
            self.close_button,
        ]
        for col, button in enumerate(
            [
                self.save_button,
                self.test_button,
                self.update_button,
                self.clear_button,
                self.disable_button,
                self.close_button,
            ]
        ):
            button.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 4, 0))
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.update_idletasks()
        _on_content_configure(None)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for button in self._buttons:
            if button is self.close_button:
                continue
            try:
                button.configure(state=state)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _on_save_clicked(self) -> None:
        if self._busy:
            return
        model = self.model_var.get().strip()
        if not model:
            self._error("请填写模型名称")
            return
        if self.settings is None and (
            self.settings_error is not None
            or store.settings_path(self.config_dir).is_file()
        ):
            self._error(
                "智能识别配置文件损坏，未覆盖原有配置、安装身份及绑定信息；请恢复备份或联系管理员"
            )
            return
        if self.settings is None and self.secrets_file.is_file():
            self._error(
                "检测到已有本地密钥或安装凭据但配置文件缺失，为避免覆盖安装身份与绑定信息，未保存；请恢复配置文件或联系管理员"
            )
            return
        key_text = self.key_var.get().strip()
        new_key = key_text or None
        keep_key = self.settings is not None and self.settings.key_configured
        if new_key is None and not keep_key:
            self._error("请输入 API Key")
            return
        confirm_reset = False
        reason = self._identity_reset_reason(new_key)
        if reason is not None:
            if not self._confirm_identity_reset(reason):
                self.status_var.set("已取消保存；原有配置、安装身份及绑定信息未修改。")
                return
            confirm_reset = True
        try:
            kind = self._save_secrets_and_settings(
                enabled=bool(self.enabled_var.get()),
                model=model,
                new_key=new_key,
                keep_key=keep_key,
                confirm_identity_reset=confirm_reset,
            )
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc) if isinstance(exc, RuntimeError) else _safe_feedback_error(exc))
            return
        self.key_var.set("")
        self._sync_after_change()
        self.status_var.set(self._save_success_message(kind))

    def _on_update_key_clicked(self) -> None:
        if self._busy:
            return
        if self.settings is None and (
            self.settings_error is not None
            or store.settings_path(self.config_dir).is_file()
        ):
            self._error(
                "智能识别配置文件损坏，未覆盖原有配置、安装身份及绑定信息；请恢复备份或联系管理员"
            )
            return
        if self.settings is None and self.secrets_file.is_file():
            self._error(
                "检测到已有本地密钥或安装凭据但配置文件缺失，为避免覆盖安装身份与绑定信息，未保存；请恢复配置文件或联系管理员"
            )
            return
        key_text = self.key_var.get().strip()
        if not key_text:
            self._error("请在 API Key 输入框填写新的密钥")
            return
        model = self.model_var.get().strip() or store.DEFAULT_MODEL
        confirm_reset = False
        reason = self._identity_reset_reason(key_text)
        if reason is not None:
            if not self._confirm_identity_reset(reason):
                self.status_var.set("已取消保存；原有配置、安装身份及绑定信息未修改。")
                return
            confirm_reset = True
        try:
            kind = self._save_secrets_and_settings(
                enabled=bool(self.enabled_var.get()),
                model=model,
                new_key=key_text,
                keep_key=False,
                confirm_identity_reset=confirm_reset,
            )
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc) if isinstance(exc, RuntimeError) else _safe_feedback_error(exc))
            return
        self.key_var.set("")
        self._sync_after_change()
        if kind in {"first_saved", "reset_corrupt_secrets", "reset_missing_bound"}:
            self.status_var.set(self._save_success_message(kind))
        elif self.settings is not None and not self.settings.bound_user_id:
            self.status_var.set(
                "API Key 已更新；旧的任务授权已失效。下一步：请绑定 RentMate 账号（绑定前不会执行智能识别）。"
            )
        else:
            self.status_var.set("API Key 已更新；旧的任务授权已失效，如需识别请重新授权。")

    def _on_clear_key_clicked(self) -> None:
        if self._busy:
            return
        if self.settings is None:
            if (
                self.settings_error is not None
                or store.settings_path(self.config_dir).is_file()
            ):
                self._error(
                    "智能识别配置文件损坏，未修改或清除原有配置、安装身份及绑定信息；请恢复备份或联系管理员"
                )
            elif self.secrets_file.is_file():
                self._error(
                    "检测到已有本地密钥或安装凭据但配置文件缺失，未清除或覆盖；请恢复配置文件后重试"
                )
            else:
                self.status_var.set("当前没有已保存的密钥。")
            return
        from tkinter import messagebox

        if not messagebox.askyesno(
            self.TITLE,
            "确定清除已保存的 API Key？清除后将关闭智能识别，未执行的任务授权会失效。",
            parent=self.root,
        ):
            return
        secret_state, blob, _secret_error = self._secret_state()
        if secret_state == "corrupt":
            self._error(
                "密钥数据损坏或无法读取，未清除密钥；请先输入新 API Key 并保存以恢复配置。"
            )
            return
        if blob is None:
            if not self.settings.key_configured:
                self.status_var.set("当前没有已保存的密钥。")
                return
            try:
                base = self.settings.to_dict()
                base.update(
                    {
                        "enabled": False,
                        "key_configured": False,
                        "secrets_digest": None,
                        "config_generation": str(uuid.uuid4()),
                        "updated_at": _now_iso(),
                    }
                )
                settings = store.AiSettings.from_dict(base)
                store.write_ai_settings(self.config_dir, settings)
                self.settings = settings
                self.secrets_blob = None
                self.secrets_state = "missing"
                self.secrets_error = None
            except Exception as exc:  # noqa: BLE001
                self._error(_safe_feedback_error(exc))
                return
        else:
            blob = {**blob, "api_key": None, "updated_at": _now_iso()}
            try:
                store.save_secrets(self.secrets_file, blob)
                digest = self._digest_secrets()
                base = self.settings.to_dict()
                base.update(
                    {
                        "enabled": False,
                        "key_configured": False,
                        "secrets_digest": digest,
                        "config_generation": str(uuid.uuid4()),
                        "updated_at": _now_iso(),
                    }
                )
                settings = store.AiSettings.from_dict(base)
                store.write_ai_settings(self.config_dir, settings)
                self.settings = settings
                self.secrets_blob = blob
                self.secrets_state = "ok"
                self.secrets_error = None
            except Exception as exc:  # noqa: BLE001
                self._error(_safe_feedback_error(exc))
                return
        self.enabled_var.set(False)
        self._sync_after_change()
        self.status_var.set("API Key 已清除，智能识别已关闭；基础功能可继续使用。")

    def _on_disable_clicked(self) -> None:
        if self._busy:
            return
        if self.settings is None:
            self.enabled_var.set(False)
            self.status_var.set("智能识别已处于关闭状态。")
            return
        try:
            base = self.settings.to_dict()
            base.update(
                {
                    "enabled": False,
                    "config_generation": str(uuid.uuid4()),
                    "updated_at": _now_iso(),
                }
            )
            settings = store.AiSettings.from_dict(base)
            store.write_ai_settings(self.config_dir, settings)
            self.settings = settings
        except Exception as exc:  # noqa: BLE001
            self._error(_safe_feedback_error(exc))
            return
        self.enabled_var.set(False)
        self._sync_after_change()
        self.status_var.set("智能识别已关闭；未执行的任务授权已失效，Worker 不会继续启动新的模型请求。")

    def _on_test_clicked(self) -> None:
        if self._busy:
            return
        from tkinter import messagebox

        key_text = self.key_var.get().strip()
        api_key = key_text
        if not api_key and self.settings is not None and self.settings.key_configured:
            try:
                api_key = store.read_api_key(self.secrets_file) or ""
            except Exception as exc:  # noqa: BLE001
                self._error(_safe_feedback_error(exc))
                return
        if not api_key:
            self._error("请先输入或保存 API Key")
            return
        model = self.model_var.get().strip()
        if not model:
            self._error("请填写模型名称")
            return
        mock_test = self.test_mock_base_url is not None
        base_url = (
            self.test_mock_base_url
            if mock_test
            else (
                self.settings.base_url
                if self.settings is not None and self.settings.base_url
                else store.DEFAULT_BASE_URL
            )
        )
        if not store.validate_base_url(base_url, allow_mock=mock_test):
            self._error("模型服务地址不受支持，请使用默认的 DeepSeek 服务地址")
            return
        if mock_test and not store.is_synthetic_test_key(api_key):
            self._error("测试模式仅允许合成测试密钥")
            return
        if not messagebox.askyesno(
            self.TITLE,
            "测试连接会向 DeepSeek 发送一次最小请求，可能产生少量 API 费用，"
            "不会发送您的材料或业务数据。是否继续？",
            parent=self.root,
        ):
            return
        self._set_busy(True)
        self.status_var.set("正在测试连接（不会发送个人材料）…")

        def work() -> None:
            try:
                ok, message = test_connection_request(
                    base_url=base_url,
                    model=model,
                    api_key=api_key,
                    allow_mock=mock_test,
                )
            except Exception:  # noqa: BLE001
                ok, message = False, "连接测试失败，请稍后重试"
            self._net_results.put(("test", "ok" if ok else "error", message))

        threading.Thread(target=work, name="rentmate-ai-test", daemon=True).start()

    def _on_bind_clicked(self) -> None:
        if self._busy:
            return
        error = validate_binding_code(self.bind_code_var.get())
        if error is not None:
            self._error(error)
            return
        if self.settings is None:
            if (
                self.settings_error is not None
                or store.settings_path(self.config_dir).is_file()
            ):
                self._error(
                    "智能识别配置文件损坏，未覆盖原有配置、安装身份及绑定信息；请恢复备份或联系管理员"
                )
                return
            if self.secrets_file.is_file():
                self._error(
                    "检测到已有本地密钥或安装凭据但配置文件缺失，为避免覆盖安装身份与绑定信息，未绑定；请恢复配置文件或联系管理员"
                )
                return
        if self.secrets_blob is None and self.settings is not None:
            if self.settings_error is not None or self.secrets_file.is_file():
                self._error("智能识别配置或密钥数据损坏，请先保存配置/更新密钥后再绑定账号")
                return
            if self.settings.bound_user_id:
                self._error("绑定账号的本机密钥文件缺失，请先更新密钥后重新绑定账号")
                return
            try:
                # Existing unbound config without a secrets file: keep installation_id
                # and non-secret settings, create the missing installation secret.
                blob = store.new_secrets_blob(api_key=None)
                store.save_secrets(self.secrets_file, blob)
                self.secrets_blob = blob
                self.secrets_state = "ok"
                self.secrets_error = None
            except Exception as exc:  # noqa: BLE001
                self._error(_safe_feedback_error(exc))
                return
        if self.settings is None or self.secrets_blob is None:
            if self.settings is not None or self.settings_error is not None:
                # Normal config with missing secrets was handled above; any other
                # path indicates an unreadable settings file.
                self._error("智能识别配置或密钥数据损坏，请先保存配置/更新密钥后再绑定账号")
                return
            model = self.model_var.get().strip() or store.DEFAULT_MODEL
            try:
                self._fresh_identity(
                    enabled=bool(self.enabled_var.get()),
                    model=model,
                    api_key=self.key_var.get().strip() or None,
                )
                self.settings = store.read_ai_settings(self.config_dir)
                self.secrets_blob = store.load_secrets(self.secrets_file)
            except Exception as exc:  # noqa: BLE001
                self._error(_safe_feedback_error(exc))
                return
            self.key_var.set("")
        if self.settings is None or self.secrets_blob is None:
            self._error("无法读取本地安装标识，请重新保存配置")
            return
        try:
            api_base = read_local_api_base(self.home)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        code = normalize_binding_code(self.bind_code_var.get())
        installation_id = self.settings.installation_id
        installation_secret = str(self.secrets_blob.get("installation_secret", ""))
        self._set_busy(True)
        self.status_var.set("正在绑定 RentMate 账号…")

        def work() -> None:
            try:
                status, body = post_bind(
                    api_base,
                    code=code,
                    installation_id=installation_id,
                    installation_secret=installation_secret,
                    confirm_rebind=False,
                )
                if (
                    status == 409
                    and body.get("code") == "STATE_ILLEGAL"
                    and isinstance(body.get("details"), dict)
                    and body["details"].get("issue") == "required"
                    and body["details"].get("field") == "confirm_rebind"
                ):
                    current = body["details"].get("current_bound_user") or {}
                    current_name = current.get("display_name") or current.get("email") or "其他账号"
                    self._net_results.put(
                        (
                            "bind_confirm",
                            "confirm",
                            {
                                "api_base": api_base,
                                "code": code,
                                "installation_id": installation_id,
                                "installation_secret": installation_secret,
                                "current_name": current_name,
                            },
                        )
                    )
                    return
                if status == 200 and isinstance(body.get("bound_user"), dict):
                    self._net_results.put(("bind", "ok", body))
                    return
                message = "绑定失败，请稍后重试"
                if status == 422:
                    message = "绑定码无效或已过期，请在网页重新生成绑定码"
                elif status == 409 and body.get("code") == "STATE_ILLEGAL":
                    message = "安装标识校验失败，请重新保存配置后重试"
                elif status in {401, 403}:
                    message = "请求校验失败，请确认本机 RentMate 服务正常运行"
                self._net_results.put(("bind", "error", message))
            except Exception as exc:  # noqa: BLE001
                self._net_results.put(("bind", "error", str(exc)))

        threading.Thread(target=work, name="rentmate-ai-bind", daemon=True).start()

    def _handle_bind_result(self, kind: str, payload: Any) -> None:
        if kind == "confirm":
            from tkinter import messagebox

            data = payload
            assert isinstance(data, dict)
            if not messagebox.askyesno(
                self.TITLE,
                f"当前本机配置已绑定账号「{data.get('current_name')}」。\n"
                "是否确认更换为本次绑定码对应的账号？更换后旧账号未执行的授权将失效。",
                parent=self.root,
            ):
                self._set_busy(False)
                self.status_var.set("已取消更换绑定账号。")
                return

            def work() -> None:
                try:
                    status, body = post_bind(
                        data["api_base"],
                        code=data["code"],
                        installation_id=data["installation_id"],
                        installation_secret=data["installation_secret"],
                        confirm_rebind=True,
                    )
                    if status == 200 and isinstance(body.get("bound_user"), dict):
                        self._net_results.put(("bind", "ok", body))
                    else:
                        self._net_results.put(("bind", "error", "更换绑定失败，请稍后重试"))
                except Exception as exc:  # noqa: BLE001
                    self._net_results.put(("bind", "error", str(exc)))

            threading.Thread(target=work, name="rentmate-ai-rebind", daemon=True).start()
            return
        if kind != "ok" or not isinstance(payload, dict):
            self._set_busy(False)
            self._error(str(payload) if isinstance(payload, str) else "绑定失败，请稍后重试")
            return
        bound = payload.get("bound_user")
        if not isinstance(bound, dict):
            self._set_busy(False)
            self._error("绑定响应格式异常，请稍后重试")
            return
        if self.settings is None:
            self._set_busy(False)
            self._error("本地配置不存在，请重新保存配置")
            return
        try:
            base = self.settings.to_dict()
            base.update(
                {
                    "bound_user_id": str(bound.get("id", "")),
                    "bound_email": str(bound.get("email", "")),
                    "bound_display_name": str(bound.get("display_name", "")),
                    "bound_at": str(payload.get("bound_at", _now_iso())),
                    "config_generation": str(uuid.uuid4()),
                    "updated_at": _now_iso(),
                }
            )
            settings = store.AiSettings.from_dict(base)
            store.write_ai_settings(self.config_dir, settings)
            self.settings = settings
        except Exception as exc:  # noqa: BLE001
            self._set_busy(False)
            self._error("保存绑定结果失败，请重试")
            return
        self.bind_code_var.set("")
        self._set_busy(False)
        self._refresh_key_status()
        self._refresh_bound_status()
        if self.settings.key_configured:
            self.status_var.set(
                "账号绑定成功。旧的任务授权已失效，可在业务页面逐任务确认执行。"
            )
        else:
            self.status_var.set(
                "账号绑定成功；下一步：请填写 API Key 并点击「保存配置」完成密钥设置（未保存密钥前不会执行智能识别）。"
            )

    def _sync_after_change(self) -> None:
        self._refresh_key_status()
        self._refresh_bound_status()
        if self.settings is not None:
            self.enabled_var.set(bool(self.settings.enabled))
            self.model_var.set(self.settings.model)
            self.notice_var.set("已启用" if self.settings.enabled else "已关闭")
        else:
            self.notice_var.set("未配置")

    def _poll_network(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, status, payload = self._net_results.get_nowait()
                if kind == "test":
                    self._set_busy(False)
                    self.status_var.set(str(payload))
                    if status == "error":
                        self._error(str(payload), status_keep=True)
                elif kind == "bind":
                    self._handle_bind_result(status, payload)
                elif kind == "bind_confirm":
                    self._handle_bind_result("confirm", payload)
        except queue.Empty:
            pass
        if not self._closed:
            self._poll_id = self.root.after(100, self._poll_network)

    def _error(self, message: str, *, status_keep: bool = False) -> None:
        if not status_keep:
            self.status_var.set(message)
        try:
            from tkinter import messagebox

            messagebox.showwarning(self.TITLE, message, parent=self.root)
        except Exception:  # noqa: BLE001
            pass

    def _on_close(self) -> None:
        self._closed = True
        if self._poll_id is not None:
            try:
                self.root.after_cancel(self._poll_id)
            except Exception:  # noqa: BLE001
                pass
            self._poll_id = None
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass


def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    _ = argv
    # The GUI uses only explicit personal paths and never reads repo/.env.
    try:
        import tkinter as tk
    except Exception as exc:  # noqa: BLE001
        print(
            "[RentMate] 当前 Python 3.12 缺少 Tkinter/Tcl，无法打开 ConfigureAI 智能识别设置窗口 "
            f"({type(exc).__name__})。基础 RentMate 功能仍可正常使用；"
            "如需配置智能识别，请重新安装 Python 3.12 x64 并勾选 tcl/tk and IDLE 后重试。",
            file=sys.stderr,
        )
        return 2
    _enable_dpi_awareness()
    home = resolve_home()
    try:
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001
        print(
            f"[RentMate] 无法打开智能识别设置窗口（{type(exc).__name__}）。"
            "请确认当前 Windows 会话有可用桌面环境；基础 RentMate 功能不受影响。",
            file=sys.stderr,
        )
        return 2
    app = ConfigureAIApp(root, home)
    _ = app
    try:
        root.mainloop()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
