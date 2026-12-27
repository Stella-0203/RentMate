"""RentMate personal Windows runtime orchestrator (P2).

Single implementation behind Install.bat / Start.bat / Stop.bat / Check.bat.
Uses only the Python standard library so it can run with the user's Python 3.12
before the personal virtual environment exists. All persistent user data lives
under %LOCALAPPDATA%\\RentMate (overridable with RENTMATE_HOME for isolated
verification) and never inside the program/package directory.
"""

from __future__ import annotations

import errno
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
APP_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = APP_ROOT / "backend"
FRONTEND_DIST = APP_ROOT / "frontend" / "dist"
COMPOSE_FILE = APP_ROOT / "ops" / "personal" / "docker-compose.yml"
RUNTIME_LOCK = BACKEND_DIR / "requirements-runtime.lock.txt"

DEFAULT_PROFILE = "personal"
DEFAULT_DB_PORT = 55432
DEFAULT_APP_PORT = 8000
APP_PORT_SCAN = 25
START_PORT_ATTEMPTS = 3
EXPECTED_ALEMBIC_HEAD = "0018_ai_task_authorization"
EXPECTED_PUBLIC_TABLE_COUNT = 31  # 30 business tables + alembic_version
FORBIDDEN_DB_NAMES = frozenset({"rentmate", "rentmate_test", "rentmate_demo"})
DB_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,50}$")
PROFILE_RE = re.compile(r"^personal$|^[a-z0-9][a-z0-9_-]{0,20}$")
INSTALL_STATE_SCHEMA = 2
APP_STATE_SCHEMA = 2
WORKER_STATE_SCHEMA = 1
EXPECTED_VOLUME_DESTINATION = "/var/lib/postgresql/data"
LIFECYCLE_LOCK_TIMEOUT = 180.0
GRACEFUL_STOP_TIMEOUT = 10.0
FORCE_STOP_TIMEOUT = 8.0
WORKER_GRACEFUL_STOP_TIMEOUT = 15.0
WORKER_FORCE_STOP_TIMEOUT = 8.0
WORKER_HEARTBEAT_STALE_SECONDS = 15.0
HEALTH_LIVEZ_ATTEMPTS = 4
HEALTH_LIVEZ_INTERVAL = 1.0
HEALTH_HEALTHZ_ATTEMPTS = 2

# Values that must never leak from the user's shell into production/alembic
# subprocesses (the explicit personal config file is authoritative).
CONFIG_ENV_KEYS = frozenset(
    {
        "APP_ENV",
        "DATABASE_URL",
        "DATABASE_URL_MIGRATOR",
        "DATABASE_URL_APP",
        "STORAGE_DIR",
        "FRONTEND_DIST_DIR",
        "MAX_UPLOAD_MB",
        "ALLOW_REGISTER",
        "COOKIE_SECURE",
        "SESSION_ABSOLUTE_TTL_SECONDS",
        "SESSION_IDLE_TTL_SECONDS",
        "SESSION_TOUCH_INTERVAL_SECONDS",
        "PARSE_MAX_CONCURRENCY",
        "PARSE_QUEUE_TIMEOUT_SECONDS",
        "ALLOWED_ORIGINS",
        "LLM_ENABLED",
        "LLM_PROVIDER",
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_MODEL",
        "LLM_MAX_CALLS_PER_JOB",
        "AI_CONFIG_DIR",
        "AI_SECRETS_DIR",
        "PGPASSWORD",
        "PGUSER",
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGSSLMODE",
        "PGPASSFILE",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "COMPOSE_PROJECT_NAME",
        "COMPOSE_FILE",
        "COMPOSE_PROFILES",
        "COMPOSE_ENV_FILES",
    }
)

_SECRETS: set[str] = set()
_HOME_FOR_LOG: Path | None = None


class UserError(Exception):
    """Expected, user-actionable error (printed without traceback)."""


class CommandError(UserError):
    def __init__(self, message: str, *, tail: str = "") -> None:
        super().__init__(message)
        self.tail = tail


@dataclass(frozen=True)
class Identity:
    profile: str
    compose_project: str
    db_container: str
    db_volume: str
    db_name: str
    db_port: int
    owner_label: str
    app_preferred_port: int


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact_text(text: str) -> str:
    value = text
    for secret in sorted(_SECRETS, key=len, reverse=True):
        if secret:
            value = value.replace(secret, "***")
    value = re.sub(
        r"(postgresql(?:\+[a-z0-9]+)?://[^:/@\s]+:)([^@\s]+)(@)",
        r"\1***\3",
        value,
    )
    value = re.sub(r"(PASSWORD=)([^\s]+)", r"\1***", value, flags=re.IGNORECASE)
    return value


def log(message: str, *, file: bool = True) -> None:
    line = redact_text(message)
    print(f"[RentMate] {line}", flush=True)
    if file and _HOME_FOR_LOG is not None:
        try:
            logs = _HOME_FOR_LOG / "logs"
            if logs.is_dir():
                with (logs / "orchestrator.log").open("a", encoding="utf-8") as fh:
                    fh.write(f"{_utc_now()} {line}\n")
        except OSError:
            pass


def register_secret(value: str | None) -> None:
    if value:
        _SECRETS.add(value)
        decoded = urllib.parse.unquote(value)
        if decoded:
            _SECRETS.add(decoded)


