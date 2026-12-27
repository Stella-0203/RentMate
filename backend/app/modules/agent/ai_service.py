"""P3.2-A per-task AI authorization, account binding and local status.

Security boundaries:
- An AgentJob is created by existing business flows without model permission.
  Calling an external model requires an explicit user authorization stored on
  the Job (authorized_at/by/fingerprint/generation).
- Authorization is only accepted from the authenticated normal user who owns
  the Job, and only while the local AI configuration is enabled, has a valid
  DPAPI secret file, and is bound to that exact RentMate user account.
- The Worker must re-check the binding, config generation and content
  fingerprint immediately before invoking a model handler.
- The API never decrypts or returns the API key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.modules.agent import commitments, contract, extract, organize
from app.modules.agent.llm import CALL_TIMEOUT_SECONDS, MAX_CONTEXT_CHARS
from app.modules.agent.models import AgentJob, AiBindingCode, AiInstallation
from app.modules.agent.prompting import PROMPT_VERSION, compose_context_text
from app.modules.archive.context import build_context
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.verification.agent_source import load_contract_context
from app.shared.ai_store import (
    BINDING_CODE_TTL_SECONDS,
    DEFAULT_BASE_URL,
    DEFAULT_MAX_CALLS_PER_JOB,
    DEFAULT_MODEL,
    DEFAULT_PROVIDER,
    AiSettings,
    AiStoreError,
    read_ai_settings,
    secrets_path,
    validate_base_url,
)
from app.shared.errors import AppError

MODEL_TASK_TYPES = frozenset(
    {
        "extract_material",
        "extract_commitments",
        "organize_observation",
        "extract_contract_items",
    }
)
_CLEANUP_TASK = "cleanup_material_file"
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 12
_ACTIVE_STATUS = "active"
_MISSING = "资源不存在"
_WORKER_HEARTBEAT_MAX_AGE_SECONDS = 15.0
_WORKER_BAD_AI_STATES = frozenset(
    {"key_unreadable", "binding_invalid", "config_invalid", "error"}
)


class AuthorizationTargetError(RuntimeError):
    """The target is missing, not owned, changed shape, or no longer eligible."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class BindingResult:
    installation_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    display_name: str
    bound_at: datetime
    rebound: bool


@dataclass(frozen=True)
class AuthorizationResult:
    job_id: uuid.UUID
    task_type: str
    authorized_at: datetime
    replayed: bool


@dataclass(frozen=True)
class AuthorizationSnapshot:
    """Exact authorized input fingerprint plus the SHA-256 of the model input.

    The model input text itself is never stored here; only its one-way hash is
    kept for a final in-memory comparison before the model request is sent.
    """

    fingerprint: str
    model_input_sha256: str


def hash_installation_secret(installation_secret: str) -> str:
    """Reuse the single installation credential hash algorithm."""

    return hashlib.sha256(installation_secret.encode("utf-8")).hexdigest()


def verify_installation_secret(
    installation: AiInstallation | None,
    installation_secret: object,
) -> bool:
    """Constant-time verification against the stored installation secret hash."""

    if installation is None:
        return False
    if not isinstance(installation_secret, str):
        return False
    normalized = installation_secret.strip()
    if not 32 <= len(normalized) <= 256:
        return False
    expected = installation.installation_secret_hash
    if not isinstance(expected, str) or len(expected) != 64:
        return False
    return hmac.compare_digest(expected, hash_installation_secret(normalized))


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _config_dir(settings: Settings) -> Path | None:
    raw = settings.ai_config_dir.strip()
    if raw == "":
        return None
    return Path(raw).expanduser()


def _secrets_file(settings: Settings, config_dir: Path) -> Path:
    explicit = settings.ai_secrets_dir.strip() or None
    return secrets_path(config_dir, explicit)


