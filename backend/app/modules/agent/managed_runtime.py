"""Controlled personal/p3.2 Worker runtime state, preflight and heartbeat.

The managed Worker always runs non-model cleanup. It only claims the four
model task types when:
1. the local non-secret settings file exists and is enabled;
2. the DPAPI secret file is intact and decrypts to a non-empty API key;
3. the installation is bound in the database to an active normal user;
4. the Job itself carries an authorization for that exact user, local config
   generation and current business-input fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.modules.agent.ai_service import (
    AuthorizationTargetError,
    MODEL_TASK_TYPES,
    authorization_snapshot_for_job,
    verify_installation_secret,
)
from app.modules.agent.request_authorization import (
    AuthorizedRequestSnapshot,
    current_authorized_request_snapshot,
    model_input_sha256,
)
from app.modules.agent.budget import PostgresJobCallBudget
from app.modules.agent.commitments import M06CommunicationSource, make_extract_commitments_handler
from app.modules.agent.contract import make_extract_contract_items_handler
from app.modules.agent.deepseek import DeepSeekCompletion
from app.modules.agent.execution import HandlerResult, PreflightCheck
from app.modules.agent.extract import make_extract_material_handler
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.jobs import ClaimedJob, register_handler
from app.modules.agent.models import AgentJob, AiInstallation
from app.modules.agent.organize import make_organize_observation_handler
from app.modules.identity.models import User
from app.modules.verification.agent_source import M08ContractSource
from app.shared.ai_store import (
    DEFAULT_PROVIDER,
    AiSettings,
    AiStoreError,
    is_synthetic_test_key,
    read_ai_settings,
    secrets_path,
    validate_base_url,
    validate_mock_base_url,
    load_secrets,
)
from app.modules.agent import extract as extract_module

_DEFAULT_MODEL = "deepseek-flash"
_WORKER_HEARTBEAT_INTERVAL_SECONDS = 2.0
_ACTIVE_STATUS = "active"


@dataclass(frozen=True)
class ManagedAIState:
    """Validated managed AI runtime. Never serialized with the API key."""

    valid: bool
    code: str
    provider: str = DEFAULT_PROVIDER
    model: str = ""
    base_url: str = ""
    max_calls_per_job: int = 1
    installation_id: str = ""
    bound_user_id: uuid.UUID | None = None
    config_generation: str | None = None
    key_digest: str | None = None
    api_key: str = ""
    mock_test_mode: bool = False


def _config_dir(settings: Settings) -> Path | None:
    raw = settings.ai_config_dir.strip()
    if raw == "":
        return None
    return Path(raw).expanduser().resolve()


def _secrets_file(settings: Settings, config_dir: Path) -> Path:
    explicit = settings.ai_secrets_dir.strip() or None
    return secrets_path(config_dir, explicit)


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _invalid(code: str) -> ManagedAIState:
    return ManagedAIState(valid=False, code=code)


def load_managed_state(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    test_mock_base_url: str | None = None,
) -> ManagedAIState:
    """Load and validate the current local AI runtime configuration.

    Formal runs accept only the official DeepSeek HTTPS endpoint stored in the
    non-secret settings. The loopback mock endpoint exists only behind an
    explicit test-only override AND a test APP_ENV AND a synthetic API key;
    ordinary config files, inherited environment values, or the personal
    production launcher never enable it.
    """

    config_dir = _config_dir(settings)
    if config_dir is None:
        return _invalid("unconfigured")
    try:
        ai_settings: AiSettings | None = read_ai_settings(config_dir)
    except AiStoreError:
        return _invalid("config_invalid")
    if ai_settings is None:
        return _invalid("unconfigured")
    if not ai_settings.enabled:
        return _invalid("disabled")
    if not ai_settings.key_configured:
        return _invalid("unconfigured")
    if (
        ai_settings.provider.strip().lower() != DEFAULT_PROVIDER
        or not ai_settings.model.strip()
    ):
        return _invalid("config_invalid")
    base_url = ai_settings.base_url.strip()
    mock_test_mode = False
    if test_mock_base_url is not None:
        if (
            settings.app_env.strip().lower() != "test"
            or not validate_mock_base_url(test_mock_base_url)
        ):
            return _invalid("config_invalid")
        base_url = test_mock_base_url.strip().rstrip("/")
        mock_test_mode = True
    elif validate_base_url(base_url):
        base_url = ai_settings.base_url.strip().rstrip("/")
    else:
        return _invalid("config_invalid")
    try:
        installation_id = uuid.UUID(ai_settings.installation_id)
        bound_user_id = uuid.UUID(ai_settings.bound_user_id) if ai_settings.bound_user_id else None
    except (ValueError, AttributeError):
        return _invalid("config_invalid")
    if bound_user_id is None:
        return _invalid("binding_invalid")

    secrets_file = _secrets_file(settings, config_dir)
    if not secrets_file.is_file():
        return _invalid("key_unreadable")
    current_digest = _digest(secrets_file)
    if current_digest is None or current_digest != ai_settings.secrets_digest:
        return _invalid("key_unreadable")
    try:
        blob = load_secrets(secrets_file)
    except AiStoreError:
        return _invalid("key_unreadable")
    api_key = blob.get("api_key")
    if not isinstance(api_key, str) or not api_key.strip():
        return _invalid("key_unreadable")
    if mock_test_mode and not is_synthetic_test_key(api_key.strip()):
        return _invalid("config_invalid")
    installation_secret = blob.get("installation_secret")
    if (
        not isinstance(installation_secret, str)
        or len(installation_secret) < 32
        or len(installation_secret) > 256
    ):
        return _invalid("key_unreadable")

    session = factory()
    try:
        installation = session.get(AiInstallation, installation_id)
        if installation is None or installation.user_id != bound_user_id:
            return _invalid("binding_invalid")
        if not verify_installation_secret(installation, installation_secret):
            # Local DPAPI identity secret no longer matches the server-side
            # installation secret hash: fail closed without disclosing digests.
            return _invalid("binding_invalid")
        user = session.get(User, installation.user_id)
        if user is None or user.role != "user" or user.status != _ACTIVE_STATUS:
            return _invalid("binding_invalid")
    finally:
        session.close()

    max_calls = min(ai_settings.max_calls_per_job, settings.llm_max_calls_per_job)
    if max_calls < 1:
        return _invalid("config_invalid")
    return ManagedAIState(
        valid=True,
        code="ready",
        provider=ai_settings.provider.strip().lower(),
        model=ai_settings.model.strip(),
        base_url=base_url,
        max_calls_per_job=max_calls,
        installation_id=str(installation_id),
        bound_user_id=bound_user_id,
        config_generation=ai_settings.config_generation,
        key_digest=current_digest,
        api_key=api_key.strip(),
        mock_test_mode=mock_test_mode,
    )


def runtime_signature(state: ManagedAIState) -> str:
    if not state.valid:
        return ""
    material = "|".join(
        [
            state.config_generation or "",
            state.key_digest or "",
            state.provider,
            state.model,
            state.base_url,
            str(state.bound_user_id),
            str(state.max_calls_per_job),
            "1" if state.mock_test_mode else "0",
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def make_managed_request_guard(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    test_mock_base_url: str | None = None,
):
    """Final guard executed immediately before every provider model call.

    It verifies the authorized snapshot against the actual outgoing model
    input hash and re-validates the local config/binding/installation identity.
    A missing snapshot, changed input, disabled config, updated key, or rebound
    account all fail closed with zero provider requests and zero budget spend.
    """

    def guard(context: object, job: object) -> str | None:
        snapshot = current_authorized_request_snapshot()
        if (
            snapshot is None
            or job is None
            or getattr(job, "id", None) != snapshot.job_id
            or getattr(job, "user_id", None) != snapshot.user_id
            or getattr(job, "authorized_by", None) != snapshot.user_id
            or getattr(job, "authorized_at", None) is None
            or getattr(job, "authorization_fingerprint", None) != snapshot.fingerprint
            or getattr(job, "authorization_generation", None) != snapshot.generation
        ):
            return "authorization_invalid"
        state = load_managed_state(
            factory,
            settings,
            test_mock_base_url=test_mock_base_url,
        )
        if (
            not state.valid
            or state.bound_user_id != snapshot.user_id
            or state.config_generation != snapshot.generation
        ):
            return "authorization_invalid"
        text = getattr(context, "text", None)
        if not isinstance(text, str) or model_input_sha256(text) != snapshot.model_input_sha256:
            return "authorization_mismatch"
        return None

    return guard


def register_managed_model_handlers(
    factory: sessionmaker[Session],
    settings: Settings,
    state: ManagedAIState,
    *,
    test_mock_base_url: str | None = None,
) -> None:
    """Register the four model handlers with a gateway bound to this state."""

    if not state.valid or state.bound_user_id is None:
        raise RuntimeError("managed AI state is not valid")
    runtime_settings = settings.model_copy(
        update={
            "llm_enabled": True,
            "llm_provider": state.provider,
            "llm_api_key": state.api_key,
            "llm_model": state.model,
            "llm_base_url": state.base_url,
            "llm_max_calls_per_job": state.max_calls_per_job,
        }
    )
    model = DeepSeekCompletion(
        runtime_settings,
        allow_mock_base_url=state.mock_test_mode,
    )
    budget_factory = lambda job: PostgresJobCallBudget(
        factory,
        job,
        state.max_calls_per_job,
    )
    gateway = AgentGateway(
        runtime_settings,
        model,
        budget_factory=budget_factory,
        allow_mock_base_url=state.mock_test_mode,
        request_guard=make_managed_request_guard(
            factory,
            settings,
            test_mock_base_url=test_mock_base_url,
        ),
    )
    register_handler("extract_material", make_extract_material_handler(factory, gateway))
    register_handler(
        "extract_commitments",
        make_extract_commitments_handler(M06CommunicationSource(factory), gateway),
    )
    register_handler(
        "organize_observation",
        make_organize_observation_handler(factory, gateway),
    )
    register_handler(
        "extract_contract_items",
        make_extract_contract_items_handler(M08ContractSource(factory), gateway),
    )


def make_managed_preflight(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    test_mock_base_url: str | None = None,
) -> PreflightCheck:
    """Re-validate config, binding, generation and content before every call.

    On success it retains only an in-memory immutable snapshot (authorized
    fingerprint + model-input hash) for the execution wrapper to hand to the
    final gateway guard. Full model input is never persisted.
    """

    pending: dict[uuid.UUID, AuthorizedRequestSnapshot] = {}
    pending_lock = threading.Lock()

    def clear(job_id: uuid.UUID) -> None:
        with pending_lock:
            pending.pop(job_id, None)

    def take_snapshot(job_id: uuid.UUID) -> AuthorizedRequestSnapshot | None:
        with pending_lock:
            return pending.pop(job_id, None)

    def check(claimed: ClaimedJob) -> HandlerResult | None:
        if claimed.task_type not in MODEL_TASK_TYPES:
            return None
        clear(claimed.id)
        state = load_managed_state(
            factory,
            settings,
            test_mock_base_url=test_mock_base_url,
        )
        if not state.valid:
            return HandlerResult(
                action="failure",
                error_code="authorization_invalid",
                last_error=f"ai_{state.code}",
                retryable=False,
            )
        if (
            claimed.authorized_at is None
            or claimed.authorized_by != claimed.user_id
            or not claimed.authorization_fingerprint
            or not claimed.authorization_generation
            or state.bound_user_id != claimed.user_id
            or state.config_generation != claimed.authorization_generation
        ):
            return HandlerResult(
                action="failure",
                error_code="authorization_invalid",
                last_error="authorization_scope_invalid",
                retryable=False,
            )
        session = factory()
        try:
            job = session.get(AgentJob, claimed.id)
            if job is None:
                return HandlerResult(
                    action="cancel",
                    last_error="authorization_target_invalid",
                )
            payload = job.payload if isinstance(job.payload, dict) else {}
            try:
                evidence = authorization_snapshot_for_job(
                    session,
                    job.user_id,
                    job.task_type,
                    job.target_type,
                    job.target_id,
                    payload,
                )
            except AuthorizationTargetError:
                return HandlerResult(
                    action="cancel",
                    last_error="authorization_target_invalid",
                )
            finally:
                session.rollback()
        except Exception:
            session.rollback()
            return HandlerResult(
                action="failure",
                error_code="authorization_invalid",
                last_error="authorization_preflight_error",
                retryable=False,
            )
        finally:
            session.close()
        if evidence.fingerprint != claimed.authorization_fingerprint:
            return HandlerResult(
                action="failure",
                error_code="authorization_mismatch",
                last_error="authorization_content_changed",
                retryable=False,
            )
        with pending_lock:
            pending[claimed.id] = AuthorizedRequestSnapshot(
                job_id=claimed.id,
                user_id=claimed.user_id,
                fingerprint=claimed.authorization_fingerprint,
                generation=claimed.authorization_generation,
                model_input_sha256=evidence.model_input_sha256,
            )
        return None

    setattr(check, "take_snapshot", take_snapshot)
    return check


def heartbeat_path(settings: Settings) -> Path | None:
    config_dir = _config_dir(settings)
    if config_dir is None:
        return None
    return config_dir.parent / "runtime" / "worker-heartbeat.json"


def write_heartbeat(
    settings: Settings,
    *,
    worker_id: str,
    started_at: datetime,
    state: ManagedAIState,
    status: str = "running",
) -> None:
    path = heartbeat_path(settings)
    if path is None:
        return
    payload = {
        "schema": 1,
        "pid": os.getpid(),
        "worker_id": worker_id,
        "status": status,
        "mode": "cleanup+ai" if state.valid else "cleanup",
        "ai_state": state.code if state.valid else state.code,
        "heartbeat_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "started_at": started_at.replace(microsecond=0).isoformat(),
        "config_generation": state.config_generation if state.valid else None,
        "bound_user_id": str(state.bound_user_id) if state.valid and state.bound_user_id else None,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass


class HeartbeatThread:
    """Keeps Worker status fresh even while a 120s model call is in progress."""

    def __init__(self, settings: Settings, worker_id: str, started_at: datetime) -> None:
        self._settings = settings
        self._worker_id = worker_id
        self._started_at = started_at
        self._lock = threading.Lock()
        self._state = _invalid("unconfigured")
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="rentmate-worker-heartbeat",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def set_state(self, state: ManagedAIState) -> None:
        with self._lock:
            self._state = state
        write_heartbeat(
            self._settings,
            worker_id=self._worker_id,
            started_at=self._started_at,
            state=state,
        )

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            state = self._state
        write_heartbeat(
            self._settings,
            worker_id=self._worker_id,
            started_at=self._started_at,
            state=state,
            status="stopped",
        )
        self._thread.join(timeout=3.0)

    def _run(self) -> None:
        while not self._stop.wait(_WORKER_HEARTBEAT_INTERVAL_SECONDS):
            with self._lock:
                state = self._state
            write_heartbeat(
                self._settings,
                worker_id=self._worker_id,
                started_at=self._started_at,
                state=state,
            )