def resolve_home() -> Path:
    override = os.environ.get("RENTMATE_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return (base / "RentMate").resolve()


def sanitize_inherited_environment() -> None:
    """Drop config variables from this process so nothing can accidentally reuse them."""

    for key in list(os.environ):
        upper = key.upper()
        if upper in CONFIG_ENV_KEYS:
            os.environ.pop(key, None)
        elif upper.startswith("RENTMATE_") and upper not in {
            "RENTMATE_HOME",
            "RENTMATE_PROFILE",
            "RENTMATE_DB_PORT",
            "RENTMATE_APP_PORT",
            "RENTMATE_NO_BROWSER",
            "RENTMATE_DEBUG",
        }:
            os.environ.pop(key, None)


def clean_child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in CONFIG_ENV_KEYS:
            continue
        if upper.startswith("RENTMATE_"):
            continue
        env[key] = value
    if extra:
        env.update(extra)
    return env


def child_env_with_temp(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Child environment with personal TEMP/TMP and no bytecode writes to program dir."""

    temp_dir = str((home / "temp").resolve())
    merged: dict[str, str] = {
        "TEMP": temp_dir,
        "TMP": temp_dir,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if extra:
        merged.update(extra)
    return clean_child_env(merged)


class LifecycleLock:
    """Cross-process lifecycle operation lock scoped to one personal home."""

    def __init__(self, home: Path, *, timeout: float = LIFECYCLE_LOCK_TIMEOUT) -> None:
        self.home = home
        self.timeout = timeout
        self.name = "Local\\RentMatePersonal-" + hashlib.sha256(
            str(home.resolve()).encode("utf-8")
        ).hexdigest()[:24]
        self._handle: Any = None
        self._lockfile: Any = None

    def __enter__(self) -> "LifecycleLock":
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel32.CreateMutexW(None, False, self.name)
            if not handle:
                raise UserError(
                    f"cannot create lifecycle mutex (Windows error {ctypes.get_last_error()})"
                )
            result = kernel32.WaitForSingleObject(handle, int(self.timeout * 1000))
            if result not in (0x00000000, 0x00000080):  # WAIT_OBJECT_0 / WAIT_ABANDONED
                kernel32.CloseHandle(handle)
                raise UserError(
                    "another RentMate lifecycle operation (Install/Start/Stop) is already in "
                    f"progress for this home; waited {int(self.timeout)}s. Retry after it finishes."
                )
            self._handle = handle
            return self

        # Non-Windows fallback (tests/CI on POSIX): advisory file lock.
        import fcntl

        self.home.mkdir(parents=True, exist_ok=True)
        lock_path = self.home / ".lifecycle.lock"
        self._lockfile = lock_path.open("a+", encoding="utf-8")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(self._lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    self._lockfile.close()
                    self._lockfile = None
                    raise UserError(
                        "another RentMate lifecycle operation (Install/Start/Stop) is already "
                        "in progress for this home; retry after it finishes."
                    )
                time.sleep(0.2)

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if os.name == "nt":
            if self._handle:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.ReleaseMutex(self._handle)
                kernel32.CloseHandle(self._handle)
                self._handle = None
        elif self._lockfile is not None:
            try:
                import fcntl

                fcntl.flock(self._lockfile.fileno(), fcntl.LOCK_UN)
            finally:
                self._lockfile.close()
                self._lockfile = None


def env_quote(value: str) -> str:
    if value == "":
        return ""
    if re.search(r'[\s#"\']', value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise UserError(f"config line {number} is missing '='")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise UserError(f"config line {number} has an empty key")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            quote = value[0]
            value = value[1:-1]
            if quote == '"':
                value = value.replace('\\"', '"').replace("\\\\", "\\")
        values[key] = value
    return values


def parse_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise UserError(f"required config file is missing: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UserError(f"cannot read config file {path}: {exc}") from exc
    return parse_env_text(text)


def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def render_env(values: dict[str, str], order: list[str] | None = None) -> str:
    keys = order or list(values.keys())
    lines: list[str] = []
    seen: set[str] = set()
    for key in keys:
        if key in values:
            lines.append(f"{key}={env_quote(values[key])}")
            seen.add(key)
    for key in values:
        if key not in seen:
            lines.append(f"{key}={env_quote(values[key])}")
    return "\n".join(lines) + "\n"


def parse_db_url(url: str, *, expected_user: str) -> dict[str, Any]:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise UserError(f"DATABASE_URL is not a valid URL for {expected_user}") from exc
    if parts.scheme != "postgresql+psycopg":
        raise UserError(f"DATABASE_URL for {expected_user} must use postgresql+psycopg")
    if not parts.hostname or parts.port is None or not parts.path or parts.path == "/":
        raise UserError(f"DATABASE_URL for {expected_user} is missing host/port/database")
    username = urllib.parse.unquote(parts.username or "")
    password = urllib.parse.unquote(parts.password or "")
    database = urllib.parse.unquote(parts.path.lstrip("/"))
    if username != expected_user:
        raise UserError(f"DATABASE_URL user must be {expected_user}, got {username!r}")
    if not password:
        raise UserError(f"DATABASE_URL for {expected_user} is missing its password")
    register_secret(password)
    register_secret(parts.password)
    return {
        "username": username,
        "password": password,
        "host": parts.hostname,
        "port": parts.port,
        "database": database,
    }


def validate_python_runtime(version_info: tuple[int, int] | None = None, bits: int | None = None) -> None:
    version_info = version_info or (sys.version_info.major, sys.version_info.minor)
    bits = bits if bits is not None else struct.calcsize("P") * 8
    if version_info != (3, 12):
        raise UserError(
            f"Python 3.12 is required (found {version_info[0]}.{version_info[1]}). "
            "Install Python 3.12 x64 and rerun the script."
        )
    if bits != 64:
        raise UserError(f"64-bit Python 3.12 is required (found {bits}-bit).")


def validate_profile(profile: str) -> str:
    if not PROFILE_RE.fullmatch(profile):
        raise UserError(
            "RENTMATE_PROFILE must be 'personal' or a short lowercase token "
            "matching [a-z0-9][a-z0-9_-]{0,20}."
        )
    return profile


def validate_db_port(port: int) -> int:
    if not 1 <= port <= 65535:
        raise UserError(f"database port must be between 1 and 65535 (got {port})")
    if port == 5432:
        raise UserError(
            "database port 5432 is reserved for the existing development PostgreSQL; "
            "choose an isolated personal port (default 55432)."
        )
    return port


def build_default_identity() -> Identity:
    requested_profile = os.environ.get("RENTMATE_PROFILE", DEFAULT_PROFILE).strip().lower()
    profile = validate_profile(requested_profile or DEFAULT_PROFILE)
    if profile == "personal":
        project = "rentmate-personal"
        container = "rentmate-personal-db"
        volume = "rentmate-personal-pgdata"
        db_name = "rentmate_personal"
        raw_port = os.environ.get("RENTMATE_DB_PORT", "").strip()
        db_port = DEFAULT_DB_PORT if raw_port == "" else int(raw_port)
    else:
        project = f"rentmate-personal-{profile}"
        container = f"{project}-db"
        volume = f"{project}-pgdata"
        db_name = f"rentmate_personal_{profile.replace('-', '_')}"
        raw_port = os.environ.get("RENTMATE_DB_PORT", "").strip()
        if raw_port == "":
            raise UserError(
                "A non-default RENTMATE_PROFILE requires an explicit RENTMATE_DB_PORT "
                "so it cannot collide with the default personal database port."
            )
        db_port = int(raw_port)
    validate_db_port(db_port)
    if not DB_NAME_RE.fullmatch(db_name) or db_name in FORBIDDEN_DB_NAMES:
        raise UserError(f"refusing unsafe personal database name: {db_name!r}")
    raw_app_port = os.environ.get("RENTMATE_APP_PORT", "").strip()
    app_preferred_port = DEFAULT_APP_PORT if raw_app_port == "" else int(raw_app_port)
    if not 1 <= app_preferred_port <= 65535:
        raise UserError(f"app port must be between 1 and 65535 (got {app_preferred_port})")
    return Identity(
        profile=profile,
        compose_project=project,
        db_container=container,
        db_volume=volume,
        db_name=db_name,
        db_port=db_port,
        owner_label=project,
        app_preferred_port=app_preferred_port,
    )


def install_state_path(home: Path) -> Path:
    return home / "config" / "install.json"


def personal_env_path(home: Path) -> Path:
    return home / "config" / "personal.env"


def compose_env_path(home: Path) -> Path:
    return home / "config" / "compose.env"


def runtime_dir(home: Path) -> Path:
    return home / "runtime"


def app_state_path(home: Path) -> Path:
    return runtime_dir(home) / "app-state.json"


def effective_env_path(home: Path) -> Path:
    return runtime_dir(home) / "effective.env"


def worker_state_path(home: Path) -> Path:
    return runtime_dir(home) / "worker-state.json"


def worker_heartbeat_path(home: Path) -> Path:
    return runtime_dir(home) / "worker-heartbeat.json"


def worker_env_path(home: Path) -> Path:
    return runtime_dir(home) / "worker.env"


def load_install_state(home: Path) -> dict[str, Any] | None:
    path = install_state_path(home)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UserError(f"install metadata is corrupted: {path} ({type(exc).__name__})") from exc
    required = {
        "profile",
        "compose_project",
        "db_container",
        "db_volume",
        "db_name",
        "db_port",
        "owner_label",
        "app_preferred_port",
    }
    if not isinstance(data, dict) or not required.issubset(data):
        raise UserError(f"install metadata is incomplete: {path}")
    return data


def identity_from_state(state: dict[str, Any]) -> Identity:
    return Identity(
        profile=str(state["profile"]),
        compose_project=str(state["compose_project"]),
        db_container=str(state["db_container"]),
        db_volume=str(state["db_volume"]),
        db_name=str(state["db_name"]),
        db_port=int(state["db_port"]),
        owner_label=str(state["owner_label"]),
        app_preferred_port=int(state["app_preferred_port"]),
    )


def check_identity_environment_overrides(identity: Identity) -> None:
    explicit_profile = os.environ.get("RENTMATE_PROFILE", "").strip().lower()
    if explicit_profile and explicit_profile != identity.profile:
        raise UserError(
            f"existing installation uses profile {identity.profile!r}; "
            f"refusing to operate with RENTMATE_PROFILE={explicit_profile!r}."
        )
    raw_port = os.environ.get("RENTMATE_DB_PORT", "").strip()
    if raw_port and int(raw_port) != identity.db_port:
        raise UserError(
            f"existing installation uses database port {identity.db_port}; "
            f"refusing to switch to RENTMATE_DB_PORT={raw_port}."
        )
    raw_app = os.environ.get("RENTMATE_APP_PORT", "").strip()
    if raw_app and int(raw_app) != identity.app_preferred_port:
        raise UserError(
            f"existing installation prefers app port {identity.app_preferred_port}; "
            f"refusing to switch to RENTMATE_APP_PORT={raw_app}."
        )


def state_payload(
    identity: Identity,
    *,
    docker_info: dict[str, str] | None = None,
    status: str = "installing",
    completed_at: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema": INSTALL_STATE_SCHEMA,
        "status": status,
        "completed_at": completed_at,
        "profile": identity.profile,
        "compose_project": identity.compose_project,
        "db_container": identity.db_container,
        "db_volume": identity.db_volume,
        "db_name": identity.db_name,
        "db_port": identity.db_port,
        "owner_label": identity.owner_label,
        "app_preferred_port": identity.app_preferred_port,
        "app_root": str(APP_ROOT),
        "frontend_dist": str(FRONTEND_DIST),
        "created_at": _utc_now(),
    }
    if docker_info:
        payload["docker_context"] = docker_info["docker_context"]
        payload["docker_engine_id"] = docker_info["docker_engine_id"]
    return payload


def install_status(state: dict[str, Any]) -> str:
    """Return installing / installed for schema 2, or legacy for old P2 metadata."""

    status = state.get("status")
    if status in {"installing", "installed"}:
        return str(status)
    if state.get("schema", 1) == 1 and status is None:
        return "legacy"
    raise UserError(f"unknown or corrupted install status in metadata: {status!r}")


def record_install_completed(
    home: Path,
    identity: Identity,
    docker_info: dict[str, str] | None,
) -> None:
    existing = load_install_state(home) or {}
    updated = dict(existing)
    updated.update(
        {
            "schema": INSTALL_STATE_SCHEMA,
            "status": "installed",
            "profile": identity.profile,
            "compose_project": identity.compose_project,
            "db_container": identity.db_container,
            "db_volume": identity.db_volume,
            "db_name": identity.db_name,
            "db_port": identity.db_port,
            "owner_label": identity.owner_label,
            "app_preferred_port": identity.app_preferred_port,
            "app_root": str(APP_ROOT),
            "frontend_dist": str(FRONTEND_DIST),
        }
    )
    now = _utc_now()
    if not updated.get("completed_at"):
        updated["completed_at"] = now
    updated.setdefault("created_at", now)
    if docker_info:
        updated["docker_context"] = docker_info["docker_context"]
        updated["docker_engine_id"] = docker_info["docker_engine_id"]
    write_text_atomic(
        install_state_path(home),
        json.dumps(updated, indent=2, ensure_ascii=False) + "\n",
    )


def ensure_home_dirs(home: Path) -> None:
    for name in ("config", "secrets", "uploads", "logs", "backups", "runtime", "temp"):
        (home / name).mkdir(parents=True, exist_ok=True)


def render_personal_env(
    identity: Identity,
    home: Path,
    app_password: str,
    migrator_password: str,
) -> dict[str, str]:
    app_pw = urllib.parse.quote(app_password, safe="")
    mig_pw = urllib.parse.quote(migrator_password, safe="")
    return {
        "APP_ENV": "production",
        "DATABASE_URL": (
            f"postgresql+psycopg://rentmate_app:{app_pw}@127.0.0.1:{identity.db_port}/{identity.db_name}"
        ),
        "DATABASE_URL_MIGRATOR": (
            f"postgresql+psycopg://rentmate_migrator:{mig_pw}@127.0.0.1:{identity.db_port}/{identity.db_name}"
        ),
        "STORAGE_DIR": (home / "uploads").resolve().as_posix(),
        "FRONTEND_DIST_DIR": FRONTEND_DIST.resolve().as_posix(),
        "ALLOWED_ORIGINS": (
            f"http://127.0.0.1:{identity.app_preferred_port},"
            f"http://localhost:{identity.app_preferred_port}"
        ),
        "ALLOW_REGISTER": "true",
        "COOKIE_SECURE": "false",
        "LLM_ENABLED": "false",
        "MAX_UPLOAD_MB": "20",
    }


def render_compose_env(identity: Identity, admin_password: str) -> dict[str, str]:
    return {
        "RENTMATE_PROFILE": identity.profile,
        "RENTMATE_COMPOSE_PROJECT": identity.compose_project,
        "RENTMATE_DB_CONTAINER": identity.db_container,
        "RENTMATE_DB_VOLUME": identity.db_volume,
        "RENTMATE_DB_PORT": str(identity.db_port),
        "RENTMATE_OWNER_LABEL": identity.owner_label,
        "RENTMATE_DB_ADMIN_PASSWORD": admin_password,
    }


def validate_static_assets(dist_dir: Path) -> list[str]:
    problems: list[str] = []
    if not dist_dir.is_dir():
        return [f"frontend dist directory does not exist: {dist_dir}"]
    index = dist_dir / "index.html"
    if not index.is_file():
        problems.append(f"missing index.html in {dist_dir}")
    assets = dist_dir / "assets"
    if not assets.is_dir():
        problems.append(f"missing assets/ directory in {dist_dir}")
    elif not any(child.is_file() for child in assets.iterdir()):
        problems.append(f"assets/ directory is empty in {dist_dir}")
    if index.is_file():
        try:
            html = index.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            problems.append(f"cannot read index.html: {exc}")
            html = ""
        for match in sorted(set(re.findall(r'(?:src|href)="/(assets/[^"?#]+)"', html))):
            if not (dist_dir / match).is_file():
                problems.append(f"index.html references missing asset: /{match}")
    return problems


def validate_config(env: dict[str, str], identity: Identity, home: Path) -> None:
    required = (
        "APP_ENV",
        "DATABASE_URL",
        "DATABASE_URL_MIGRATOR",
        "STORAGE_DIR",
        "FRONTEND_DIST_DIR",
        "ALLOWED_ORIGINS",
        "ALLOW_REGISTER",
        "COOKIE_SECURE",
        "LLM_ENABLED",
    )
    missing = [key for key in required if not env.get(key)]
    if missing:
        raise UserError(f"personal config is missing keys: {', '.join(missing)}")
    if env["APP_ENV"].strip().lower() != "production":
        raise UserError("personal config APP_ENV must be production")
    for key, expected in (("ALLOW_REGISTER", "true"), ("COOKIE_SECURE", "false"), ("LLM_ENABLED", "false")):
        if env[key].strip().lower() != expected:
            raise UserError(f"personal config {key} must be {expected} for the P2 personal runtime")
    app = parse_db_url(env["DATABASE_URL"], expected_user="rentmate_app")
    migrator = parse_db_url(env["DATABASE_URL_MIGRATOR"], expected_user="rentmate_migrator")
    for label, parsed in (("DATABASE_URL", app), ("DATABASE_URL_MIGRATOR", migrator)):
        if parsed["host"] != "127.0.0.1" or parsed["port"] != identity.db_port:
            raise UserError(
                f"{label} must target 127.0.0.1:{identity.db_port} (personal instance), "
                f"got {parsed['host']}:{parsed['port']}"
            )
        if parsed["database"] in FORBIDDEN_DB_NAMES:
            raise UserError(f"{label} points at forbidden database {parsed['database']!r}")
        if parsed["database"] != identity.db_name:
            raise UserError(
                f"{label} database must be {identity.db_name!r}, got {parsed['database']!r}"
            )
    storage = Path(env["STORAGE_DIR"]).expanduser().resolve()
    expected_storage = (home / "uploads").resolve()
    if storage != expected_storage:
        raise UserError(
            f"STORAGE_DIR must stay inside the personal runtime ({expected_storage}), got {storage}"
        )
    dist = Path(env["FRONTEND_DIST_DIR"]).expanduser()
    if not dist.is_absolute():
        raise UserError("FRONTEND_DIST_DIR must be an absolute path in the personal config")
    problems = validate_static_assets(dist)
    if problems:
        raise UserError("frontend static assets are invalid: " + "; ".join(problems))
    origins = [part.strip() for part in env["ALLOWED_ORIGINS"].split(",") if part.strip()]
    if not origins or any(not re.fullmatch(r"https?://[A-Za-z0-9.\[\]:-]+", origin) for origin in origins):
        raise UserError("ALLOWED_ORIGINS must contain at least one valid http(s) origin")
    # Reject template placeholders that were never substituted.
    for key in ("DATABASE_URL", "DATABASE_URL_MIGRATOR", "STORAGE_DIR", "FRONTEND_DIST_DIR"):
        if "<" in env[key] or ">" in env[key] or "%LOCALAPPDATA%" in env[key]:
            raise UserError(f"personal config {key} still contains a template placeholder")


def validate_compose_config(env: dict[str, str], identity: Identity) -> None:
    required = (
        "RENTMATE_PROFILE",
        "RENTMATE_COMPOSE_PROJECT",
        "RENTMATE_DB_CONTAINER",
        "RENTMATE_DB_VOLUME",
        "RENTMATE_DB_PORT",
        "RENTMATE_OWNER_LABEL",
        "RENTMATE_DB_ADMIN_PASSWORD",
    )
    missing = [key for key in required if not env.get(key)]
    if missing:
        raise UserError(f"compose config is missing keys: {', '.join(missing)}")
    if (
        env["RENTMATE_PROFILE"] != identity.profile
        or env["RENTMATE_COMPOSE_PROJECT"] != identity.compose_project
        or env["RENTMATE_DB_CONTAINER"] != identity.db_container
        or env["RENTMATE_DB_VOLUME"] != identity.db_volume
        or env["RENTMATE_DB_PORT"] != str(identity.db_port)
        or env["RENTMATE_OWNER_LABEL"] != identity.owner_label
    ):
        raise UserError("compose.env identity does not match install.json; refusing to continue")
    register_secret(env["RENTMATE_DB_ADMIN_PASSWORD"])


def load_and_validate_configs(home: Path, identity: Identity) -> tuple[dict[str, str], dict[str, str]]:
    personal = parse_env_file(personal_env_path(home))
    compose = parse_env_file(compose_env_path(home))
    validate_config(personal, identity, home)
    validate_compose_config(compose, identity)
    return personal, compose


API_EFFECTIVE_ENV_KEYS = (
    "APP_ENV",
    "DATABASE_URL",
    "STORAGE_DIR",
    "FRONTEND_DIST_DIR",
    "ALLOWED_ORIGINS",
    "ALLOW_REGISTER",
    "COOKIE_SECURE",
    "LLM_ENABLED",
    "MAX_UPLOAD_MB",
    "AI_CONFIG_DIR",
)

WORKER_ENV_KEYS = (
    "APP_ENV",
    "DATABASE_URL",
    "STORAGE_DIR",
    "AI_CONFIG_DIR",
    "AI_SECRETS_DIR",
    "LLM_MAX_CALLS_PER_JOB",
)


def build_effective_env_values(
    personal: dict[str, str],
    port: int,
    home: Path | None = None,
) -> dict[str, str]:
    """Explicit whitelist for the daily FastAPI runtime (application role only).

    Adds only the non-secret AI_CONFIG_DIR path; never the model key, worker
    DPAPI secret path, or migration credentials.
    """

    home_path = (
        Path(home).resolve()
        if home is not None
        else Path(personal["STORAGE_DIR"]).expanduser().resolve().parent
    )
    values = {
        "APP_ENV": "production",
        "DATABASE_URL": personal["DATABASE_URL"],
        "STORAGE_DIR": personal["STORAGE_DIR"],
        "FRONTEND_DIST_DIR": personal["FRONTEND_DIST_DIR"],
        "ALLOWED_ORIGINS": f"http://127.0.0.1:{port},http://localhost:{port}",
        "ALLOW_REGISTER": personal.get("ALLOW_REGISTER", "true"),
        "COOKIE_SECURE": personal.get("COOKIE_SECURE", "false"),
        "LLM_ENABLED": "false",
        "AI_CONFIG_DIR": (home_path / "config").resolve().as_posix(),
    }
    if personal.get("MAX_UPLOAD_MB"):
        values["MAX_UPLOAD_MB"] = personal["MAX_UPLOAD_MB"]
    return values


def write_effective_env(home: Path, personal: dict[str, str], port: int) -> Path:
    values = build_effective_env_values(personal, port, home)
    path = effective_env_path(home)
    write_text_atomic(path, render_env(values, list(API_EFFECTIVE_ENV_KEYS)))
    return path


def build_worker_env_values(home: Path, personal: dict[str, str]) -> dict[str, str]:
    """Explicit minimal Worker configuration; no API key or migrator URL."""

    return {
        "APP_ENV": "production",
        "DATABASE_URL": personal["DATABASE_URL"],
        "STORAGE_DIR": personal["STORAGE_DIR"],
        "AI_CONFIG_DIR": (home / "config").resolve().as_posix(),
        "AI_SECRETS_DIR": (home / "secrets").resolve().as_posix(),
        "LLM_MAX_CALLS_PER_JOB": "1",
    }


def write_worker_env(home: Path, personal: dict[str, str]) -> Path:
    runtime_dir(home).mkdir(parents=True, exist_ok=True)
    values = build_worker_env_values(home, personal)
    path = worker_env_path(home)
    write_text_atomic(path, render_env(values, list(WORKER_ENV_KEYS)))
    return path


PORT_STATE_FREE = "free"
PORT_STATE_IN_USE = "in_use"
PORT_STATE_RESTRICTED = "restricted"
PORT_STATE_UNKNOWN = "unknown"
PORT_CONNECT_TIMEOUT = 0.25
PORT_PROBE_LABELS = {
    PORT_STATE_FREE: "free",
    PORT_STATE_IN_USE: "in use",
    PORT_STATE_RESTRICTED: "unavailable (permission denied or reserved port)",
    PORT_STATE_UNKNOWN: "unknown (probe inconclusive; treated as not free)",
}


@dataclass(frozen=True)
class PortProbe:
    port: int
    state: str
    detail: str

    @property
    def available(self) -> bool:
        return self.state == PORT_STATE_FREE


def _socket_error_code(exc: OSError) -> int | None:
    return getattr(exc, "winerror", None) or exc.errno


def _connect_probe(family: int, host: str, port: int) -> tuple[str, str]:
    """Diagnostic TCP connect probe (listening vs refused vs restricted vs inconclusive).

    The probe binds an ephemeral source port that differs from the destination
    port. On Windows loopback, connecting to a free port inside the dynamic
    port range can self-connect (source port == destination port), which would
    otherwise make a free port look like it has a listener.
    """

    for _attempt in range(5):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError as exc:
            return "unavailable", f"{host} socket unavailable ({exc})"
        try:
            try:
                sock.bind((host, 0))
                source_port = sock.getsockname()[1]
                if source_port == port:
                    continue
            except OSError:
                pass
            sock.settimeout(PORT_CONNECT_TIMEOUT)
            try:
                rc = sock.connect_ex((host, port))
            except OSError as exc:
                rc = _socket_error_code(exc)
            if rc == 0:
                try:
                    local = sock.getsockname()
                    peer = sock.getpeername()
                except OSError:
                    local = peer = None
                if local is not None and peer is not None and local[1] == port and peer[1] == port:
                    return "inconclusive", f"{host}:{port} loopback self-connect ignored"
                return "listening", f"{host} accepted a TCP connection"
            if rc in (10061, errno.ECONNREFUSED):
                return "refused", f"{host} refused connection ({rc})"
            if rc in (10013, errno.EACCES):
                return "restricted", f"{host} connection probe denied ({rc})"
            return "inconclusive", f"{host} connection probe inconclusive ({rc})"
        finally:
            sock.close()
    return "inconclusive", f"{host}:{port} could not allocate a non-self source port"


def _exclusive_bind_probe(host: str, family: int, port: int) -> tuple[str, str]:
    """Verify exclusive binding of host:port (the address the API will listen on).

    SO_REUSEADDR is never set here: shared-address semantics could make a busy
    port look free. On Windows SO_EXCLUSIVEADDRUSE is requested so that a port
    bound by another socket cannot be adopted.
    """

    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
    except OSError as exc:
        return "unknown", f"{host} socket unavailable ({exc})"
    try:
        if os.name == "nt":
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                try:
                    sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
                except OSError:
                    pass
        sock.bind((host, port))
        sock.listen(1)
        return "bindable", f"{host}:{port} exclusive bind succeeded"
    except OSError as exc:
        code = _socket_error_code(exc)
        if code in (10048, errno.EADDRINUSE):
            return "in_use", f"{host}:{port} is already bound ({code})"
        if code in (10013, errno.EACCES):
            return "restricted", f"{host}:{port} bind denied or port reserved ({code})"
        if code in (10049, errno.EADDRNOTAVAIL):
            return "unknown", f"{host}:{port} address unavailable ({code})"
        return "unknown", f"{host}:{port} bind probe inconclusive ({code}: {exc})"
    finally:
        sock.close()


def probe_port(port: int) -> PortProbe:
    """Classify a local TCP port for the personal runtime.

    Listener diagnostics use connect probes on both IPv4 and IPv6 loopback.
    Port availability, however, is only granted by a successful exclusive
    bind+listen on 127.0.0.1 (the exact address the production API binds).
    Permission errors, bind failures and inconclusive probes are reported as
    not free; they are never interpreted as an available port.
    """

    if not 1 <= port <= 65535:
        return PortProbe(port, PORT_STATE_UNKNOWN, f"invalid port {port}")
    v4_state, v4_detail = _connect_probe(socket.AF_INET, "127.0.0.1", port)
    if v4_state == "listening":
        return PortProbe(port, PORT_STATE_IN_USE, v4_detail)
    v6_state, v6_detail = _connect_probe(socket.AF_INET6, "::1", port)
    if v6_state == "listening":
        return PortProbe(port, PORT_STATE_IN_USE, v6_detail)
    bind_state, bind_detail = _exclusive_bind_probe("127.0.0.1", socket.AF_INET, port)
    if bind_state == "bindable":
        detail = bind_detail
        if v4_state == "restricted":
            detail += f"; connect probe denied ({v4_detail}) but exclusive bind verified availability"
        return PortProbe(port, PORT_STATE_FREE, detail)
    if bind_state == "in_use":
        return PortProbe(port, PORT_STATE_IN_USE, bind_detail)
    if bind_state == "restricted":
        return PortProbe(port, PORT_STATE_RESTRICTED, bind_detail)
    return PortProbe(port, PORT_STATE_UNKNOWN, bind_detail)


def port_in_use(port: int) -> bool:
    """Fail-closed availability predicate for allocation and conflict checks.

    True when the port is bound/listening, restricted, or cannot be verified as
    free. Only a verified available port returns False.
    """

    return not probe_port(port).available


def choose_app_port(preferred: int, db_port: int, scan: int = APP_PORT_SCAN) -> int:
    last_probe: PortProbe | None = None
    for candidate in range(preferred, min(65536, preferred + scan)):
        if candidate == db_port:
            continue
        probe = probe_port(candidate)
        if probe.available:
            return candidate
        last_probe = probe
    detail = f" (last probe: {last_probe.detail})" if last_probe else ""
    raise UserError(
        f"no free application port found in range {preferred}-{preferred + scan - 1}{detail}; "
        "set RENTMATE_APP_PORT to another preferred port or free a port."
    )


def check_docker() -> None:
    docker = shutil.which("docker")
    if not docker:
        raise UserError(
            "Docker CLI was not found. Install Docker Desktop, start it, and ensure 'docker' is on PATH."
        )
    for args in (["--version"], ["compose", "version"]):
        try:
            result = subprocess.run(
                [docker, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=clean_child_env(),
                timeout=20,
            )
        except OSError as exc:
            raise UserError(f"Docker CLI could not be executed: {exc}") from exc
        if result.returncode != 0:
            raise UserError(
                "Docker Compose is not available. Install/repair Docker Desktop and retry. "
                f"({redact_text((result.stderr or result.stdout).strip())})"
            )
    try:
        info = subprocess.run(
            [docker, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_child_env(),
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise UserError("Docker Engine did not respond. Start Docker Desktop and retry.") from exc
    if info.returncode != 0 or not info.stdout.strip():
        raise UserError(
            "Docker Engine is not available. Start Docker Desktop, wait until it reports running, "
            "and rerun the script."
        )


def docker_identity() -> dict[str, str]:
    """Return the active Docker context and Engine ID (never contains credentials)."""

    docker = shutil.which("docker")
    if not docker:
        raise UserError("Docker CLI was not found.")
    try:
        context_res = subprocess.run(
            [docker, "context", "show"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_child_env(),
            timeout=20,
        )
        info_res = subprocess.run(
            [docker, "info", "--format", "{{.ID}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_child_env(),
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UserError("Docker Engine is not available; cannot determine Docker context/identity.") from exc
    context = (context_res.stdout or "").strip()
    engine_id = (info_res.stdout or "").strip()
    if context_res.returncode != 0 or not context:
        raise UserError("cannot determine the active Docker context; refusing lifecycle operation.")
    if info_res.returncode != 0 or not engine_id:
        raise UserError(
            "Docker Engine is not available or the active Docker context cannot connect; "
            "refusing to interpret resources as missing."
        )
    return {"docker_context": context, "docker_engine_id": engine_id}


def check_recorded_docker_identity(
    state: dict[str, Any],
    current: dict[str, str] | None = None,
) -> dict[str, str]:
    current = current or docker_identity()
    recorded_engine = str(state.get("docker_engine_id") or "")
    recorded_context = str(state.get("docker_context") or "")
    if recorded_engine and current["docker_engine_id"] != recorded_engine:
        raise UserError(
            "Docker Engine identity changed since installation "
            f"(recorded {recorded_engine[:12]}..., current {current['docker_engine_id'][:12]}...). "
            "Refusing to interpret personal resources as missing or deleted. Switch back to the "
            "original Docker Engine/context or restore from backup."
        )
    if recorded_context and current["docker_context"] != recorded_context:
        raise UserError(
            f"Docker context changed since installation (recorded {recorded_context!r}, "
            f"current {current['docker_context']!r}). Refusing to operate on the wrong Docker Engine."
        )
    return current


def run_command(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout: float | None = None,
    context: str = "",
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            env=env if env is not None else clean_child_env(),
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise CommandError(f"{context or args[0]} executable not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"{context or args[0]} timed out after {timeout}s") from exc
    if result.returncode != 0:
        combined = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
        tail = "\n".join(combined.splitlines()[-12:])
        raise CommandError(
            f"{context or 'command'} failed (exit {result.returncode})",
            tail=redact_text(tail),
        )
    return result


def compose_args(identity: Identity, compose_env: Path, *tail: str) -> list[str]:
    docker = shutil.which("docker")
    if not docker:
        raise UserError("Docker CLI was not found.")
    return [
        docker,
        "compose",
        "-p",
        identity.compose_project,
        "--env-file",
        str(compose_env),
        "-f",
        str(COMPOSE_FILE),
        *tail,
    ]


def _is_no_such_docker_object(stderr: str) -> bool:
    return bool(re.search(r"no such (?:container|volume|object)", stderr or "", re.IGNORECASE))


def _docker_inspect_output(args: list[str], *, kind: str, name: str) -> str | None:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_child_env(),
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UserError(
            f"cannot inspect Docker {kind} {name!r}: Docker CLI failed ({type(exc).__name__})"
        ) from exc
    if result.returncode == 0:
        return result.stdout.strip()
    stderr = (result.stderr or result.stdout or "").strip()
    if _is_no_such_docker_object(stderr):
        return None
    raise UserError(
        f"cannot inspect Docker {kind} {name!r}; Docker Engine/context may be unavailable or "
        f"changed: {redact_text(stderr[:200])}"
    )


def inspect_container(name: str) -> dict[str, Any] | None:
    docker = shutil.which("docker")
    if not docker:
        raise UserError("Docker CLI was not found.")
    fmt = (
        '{{.State.Status}}|{{index .Config.Labels "rentmate.managed"}}|'
        '{{index .Config.Labels "rentmate.owner"}}|'
        '{{index .Config.Labels "rentmate.profile"}}|'
        '{{index .Config.Labels "com.docker.compose.project"}}|'
        '{{range .Mounts}}{{.Type}}~{{.Name}}~{{.Destination}};{{end}}'
    )
    raw = _docker_inspect_output(
        [docker, "inspect", "--type", "container", "--format", fmt, name],
        kind="container",
        name=name,
    )
    if raw is None:
        return None
    if not raw:
        return None
    parts = raw.split("|", 5)
    if len(parts) < 6:
        raise UserError(f"unexpected Docker container inspect output for {name!r}")
    mounts: list[dict[str, str]] = []
    for entry in parts[5].split(";"):
        entry = entry.strip()
        if not entry:
            continue
        bits = entry.split("~")
        if len(bits) < 3:
            raise UserError(f"unexpected Docker mount metadata for container {name!r}")
        mounts.append({"type": bits[0], "name": bits[1], "destination": bits[2]})
    return {
        "status": parts[0],
        "managed": parts[1],
        "owner": parts[2],
        "profile": parts[3],
        "project": parts[4],
        "mounts": mounts,
    }


def inspect_volume(name: str) -> dict[str, Any] | None:
    docker = shutil.which("docker")
    if not docker:
        raise UserError("Docker CLI was not found.")
    fmt = (
        '{{index .Labels "rentmate.managed"}}|'
        '{{index .Labels "rentmate.owner"}}|'
        '{{index .Labels "rentmate.profile"}}'
    )
    raw = _docker_inspect_output(
        [docker, "volume", "inspect", "--format", fmt, name],
        kind="volume",
        name=name,
    )
    if raw is None:
        return None
    if not raw:
        return None
    parts = raw.split("|")
    if len(parts) < 3:
        raise UserError(f"unexpected Docker volume inspect output for {name!r}")
    return {"managed": parts[0], "owner": parts[1], "profile": parts[2]}


def labels_match(meta: dict[str, Any], identity: Identity, kind: str) -> bool:
    return (
        meta.get("managed") == "true"
        and meta.get("owner") == identity.owner_label
        and meta.get("profile") == identity.profile
        and (kind != "container" or meta.get("project") == identity.compose_project)
    )


def has_expected_volume_mount(container: dict[str, Any], identity: Identity) -> bool:
    mounts = container.get("mounts")
    if not isinstance(mounts, list) or len(mounts) != 1:
        return False
    mount = mounts[0]
    return (
        mount.get("type") == "volume"
        and mount.get("name") == identity.db_volume
        and mount.get("destination") == EXPECTED_VOLUME_DESTINATION
    )


def verify_existing_resources(identity: Identity) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    container = inspect_container(identity.db_container)
    if container is not None and not labels_match(container, identity, "container"):
        raise UserError(
            f"existing container {identity.db_container!r} has no matching RentMate ownership labels; "
            "refusing to modify or remove it. Inspect/rename that resource manually."
        )
    volume = inspect_volume(identity.db_volume)
    if volume is not None and not labels_match(volume, identity, "volume"):
        raise UserError(
            f"existing volume {identity.db_volume!r} has no matching RentMate ownership labels; "
            "refusing to reuse or overwrite it. Inspect/rename that volume manually."
        )
    if container is not None and not has_expected_volume_mount(container, identity):
        raise UserError(
            f"container {identity.db_container!r} does not mount volume {identity.db_volume!r} "
            f"exactly at {EXPECTED_VOLUME_DESTINATION}; refusing to use it."
        )
    return container, volume


def classify_install_resources(
    state: dict[str, Any],
    identity: Identity,
    container: dict[str, Any] | None,
    volume: dict[str, Any] | None,
) -> str:
    """Classify an existing installation for Install (no destructive actions)."""

    if container is not None:
        if not labels_match(container, identity, "container"):
            raise UserError(
                f"existing container {identity.db_container!r} has no matching RentMate ownership labels; "
                "refusing to modify or remove it."
            )
        if not has_expected_volume_mount(container, identity):
            raise UserError(
                f"container {identity.db_container!r} does not mount volume {identity.db_volume!r} "
                f"exactly at {EXPECTED_VOLUME_DESTINATION}; refusing to use it."
            )
    if volume is not None and not labels_match(volume, identity, "volume"):
        raise UserError(
            f"existing volume {identity.db_volume!r} has no matching RentMate ownership labels; "
            "refusing to reuse or overwrite it."
        )
    if container is not None and volume is None:
        raise UserError(
            f"container {identity.db_container!r} exists but managed data volume {identity.db_volume!r} "
            "is missing; refusing to continue."
        )
    status = install_status(state)
    if status == "installing":
        return "resume_install"
    if status in {"installed", "legacy"}:
        if volume is None:
            label = "completed installation" if status == "installed" else "legacy installation metadata"
            raise UserError(
                f"{label} references managed data volume {identity.db_volume!r}, but that volume is missing. "
                "Refusing to create a new empty database. Confirm the Docker context/engine and that the "
                "volume was not removed, or restore from backup."
            )
        return "recover_container" if container is None else "complete"
    raise UserError(f"unsupported installation status: {status!r}")


def wait_for_database(identity: Identity, timeout: float = 90.0) -> None:
    docker = shutil.which("docker")
    if not docker:
        raise UserError("Docker CLI was not found.")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        container = inspect_container(identity.db_container)
        if container is not None and container["status"] in {"exited", "dead"}:
            raise UserError(
                f"personal database container {identity.db_container!r} exited before becoming ready; "
                "run Check.bat and inspect logs."
            )
        result = subprocess.run(
            [docker, "exec", identity.db_container, "pg_isready", "-U", "postgres", "-d", "postgres"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_child_env(),
            timeout=10,
        )
        if result.returncode == 0:
            return
        time.sleep(1.0)
    raise UserError(f"personal database did not become ready within {int(timeout)}s")


def psql_sql(identity: Identity, database: str, sql: str, *, timeout: float = 60.0) -> str:
    docker = shutil.which("docker")
    if not docker:
        raise UserError("Docker CLI was not found.")
    args = [
        docker,
        "exec",
        "-i",
        identity.db_container,
        "psql",
        "-U",
        "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-X",
        "-q",
        "-t",
        "-A",
        "-F",
        "|",
    ]
    text = sql.rstrip()
    if text and not text.endswith(";"):
        text += ";"
    text += "\n"
    result = run_command(
        args,
        input_text=text,
        timeout=timeout,
        context=f"psql({database})",
    )
    return (result.stdout or "").strip()


def psql_scalar(identity: Identity, database: str, sql: str) -> str:
    output = psql_sql(identity, database, sql)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != 1:
        raise UserError(f"unexpected database probe result: {output[:200]!r}")
    return lines[0]


def psql_optional_scalar(identity: Identity, database: str, sql: str) -> str | None:
    """Return one value, or None when the query returns zero rows."""

    output = psql_sql(identity, database, sql)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        return None
    if len(lines) != 1:
        raise UserError(f"unexpected database probe result: {output[:200]!r}")
    return lines[0]


def sql_literal(value: str) -> str:
    if "'" in value or "\x00" in value:
        raise UserError("value contains characters that are not allowed in SQL literals")
    return "'" + value + "'"


def quote_identifier(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,50}", value):
        raise UserError(f"unsafe SQL identifier: {value!r}")
    return '"' + value + '"'


def initialize_roles_and_database(
    identity: Identity,
    personal_env: dict[str, str],
) -> None:
    app = parse_db_url(personal_env["DATABASE_URL"], expected_user="rentmate_app")
    migrator = parse_db_url(personal_env["DATABASE_URL_MIGRATOR"], expected_user="rentmate_migrator")
    db_literal = sql_literal(identity.db_name)
    db_ident = quote_identifier(identity.db_name)

    found_app = psql_optional_scalar(
        identity,
        "postgres",
        f"SELECT 1 FROM pg_roles WHERE rolname = 'rentmate_app'",
    )
    if found_app != "1":
        psql_sql(
            identity,
            "postgres",
            f"CREATE ROLE rentmate_app LOGIN PASSWORD {sql_literal(app['password'])};\n",
        )
    found_migrator = psql_optional_scalar(
        identity,
        "postgres",
        f"SELECT 1 FROM pg_roles WHERE rolname = 'rentmate_migrator'",
    )
    if found_migrator != "1":
        psql_sql(
            identity,
            "postgres",
            f"CREATE ROLE rentmate_migrator LOGIN PASSWORD {sql_literal(migrator['password'])};\n",
        )
    # Normalize role attributes without ever rotating existing passwords.
    psql_sql(
        identity,
        "postgres",
        "ALTER ROLE rentmate_app LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
        "NOREPLICATION NOBYPASSRLS;\n"
        "ALTER ROLE rentmate_migrator LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
        "NOREPLICATION NOBYPASSRLS;\n",
    )
    exists = psql_optional_scalar(
        identity,
        "postgres",
        f"SELECT 1 FROM pg_database WHERE datname = {db_literal}",
    )
    if exists != "1":
        psql_sql(
            identity,
            "postgres",
            f"CREATE DATABASE {db_ident} OWNER rentmate_migrator ENCODING 'UTF8' TEMPLATE template0;\n",
        )
    psql_sql(
        identity,
        "postgres",
        f"GRANT CONNECT ON DATABASE {db_ident} TO rentmate_app, rentmate_migrator;\n",
    )
    psql_sql(
        identity,
        identity.db_name,
        "GRANT USAGE ON SCHEMA public TO rentmate_app;\n"
        "GRANT USAGE, CREATE ON SCHEMA public TO rentmate_migrator;\n"
        "DO $$\n"
        "DECLARE r record;\n"
        "BEGIN\n"
        "  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r','p') ORDER BY c.relname LOOP\n"
        "    EXECUTE format('ALTER TABLE public.%I OWNER TO rentmate_migrator', r.relname);\n"
        "  END LOOP;\n"
        "  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'S' AND NOT EXISTS ("
        "SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.classid = 'pg_class'::regclass "
        "AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a','i')) ORDER BY c.relname LOOP\n"
        "    EXECUTE format('ALTER SEQUENCE public.%I OWNER TO rentmate_migrator', r.relname);\n"
        "  END LOOP;\n"
        "END $$;\n",
    )


def venv_python_path(home: Path) -> Path:
    return runtime_dir(home) / "venv" / "Scripts" / "python.exe"


def lock_pins() -> list[tuple[str, str]]:
    if not RUNTIME_LOCK.is_file():
        raise UserError(f"runtime dependency lock is missing: {RUNTIME_LOCK}")
    pins: list[tuple[str, str]] = []
    for raw in RUNTIME_LOCK.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "==" not in line:
            raise UserError(f"invalid pin in runtime lock: {line!r}")
        name, version = line.split("==", 1)
        pins.append((name.strip(), version.strip()))
    if not pins:
        raise UserError("runtime dependency lock is empty")
    return pins


def verify_venv_pins(venv_python: Path) -> bool:
    probe = (
        "import importlib.metadata as md, sys\n"
        "from pathlib import Path\n"
        "bad=[]\n"
        "for raw in Path(sys.argv[1]).read_text(encoding='utf-8').splitlines():\n"
        "    line=raw.strip()\n"
        "    if not line or line.startswith('#'): continue\n"
        "    name,ver=line.split('==',1)\n"
        "    try: got=md.version(name)\n"
        "    except md.PackageNotFoundError: bad.append(f'{name}:missing'); continue\n"
        "    if got != ver: bad.append(f'{name}:{got}!={ver}')\n"
        "print(';'.join(bad))\n"
        "sys.exit(0 if not bad else 1)\n"
    )
    result = subprocess.run(
        [str(venv_python), "-c", probe, str(RUNTIME_LOCK)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=clean_child_env(),
        timeout=60,
    )
    return result.returncode == 0


def ensure_venv_and_deps(home: Path) -> str:
    venv_dir = runtime_dir(home) / "venv"
    venv_python = venv_python_path(home)
    if venv_dir.exists() and not venv_python.is_file():
        log("Removing incomplete personal virtual environment and recreating it.")
        shutil.rmtree(venv_dir, ignore_errors=True)
    temp_env = child_env_with_temp(home)
    temp_cwd = str((home / "temp").resolve())
    if not venv_python.is_file():
        log(f"Creating personal virtual environment at {venv_dir}")
        # The venv is created with the current Python 3.12 interpreter.
        result = subprocess.run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            cwd=temp_cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=temp_env,
            timeout=300,
        )
        if result.returncode != 0 or not venv_python.is_file():
            raise CommandError(
                "failed to create the personal Python virtual environment",
                tail=redact_text(((result.stdout or "") + "\n" + (result.stderr or "")).strip()[-500:]),
            )
    lock_hash = hashlib.sha256(RUNTIME_LOCK.read_bytes()).hexdigest()
    marker = runtime_dir(home) / "venv.lock.json"
    marker_ok = False
    if marker.is_file():
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            marker_ok = data.get("lock_sha256") == lock_hash
        except (OSError, json.JSONDecodeError):
            marker_ok = False
    if marker_ok and verify_venv_pins(venv_python):
        log("Personal virtual environment already satisfies the pinned runtime lock.")
    else:
        log("Installing pinned runtime dependencies into the personal virtual environment...")
        result = subprocess.run(
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "--no-cache-dir",
                "--no-deps",
                "--index-url",
                "https://pypi.org/simple",
                "-r",
                str(RUNTIME_LOCK),
            ],
            cwd=temp_cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=temp_env,
            timeout=900,
        )
        if result.returncode != 0:
            tail = "\n".join(
                (((result.stdout or "") + "\n" + (result.stderr or "")).strip()).splitlines()[-12:]
            )
            raise CommandError(
                "failed to install pinned runtime dependencies",
                tail=redact_text(tail),
            )
        if not verify_venv_pins(venv_python):
            raise UserError("pinned runtime dependencies were not installed correctly")
        marker.write_text(
            json.dumps({"lock_sha256": lock_hash, "updated_at": _utc_now()}, indent=2) + "\n",
            encoding="utf-8",
        )
    check = subprocess.run(
        [str(venv_python), "-m", "pip", "check"],
        cwd=temp_cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=temp_env,
        timeout=120,
    )
    if check.returncode != 0:
        raise CommandError("pip check failed in the personal virtual environment", tail=redact_text((check.stdout or check.stderr).strip()))
    pip_version = subprocess.run(
        [str(venv_python), "-m", "pip", "--version"],
        cwd=temp_cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=temp_env,
        timeout=30,
    ).stdout.strip()
    return pip_version


def up_database(identity: Identity, compose_env: Path) -> None:
    compose_container, _ = verify_existing_resources(identity)
    if compose_container is None:
        if port_in_use(identity.db_port):
            raise UserError(
                f"port 127.0.0.1:{identity.db_port} is already in use by another process; "
                "stop that process or configure a different isolated port. No existing resource was killed."
            )
    log(f"Starting personal PostgreSQL container {identity.db_container} (127.0.0.1:{identity.db_port})...")
    result = run_command(
        compose_args(identity, compose_env, "up", "-d", "db"),
        timeout=300,
        context="docker compose up",
    )
    if result.stderr and "warning" in result.stderr.lower():
        log(redact_text(result.stderr.strip().splitlines()[-1]))
    wait_for_database(identity)
    container = inspect_container(identity.db_container)
    if (
        container is None
        or not labels_match(container, identity, "container")
        or not has_expected_volume_mount(container, identity)
    ):
        raise UserError(
            f"personal database container {identity.db_container!r} is missing required ownership labels "
            "or exact volume mount"
        )


def run_migrations(identity: Identity, home: Path) -> None:
    venv_python = venv_python_path(home)
    env = child_env_with_temp(
        home, {"RENTMATE_ALEMBIC_ENV_FILE": str(personal_env_path(home))}
    )
    log("Running Alembic migrations with the dedicated migration role...")
    try:
        run_command(
            [
                str(venv_python),
                "-m",
                "alembic",
                "-c",
                str(BACKEND_DIR / "alembic.ini"),
                "upgrade",
                "head",
            ],
            cwd=BACKEND_DIR,
            env=env,
            timeout=600,
            context="alembic upgrade head",
        )
    except CommandError as exc:
        raise UserError(
            "database migration failed; the database volume was preserved and no automatic reset was attempted. "
            f"{exc}\n{exc.tail}"
        ) from exc


def run_app_role_probe(identity: Identity, home: Path) -> None:
    venv_python = venv_python_path(home)
    probe = (
        "import sys\n"
        "from sqlalchemy import create_engine, text\n"
        "from app.core.settings import load_settings_from_file\n"
        "settings = load_settings_from_file(sys.argv[1])\n"
        "engine = create_engine(settings.database_url, connect_args={'connect_timeout': 3})\n"
        "try:\n"
        "    with engine.connect() as conn:\n"
        "        row = conn.execute(text('SELECT current_user, current_database()')).one()\n"
        "    if row[0] != 'rentmate_app' or row[1] != sys.argv[2]:\n"
        "        print(f'UNEXPECTED {row[0]} {row[1]}')\n"
        "        sys.exit(1)\n"
        "    print('APP_ROLE_OK')\n"
        "finally:\n"
        "    engine.dispose()\n"
    )
    result = run_command(
        [str(venv_python), "-c", probe, str(personal_env_path(home)), identity.db_name],
        cwd=BACKEND_DIR,
        env=child_env_with_temp(home),
        timeout=60,
        context="application database role probe",
    )
    if "APP_ROLE_OK" not in (result.stdout or ""):
        raise UserError("application database role probe did not confirm rentmate_app connectivity")


def verify_database_state(identity: Identity, home: Path) -> dict[str, Any]:
    head = psql_scalar(identity, identity.db_name, "SELECT version_num FROM alembic_version;")
    if head != EXPECTED_ALEMBIC_HEAD:
        raise UserError(
            f"database migration head is {head!r}, expected {EXPECTED_ALEMBIC_HEAD!r}"
        )
    table_count = int(
        psql_scalar(
            identity,
            identity.db_name,
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE';",
        )
    )
    if table_count != EXPECTED_PUBLIC_TABLE_COUNT:
        raise UserError(
            f"database has {table_count} public tables, expected {EXPECTED_PUBLIC_TABLE_COUNT}"
        )
    index_ok = psql_scalar(
        identity,
        identity.db_name,
        "SELECT (to_regclass('public.ux_agent_jobs_extract_target_active') IS NOT NULL)::text;",
    )
    if index_ok.strip().lower() not in {"t", "true"}:
        raise UserError("required active-extract partial unique index is missing")
    privileges = psql_sql(
        identity,
        identity.db_name,
        "SELECT "
        "has_table_privilege('rentmate_app','public.rental_plans','SELECT'),"
        "has_table_privilege('rentmate_app','public.rental_plans','INSERT'),"
        "has_table_privilege('rentmate_app','public.rental_plans','UPDATE'),"
        "has_table_privilege('rentmate_app','public.rental_plans','DELETE'),"
        "has_table_privilege('rentmate_app','public.alembic_version','SELECT'),"
        "has_schema_privilege('rentmate_app','public','CREATE');",
    )
    raw_parts = [part.strip().lower() for part in privileges.splitlines()[-1].split("|")]
    parts = [part in {"t", "true"} for part in raw_parts]
    if parts != [True, True, True, False, False, False]:
        raise UserError(f"unexpected rentmate_app privilege matrix: {raw_parts}")
    role_flags = psql_sql(
        identity,
        identity.db_name,
        "SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = 'rentmate_app';",
    )
    raw_flags = [part.strip().lower() for part in role_flags.splitlines()[-1].split("|")]
    flags = [part in {"t", "true"} for part in raw_flags]
    if flags != [False, False, False]:
        raise UserError(f"rentmate_app has unsafe role attributes: {raw_flags}")
    run_app_role_probe(identity, home)
    return {
        "head": head,
        "table_count": table_count,
        "index_ok": True,
        "privileges": parts,
        "role_flags": flags,
    }


def ensure_database_head(identity: Identity) -> str:
    head = psql_scalar(identity, identity.db_name, "SELECT version_num FROM alembic_version;")
    if head != EXPECTED_ALEMBIC_HEAD:
        raise UserError(
            f"database migration head is {head!r}, expected {EXPECTED_ALEMBIC_HEAD!r}. "
            "Run Install.bat to apply migrations."
        )
    return head


def get_process_info(pid: int) -> dict[str, Any] | None:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return None
        return {"pid": pid, "exe": "", "create_time": 0}
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
    if not handle:
        return None
    try:
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel_time = wintypes.FILETIME()
        user_time = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            return None
        create_time = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return {
            "pid": int(pid),
            "create_time": create_time,
            "exe": str(Path(buffer.value).resolve()) if buffer.value else "",
        }
    finally:
        kernel32.CloseHandle(handle)


def expected_app_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def read_app_state_strict(home: Path) -> dict[str, Any] | None:
    """Read runtime/app-state.json; raise on corruption instead of treating it as absent."""

    path = app_state_path(home)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UserError(
            f"runtime state file is corrupted: {path} ({type(exc).__name__}); refusing to "
            "start/stop automatically. Inspect the running process and repair/remove the file manually if safe."
        ) from exc
    if not isinstance(data, dict):
        raise UserError(f"runtime state file is corrupted: {path} (not a JSON object); refusing lifecycle action.")
    return data


def write_app_state(home: Path, record: dict[str, Any]) -> None:
    write_text_atomic(
        app_state_path(home),
        json.dumps(record, indent=2, ensure_ascii=False) + "\n",
    )


def verify_app_state(state: dict[str, Any], home: Path) -> tuple[str, str]:
    """Return (status, detail): status is running/stopped/mismatch/corrupt."""

    required = ("pid", "create_time", "python_path", "home", "port", "url", "app_root")
    missing = [key for key in required if key not in state]
    if missing:
        return "corrupt", f"state file is missing fields: {', '.join(missing)}"
    try:
        pid = int(state["pid"])
        expected_create = int(state["create_time"])
        port = int(state["port"])
        expected_exe = str(Path(str(state["python_path"])).resolve())
        state_home = str(Path(str(state["home"])).resolve())
        state_root = str(Path(str(state["app_root"])).resolve())
        state_url = str(state["url"]).strip()
    except (TypeError, ValueError, OSError):
        return "corrupt", "state file contains invalid field types"
    if pid <= 0 or expected_create <= 0 or not 1 <= port <= 65535:
        return "corrupt", "state file contains invalid pid/create_time/port"
    if state_home != str(home.resolve()):
        return "mismatch", "state file belongs to a different personal home"
    expected_exe_real = str(venv_python_path(home).resolve())
    if expected_exe != expected_exe_real:
        return "mismatch", "state python_path does not match the personal virtual environment"
    if state_root != str(APP_ROOT.resolve()):
        return "mismatch", "state file belongs to a different program root"
    if state_url != expected_app_url(port):
        return "corrupt", (
            f"state URL/port mismatch ({state_url!r} != {expected_app_url(port)!r}); "
            "refusing to probe a non-expected address"
        )
    runtime_status = state.get("status", "running")
    if runtime_status not in {"starting", "running"}:
        return "corrupt", f"state file contains unknown runtime status {runtime_status!r}"
    info = get_process_info(pid)
    if info is None:
        return "stopped", "process no longer exists"
    if info["exe"] != expected_exe or info["create_time"] != expected_create:
        return "mismatch", "PID belongs to a different process"
    return "running", "managed process is running"


def http_probe_json(url: str, timeout: float = 3.0) -> tuple[int, dict[str, Any] | None]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            body = response.read(8192)
            try:
                return int(response.status), json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return int(response.status), None
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(8192)
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            payload = None
        return int(exc.code), payload


def wait_for_api(proc: subprocess.Popen[Any], port: int, timeout: float = 40.0) -> None:
    deadline = time.monotonic() + timeout
    livez_ok = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise UserError(
                f"production API exited during startup with code {proc.returncode}; "
                "see logs/app.log for details"
            )
        try:
            code, _ = http_probe_json(f"http://127.0.0.1:{port}/livez", timeout=1.5)
            if code == 200:
                livez_ok = True
                hcode, hbody = http_probe_json(f"http://127.0.0.1:{port}/healthz", timeout=3.0)
                checks = (hbody or {}).get("checks", {}) if isinstance(hbody, dict) else {}
                if hcode == 200 and checks.get("database") == "ok" and checks.get("storage") == "ok":
                    return
        except Exception:
            pass
        time.sleep(0.5)
    state = "livez ok but /healthz not healthy" if livez_ok else "API did not respond"
    raise UserError(f"production API readiness check failed after {int(timeout)}s ({state})")


def probe_instance_health(
    port: int,
    *,
    livez_attempts: int = HEALTH_LIVEZ_ATTEMPTS,
    livez_interval: float = HEALTH_LIVEZ_INTERVAL,
    healthz_attempts: int = HEALTH_HEALTHZ_ATTEMPTS,
) -> dict[str, Any]:
    """Bounded probe of a validated managed instance.

    Returns state=healthy/degraded/unresponsive. /healthz 503 or non-ok checks
    are reported as degraded, never as fully healthy.
    """

    if not 1 <= port <= 65535:
        return {"state": "unresponsive", "livez": None, "detail": "invalid port"}
    livez_url = expected_app_url(port) + "/livez"
    healthz_url = expected_app_url(port) + "/healthz"
    last_error = ""
    livez_ok = False
    for attempt in range(max(1, livez_attempts)):
        try:
            code, body = http_probe_json(livez_url, timeout=1.5)
            if code == 200 and isinstance(body, dict) and body.get("status") == "ok":
                livez_ok = True
                break
            last_error = f"/livez returned HTTP {code}"
        except Exception as exc:  # noqa: BLE001 - bounded probe
            last_error = f"/livez probe failed ({type(exc).__name__})"
        if attempt + 1 < max(1, livez_attempts):
            time.sleep(livez_interval)
    if not livez_ok:
        return {"state": "unresponsive", "livez": None, "detail": last_error}

    last_detail = ""
    last_code: int | None = None
    last_checks: Any = None
    for attempt in range(max(1, healthz_attempts)):
        try:
            code, body = http_probe_json(healthz_url, timeout=3.0)
            last_code = code
            checks = body.get("checks") if isinstance(body, dict) else None
            last_checks = checks
            if (
                code == 200
                and isinstance(body, dict)
                and body.get("status") == "ok"
                and isinstance(checks, dict)
                and checks.get("database") == "ok"
                and checks.get("storage") == "ok"
            ):
                return {"state": "healthy", "livez": 200, "healthz": 200, "checks": checks}
            last_detail = f"/healthz returned HTTP {code} checks={checks}"
        except Exception as exc:  # noqa: BLE001 - bounded probe
            last_detail = f"/healthz probe failed ({type(exc).__name__})"
        if attempt + 1 < max(1, healthz_attempts):
            time.sleep(0.5)
    return {
        "state": "degraded",
        "livez": 200,
        "healthz": last_code,
        "checks": last_checks,
        "detail": last_detail,
    }


_GRACEFUL_STOP_HELPER = r"""
import ctypes
import sys
import time

pid = int(sys.argv[1])
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    kernel32.FreeConsole()
except Exception:
    pass
if not kernel32.AttachConsole(pid):
    print("attach_failed", ctypes.get_last_error())
    sys.exit(2)
kernel32.SetConsoleCtrlHandler(None, True)
ok = kernel32.GenerateConsoleCtrlEvent(1, pid)  # CTRL_BREAK_EVENT to the child process group
err = ctypes.get_last_error()
time.sleep(0.5)
try:
    kernel32.FreeConsole()
except Exception:
    pass
if not ok:
    print("generate_failed", err)
    sys.exit(3)
print("ctrl_break_sent")
sys.exit(0)
"""


def request_graceful_stop(pid: int) -> tuple[bool, str]:
    """Ask the managed uvicorn process group to exit via CTRL_BREAK_EVENT."""

    if os.name != "nt":
        try:
            os.kill(pid, signal.SIGTERM)
            return True, "SIGTERM sent"
        except OSError as exc:
            return False, type(exc).__name__
    try:
        result = subprocess.run(
            [sys.executable, "-c", _GRACEFUL_STOP_HELPER, str(pid)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_child_env(),
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, type(exc).__name__
    detail = ((result.stdout or "") + " " + (result.stderr or "")).strip()
    return result.returncode == 0, redact_text(detail or f"helper exit {result.returncode}")


def wait_port_released(port: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not port_in_use(port):
            return True
        time.sleep(0.25)
    return not port_in_use(port)


def force_terminate_verified(pid: int) -> None:
    if os.name != "nt":
        os.kill(pid, signal.SIGKILL)
        return
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True,
        text=True,
        env=clean_child_env(),
        timeout=15,
    )


def stop_managed_process(
    state: dict[str, Any],
    home: Path,
    *,
    graceful_timeout: float = GRACEFUL_STOP_TIMEOUT,
    force_timeout: float = FORCE_STOP_TIMEOUT,
) -> str:
    """Stop a verified managed instance gracefully, with bounded verified fallback."""

    status, detail = verify_app_state(state, home)
    if status == "stopped":
        return "already_stopped"
    if status != "running":
        raise UserError(
            f"managed API process cannot be stopped safely ({status}: {detail}); "
            "runtime state preserved; no process was terminated."
        )
    pid = int(state["pid"])
    port = int(state["port"])
    log(f"Requesting graceful stop of managed RentMate API process (PID {pid})...")
    ok, msg = request_graceful_stop(pid)
    if not ok:
        log(
            f"Graceful stop request did not report success ({msg}); waiting bounded exit window "
            "before any fallback."
        )
    if wait_process_gone(pid, graceful_timeout):
        if not wait_port_released(port, 5.0):
            raise UserError(
                f"managed API process stopped but port 127.0.0.1:{port} is still in use by another process; "
                "runtime state preserved and database was not stopped."
            )
        return "graceful"
    status2, detail2 = verify_app_state(state, home)
    if status2 == "stopped":
        if not wait_port_released(port, 5.0):
            raise UserError(
                f"managed API process stopped but port 127.0.0.1:{port} is still in use; "
                "runtime state preserved and database was not stopped."
            )
        return "graceful"
    if status2 != "running":
        raise UserError(
            f"managed API process identity changed during stop ({detail2}); refusing to force-terminate "
            "an unknown process. Runtime state preserved."
        )
    log("Graceful stop timed out; re-validated managed process identity; using bounded forced termination as last resort...")
    force_terminate_verified(pid)
    if not wait_process_gone(pid, force_timeout):
        raise UserError(
            f"managed API process {pid} did not exit after forced termination; runtime state preserved "
            "and database was not stopped."
        )
    if not wait_port_released(port, 5.0):
        raise UserError(
            f"managed API process exited but port 127.0.0.1:{port} is still in use; "
            "runtime state preserved and database was not stopped."
        )
    return "forced"


def check_configure_gui_available() -> tuple[bool, str]:
    """Return whether the standalone Tkinter configuration tool can run."""

    if not (SCRIPT_DIR / "configure_ai.py").is_file():
        return False, "configure_ai.py is missing"
    try:
        import tkinter

        return True, f"Tkinter {tkinter.TkVersion} / Tcl {tkinter.TclVersion}"
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def read_worker_state_strict(home: Path) -> dict[str, Any] | None:
    """Read runtime/worker-state.json; raise on corruption instead of ignoring it."""

    path = worker_state_path(home)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UserError(
            f"runtime/worker-state.json is corrupted: {path} ({type(exc).__name__}); refusing to "
            "start/stop the Worker automatically. Inspect the process and repair the file manually if safe."
        ) from exc
    if not isinstance(data, dict):
        raise UserError(f"runtime/worker-state.json is corrupted: {path} (not a JSON object).")
    return data


def write_worker_state(home: Path, record: dict[str, Any]) -> None:
    write_text_atomic(
        worker_state_path(home),
        json.dumps(record, indent=2, ensure_ascii=False) + "\n",
    )


def venv_base_python_path(home: Path) -> Path | None:
    """Return the base Python interpreter from the venv's pyvenv.cfg, if present."""

    cfg = venv_python_path(home).parent.parent / "pyvenv.cfg"
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip().lower() == "executable" and value.strip():
                return Path(value.strip()).expanduser().resolve()
    except OSError:
        return None
    return None


def _same_windows_path(left: str, right: str) -> bool:
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(
        str(Path(right).resolve())
    )


def verify_worker_state(state: dict[str, Any], home: Path) -> tuple[str, str]:
    """Return (status, detail): running/stopped/mismatch/corrupt for Worker state."""

    required = ("pid", "create_time", "python_path", "home", "app_root", "config_env")
    missing = [key for key in required if key not in state]
    if missing:
        return "corrupt", f"worker state file is missing fields: {', '.join(missing)}"
    try:
        pid = int(state["pid"])
        expected_create = int(state["create_time"])
        expected_exe = str(Path(str(state["python_path"])).resolve())
        state_home = str(Path(str(state["home"])).resolve())
        state_root = str(Path(str(state["app_root"])).resolve())
        state_config = str(Path(str(state["config_env"])).resolve())
    except (TypeError, ValueError, OSError):
        return "corrupt", "worker state contains invalid field types"
    if pid <= 0 or expected_create <= 0:
        return "corrupt", "worker state contains invalid pid/create_time"
    if state_home != str(home.resolve()):
        return "mismatch", "worker state belongs to a different personal home"
    expected_exe_real = str(venv_python_path(home).resolve())
    if expected_exe != expected_exe_real:
        return "mismatch", "worker python_path does not match the personal virtual environment"
    if state_root != str(APP_ROOT.resolve()):
        return "mismatch", "worker state belongs to a different program root"
    if state_config != str(worker_env_path(home).resolve()):
        return "mismatch", "worker config_env does not match the managed worker.env path"
    runtime_status = state.get("status", "running")
    if runtime_status not in {"starting", "running"}:
        return "corrupt", f"worker state contains unknown status {runtime_status!r}"
    info = get_process_info(pid)
    if info is None:
        return "stopped", "worker process no longer exists"
    if not _same_windows_path(info["exe"], expected_exe) or info["create_time"] != expected_create:
        return "mismatch", "worker launcher PID belongs to a different process"
    worker_pid_raw = state.get("worker_pid")
    if worker_pid_raw is not None:
        try:
            worker_pid = int(worker_pid_raw)
        except (TypeError, ValueError):
            return "corrupt", "worker state contains invalid worker_pid"
        if worker_pid <= 0:
            return "corrupt", "worker state contains invalid worker_pid"
        worker_info = get_process_info(worker_pid)
        if worker_info is None:
            return "stopped", "worker child process no longer exists"
        base_python = venv_base_python_path(home)
        if base_python is not None and not _same_windows_path(worker_info["exe"], str(base_python)):
            return "mismatch", "worker child PID belongs to a different process"
    return "running", "managed Worker process is running"


def worker_heartbeat_status(
    home: Path,
    expected_pid: int | None = None,
) -> tuple[str, str, dict[str, Any] | None]:
    """Return (status, detail, payload): running/missing/stale/stopped/corrupt/mismatch."""

    path = worker_heartbeat_path(home)
    if not path.is_file():
        return "missing", "no worker heartbeat", None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return "corrupt", f"worker heartbeat is not readable ({type(exc).__name__})", None
    if not isinstance(payload, dict):
        return "corrupt", "worker heartbeat is not a JSON object", None
    hb_pid = payload.get("pid")
    if expected_pid is not None and hb_pid != expected_pid:
        return "mismatch", f"heartbeat pid {hb_pid!r} does not match worker PID {expected_pid}", payload
    if payload.get("status") == "stopped":
        return "stopped", "worker reported stopped", payload
    if payload.get("status") != "running":
        return "corrupt", "worker heartbeat status is invalid", payload
    raw_time = payload.get("heartbeat_at")
    if not isinstance(raw_time, str) or raw_time == "":
        return "corrupt", "worker heartbeat timestamp is missing", payload
    try:
        heartbeat_at = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
    except ValueError:
        return "corrupt", "worker heartbeat timestamp is invalid", payload
    if heartbeat_at.tzinfo is None:
        heartbeat_at = heartbeat_at.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - heartbeat_at).total_seconds()
    if age > WORKER_HEARTBEAT_STALE_SECONDS:
        return "stale", f"worker heartbeat is {age:.1f}s old", payload
    return "running", "worker heartbeat is fresh", payload


def stop_worker_process(
    state: dict[str, Any],
    home: Path,
    *,
    graceful_timeout: float = WORKER_GRACEFUL_STOP_TIMEOUT,
    force_timeout: float = WORKER_FORCE_STOP_TIMEOUT,
) -> str:
    """Stop a verified managed Worker gracefully, with bounded verified fallback."""

    status, detail = verify_worker_state(state, home)
    if status == "stopped":
        return "already_stopped"
    if status != "running":
        raise UserError(
            f"managed Worker process cannot be stopped safely ({status}: {detail}); "
            "runtime state preserved; no process was terminated."
        )
    pid = int(state["pid"])
    log(f"Requesting graceful stop of managed RentMate Worker process (PID {pid})...")
    ok, msg = request_graceful_stop(pid)
    if not ok:
        log(
            f"Worker graceful stop request did not report success ({msg}); waiting bounded exit window "
            "before any fallback."
        )
    if wait_process_gone(pid, graceful_timeout):
        return "graceful"
    status2, detail2 = verify_worker_state(state, home)
    if status2 == "stopped":
        return "graceful"
    if status2 != "running":
        raise UserError(
            f"managed Worker identity changed during stop ({detail2}); refusing to force-terminate "
            "an unknown process. Runtime state preserved."
        )
    log("Worker graceful stop timed out; re-validated managed process identity; using bounded forced termination as last resort...")
    force_terminate_verified(pid)
    if not wait_process_gone(pid, force_timeout):
        raise UserError(
            f"managed Worker process {pid} did not exit after forced termination; runtime state preserved "
            "and database was not stopped."
        )
    return "forced"


def ensure_worker_running(
    home: Path,
    personal: dict[str, str],
    venv_python: Path,
) -> None:
    """Start the single controlled Worker process for this personal home if needed."""

    existing = read_worker_state_strict(home)
    if existing is not None:
        status, detail = verify_worker_state(existing, home)
        if status == "running":
            expected_worker_pid = existing.get("worker_pid")
            hb_status, hb_detail, _payload = worker_heartbeat_status(
                home,
                int(expected_worker_pid) if expected_worker_pid is not None else None,
            )
            if hb_status == "running":
                log(
                    f"RentMate Worker is already running (PID {existing['pid']}, worker PID "
                    f"{existing.get('worker_pid')}; single instance; cleanup active; model tasks "
                    "require per-task authorization)."
                )
                return
            raise UserError(
                f"managed Worker process (PID {existing['pid']}) exists but heartbeat is {hb_status} "
                f"({hb_detail}); refusing to start a second instance. Run Stop.bat and inspect logs/worker.log."
            )
        if status in {"mismatch", "corrupt"}:
            raise UserError(
                f"runtime/worker-state.json cannot be verified ({detail}); refusing to start a second "
                "Worker or terminate an unknown process."
            )
        log(f"Cleaning stale Worker runtime state ({detail}).")
        remove_worker_runtime_files(home)
    else:
        # Remove orphan heartbeat/env from an old interrupted run before spawning.
        remove_worker_runtime_files(home)

    ensure_home_dirs(home)
    worker_env = write_worker_env(home, personal)
    log_path = home / "logs" / "worker.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("a", encoding="utf-8")
    cmd = [
        str(venv_python),
        "-m",
        "app.worker_main",
        "--env-file",
        str(worker_env),
        "--managed",
    ]
    creationflags = 0
    startupinfo = None
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NEW_CONSOLE
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
    log("Starting controlled Worker (cleanup always active; per-task authorized AI only)...")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BACKEND_DIR),
            env=child_env_with_temp(home),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            startupinfo=startupinfo,
            close_fds=True,
        )
    finally:
        log_handle.close()
    info = get_process_info(proc.pid)
    if info is None:
        for _ in range(10):
            if proc.poll() is not None:
                break
            time.sleep(0.1)
            info = get_process_info(proc.pid)
            if info is not None:
                break
    if info is None:
        if proc.poll() is None:
            force_terminate_verified(proc.pid)
            wait_process_gone(proc.pid, 5.0)
        remove_worker_runtime_files(home)
        raise UserError("Worker process could not be verified immediately after startup")
    record: dict[str, Any] = {
        "schema": WORKER_STATE_SCHEMA,
        "status": "starting",
        "home": str(home),
        "app_root": str(APP_ROOT),
        "pid": int(proc.pid),
        "create_time": int(info["create_time"]),
        "python_path": str(venv_python.resolve()),
        "config_env": str(worker_env.resolve()),
        "started_at": _utc_now(),
        "ready_at": None,
        "log_path": str(log_path),
    }
    write_worker_state(home, record)
    deadline = time.monotonic() + 20.0
    ready = False
    worker_pid: int | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        hb_status, _hb_detail, payload = worker_heartbeat_status(home, None)
        if hb_status == "running" and payload is not None:
            raw_pid = payload.get("pid")
            if isinstance(raw_pid, int) and raw_pid > 0 and raw_pid != proc.pid:
                child_info = get_process_info(raw_pid)
                base_python = venv_base_python_path(home)
                if child_info is not None and (
                    base_python is None
                    or _same_windows_path(child_info["exe"], str(base_python))
                ):
                    worker_pid = raw_pid
                    ready = True
                    break
        time.sleep(0.25)
    if not ready:
        log(f"Worker startup readiness failed. Log tail:\n{tail_log(log_path)}")
        if proc.poll() is None:
            try:
                stop_worker_process(record, home, graceful_timeout=5.0, force_timeout=5.0)
            except Exception as stop_exc:  # noqa: BLE001
                log(
                    "Failed to stop partially started Worker; runtime state preserved for Stop.bat: "
                    f"{redact_text(str(stop_exc))}"
                )
                raise
        remove_worker_runtime_files(home)
        raise UserError(
            f"Worker readiness check failed after 20s (process exit={proc.poll()}); see logs/worker.log"
        )
    record["status"] = "running"
    record["worker_pid"] = worker_pid
    record["ready_at"] = _utc_now()
    write_worker_state(home, record)
    log(
        f"RentMate Worker is running (PID {proc.pid}, worker PID {worker_pid}; cleanup active; "
        "model tasks require enabled/bound config and per-task authorization)."
    )