def _file_digest(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(raw).hexdigest()


def _read_user(db: Session, user_id: uuid.UUID) -> CurrentUser | None:
    row = db.get(User, user_id)
    if row is None:
        return None
    return CurrentUser(
        id=row.id,
        email=row.email,
        display_name=row.display_name,
        role=row.role,
        created_at=row.created_at,
    )


def _parse_payload_uuid(
    payload: dict[str, Any],
    key: str,
    target_id: uuid.UUID,
    *,
    optional: bool = True,
) -> uuid.UUID | None:
    if key not in payload or payload.get(key) is None:
        if optional:
            return None
        raise AuthorizationTargetError("missing_payload_key")
    raw = payload.get(key)
    if not isinstance(raw, str):
        raise AuthorizationTargetError("invalid_payload_uuid")
    try:
        parsed = uuid.UUID(raw)
    except ValueError as exc:
        raise AuthorizationTargetError("invalid_payload_uuid") from exc
    if parsed != target_id:
        raise AuthorizationTargetError("payload_target_mismatch")
    return parsed


def _parse_optional_uuid(payload: dict[str, Any], key: str) -> uuid.UUID | None:
    raw = payload.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise AuthorizationTargetError("invalid_payload_uuid")
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AuthorizationTargetError("invalid_payload_uuid") from exc


def _canonical_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def authorization_snapshot_for_job(
    db: Session,
    user_id: uuid.UUID,
    task_type: str,
    target_type: str,
    target_id: uuid.UUID,
    payload: dict[str, Any],
) -> AuthorizationSnapshot:
    """Hash the exact business input that the model request will contain.

    Returns both the authorization fingerprint and the SHA-256 of the exact
    composed model input. Raises ``AuthorizationTargetError`` when the target
    is missing, foreign, deleted, completed/closed, or the payload disagrees
    with the Job target.
    """

    user = _read_user(db, user_id)
    if user is None or user.role != "user":
        raise AuthorizationTargetError("user_invalid")

    input_sha256 = ""
    evidence: dict[str, Any] = {}

    def begin(caller: str) -> None:
        nonlocal input_sha256, evidence
        input_sha256 = hashlib.sha256(caller.encode("utf-8")).hexdigest()
        evidence = {
            "task_type": task_type,
            "prompt_version": PROMPT_VERSION,
            "target_id": str(target_id),
            "model_input_sha256": input_sha256,
        }

    def snapshot() -> AuthorizationSnapshot:
        return AuthorizationSnapshot(
            fingerprint=_canonical_hash(evidence),
            model_input_sha256=input_sha256,
        )

    if task_type == "extract_material":
        if target_type != "material":
            raise AuthorizationTargetError("target_type_mismatch")
        _parse_payload_uuid(payload, "material_id", target_id)
        property_id = _parse_optional_uuid(payload, "property_id")
        try:
            context = build_context(db, user, target_id, property_id=property_id)
        except AppError as exc:
            raise AuthorizationTargetError("material_unavailable") from exc
        if not context.text_present or not context.text or len(context.property_ids) != 1:
            raise AuthorizationTargetError("material_unavailable")
        caller = compose_context_text("extract_material", extract.caller_text(context))
        begin(caller)
        evidence["property_ids"] = [str(item) for item in context.property_ids]
        return snapshot()

    if task_type == "extract_commitments":
        if target_type != "communication_version":
            raise AuthorizationTargetError("target_type_mismatch")
        _parse_payload_uuid(
            payload, "communication_version_id", target_id, optional=True
        )
        loaded = commitments.load_communication_context(db, user, target_id)
        if loaded is None:
            raise AuthorizationTargetError("communication_version_unavailable")
        caller = compose_context_text("extract_commitments", commitments.caller_text(loaded))
        begin(caller)
        return snapshot()

    if task_type == "organize_observation":
        if target_type != "viewing_record":
            raise AuthorizationTargetError("target_type_mismatch")
        _parse_payload_uuid(payload, "viewing_record_id", target_id, optional=True)
        from app.modules.agent import organize as organize_module

        loaded_view = organize_module.load_viewing_context(db, user, target_id)
        if loaded_view is None:
            raise AuthorizationTargetError("viewing_unavailable")
        record, values = loaded_view
        caller = compose_context_text(
            "organize_observation", organize_module.model_text(record, values)
        )
        begin(caller)
        evidence["property_id"] = str(record.property_id)
        evidence["observation_ids"] = [str(item.id) for item in record.observations]
        return snapshot()

    if task_type == "extract_contract_items":
        if target_type != "verification_task":
            raise AuthorizationTargetError("target_type_mismatch")
        _parse_payload_uuid(payload, "verification_task_id", target_id, optional=True)
        from app.modules.agent import contract as contract_module

        loaded_contract = load_contract_context(db, user, target_id)
        if loaded_contract is None:
            raise AuthorizationTargetError("verification_task_unavailable")
        caller = compose_context_text(
            "extract_contract_items", contract_module.model_text(loaded_contract)
        )
        begin(caller)
        return snapshot()

    raise AuthorizationTargetError("unsupported_task_type")


def authorization_fingerprint_for_job(
    db: Session,
    user_id: uuid.UUID,
    task_type: str,
    target_type: str,
    target_id: uuid.UUID,
    payload: dict[str, Any],
) -> str:
    """Backward-compatible fingerprint accessor used by authorization flow."""

    return authorization_snapshot_for_job(
        db, user_id, task_type, target_type, target_id, payload
    ).fingerprint


def authorization_fingerprint_for_record(
    db: Session,
    job: AgentJob,
) -> str:
    """Compute the current fingerprint for a persisted AgentJob row."""

    payload = job.payload if isinstance(job.payload, dict) else {}
    return authorization_fingerprint_for_job(
        db,
        job.user_id,
        job.task_type,
        job.target_type,
        job.target_id,
        payload,
    )


def _normalize_code(raw: str) -> str:
    return "".join(ch for ch in raw.strip().upper() if ch not in {"-", " ", "\t"})


def _hash_code(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _generate_code() -> str:
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
    return f"{raw[0:4]}-{raw[4:8]}-{raw[8:12]}"


def create_binding_code(
    db: Session,
    actor: CurrentUser,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    """Create one short-lived single-use code for an authenticated normal user."""

    if actor.role != "user":
        raise AppError("OVERREACH", _MISSING)
    moment = _now(now)
    db.execute(
        AiBindingCode.__table__.update()
        .where(
            AiBindingCode.user_id == actor.id,
            AiBindingCode.consumed_at.is_(None),
        )
        .values(consumed_at=moment)
    )
    code = _generate_code()
    expires_at = moment + timedelta(seconds=BINDING_CODE_TTL_SECONDS)
    db.add(
        AiBindingCode(
            id=uuid.uuid4(),
            user_id=actor.id,
            code_hash=_hash_code(_normalize_code(code)),
            expires_at=expires_at,
            created_at=moment,
        )
    )
    db.flush()
    return code, expires_at


def claim_binding(
    db: Session,
    *,
    code: str,
    installation_id: str,
    installation_secret: str,
    confirm_rebind: bool = False,
    now: datetime | None = None,
) -> BindingResult:
    """Consume a one-time code and bind one local installation to its user."""

    normalized = _normalize_code(code)
    if (
        len(normalized) != _CODE_LENGTH
        or any(ch not in _CODE_ALPHABET for ch in normalized)
    ):
        raise AppError("VALIDATION_FAILED", "绑定码无效或已过期")
    try:
        installation_uuid = uuid.UUID(installation_id.strip())
    except (ValueError, AttributeError) as exc:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": "installation_id", "issue": "invalid"}]) from exc
    secret = installation_secret.strip() if isinstance(installation_secret, str) else ""
    if not 32 <= len(secret) <= 256:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": "installation_secret", "issue": "invalid"}])

    moment = _now(now)
    code_row = db.scalar(
        select(AiBindingCode)
        .where(AiBindingCode.code_hash == _hash_code(normalized))
        .with_for_update()
    )
    if (
        code_row is None
        or code_row.consumed_at is not None
        or code_row.expires_at <= moment
    ):
        raise AppError("VALIDATION_FAILED", "绑定码无效或已过期")
    user = db.get(User, code_row.user_id)
    if user is None or user.role != "user" or user.status != _ACTIVE_STATUS:
        raise AppError("VALIDATION_FAILED", "绑定码无效或已过期")

    secret_hash = hash_installation_secret(secret)
    installation = db.scalar(
        select(AiInstallation)
        .where(AiInstallation.installation_id == installation_uuid)
        .with_for_update()
    )
    rebound = False
    if installation is not None:
        if not verify_installation_secret(installation, secret):
            raise AppError("STATE_ILLEGAL", "安装标识校验失败")
        if installation.user_id != user.id and not confirm_rebind:
            previous = db.get(User, installation.user_id)
            details: dict[str, Any] = {
                "field": "confirm_rebind",
                "issue": "required",
            }
            if previous is not None:
                details["current_bound_user"] = {
                    "display_name": previous.display_name,
                    "email": previous.email,
                }
            raise AppError("STATE_ILLEGAL", "更换绑定账号需要明确确认", details=details)
        rebound = installation.user_id != user.id
        installation.user_id = user.id
        installation.bound_at = moment
        installation.updated_at = moment
    else:
        installation = AiInstallation(
            installation_id=installation_uuid,
            user_id=user.id,
            installation_secret_hash=secret_hash,
            bound_at=moment,
            updated_at=moment,
        )
        db.add(installation)
    code_row.consumed_at = moment
    db.flush()
    return BindingResult(
        installation_id=installation_uuid,
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        bound_at=moment,
        rebound=rebound,
    )


def _worker_status(config_dir: Path, now: datetime) -> dict[str, Any]:
    heartbeat_path = config_dir.expanduser().resolve().parent / "runtime" / "worker-heartbeat.json"
    base: dict[str, Any] = {
        "running": False,
        "status": "unavailable",
        "heartbeat_at": None,
        "mode": None,
        "ai_state": None,
    }
    try:
        raw = heartbeat_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return base
    if not isinstance(data, dict):
        return base
    heartbeat_at = data.get("heartbeat_at")
    mode = data.get("mode") if isinstance(data.get("mode"), str) else None
    ai_state = data.get("ai_state") if isinstance(data.get("ai_state"), str) else None
    if not isinstance(heartbeat_at, str) or heartbeat_at == "":
        return {**base, "mode": mode, "ai_state": ai_state}
    try:
        parsed = datetime.fromisoformat(heartbeat_at.replace("Z", "+00:00"))
    except ValueError:
        return {**base, "mode": mode, "ai_state": ai_state}
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    age = (now - parsed).total_seconds()
    age = max(0.0, age)
    if data.get("status") != "running":
        return {
            "running": False,
            "status": "stopped",
            "heartbeat_at": heartbeat_at,
            "mode": mode,
            "ai_state": ai_state,
        }
    if age <= _WORKER_HEARTBEAT_MAX_AGE_SECONDS:
        return {
            "running": True,
            "status": "running",
            "heartbeat_at": heartbeat_at,
            "mode": mode,
            "ai_state": ai_state,
        }
    return {
        "running": False,
        "status": "stale",
        "heartbeat_at": heartbeat_at,
        "mode": mode,
        "ai_state": ai_state,
    }


def _installation_for_settings(
    db: Session, ai_settings: AiSettings
) -> tuple[AiInstallation | None, User | None]:
    try:
        installation_id = uuid.UUID(ai_settings.installation_id)
    except ValueError:
        return None, None
    installation = db.get(AiInstallation, installation_id)
    if installation is None:
        return None, None
    user = db.get(User, installation.user_id)
    return installation, user


def _key_state(
    settings: Settings, config_dir: Path, ai_settings: AiSettings
) -> tuple[bool, str]:
    """Return (ok, status) without decrypting or exposing the key."""

    if not ai_settings.key_configured:
        return False, "not_configured"
    secrets_file = _secrets_file(settings, config_dir)
    if not secrets_file.is_file():
        return False, "missing"
    if ai_settings.secrets_digest is None:
        return False, "digest_missing"
    if _file_digest(secrets_file) != ai_settings.secrets_digest:
        return False, "digest_mismatch"
    return True, "ok"


def read_local_ai_status(
    db: Session,
    settings: Settings,
    current_user: CurrentUser,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return safe local AI configuration, binding and Worker status."""

    moment = _now(now)
    config_dir = _config_dir(settings)
    ai_settings: AiSettings | None = None
    settings_error: str | None = None
    if config_dir is not None:
        try:
            ai_settings = read_ai_settings(config_dir)
        except AiStoreError as exc:
            settings_error = exc.code
    worker = (
        _worker_status(config_dir, moment)
        if config_dir is not None
        else {
            "running": False,
            "status": "unavailable",
            "heartbeat_at": None,
            "mode": None,
            "ai_state": None,
        }
    )
    eligible = current_user.role == "user"
    base: dict[str, Any] = {
        "configured": False,
        "enabled": False,
        "provider": DEFAULT_PROVIDER,
        "model": "",
        "key_configured": False,
        "installation_id": None,
        "bound": False,
        "bound_to_current_user": False,
        "bound_user": None,
        "state": "unconfigured" if eligible else "ineligible",
        "config_generation": None,
        "max_calls_per_job": DEFAULT_MAX_CALLS_PER_JOB,
        "timeout_seconds": int(CALL_TIMEOUT_SECONDS),
        "max_context_chars": MAX_CONTEXT_CHARS,
        "worker": worker,
    }
    if settings_error is not None:
        base["state"] = "config_error"
        return base
    if ai_settings is None:
        return base

    key_ok, _key_status = _key_state(settings, config_dir, ai_settings)
    installation, bound_user = _installation_for_settings(db, ai_settings)
    local_binding_ok = (
        installation is not None
        and bound_user is not None
        and bound_user.role == "user"
        and bound_user.status == _ACTIVE_STATUS
        and ai_settings.bound_user_id == str(installation.user_id)
    )
    bound_to_current = (
        eligible
        and local_binding_ok
        and installation is not None
        and installation.user_id == current_user.id
    )
    base.update(
        {
            "configured": bool(ai_settings.key_configured and key_ok),
            "enabled": ai_settings.enabled,
            "provider": ai_settings.provider or DEFAULT_PROVIDER,
            "model": ai_settings.model,
            "key_configured": ai_settings.key_configured,
            "installation_id": ai_settings.installation_id,
            "bound": bool(local_binding_ok),
            "bound_to_current_user": bool(bound_to_current),
            "bound_user": (
                {
                    "display_name": bound_user.display_name,
                    "email": bound_user.email,
                }
                if bound_to_current and bound_user is not None
                else None
            ),
            "config_generation": ai_settings.config_generation,
            "max_calls_per_job": ai_settings.max_calls_per_job,
        }
    )
    if not eligible:
        base["state"] = "ineligible"
    elif not ai_settings.key_configured:
        base["state"] = "unconfigured"
    elif not key_ok:
        base["state"] = "config_error"
    elif not ai_settings.enabled:
        base["state"] = "disabled"
    elif not bound_to_current:
        base["state"] = "unauthorized"
    elif worker["running"] and worker.get("ai_state") in _WORKER_BAD_AI_STATES:
        base["state"] = "config_error"
    elif not worker["running"]:
        base["state"] = "worker_unavailable"
    else:
        base["state"] = "ready"
    return base


def _require_ready_config(
    db: Session,
    settings: Settings,
    user: CurrentUser,
) -> AiSettings:
    if user.role != "user":
        raise AppError("OVERREACH", _MISSING)
    config_dir = _config_dir(settings)
    if config_dir is None:
        raise AppError(
            "STATE_ILLEGAL",
            "尚未完成智能识别配置，请运行 ConfigureAI.bat 配置 API Key",
        )
    try:
        ai_settings = read_ai_settings(config_dir)
    except AiStoreError as exc:
        raise AppError(
            "STATE_ILLEGAL",
            "智能识别配置不可用，请运行 ConfigureAI.bat 检查配置",
        ) from exc
    if ai_settings is None or not ai_settings.key_configured:
        raise AppError(
            "STATE_ILLEGAL",
            "尚未完成智能识别配置，请运行 ConfigureAI.bat 配置 API Key",
        )
    if (
        ai_settings.provider.strip().lower() != DEFAULT_PROVIDER
        or not ai_settings.model.strip()
        or not validate_base_url(ai_settings.base_url)
    ):
        raise AppError(
            "STATE_ILLEGAL",
            "智能识别配置不可用，请运行 ConfigureAI.bat 检查配置",
        )
    key_ok, _key_status = _key_state(settings, config_dir, ai_settings)
    if not key_ok:
        raise AppError(
            "STATE_ILLEGAL",
            "智能识别密钥不可用，请运行 ConfigureAI.bat 重新保存密钥",
        )
    if not ai_settings.enabled:
        raise AppError(
            "STATE_ILLEGAL",
            "智能识别已关闭，请运行 ConfigureAI.bat 开启智能识别",
        )
    installation, bound_user = _installation_for_settings(db, ai_settings)
    if (
        installation is None
        or bound_user is None
        or bound_user.role != "user"
        or bound_user.status != _ACTIVE_STATUS
        or ai_settings.bound_user_id != str(installation.user_id)
        or installation.user_id != user.id
    ):
        raise AppError(
            "STATE_ILLEGAL",
            "当前账号未绑定此智能识别配置",
        )
    worker = _worker_status(config_dir, _now())
    if worker["running"] and worker.get("ai_state") in _WORKER_BAD_AI_STATES:
        raise AppError(
            "STATE_ILLEGAL",
            "智能识别配置不可用，请运行 ConfigureAI.bat 检查配置",
        )
    return ai_settings


def authorize_job(
    db: Session,
    settings: Settings,
    actor: CurrentUser,
    job_id: uuid.UUID,
    now: datetime | None = None,
) -> AuthorizationResult:
    """Persist explicit user authorization for one owned queued model Job."""

    if actor.role != "user":
        raise AppError("OVERREACH", _MISSING)
    moment = _now(now)
    job = db.scalar(
        select(AgentJob)
        .where(AgentJob.id == job_id, AgentJob.user_id == actor.id)
        .with_for_update()
    )
    if job is None:
        raise AppError("OVERREACH", _MISSING)
    if job.task_type not in MODEL_TASK_TYPES:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "task_type", "issue": "unsupported"}],
        )
    if job.status == "running":
        raise AppError("STATE_ILLEGAL", "任务正在执行中")
    if job.status != "queued":
        raise AppError("STATE_ILLEGAL", "任务已结束，不能重复授权")

    ai_settings = _require_ready_config(db, settings, actor)
    payload = job.payload if isinstance(job.payload, dict) else {}
    try:
        fingerprint = authorization_fingerprint_for_job(
            db,
            actor.id,
            job.task_type,
            job.target_type,
            job.target_id,
            payload,
        )
    except AuthorizationTargetError as exc:
        raise AppError(
            "STATE_ILLEGAL",
            "任务目标已失效，无法授权智能识别",
        ) from exc

    same_existing = (
        job.authorized_at is not None
        and job.authorized_by == actor.id
        and job.authorization_fingerprint == fingerprint
        and job.authorization_generation == ai_settings.config_generation
    )
    if same_existing:
        if job.authorized_at is None:
            raise AppError("STATE_ILLEGAL", "任务授权状态异常")
        return AuthorizationResult(
            job_id=job.id,
            task_type=job.task_type,
            authorized_at=job.authorized_at,
            replayed=True,
        )
    job.authorized_at = moment
    job.authorized_by = actor.id
    job.authorization_fingerprint = fingerprint
    job.authorization_generation = ai_settings.config_generation
    db.flush()
    return AuthorizationResult(
        job_id=job.id,
        task_type=job.task_type,
        authorized_at=moment,
        replayed=False,
    )
