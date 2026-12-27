"""Local AI settings and Windows DPAPI credential storage (standard library only).

This module is imported by:
- the FastAPI process only for non-secret settings/status (it never reads or
  decrypts the secrets file);
- the managed Worker to load the enabled config and decrypt its API key;
- the standalone Tkinter configuration tool (via a direct file import so it
  can use the system Python 3.12 without third-party packages).

Security rules:
- ``ai-settings.json`` contains configuration metadata only; it never contains
  the API key or the installation secret.
- ``ai-secrets.dpapi`` is a Windows DPAPI (current-user scope) encrypted JSON
  blob containing the API key and installation identity secret.
- Decryption or integrity failures raise ``AiStoreError`` and callers must
  fail closed (never fall back to plaintext or execution).
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DEFAULT_PROVIDER = "deepseek"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_BASE_URL = "https://api.deepseek.com"
OFFICIAL_DEEPSEEK_HOST = "api.deepseek.com"
MOCK_TEST_HOST = "127.0.0.1"
SYNTHETIC_TEST_KEY_PREFIX = "sk-synthetic-"
DEFAULT_MAX_CALLS_PER_JOB = 1
BINDING_CODE_TTL_SECONDS = 300
MAX_SETTINGS_BYTES = 64 * 1024
MAX_SECRETS_BYTES = 64 * 1024
_DPAPI_ENTROPY = b"RentMate.AI.Secrets.v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_SETTINGS_VERSION = 1
_SECRETS_VERSION = 1


class AiStoreError(RuntimeError):
    """Safe storage error code. Never contains key material or raw paths."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _is_uuid(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _parse_clean_base_url(value: str) -> Any | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 512:
        return None
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.query or parsed.fragment:
        return None
    if not parsed.hostname:
        return None
    return parsed


def validate_official_base_url(value: str) -> bool:
    """Formal runtime accepts only the supported DeepSeek HTTPS endpoint."""

    parsed = _parse_clean_base_url(value)
    if parsed is None:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.hostname != OFFICIAL_DEEPSEEK_HOST:
        return False
    if parsed.port is not None:
        return False
    if parsed.netloc != OFFICIAL_DEEPSEEK_HOST:
        return False
    if parsed.path not in {"", "/"}:
        return False
    return True


def validate_mock_base_url(value: str) -> bool:
    """Explicit test-only local mock endpoint: loopback HTTP with an explicit port."""

    parsed = _parse_clean_base_url(value)
    if parsed is None:
        return False
    if parsed.scheme != "http" or parsed.hostname != MOCK_TEST_HOST:
        return False
    if parsed.port is None or not 1 <= parsed.port <= 65535:
        return False
    if parsed.netloc != f"{MOCK_TEST_HOST}:{parsed.port}":
        return False
    if parsed.path not in {"", "/"}:
        return False
    return True


def validate_base_url(value: str, *, allow_mock: bool = False) -> bool:
    """Central URL policy shared by ConfigureAI and the managed Worker.

    Normal/formal calls accept only ``https://api.deepseek.com``. Local mock
    endpoints are accepted only when the caller explicitly opts into test mode
    and only on ``http://127.0.0.1:<port>``.
    """

    if validate_official_base_url(value):
        return True
    if allow_mock and validate_mock_base_url(value):
        return True
    return False


def normalize_base_url(value: str) -> str:
    """Canonical stored base URL (official only unless explicitly validated)."""

    text = value.strip()
    if validate_official_base_url(text):
        return DEFAULT_BASE_URL
    return text.rstrip("/")


def is_synthetic_test_key(api_key: object) -> bool:
    """True only for explicit synthetic test keys; never a real DeepSeek key."""

    return (
        isinstance(api_key, str)
        and api_key.startswith(SYNTHETIC_TEST_KEY_PREFIX)
        and len(api_key) > len(SYNTHETIC_TEST_KEY_PREFIX)
        and len(api_key) <= 1024
        and all(ch.isprintable() and not ch.isspace() for ch in api_key)
    )