def read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def tail_log(path: Path, max_lines: int = 10) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return redact_text("\n".join(lines[-max_lines:]))
    except OSError:
        return ""


def log_shows_bind_conflict(path: Path) -> bool:
    """Detect a TCP bind failure in the app log (port taken between probe and bind)."""

    try:
        text = path.read_text(encoding="utf-8", errors="replace")[-8192:].lower()
    except OSError:
        return False
    markers = (
        "address already in use",
        "only one usage of each socket address",
        "error while attempting to bind",
        "errno 10048",
        "winerror 10048",
    )
    return any(marker in text for marker in markers)


def remove_runtime_files(home: Path) -> None:
    for path in (app_state_path(home), effective_env_path(home)):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


def remove_worker_runtime_files(home: Path) -> None:
    for path in (
        worker_state_path(home),
        worker_heartbeat_path(home),
        worker_env_path(home),
    ):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


def stop_process(pid: int) -> None:
    if os.name != "nt":
        os.kill(pid, 15)
        return
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T"],
        capture_output=True,
        text=True,
        env=clean_child_env(),
        timeout=15,
    )
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if get_process_info(pid) is None:
            return
        time.sleep(0.2)
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True,
        text=True,
        env=clean_child_env(),
        timeout=15,
    )


def wait_process_gone(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if get_process_info(pid) is None:
            return True
        time.sleep(0.25)
    return False


def cmd_install() -> int:
    validate_python_runtime()
    validate_program_files()
    problems = validate_static_assets(FRONTEND_DIST)
    if problems:
        raise UserError(
            "frontend production assets are missing or incomplete: "
            + "; ".join(problems)
            + ". Build them on the build machine with `npm ci && npm run build` before packaging."
        )
    gui_ok, gui_detail = check_configure_gui_available()
    if gui_ok:
        print(f"[RentMate] AI configuration GUI: available ({gui_detail})")
    else:
        print(
            "[RentMate] WARNING: ConfigureAI.bat requires Python 3.12 with Tkinter "
            f"({gui_detail}); core RentMate still works without AI configuration."
        )
    check_docker()
    home = resolve_home()
    with LifecycleLock(home):
        return _cmd_install_locked(home)


def _write_fresh_credentials(home: Path, identity: Identity) -> tuple[dict[str, str], dict[str, str]]:
    admin_password = secrets.token_urlsafe(36)
    app_password = secrets.token_urlsafe(36)
    migrator_password = secrets.token_urlsafe(36)
    register_secret(admin_password)
    register_secret(app_password)
    register_secret(migrator_password)
    compose_values = render_compose_env(identity, admin_password)
    personal_values = render_personal_env(identity, home, app_password, migrator_password)
    write_text_atomic(compose_env_path(home), render_env(compose_values))
    write_text_atomic(personal_env_path(home), render_env(personal_values, list(personal_values)))
    return personal_values, compose_values


def _cmd_install_locked(home: Path) -> int:
    current_docker = docker_identity()
    existing_state = load_install_state(home)
    action = "fresh_install"
    if existing_state is not None:
        identity = identity_from_state(existing_state)
        check_identity_environment_overrides(identity)
        check_recorded_docker_identity(existing_state, current_docker)
        ensure_home_dirs(home)
        try:
            personal, compose = load_and_validate_configs(home, identity)
        except UserError as config_exc:
            # A crash between writing install.json (installing) and config files
            # must be recoverable only when no Docker resource was created yet.
            if install_status(existing_state) != "installing":
                raise
            personal_file = personal_env_path(home)
            compose_file = compose_env_path(home)
            if personal_file.is_file() and compose_file.is_file():
                raise  # files exist but are invalid/corrupted; never overwrite user config
            container = inspect_container(identity.db_container)
            volume = inspect_volume(identity.db_volume)
            if container is not None or volume is not None:
                raise UserError(
                    "personal configuration file(s) are missing while Docker resources already exist; "
                    "refusing to regenerate credentials or overwrite data. Restore the config backup."
                ) from config_exc
            log(
                "Recovering incomplete installation with missing config file(s) and no Docker resources yet; "
                "preserving any existing credentials and generating only what is missing."
            )
            if personal_file.is_file():
                personal_existing = parse_env_file(personal_file)
                validate_config(personal_existing, identity, home)
                app = parse_db_url(personal_existing["DATABASE_URL"], expected_user="rentmate_app")
                migrator = parse_db_url(personal_existing["DATABASE_URL_MIGRATOR"], expected_user="rentmate_migrator")
                register_secret(app["password"])
                register_secret(migrator["password"])
                admin_password = secrets.token_urlsafe(36)
                register_secret(admin_password)
                compose_values = render_compose_env(identity, admin_password)
                write_text_atomic(compose_file, render_env(compose_values))
            elif compose_file.is_file():
                compose_existing = parse_env_file(compose_file)
                validate_compose_config(compose_existing, identity)
                register_secret(compose_existing["RENTMATE_DB_ADMIN_PASSWORD"])
                app_password = secrets.token_urlsafe(36)
                migrator_password = secrets.token_urlsafe(36)
                register_secret(app_password)
                register_secret(migrator_password)
                personal_values = render_personal_env(identity, home, app_password, migrator_password)
                write_text_atomic(personal_file, render_env(personal_values, list(personal_values)))
            else:
                _write_fresh_credentials(home, identity)
            personal, compose = load_and_validate_configs(home, identity)
        container = inspect_container(identity.db_container)
        volume = inspect_volume(identity.db_volume)
        action = classify_install_resources(existing_state, identity, container, volume)
        if action == "complete":
            log("Existing completed RentMate personal installation detected; preserving credentials and data.")
        elif action == "recover_container":
            log(
                "Managed database volume is present and verified, but the container is missing; "
                "recreating the container from the existing volume without reinitializing data."
            )
        elif action == "resume_install":
            log("Resuming incomplete RentMate personal installation; preserving existing credentials and data.")
        if container is None and port_in_use(identity.db_port):
            raise UserError(
                f"port 127.0.0.1:{identity.db_port} is occupied by another process; "
                "cannot start/recover the personal database container. No existing resource was touched."
            )
    else:
        config_dir = home / "config"
        if any((config_dir / name).exists() for name in ("personal.env", "compose.env")):
            raise UserError(
                f"config files exist under {config_dir} but install metadata is missing; "
                "refusing to regenerate credentials or overwrite user configuration."
            )
        identity = build_default_identity()
        check_identity_environment_overrides(identity)
        # Blank install: refuse to adopt any pre-existing same-name Docker resource.
        container = inspect_container(identity.db_container)
        volume = inspect_volume(identity.db_volume)
        if container is not None or volume is not None:
            raise UserError(
                "a Docker container/volume with a personal RentMate name already exists, but this "
                "installation has no metadata to prove ownership; refusing to reuse or overwrite it."
            )
        if port_in_use(identity.db_port):
            raise UserError(
                f"port 127.0.0.1:{identity.db_port} is already in use; "
                "stop the conflicting service or configure another isolated port."
            )
        ensure_home_dirs(home)
        # Write installing metadata first; completion is only recorded after DB verification.
        write_text_atomic(
            install_state_path(home),
            json.dumps(
                state_payload(identity, docker_info=current_docker, status="installing"),
                indent=2,
                ensure_ascii=False,
            ) + "\n",
        )
        _write_fresh_credentials(home, identity)
        personal, compose = load_and_validate_configs(home, identity)
        container = None
    log(f"Personal home: {home}")
    log(
        f"Database instance: container={identity.db_container} volume={identity.db_volume} "
        f"db={identity.db_name} port=127.0.0.1:{identity.db_port} action={action}"
    )
    pip_version = ensure_venv_and_deps(home)
    log(f"Personal virtual environment ready ({pip_version}).")
    up_database(identity, compose_env_path(home))
    log("Initializing dedicated database roles and database (idempotent, existing passwords preserved)...")
    initialize_roles_and_database(identity, personal)
    run_migrations(identity, home)
    state = verify_database_state(identity, home)
    record_install_completed(home, identity, current_docker)
    log(
        f"Database verified: head={state['head']} tables={state['table_count']} "
        f"index=ok app_privileges={state['privileges']}"
    )
    log("Installation complete. Start the personal runtime with Start.bat.")
    log(f"Home/config/logs: {home} | logs: {home / 'logs'} | uploads: {home / 'uploads'}")
    return 0


def validate_program_files() -> None:
    required = [
        BACKEND_DIR / "app" / "production.py",
        BACKEND_DIR / "app" / "application.py",
        BACKEND_DIR / "alembic" / "env.py",
        BACKEND_DIR / "alembic.ini",
        RUNTIME_LOCK,
        COMPOSE_FILE,
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise UserError("program package is incomplete; missing files: " + ", ".join(missing))


def cmd_start() -> int:
    validate_python_runtime()
    home = resolve_home()
    with LifecycleLock(home):
        return _cmd_start_locked(home)


def _cmd_start_locked(home: Path) -> int:
    state = load_install_state(home)
    if state is None:
        raise UserError(f"RentMate personal runtime is not installed in {home}. Run Install.bat first.")
    identity = identity_from_state(state)
    check_identity_environment_overrides(identity)
    inst_status = install_status(state)
    if inst_status == "installing":
        raise UserError(
            "RentMate personal installation is not complete (status=installing). Run Install.bat first."
        )
    if inst_status == "legacy":
        log("Legacy P2 installation metadata detected; verifying managed resources before start.")
    validate_program_files()
    problems = validate_static_assets(FRONTEND_DIST)
    if problems:
        raise UserError("frontend static assets are invalid: " + "; ".join(problems))
    personal, compose = load_and_validate_configs(home, identity)
    venv_python = venv_python_path(home)
    if not venv_python.is_file() or not verify_venv_pins(venv_python):
        raise UserError("personal virtual environment is missing or incomplete. Run Install.bat first.")
    check_docker()
    current_docker = docker_identity()
    check_recorded_docker_identity(state, current_docker)

    existing_state = read_app_state_strict(home)
    if existing_state is not None:
        status, detail = verify_app_state(existing_state, home)
        if status == "running":
            port = int(existing_state["port"])
            pid = int(existing_state["pid"])
            probe = probe_instance_health(port)
            if probe["state"] == "healthy":
                if existing_state.get("status", "running") != "running":
                    existing_state["status"] = "running"
                    existing_state["ready_at"] = _utc_now()
                    write_app_state(home, existing_state)
                ensure_worker_running(home, personal, venv_python)
                log(
                    f"RentMate is already running at {expected_app_url(port)} "
                    "(healthy; single instance; not starting another)."
                )
                return 0
            if probe["state"] == "degraded":
                log(
                    f"RentMate managed process (PID {pid}) is live at {expected_app_url(port)} but "
                    f"/healthz is degraded ({probe.get('detail')}). Runtime state preserved; not starting "
                    "a second instance. Run Check.bat or Stop.bat."
                )
                return 1
            log(
                f"RentMate managed process (PID {pid}) exists but /livez did not respond after bounded "
                f"retries ({probe.get('detail')}). Runtime state preserved; refusing to start a second "
                "instance. Use Stop.bat or inspect logs."
            )
            return 1
        if status in {"mismatch", "corrupt"}:
            raise UserError(
                f"runtime/app-state.json cannot be verified ({detail}); refusing to start a second "
                "instance or terminate an unknown process. Inspect runtime state manually."
            )
        log(f"Cleaning stale runtime state ({detail}).")
        remove_runtime_files(home)

    container = inspect_container(identity.db_container)
    volume = inspect_volume(identity.db_volume)
    if volume is None:
        raise UserError(
            f"managed data volume {identity.db_volume!r} is missing for a completed installation; "
            "refusing to start with an empty/new database. Check Docker context/engine or restore backup."
        )
    if not labels_match(volume, identity, "volume"):
        raise UserError(
            f"managed data volume {identity.db_volume!r} has no matching RentMate ownership labels; "
            "refusing to use it."
        )
    if container is None:
        log(
            "Managed database container is missing but the verified data volume is present; "
            "recovering the container from the existing volume without reinitializing data..."
        )
        up_database(identity, compose_env_path(home))
        container = inspect_container(identity.db_container)
        if container is None:
            raise UserError(
                f"failed to recover personal database container {identity.db_container!r} from the existing volume."
            )
    if not labels_match(container, identity, "container"):
        raise UserError(
            f"container {identity.db_container!r} has no matching RentMate ownership labels; refusing to start it."
        )
    if not has_expected_volume_mount(container, identity):
        raise UserError(
            f"container {identity.db_container!r} does not mount volume {identity.db_volume!r} "
            f"exactly at {EXPECTED_VOLUME_DESTINATION}; refusing to start it."
        )
    if container["status"] != "running":
        log(f"Starting personal database container {identity.db_container}...")
        run_command(
            [shutil.which("docker") or "docker", "start", identity.db_container],
            timeout=60,
            context="docker start",
        )
    wait_for_database(identity)
    head = ensure_database_head(identity)

    preferred = identity.app_preferred_port
    log_path = home / "logs" / "app.log"
    next_preferred = preferred
    for attempt in range(START_PORT_ATTEMPTS):
        port = choose_app_port(next_preferred, identity.db_port)
        if port != next_preferred:
            log(
                f"Port 127.0.0.1:{next_preferred} is occupied by another process; "
                f"using available port {port} instead (no unknown process was touched)."
            )
        elif port != preferred:
            log(
                f"Preferred port 127.0.0.1:{preferred} is occupied by another process; "
                f"using available port {port} instead (no unknown process was touched)."
            )
        effective = write_effective_env(home, personal, port)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_handle = log_path.open("a", encoding="utf-8")
        cmd = [
            str(venv_python),
            "-m",
            "app.production",
            "--env-file",
            str(effective),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        creationflags = 0
        startupinfo = None
        if os.name == "nt":
            # New hidden console + process group so Stop can deliver CTRL_BREAK_EVENT
            # for a graceful Uvicorn lifespan shutdown.
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NEW_CONSOLE
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE
        log("Starting production API (FastAPI serving built frontend, same origin)...")
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(BACKEND_DIR),
                env=child_env_with_temp(home),
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
                startupinfo=startupinfo,
                close_fds=True,
            )
        finally:
            log_handle.close()
        info = get_process_info(proc.pid)
        if info is None:
            for _ in range(10):
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
                info = get_process_info(proc.pid)
                if info is not None:
                    break
        if info is None:
            if proc.poll() is None:
                force_terminate_verified(proc.pid)
                wait_process_gone(proc.pid, 5.0)
            remove_runtime_files(home)
            raise UserError("production API process could not be verified immediately after startup")
        url = expected_app_url(port)
        state_record: dict[str, Any] = {
            "schema": APP_STATE_SCHEMA,
            "status": "starting",
            "home": str(home),
            "app_root": str(APP_ROOT),
            "pid": int(proc.pid),
            "create_time": int(info["create_time"]),
            "python_path": str(venv_python.resolve()),
            "port": port,
            "url": url,
            "started_at": _utc_now(),
            "ready_at": None,
            "alembic_head": head,
            "log_path": str(log_path),
        }
        # Persist process identity before waiting for readiness so an interrupted
        # Start can be recovered safely on the next invocation.
        write_app_state(home, state_record)
        try:
            wait_for_api(proc, port)
        except Exception:
            log(f"API startup readiness failed. Log tail:\n{tail_log(log_path)}")
            exited = proc.poll() is not None
            bind_conflict = exited and log_shows_bind_conflict(log_path)
            if not exited:
                try:
                    stop_managed_process(state_record, home, graceful_timeout=5.0, force_timeout=5.0)
                    remove_runtime_files(home)
                except Exception as stop_exc:  # noqa: BLE001
                    log(
                        "Failed to stop partially started API; runtime state preserved for Stop.bat: "
                        f"{redact_text(str(stop_exc))}"
                    )
                    raise
            else:
                remove_runtime_files(home)
            if bind_conflict and attempt + 1 < START_PORT_ATTEMPTS:
                log(
                    f"Port 127.0.0.1:{port} was taken between selection and bind; retrying with "
                    f"another port (attempt {attempt + 2}/{START_PORT_ATTEMPTS})."
                )
                next_preferred = port + 1
                continue
            raise
        state_record["status"] = "running"
        state_record["ready_at"] = _utc_now()
        write_app_state(home, state_record)
        try:
            ensure_worker_running(home, personal, venv_python)
        except Exception:
            log("Worker startup failed; stopping the API to avoid a partially started runtime...")
            try:
                stop_managed_process(state_record, home, graceful_timeout=5.0, force_timeout=5.0)
                remove_runtime_files(home)
            except Exception as stop_exc:  # noqa: BLE001
                log(
                    "Failed to stop partially started API; runtime state preserved for Stop.bat: "
                    f"{redact_text(str(stop_exc))}"
                )
            raise
        log(f"RentMate is running at {url} (health: /healthz ok, database ok, storage ok).")
        log(f"Logs: {home / 'logs'} | Stop with Stop.bat")
        if os.environ.get("RENTMATE_NO_BROWSER", "").strip().lower() not in {"1", "true", "yes"}:
            try:
                webbrowser.open(url)
            except Exception:
                log("Could not open the default browser automatically; open the URL manually.")
        return 0
    raise UserError("production API could not be started on any available port")


def cmd_stop() -> int:
    home = resolve_home()
    with LifecycleLock(home):
        return _cmd_stop_locked(home)


def _cmd_stop_locked(home: Path) -> int:
    state = load_install_state(home)
    if state is None:
        log(f"RentMate personal runtime is not installed in {home}; nothing to stop.")
        return 0
    identity = identity_from_state(state)
    check_identity_environment_overrides(identity)
    worker_state = read_worker_state_strict(home)
    if worker_state is not None:
        wstatus, wdetail = verify_worker_state(worker_state, home)
        if wstatus == "running":
            wresult = stop_worker_process(worker_state, home)
            if wresult == "graceful":
                log("Managed Worker process stopped gracefully.")
            elif wresult == "forced":
                log("Managed Worker stopped via verified forced termination after graceful timeout.")
            else:
                log(f"Managed Worker process already stopped ({wdetail}).")
            remove_worker_runtime_files(home)
        elif wstatus == "mismatch":
            raise UserError(
                f"Worker runtime state PID/identity does not match the recorded RentMate Worker ({wdetail}); "
                "refusing to terminate an unknown process. Runtime state preserved."
            )
        elif wstatus == "corrupt":
            raise UserError(
                f"Worker runtime state file cannot be verified ({wdetail}); refusing to stop anything. "
                "Runtime state preserved for inspection."
            )
        else:
            log(f"Recorded Worker process is already stopped ({wdetail}).")
            remove_worker_runtime_files(home)
    else:
        log("No running Worker state record found.")
    app_state = read_app_state_strict(home)
    if app_state is not None:
        status, detail = verify_app_state(app_state, home)
        if status == "running":
            result = stop_managed_process(app_state, home)
            if result == "graceful":
                log("Managed API process stopped gracefully; port released.")
            elif result == "forced":
                log("Managed API process stopped via verified forced termination after graceful timeout; port released.")
            else:
                log(f"Managed API process already stopped ({detail}).")
            remove_runtime_files(home)
        elif status == "mismatch":
            raise UserError(
                f"runtime state PID/identity does not match the recorded RentMate instance ({detail}); "
                "refusing to terminate an unknown process. Runtime state preserved."
            )
        elif status == "corrupt":
            raise UserError(
                f"runtime state file cannot be verified ({detail}); refusing to stop anything. "
                "Runtime state preserved for inspection."
            )
        else:
            log(f"Recorded API process is already stopped ({detail}).")
            remove_runtime_files(home)
    else:
        log("No running API state record found.")
        try:
            if effective_env_path(home).exists():
                effective_env_path(home).unlink()
        except OSError:
            pass

    if not shutil.which("docker"):
        log("Docker CLI not available; database container was not checked.")
        return 0
    current_docker = docker_identity()
    check_recorded_docker_identity(state, current_docker)
    container = inspect_container(identity.db_container)
    if container is None:
        log(f"Personal database container {identity.db_container!r} does not exist; nothing to stop.")
        return 0
    if not labels_match(container, identity, "container"):
        raise UserError(
            f"container {identity.db_container!r} has no matching RentMate ownership labels; "
            "refusing to stop it."
        )
    if not has_expected_volume_mount(container, identity):
        raise UserError(
            f"container {identity.db_container!r} does not mount volume {identity.db_volume!r} "
            f"exactly at {EXPECTED_VOLUME_DESTINATION}; refusing to stop it."
        )
    if container["status"] == "running":
        log(f"Stopping personal database container {identity.db_container} (volume preserved)...")
        run_command(
            [shutil.which("docker") or "docker", "stop", "-t", "15", identity.db_container],
            timeout=60,
            context="docker stop",
        )
        log("Personal database container stopped; all volumes and uploads are preserved.")
    else:
        log(f"Personal database container is already {container['status']}; volume preserved.")
    log("Stop complete.")
    return 0


_AI_STORE_MODULE: Any = None


def load_ai_store_module() -> Any:
    """Load the stdlib-only AI store module from the backend source tree."""

    global _AI_STORE_MODULE
    if _AI_STORE_MODULE is not None:
        return _AI_STORE_MODULE
    path = BACKEND_DIR / "app" / "shared" / "ai_store.py"
    spec = importlib.util.spec_from_file_location("rentmate_ai_store", path)
    if spec is None or spec.loader is None:
        raise UserError("AI storage module is missing from this package")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("rentmate_ai_store", module)
    spec.loader.exec_module(module)
    _AI_STORE_MODULE = module
    return module


def check_ai_and_worker_diagnostics(
    home: Path,
    identity: Identity,
    failures: list[str],
    db_running: bool,
) -> None:
    """Print safe AI config/key/binding/Worker/queue diagnostics (status only)."""

    try:
        store = load_ai_store_module()
    except Exception as exc:  # noqa: BLE001
        print(f"AI configuration: FAIL - AI storage module unavailable ({type(exc).__name__})")
        failures.append("AI storage module unavailable")
        return
    config_dir = store.config_dir_from_home(home)
    settings_obj = None
    settings_error = False
    try:
        settings_obj = store.read_ai_settings(config_dir)
    except Exception as exc:  # noqa: BLE001
        settings_error = True
        code = getattr(exc, "code", type(exc).__name__)
        print(f"AI configuration: FAIL - settings unreadable or corrupt ({code})")
        failures.append("AI settings unreadable or corrupt")

    if settings_obj is None:
        if not settings_error:
            print("AI configuration: not configured (run ConfigureAI.bat)")
    else:
        print(
            f"AI configuration: {'enabled' if settings_obj.enabled else 'disabled'} "
            f"(provider={settings_obj.provider}, model={settings_obj.model}, "
            f"max_calls_per_job={settings_obj.max_calls_per_job})"
        )
        if settings_obj.key_configured:
            secrets_file = store.secrets_path(config_dir)
            try:
                if not secrets_file.is_file():
                    raise store.AiStoreError("secrets_missing")
                digest = hashlib.sha256(secrets_file.read_bytes()).hexdigest()
                if settings_obj.secrets_digest is None or digest != settings_obj.secrets_digest:
                    raise store.AiStoreError("secrets_digest_mismatch")
                key = store.read_api_key(secrets_file)
                if key is None:
                    raise store.AiStoreError("secrets_unreadable")
                print("AI key: stored and readable (DPAPI current-user)")
            except Exception as exc:  # noqa: BLE001
                code = getattr(exc, "code", type(exc).__name__)
                print(f"AI key: FAIL - {code}; run ConfigureAI.bat to update the key")
                failures.append("AI key missing or unreadable")
        else:
            print("AI key: not configured")

        if db_running:
            try:
                row = psql_optional_scalar(
                    identity,
                    identity.db_name,
                    "SELECT u.role || '|' || u.status || '|' || i.user_id::text "
                    "FROM ai_installations i JOIN users u ON u.id = i.user_id "
                    "WHERE i.installation_id = "
                    + sql_literal(str(settings_obj.installation_id))
                    + ";",
                )
            except Exception as exc:  # noqa: BLE001
                print(f"AI account binding: not checked ({type(exc).__name__})")
            else:
                if row is None:
                    print("AI account binding: NOT BOUND (use a binding code in ConfigureAI.bat)")
                else:
                    parts = row.split("|")
                    if len(parts) != 3:
                        print("AI account binding: FAIL - unexpected database result")
                        failures.append("AI account binding query failed")
                    else:
                        role, status, db_user = parts
                        local_bound = settings_obj.bound_user_id
                        if local_bound is None:
                            print(
                                "AI account binding: NOT BOUND locally (use a binding code in ConfigureAI.bat)"
                            )
                        elif local_bound != db_user:
                            print("AI account binding: FAIL - local binding does not match database")
                            failures.append("AI account binding mismatch")
                        elif role != "user" or status != "active":
                            print(
                                "AI account binding: FAIL - bound account is not an active normal user"
                            )
                            failures.append("AI account binding account invalid")
                        else:
                            print("AI account binding: OK (bound to an active normal user)")
        else:
            print("AI account binding: not checked (database stopped)")

    try:
        worker_state = read_worker_state_strict(home)
    except UserError as exc:
        print(f"Worker: FAIL - {redact_text(str(exc))}")
        failures.append("Worker runtime state corrupt")
    else:
        if worker_state is None:
            print("Worker: not running (cleanup and model tasks wait in queue)")
            print("Cleanup worker: not running")
        else:
            status, detail = verify_worker_state(worker_state, home)
            if status == "running":
                expected_worker_pid = worker_state.get("worker_pid")
                hb_status, hb_detail, payload = worker_heartbeat_status(
                    home,
                    int(expected_worker_pid) if expected_worker_pid is not None else None,
                )
                if hb_status == "running":
                    mode = (payload or {}).get("mode") or "unknown"
                    ai_state = (payload or {}).get("ai_state") or "unknown"
                    print(
                        f"Worker: running PID={worker_state['pid']} heartbeat=healthy "
                        f"mode={mode} ai_state={ai_state}"
                    )
                    print("Cleanup worker: active")
                else:
                    print(
                        f"Worker: FAIL - PID={worker_state['pid']} running but heartbeat "
                        f"{hb_status} ({hb_detail})"
                    )
                    failures.append("Worker heartbeat unhealthy")
                    print("Cleanup worker: unavailable")
            elif status == "mismatch":
                print(f"Worker: FAIL - {detail}")
                failures.append("Worker runtime identity mismatch")
            elif status == "corrupt":
                print(f"Worker: FAIL - {detail}")
                failures.append("Worker runtime state corrupt")
            else:
                print(f"Worker: not running ({detail})")
                print("Cleanup worker: not running")

    if db_running:
        try:
            output = psql_sql(
                identity,
                identity.db_name,
                """SELECT
count(*) FILTER (WHERE task_type = 'cleanup_material_file' AND status = 'queued'),
count(*) FILTER (WHERE task_type <> 'cleanup_material_file' AND status = 'queued' AND authorized_at IS NULL),
count(*) FILTER (WHERE task_type <> 'cleanup_material_file' AND status = 'queued' AND authorized_at IS NOT NULL),
count(*) FILTER (WHERE status = 'running'),
count(*) FILTER (WHERE status = 'failed'),
count(*) FILTER (WHERE status = 'needs_manual')
FROM agent_jobs;""",
            )
            lines = [line.strip() for line in output.splitlines() if line.strip()]
            parts = lines[-1].split("|") if lines else []
            if len(parts) == 6:
                print(
                    "Task queue: "
                    f"cleanup_queued={parts[0]}, model_unauthorized_queued={parts[1]}, "
                    f"model_authorized_queued={parts[2]}, running={parts[3]}, "
                    f"failed={parts[4]}, needs_manual={parts[5]}"
                )
        except Exception as exc:  # noqa: BLE001
            print(f"Task queue: not checked ({type(exc).__name__})")


def cmd_check() -> int:
    home = resolve_home()
    failures: list[str] = []
    print("RentMate personal runtime check")
    print("================================")
    print(f"Python (launcher): {sys.version.split()[0]} ({struct.calcsize('P')*8}-bit)")
    print(f"Program root: {APP_ROOT}")
    print(f"Personal home: {home}")
    print(f"Config: {personal_env_path(home)}")
    print(f"Logs: {home / 'logs'} | Uploads: {home / 'uploads'} | Backups: {home / 'backups'}")
    try:
        validate_python_runtime()
        print("Python 3.12 x64: OK")
    except UserError as exc:
        failures.append(str(exc))
        print(f"Python 3.12 x64: FAIL - {exc}")

    gui_ok, gui_detail = check_configure_gui_available()
    if gui_ok:
        print(f"Configure AI GUI: OK ({gui_detail})")
    else:
        print(
            f"Configure AI GUI: WARN - unavailable ({gui_detail}); core RentMate still works"
        )

    static_problems = validate_static_assets(FRONTEND_DIST)
    if static_problems:
        failures.append("frontend static assets invalid")
        print("Frontend static assets: FAIL - " + "; ".join(static_problems))
    else:
        print(f"Frontend static assets: OK ({FRONTEND_DIST})")

    docker_ok = True
    docker_bin = shutil.which("docker")
    if not docker_bin:
        docker_ok = False
        failures.append("docker CLI missing")
        print("Docker CLI: FAIL - not found")
    else:
        v = subprocess.run(
            [docker_bin, "--version"],
            capture_output=True,
            text=True,
            env=clean_child_env(),
            timeout=20,
        )
        c = subprocess.run(
            [docker_bin, "compose", "version"],
            capture_output=True,
            text=True,
            env=clean_child_env(),
            timeout=20,
        )
        i = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            env=clean_child_env(),
            timeout=30,
        )
        print(f"Docker CLI: {v.stdout.strip() or 'FAIL'}")
        print(f"Docker Compose: {c.stdout.strip() or 'FAIL'}")
        if i.returncode != 0 or not i.stdout.strip():
            docker_ok = False
            failures.append("Docker Engine unavailable")
            print("Docker Engine: FAIL - start Docker Desktop")
        else:
            print(f"Docker Engine: OK ({i.stdout.strip()})")

    state = None
    try:
        state = load_install_state(home)
    except UserError as exc:
        failures.append(str(exc))
        print(f"Install metadata: FAIL - {exc}")
    if state is None:
        print("Installation: NOT INSTALLED (run Install.bat)")
        print("Overall: NOT INSTALLED")
        return 1
    identity = identity_from_state(state)
    try:
        state_status = install_status(state)
    except UserError as exc:
        state_status = "invalid"
        failures.append(str(exc))
    print(
        f"Installation: {state_status} (profile={identity.profile}, project={identity.compose_project}, "
        f"container={identity.db_container}, volume={identity.db_volume}, "
        f"db={identity.db_name}, db_port=127.0.0.1:{identity.db_port})"
    )
    if state_status == "installing":
        failures.append("installation is incomplete")
    if docker_ok:
        if state.get("docker_engine_id") or state.get("docker_context"):
            try:
                check_recorded_docker_identity(state)
                print("Docker identity: matches recorded installation metadata")
            except UserError as exc:
                failures.append(str(exc))
                print(f"Docker identity: FAIL - {exc}")
        else:
            print("Docker identity: not recorded (legacy installation metadata)")

    try:
        check_identity_environment_overrides(identity)
    except UserError as exc:
        failures.append(str(exc))
        print(f"Identity overrides: FAIL - {exc}")

    personal = None
    try:
        personal, _ = load_and_validate_configs(home, identity)
        print("Configuration: OK (APP_ENV=production, LLM_ENABLED=false, ALLOW_REGISTER=true, COOKIE_SECURE=false)")
        app_db = parse_db_url(personal["DATABASE_URL"], expected_user="rentmate_app")
        print(
            "Database target: "
            f"postgresql://{app_db['username']}@127.0.0.1:{app_db['port']}/{app_db['database']} (password hidden)"
        )
        print("AI configuration and Worker diagnostics: see below")
    except UserError as exc:
        failures.append(str(exc))
        print(f"Configuration: FAIL - {exc}")

    try:
        (home / "temp").mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    check_env = child_env_with_temp(home)
    venv_py = venv_python_path(home)
    if not venv_py.is_file():
        failures.append("personal venv missing")
        print("Virtual environment: FAIL - missing (run Install.bat)")
    else:
        ver = subprocess.run(
            [str(venv_py), "--version"],
            capture_output=True,
            text=True,
            env=check_env,
            timeout=20,
        )
        pip_check = subprocess.run(
            [str(venv_py), "-m", "pip", "check"],
            capture_output=True,
            text=True,
            env=check_env,
            timeout=60,
        )
        pins_ok = verify_venv_pins(venv_py)
        print(f"Virtual environment: {venv_py} ({ver.stdout.strip() or 'version unknown'})")
        print(f"Runtime dependency pins: {'OK' if pins_ok else 'FAIL'} | pip check: {'OK' if pip_check.returncode == 0 else 'FAIL'}")
        if not pins_ok or pip_check.returncode != 0:
            failures.append("virtual environment dependency check failed")

    if docker_ok:
        container = inspect_container(identity.db_container)
        try:
            container = inspect_container(identity.db_container)
            volume = inspect_volume(identity.db_volume)
        except UserError as exc:
            failures.append(str(exc))
            print(f"Docker resources: FAIL - {exc}")
            container = None
            volume = None
            docker_resources_checked = False
        else:
            docker_resources_checked = True
        if docker_resources_checked:
            if container is None:
                failures.append("database container missing")
                print(f"Database container {identity.db_container}: MISSING")
            elif not labels_match(container, identity, "container"):
                failures.append("database container ownership mismatch")
                print(f"Database container {identity.db_container}: OWNERSHIP MISMATCH")
            elif not has_expected_volume_mount(container, identity):
                failures.append("database container mount mismatch")
                print(f"Database container {identity.db_container}: MOUNT MISMATCH")
            else:
                print(f"Database container {identity.db_container}: {container['status']} (ownership/mount OK)")
                if container["status"] == "running":
                    try:
                        head = ensure_database_head(identity)
                        print(f"Database migration head: {head}")
                    except UserError as exc:
                        failures.append(str(exc))
                        print(f"Database migration head: FAIL - {exc}")
                else:
                    print("Database migration head: not checked (container stopped)")
            if volume is None:
                failures.append("database volume missing")
                print(f"Database volume {identity.db_volume}: MISSING")
            elif not labels_match(volume, identity, "volume"):
                failures.append("database volume ownership mismatch")
                print(f"Database volume {identity.db_volume}: OWNERSHIP MISMATCH")
            else:
                print(f"Database volume {identity.db_volume}: present (ownership OK, preserved)")

    for port, role in (
        (identity.db_port, "database"),
        (identity.app_preferred_port, "preferred app"),
    ):
        probe = probe_port(port)
        label = PORT_PROBE_LABELS.get(probe.state, probe.state)
        print(f"Port 127.0.0.1:{port} ({role}): {label} - {probe.detail}")

    uploads = home / "uploads"
    try:
        uploads.mkdir(parents=True, exist_ok=True)
        probe = uploads / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print("Uploads directory writable: OK")
    except OSError as exc:
        failures.append("uploads directory not writable")
        print(f"Uploads directory writable: FAIL - {exc}")

    try:
        app_state = read_app_state_strict(home)
    except UserError as exc:
        failures.append(str(exc))
        print(f"API runtime state: FAIL - {exc}")
        app_state = None
        app_state_invalid = True
    else:
        app_state_invalid = False
    if app_state_invalid:
        pass
    elif app_state is None:
        print("API instance: not running (no runtime/app-state.json)")
    else:
        status, detail = verify_app_state(app_state, home)
        if status == "running":
            port = int(app_state["port"])
            url = expected_app_url(port)
            probe = probe_instance_health(port, livez_attempts=1, healthz_attempts=1)
            print(f"API instance: running PID={app_state.get('pid')} status={app_state.get('status', 'running')} URL={url}")
            print(
                f"API health: {probe['state']} /livez={probe.get('livez')} "
                f"/healthz={probe.get('healthz')} checks={probe.get('checks')}"
            )
            if probe["state"] != "healthy":
                failures.append("API health check failed or degraded")
        elif status == "mismatch":
            failures.append("API runtime state does not match a managed process")
            print(f"API instance: {status} ({detail})")
        elif status == "corrupt":
            failures.append("API runtime state is corrupt")
            print(f"API instance: {status} ({detail})")
        else:
            print(f"API instance: {status} ({detail})")

    db_running_now = False
    if docker_ok:
        try:
            current_container = inspect_container(identity.db_container)
            db_running_now = (
                current_container is not None and current_container["status"] == "running"
            )
        except UserError:
            db_running_now = False
    check_ai_and_worker_diagnostics(home, identity, failures, db_running_now)

    if failures:
        print("Overall: ISSUES FOUND")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("Overall: OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    global _HOME_FOR_LOG
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print("Usage: rentmate_personal.py <install|start|stop|check>")
        return 0 if args else 2
    action = args[0].lower()
    sanitize_inherited_environment()
    if action not in {"install", "start", "stop", "check"}:
        print(f"[RentMate] ERROR: unknown action {action!r}; use install, start, stop, or check", file=sys.stderr)
        return 2
    try:
        _HOME_FOR_LOG = resolve_home()
    except Exception:
        _HOME_FOR_LOG = None
    try:
        if action == "install":
            return cmd_install()
        if action == "start":
            return cmd_start()
        if action == "stop":
            return cmd_stop()
        return cmd_check()
    except CommandError as exc:
        print(f"[RentMate] ERROR: {redact_text(str(exc))}", file=sys.stderr)
        if exc.tail:
            print(redact_text(exc.tail), file=sys.stderr)
        return 1
    except UserError as exc:
        print(f"[RentMate] ERROR: {redact_text(str(exc))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("[RentMate] Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:  # do not dump tracebacks that might contain config values
        print(f"[RentMate] ERROR: unexpected {type(exc).__name__}: {redact_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