@dataclass(frozen=True)
class AiSettings:
    """Non-secret local AI configuration metadata."""

    version: int
    installation_id: str
    enabled: bool
    provider: str
    model: str
    base_url: str
    max_calls_per_job: int
    key_configured: bool
    secrets_digest: str | None
    bound_user_id: str | None
    bound_email: str | None
    bound_display_name: str | None
    bound_at: str | None
    config_generation: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: object) -> "AiSettings":
        if not isinstance(raw, dict):
            raise AiStoreError("ai_settings_corrupt")
        try:
            version = raw["version"]
            installation_id = raw["installation_id"]
            enabled = raw["enabled"]
            provider = raw["provider"]
            model = raw["model"]
            base_url = raw["base_url"]
            max_calls = raw["max_calls_per_job"]
            key_configured = raw["key_configured"]
            secrets_digest = raw.get("secrets_digest")
            bound_user_id = raw.get("bound_user_id")
            bound_email = raw.get("bound_email")
            bound_display_name = raw.get("bound_display_name")
            bound_at = raw.get("bound_at")
            config_generation = raw["config_generation"]
            updated_at = raw["updated_at"]
        except KeyError as exc:
            raise AiStoreError("ai_settings_corrupt") from exc
        if (
            isinstance(version, bool)
            or version != _SETTINGS_VERSION
            or not _is_uuid(installation_id)
            or not isinstance(enabled, bool)
            or not isinstance(provider, str)
            or not provider.strip()
            or not isinstance(model, str)
            or not model.strip()
            or not isinstance(base_url, str)
            or not validate_base_url(base_url)
            or isinstance(max_calls, bool)
            or not isinstance(max_calls, int)
            or not 1 <= max_calls <= 20
            or not isinstance(key_configured, bool)
            or not _is_uuid(config_generation)
            or not isinstance(updated_at, str)
            or updated_at == ""
        ):
            raise AiStoreError("ai_settings_corrupt")
        if secrets_digest is not None and (
            not isinstance(secrets_digest, str)
            or len(secrets_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in secrets_digest)
        ):
            raise AiStoreError("ai_settings_corrupt")
        if bound_user_id is not None and not _is_uuid(bound_user_id):
            raise AiStoreError("ai_settings_corrupt")
        for optional in (bound_email, bound_display_name, bound_at):
            if optional is not None and not isinstance(optional, str):
                raise AiStoreError("ai_settings_corrupt")
        return cls(
            version=int(version),
            installation_id=str(installation_id),
            enabled=enabled,
            provider=provider.strip(),
            model=model.strip(),
            base_url=base_url.strip(),
            max_calls_per_job=max_calls,
            key_configured=key_configured,
            secrets_digest=secrets_digest,
            bound_user_id=bound_user_id,
            bound_email=bound_email,
            bound_display_name=bound_display_name,
            bound_at=bound_at,
            config_generation=str(config_generation),
            updated_at=updated_at,
        )


def new_ai_settings(
    *,
    installation_id: str | None = None,
    enabled: bool = False,
    provider: str = DEFAULT_PROVIDER,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
    max_calls_per_job: int = DEFAULT_MAX_CALLS_PER_JOB,
    key_configured: bool = False,
    secrets_digest: str | None = None,
    bound_user_id: str | None = None,
    bound_email: str | None = None,
    bound_display_name: str | None = None,
    bound_at: str | None = None,
    config_generation: str | None = None,
) -> AiSettings:
    return AiSettings(
        version=_SETTINGS_VERSION,
        installation_id=installation_id or str(uuid.uuid4()),
        enabled=enabled,
        provider=provider,
        model=model,
        base_url=base_url,
        max_calls_per_job=max_calls_per_job,
        key_configured=key_configured,
        secrets_digest=secrets_digest,
        bound_user_id=bound_user_id,
        bound_email=bound_email,
        bound_display_name=bound_display_name,
        bound_at=bound_at,
        config_generation=config_generation or str(uuid.uuid4()),
        updated_at=_now_iso(),
    )


def config_dir_from_home(home: Path) -> Path:
    return Path(home).resolve() / "config"


def secrets_dir_from_home(home: Path) -> Path:
    return Path(home).resolve() / "secrets"


def settings_path(config_dir: Path) -> Path:
    return Path(config_dir) / "ai-settings.json"


def secrets_path(config_dir: Path, explicit_secrets_dir: Path | str | None = None) -> Path:
    if explicit_secrets_dir is not None and str(explicit_secrets_dir).strip() != "":
        return Path(explicit_secrets_dir).expanduser().resolve() / "ai-secrets.dpapi"
    return Path(config_dir).expanduser().resolve().parent / "secrets" / "ai-secrets.dpapi"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise AiStoreError("write_failed") from exc


def read_ai_settings(config_dir: Path) -> AiSettings | None:
    path = settings_path(config_dir)
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AiStoreError("ai_settings_unreadable") from exc
    if len(raw) > MAX_SETTINGS_BYTES:
        raise AiStoreError("ai_settings_corrupt")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AiStoreError("ai_settings_corrupt") from exc
    return AiSettings.from_dict(parsed)


def write_ai_settings(config_dir: Path, settings: AiSettings) -> Path:
    if not validate_base_url(settings.base_url):
        raise AiStoreError("ai_settings_corrupt")
    payload = json.dumps(settings.to_dict(), ensure_ascii=False, indent=2) + "\n"
    path = settings_path(config_dir)
    _atomic_write(path, payload.encode("utf-8"))
    return path


def _blob_bytes(data: bytes) -> Any:
    buffer = ctypes.create_string_buffer(data, len(data))
    return buffer


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DataBlob, Any]:
    if not data:
        raise AiStoreError("dpapi_empty_input")
    buffer = _blob_bytes(data)
    blob = _DataBlob(
        len(data),
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)),
    )
    return blob, buffer


def dpapi_available() -> bool:
    if os.name != "nt":
        return False
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        return hasattr(crypt32, "CryptProtectData") and hasattr(crypt32, "CryptUnprotectData")
    except OSError:
        return False


def _dpapi_protect(data: bytes) -> bytes:
    if os.name != "nt":
        raise AiStoreError("dpapi_unavailable")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_blob, in_buffer = _make_blob(data)
    entropy_blob, entropy_buffer = _make_blob(_DPAPI_ENTROPY)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "RentMate AI secret",
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    _ = (in_buffer, entropy_buffer)
    if not ok:
        raise AiStoreError("dpapi_protect_failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def _dpapi_unprotect(blob: bytes) -> bytes:
    if os.name != "nt":
        raise AiStoreError("dpapi_unavailable")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_blob, in_buffer = _make_blob(blob)
    entropy_blob, entropy_buffer = _make_blob(_DPAPI_ENTROPY)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    _ = (in_buffer, entropy_buffer)
    if not ok:
        raise AiStoreError("secrets_unreadable")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def new_secrets_blob(
    *,
    api_key: str | None = None,
    installation_secret: str | None = None,
) -> dict[str, Any]:
    return {
        "version": _SECRETS_VERSION,
        "api_key": api_key,
        "installation_secret": installation_secret or secrets.token_hex(32),
        "updated_at": _now_iso(),
    }


def _validate_secrets_blob(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AiStoreError("secrets_corrupt")
    if raw.get("version") != _SECRETS_VERSION:
        raise AiStoreError("secrets_corrupt")
    api_key = raw.get("api_key")
    if api_key is not None and (not isinstance(api_key, str) or len(api_key) > 1024):
        raise AiStoreError("secrets_corrupt")
    installation_secret = raw.get("installation_secret")
    if (
        not isinstance(installation_secret, str)
        or len(installation_secret) < 32
        or len(installation_secret) > 256
    ):
        raise AiStoreError("secrets_corrupt")
    updated_at = raw.get("updated_at")
    if not isinstance(updated_at, str):
        raise AiStoreError("secrets_corrupt")
    return {
        "version": _SECRETS_VERSION,
        "api_key": api_key,
        "installation_secret": installation_secret,
        "updated_at": updated_at,
    }


def load_secrets(secrets_file: Path) -> dict[str, Any]:
    if not secrets_file.is_file():
        raise AiStoreError("secrets_missing")
    try:
        raw = secrets_file.read_bytes()
    except OSError as exc:
        raise AiStoreError("secrets_unreadable") from exc
    if not raw or len(raw) > MAX_SECRETS_BYTES:
        raise AiStoreError("secrets_corrupt")
    plaintext = _dpapi_unprotect(raw)
    try:
        parsed = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AiStoreError("secrets_corrupt") from exc
    return _validate_secrets_blob(parsed)


def save_secrets(secrets_file: Path, blob: dict[str, Any]) -> None:
    validated = _validate_secrets_blob(blob)
    data = json.dumps(validated, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encrypted = _dpapi_protect(data)
    _atomic_write(secrets_file, encrypted)


def read_api_key(secrets_file: Path) -> str | None:
    if not secrets_file.is_file():
        return None
    blob = load_secrets(secrets_file)
    key = blob.get("api_key")
    if not isinstance(key, str) or not key.strip():
        return None
    return key.strip()
