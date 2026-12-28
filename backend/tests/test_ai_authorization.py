"""P3.2-A per-task AI authorization, account binding, claim and API tests.

All API keys are synthetic fake strings stored in a temp directory via DPAPI /
file test setup; no external model service is called.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.session import create_db_engine, create_session_factory
from app.modules.agent import ai_service
from app.modules.agent.budget import PostgresJobCallBudget
from app.modules.agent.commitments import M06CommunicationSource, make_extract_commitments_handler
from app.modules.agent.contract import FORMAL_CONTRACT_DEFINITIONS, make_extract_contract_items_handler
from app.modules.agent.extract import make_extract_material_handler
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.managed_runtime import (
    make_managed_request_guard,
)
from app.modules.agent.organize import make_organize_observation_handler
from app.modules.communication.models import CommunicationVersion
from app.modules.communication.queries import CommunicationQuery
from app.modules.communication.schemas import CommunicationCreate
from app.modules.communication.service import create_communication
from app.modules.verification import service as verification_service
from app.modules.verification.agent_source import M08ContractSource
from app.modules.viewing.models import ViewingObservation
from app.modules.viewing.schemas import ObservationCreate
from app.modules.viewing.service import ChecklistSnapshot, add_observation, create_viewing
from app.modules.agent.ai_api import router as ai_router
from app.modules.agent.api import router as job_router
from app.modules.agent.execution import HandlerResult, execute_claimed
from app.modules.agent.jobs import ClaimedJob, claim, enqueue, reap_expired
from app.modules.agent.managed_runtime import (
    load_managed_state,
    make_managed_preflight,
)
from app.worker_main import register_worker_handlers, run_managed_iteration
from app.modules.agent.models import AgentJob, AiBindingCode, AiInstallation
from app.modules.archive.item_models import InformationItem
from app.modules.archive.models import Material, MaterialLink
from app.modules.identity.api import get_current_user
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.shared import ai_store
from app.shared.errors import AppError, register_exception_handlers

_PREFIX = "p32a-"
_FAKE_KEY = "sk-synthetic-p32a-ai-test-key"
# Keep the fixture clock ahead of wall time: Postgres now() drives lease/budget
# fencing and claim_binding uses wall time when tests omit ``now``.
_NOW = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)


def _purge(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        session.execute(
            text("SELECT set_config('rentmate.history_maintenance', 'on', true)")
        )
        session.execute(
            text(
                "DELETE FROM ai_binding_codes WHERE user_id IN "
                "(SELECT id FROM users WHERE email LIKE :p)"
            ),
            {"p": f"{_PREFIX}%"},
        )
        session.execute(
            text(
                "DELETE FROM ai_installations WHERE user_id IN "
                "(SELECT id FROM users WHERE email LIKE :p)"
            ),
            {"p": f"{_PREFIX}%"},
        )
        session.execute(
            text(
                "DELETE FROM agent_jobs WHERE user_id IN "
                "(SELECT id FROM users WHERE email LIKE :p)"
            ),
            {"p": f"{_PREFIX}%"},
        )
        user_plans = (
            "(SELECT id FROM rental_plans WHERE user_id IN "
            "(SELECT id FROM users WHERE email LIKE :p))"
        )
        user_properties = (
            "(SELECT id FROM properties WHERE plan_id IN " + user_plans + ")"
        )
        for statement in (
            "DELETE FROM verification_items WHERE task_id IN "
            "(SELECT id FROM verification_tasks WHERE property_id IN "
            + user_properties
            + ")",
            "DELETE FROM verification_tasks WHERE property_id IN " + user_properties,
            "DELETE FROM communication_versions WHERE record_id IN "
            "(SELECT id FROM communication_records WHERE property_id IN "
            + user_properties
            + ")",
            "DELETE FROM communication_records WHERE property_id IN " + user_properties,
            "DELETE FROM viewing_observations WHERE viewing_record_id IN "
            "(SELECT id FROM viewing_records WHERE property_id IN "
            + user_properties
            + ")",
            "DELETE FROM viewing_records WHERE property_id IN " + user_properties,
            "DELETE FROM information_items WHERE property_id IN " + user_properties,
            "DELETE FROM material_links WHERE material_id IN "
            "(SELECT id FROM materials WHERE plan_id IN " + user_plans + ")",
        ):
            session.execute(text(statement), {"p": f"{_PREFIX}%"})
        session.execute(
            text(
                "DELETE FROM materials WHERE plan_id IN "
                "(SELECT id FROM rental_plans WHERE user_id IN "
                "(SELECT id FROM users WHERE email LIKE :p))"
            ),
            {"p": f"{_PREFIX}%"},
        )
        session.execute(
            text(
                "DELETE FROM properties WHERE plan_id IN "
                "(SELECT id FROM rental_plans WHERE user_id IN "
                "(SELECT id FROM users WHERE email LIKE :p))"
            ),
            {"p": f"{_PREFIX}%"},
        )
        session.execute(
            text(
                "DELETE FROM rental_plans WHERE user_id IN "
                "(SELECT id FROM users WHERE email LIKE :p)"
            ),
            {"p": f"{_PREFIX}%"},
        )
        session.execute(text("DELETE FROM users WHERE email LIKE :p"), {"p": f"{_PREFIX}%"})
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    session_factory = create_session_factory(engine)
    _purge(session_factory)
    try:
        yield session_factory
    finally:
        _purge(session_factory)
        engine.dispose()


@contextmanager
def _tx(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _make_user(
    factory: sessionmaker[Session],
    *,
    role: str = "user",
    status: str = "active",
) -> uuid.UUID:
    user_id = uuid.uuid4()
    with _tx(factory) as session:
        session.add(
            User(
                id=user_id,
                email=f"{_PREFIX}{role}-{user_id.hex}@example.com",
                password_hash="not-used",
                display_name=f"{role}-{user_id.hex[:6]}",
                role=role,
                status=status,
            )
        )
    return user_id


def _current(factory: sessionmaker[Session], user_id: uuid.UUID) -> CurrentUser:
    session = factory()
    try:
        row = session.get(User, user_id)
        assert row is not None
        return CurrentUser(
            id=row.id,
            email=row.email,
            display_name=row.display_name,
            role=row.role,
            created_at=row.created_at,
        )
    finally:
        session.close()


def _material_world(
    factory: sessionmaker[Session], user_id: uuid.UUID, text_value: str = "月租金4500元"
) -> tuple[uuid.UUID, uuid.UUID]:
    with _tx(factory) as session:
        plan = RentalPlan(user_id=user_id, name=f"plan-{uuid.uuid4().hex[:8]}")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        session.add(prop)
        session.flush()
        material = Material(
            plan_id=plan.id,
            title="note.txt",
            material_type="text",
            origin="upload",
            content_text=text_value,
            parsed_text=text_value,
            mime_type="text/plain",
            byte_size=len(text_value.encode("utf-8")),
            parse_status="parsed",
            uploaded_by=user_id,
        )
        session.add(material)
        session.flush()
        session.add(
            MaterialLink(
                material_id=material.id,
                target_type="property",
                target_id=prop.id,
                linked_by=user_id,
            )
        )
        return material.id, prop.id


def _base_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": os.environ["DATABASE_URL"],
        "storage_dir": str(tmp_path / "uploads"),
        "allowed_origins": "http://testserver",
        "ai_config_dir": str(tmp_path / "config"),
        "ai_secrets_dir": str(tmp_path / "secrets"),
        "llm_enabled": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _write_heartbeat(
    tmp_path: Path,
    *,
    state: str = "ready",
    status: str = "running",
    age_seconds: float = 0.0,
) -> Path:
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    heartbeat_at = (
        datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    ).replace(microsecond=0).isoformat()
    path = runtime / "worker-heartbeat.json"
    path.write_text(
        json.dumps(
            {
                "schema": 1,
                "pid": os.getpid(),
                "worker_id": "worker-test",
                "status": status,
                "mode": "cleanup+ai" if state == "ready" else "cleanup",
                "ai_state": state,
                "heartbeat_at": heartbeat_at,
                "started_at": heartbeat_at,
                "config_generation": None,
                "bound_user_id": None,
            }
        ),
        encoding="utf-8",
    )
    return path


def _create_local_config(
    factory: sessionmaker[Session],
    tmp_path: Path,
    user_id: uuid.UUID,
    *,
    enabled: bool = True,
    bind: bool = True,
    write_heartbeat: bool = False,
) -> tuple[Settings, ai_store.AiSettings, dict[str, object]]:
    settings = _base_settings(tmp_path)
    config_dir = Path(settings.ai_config_dir)
    secrets_file = ai_store.secrets_path(config_dir, settings.ai_secrets_dir)
    blob = ai_store.new_secrets_blob(api_key=_FAKE_KEY)
    ai_store.save_secrets(secrets_file, blob)
    digest = hashlib.sha256(secrets_file.read_bytes()).hexdigest()
    installation_id = uuid.uuid4()
    ai_settings = ai_store.AiSettings.from_dict(
        {
            **ai_store.new_ai_settings(
                installation_id=str(installation_id),
                enabled=enabled,
                key_configured=True,
                secrets_digest=digest,
            ).to_dict(),
        }
    )
    ai_store.write_ai_settings(config_dir, ai_settings)
    if bind:
        actor = _current(factory, user_id)
        with _tx(factory) as session:
            code, _expires = ai_service.create_binding_code(session, actor)
        with _tx(factory) as session:
            result = ai_service.claim_binding(
                session,
                code=code,
                installation_id=str(installation_id),
                installation_secret=blob["installation_secret"],
            )
        ai_settings = ai_store.AiSettings.from_dict(
            {
                **ai_settings.to_dict(),
                "bound_user_id": str(result.user_id),
                "bound_email": result.email,
                "bound_display_name": result.display_name,
                "bound_at": result.bound_at.isoformat(),
            }
        )
        ai_store.write_ai_settings(config_dir, ai_settings)
    if write_heartbeat:
        _write_heartbeat(tmp_path)
    return settings, ai_settings, blob


def _enqueue_material_job(
    factory: sessionmaker[Session],
    user_id: uuid.UUID,
    material_id: uuid.UUID,
    key: str | None = None,
) -> uuid.UUID:
    with _tx(factory) as session:
        result = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material_id,
            user_id=user_id,
            enqueue_key=key or f"{_PREFIX}{uuid.uuid4().hex}",
            payload={"material_id": str(material_id)},
        )
    return result.id


def _enqueue_cleanup_job(
    factory: sessionmaker[Session],
    user_id: uuid.UUID,
    material_id: uuid.UUID,
    key: str | None = None,
) -> uuid.UUID:
    with _tx(factory) as session:
        result = enqueue(
            session,
            task_type="cleanup_material_file",
            target_type="material",
            target_id=material_id,
            user_id=user_id,
            enqueue_key=key or f"{_PREFIX}cleanup-{uuid.uuid4().hex}",
            payload={"material_id": str(material_id), "storage_key": None},
        )
    return result.id


def test_binding_code_single_use_hash_and_rebind_confirmation(
    factory: sessionmaker[Session],
) -> None:
    first = _current(factory, _make_user(factory))
    second = _current(factory, _make_user(factory))
    admin = _current(factory, _make_user(factory, role="admin"))

    with _tx(factory) as session:
        code, expires_at = ai_service.create_binding_code(session, first, now=_NOW)
        assert expires_at == _NOW + timedelta(seconds=300)
        normalized = code.replace("-", "")
        assert len(normalized) == 12
        stored = session.scalar(
            text("SELECT code_hash FROM ai_binding_codes WHERE code_hash = :h"),
            {"h": hashlib.sha256(normalized.encode()).hexdigest()},
        )
        assert stored == hashlib.sha256(normalized.encode()).hexdigest()
        plaintext_hits = session.execute(
            text("SELECT count(*) FROM ai_binding_codes WHERE code_hash = :c"),
            {"c": code},
        ).scalar_one()
        assert plaintext_hits == 0
    with pytest.raises(AppError) as admin_error:
        with _tx(factory) as session:
            ai_service.create_binding_code(session, admin)
    assert admin_error.value.code == "OVERREACH"

    installation_id = str(uuid.uuid4())
    secret = "s" * 64
    with _tx(factory) as session:
        result = ai_service.claim_binding(
            session,
            code=code,
            installation_id=installation_id,
            installation_secret=secret,
            now=_NOW + timedelta(seconds=1),
        )
    assert result.user_id == first.id
    assert result.rebound is False
    with factory() as session:
        row = session.get(AiInstallation, uuid.UUID(installation_id))
        assert row is not None
        assert row.user_id == first.id
        assert row.installation_secret_hash == hashlib.sha256(secret.encode()).hexdigest()
        assert secret not in row.installation_secret_hash
        consumed = session.scalar(
            text("SELECT consumed_at FROM ai_binding_codes WHERE code_hash = :h"),
            {"h": hashlib.sha256(normalized.encode()).hexdigest()},
        )
        assert consumed is not None
    # Reusing a consumed code fails.
    with pytest.raises(AppError) as reused:
        with _tx(factory) as session:
            ai_service.claim_binding(
                session,
                code=code,
                installation_id=installation_id,
                installation_secret=secret,
            )
    assert reused.value.code == "VALIDATION_FAILED"
    # Wrong secret cannot overwrite the binding even with a fresh code.
    with _tx(factory) as session:
        second_code, _ = ai_service.create_binding_code(session, second, now=_NOW)
    with pytest.raises(AppError) as wrong_secret:
        with _tx(factory) as session:
            ai_service.claim_binding(
                session,
                code=second_code,
                installation_id=installation_id,
                installation_secret="x" * 64,
            )
    assert wrong_secret.value.code == "STATE_ILLEGAL"
    # Rebind requires explicit confirmation and reports the current user safely.
    with pytest.raises(AppError) as rebind_required:
        with _tx(factory) as session:
            ai_service.claim_binding(
                session,
                code=second_code,
                installation_id=installation_id,
                installation_secret=secret,
                now=_NOW + timedelta(seconds=2),
            )
    assert rebind_required.value.code == "STATE_ILLEGAL"
    details = rebind_required.value.details
    assert isinstance(details, dict)
    assert details.get("field") == "confirm_rebind"
    assert details.get("issue") == "required"
    assert details["current_bound_user"]["email"] == first.email
    # The failed attempt must not consume the code; explicit confirmation rebinds.
    with _tx(factory) as session:
        rebound = ai_service.claim_binding(
            session,
            code=second_code,
            installation_id=installation_id,
            installation_secret=secret,
            confirm_rebind=True,
            now=_NOW + timedelta(seconds=3),
        )
    assert rebound.user_id == second.id
    assert rebound.rebound is True
    with factory() as session:
        row = session.get(AiInstallation, uuid.UUID(installation_id))
        assert row is not None and row.user_id == second.id

    # Expired code fails closed.
    with _tx(factory) as session:
        expired_code, _ = ai_service.create_binding_code(session, first, now=_NOW)
    with pytest.raises(AppError) as expired:
        with _tx(factory) as session:
            ai_service.claim_binding(
                session,
                code=expired_code,
                installation_id=str(uuid.uuid4()),
                installation_secret=secret,
                now=_NOW + timedelta(seconds=301),
            )
    assert expired.value.code == "VALIDATION_FAILED"


def test_status_reports_config_binding_worker_and_never_leaks_key(
    factory: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id = _make_user(factory)
    actor = _current(factory, user_id)
    admin = _current(factory, _make_user(factory, role="admin"))
    other = _current(factory, _make_user(factory))

    settings = _base_settings(tmp_path / "empty")
    with factory() as session:
        initial = ai_service.read_local_ai_status(session, settings, actor, now=_NOW)
        admin_status = ai_service.read_local_ai_status(session, settings, admin, now=_NOW)
    assert initial["state"] == "unconfigured"
    assert initial["configured"] is False
    assert initial["bound_to_current_user"] is False
    assert admin_status["state"] == "ineligible"

    config_home = tmp_path / "ready"
    ready_settings, ai_settings, _blob = _create_local_config(
        factory, config_home, user_id, write_heartbeat=True
    )
    with factory() as session:
        ready = ai_service.read_local_ai_status(
            session, ready_settings, actor, now=datetime.now(timezone.utc)
        )
        other_status = ai_service.read_local_ai_status(
            session, ready_settings, other, now=datetime.now(timezone.utc)
        )
    assert ready["state"] == "ready"
    assert ready["configured"] is True
    assert ready["enabled"] is True
    assert ready["bound"] is True
    assert ready["bound_to_current_user"] is True
    assert ready["bound_user"]["email"] == actor.email
    assert ready["config_generation"] == ai_settings.config_generation
    assert ready["max_calls_per_job"] == 1
    assert ready["timeout_seconds"] == 120
    assert ready["max_context_chars"] == 64000
    assert ready["worker"]["running"] is True
    serialized = json.dumps(ready, ensure_ascii=False)
    assert _FAKE_KEY not in serialized
    assert "api_key" not in ready
    assert other_status["state"] == "unauthorized"
    assert other_status["bound_to_current_user"] is False
    assert other_status["bound_user"] is None

    # Stale heartbeat is reported as worker unavailable, not ready.
    _write_heartbeat(config_home, age_seconds=60)
    with factory() as session:
        stale = ai_service.read_local_ai_status(session, ready_settings, actor)
    assert stale["state"] == "worker_unavailable"
    assert stale["worker"]["running"] is False
    assert stale["worker"]["status"] == "stale"

    # Disabled config and unreadable secret file are distinct fail-closed states.
    ai_store.write_ai_settings(
        Path(ready_settings.ai_config_dir),
        ai_store.AiSettings.from_dict({**ai_settings.to_dict(), "enabled": False}),
    )
    with factory() as session:
        disabled = ai_service.read_local_ai_status(session, ready_settings, actor)
    assert disabled["state"] == "disabled"
    ai_store.write_ai_settings(Path(ready_settings.ai_config_dir), ai_settings)
    secrets_file = ai_store.secrets_path(
        Path(ready_settings.ai_config_dir), ready_settings.ai_secrets_dir
    )
    secrets_file.write_bytes(b"corrupt")
    with factory() as session:
        corrupt = ai_service.read_local_ai_status(session, ready_settings, actor)
    assert corrupt["state"] == "config_error"
    secrets_file.unlink()
    with factory() as session:
        missing = ai_service.read_local_ai_status(session, ready_settings, actor)
    assert missing["state"] == "config_error"

    bad_dir = tmp_path / "bad-settings"
    bad_dir.mkdir(parents=True)
    (bad_dir / "ai-settings.json").write_text("{broken", encoding="utf-8")
    bad_settings = _base_settings(
        tmp_path / "bad-home",
        ai_config_dir=str(bad_dir),
        ai_secrets_dir=str(tmp_path / "bad-home" / "secrets"),
    )
    with factory() as session:
        bad = ai_service.read_local_ai_status(session, bad_settings, actor)
    assert bad["state"] == "config_error"


def test_authorize_job_enforces_owner_role_status_generation_and_replay(
    factory: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id = _make_user(factory)
    actor = _current(factory, user_id)
    other = _current(factory, _make_user(factory))
    admin = _current(factory, _make_user(factory, role="admin"))
    material_id, _property_id = _material_world(factory, user_id)
    settings, ai_settings, _blob = _create_local_config(factory, tmp_path, user_id)
    job_id = _enqueue_material_job(factory, user_id, material_id)
    cleanup_id = _enqueue_cleanup_job(factory, user_id, material_id)

    with factory() as session:
        with pytest.raises(AppError) as cleanup_error:
            ai_service.authorize_job(session, settings, actor, cleanup_id)
        assert cleanup_error.value.code == "VALIDATION_FAILED"
        session.rollback()

    with factory() as session:
        with pytest.raises(AppError) as other_error:
            ai_service.authorize_job(session, settings, other, job_id)
        assert other_error.value.code == "OVERREACH"
        session.rollback()
        with pytest.raises(AppError) as admin_error:
            ai_service.authorize_job(session, settings, admin, job_id)
        assert admin_error.value.code == "OVERREACH"
        session.rollback()

    with factory() as session:
        result = ai_service.authorize_job(session, settings, actor, job_id, now=_NOW)
        session.commit()
        assert result.replayed is False
        row = session.get(AgentJob, job_id)
        assert row is not None
        assert row.status == "queued"
        assert row.authorized_by == user_id
        assert row.authorized_at is not None
        assert row.authorization_generation == ai_settings.config_generation
        assert row.authorization_fingerprint is not None
        assert len(row.authorization_fingerprint) == 64
        first_fingerprint = row.authorization_fingerprint
        first_at = row.authorized_at

    # Replay with identical content/configuration is idempotent.
    with factory() as session:
        replay = ai_service.authorize_job(session, settings, actor, job_id, now=_NOW)
        session.commit()
        assert replay.replayed is True
        assert replay.authorized_at == first_at

    # Editing the business content changes the fingerprint and requires reauthorization.
    with _tx(factory) as session:
        material = session.get(Material, material_id)
        assert material is not None
        material.parsed_text = "月租金4700元"
        material.content_text = "月租金4700元"
    with factory() as session:
        reauthorized = ai_service.authorize_job(session, settings, actor, job_id, now=_NOW)
        session.commit()
        assert reauthorized.replayed is False
        row = session.get(AgentJob, job_id)
        assert row is not None
        assert row.authorization_fingerprint != first_fingerprint

    # Running/terminal jobs cannot be re-authorized; a second user cannot steal scope.
    with _tx(factory) as session:
        row = session.get(AgentJob, job_id)
        assert row is not None
        row.status = "running"
        row.worker_id = "worker-test"
        row.lease_expires_at = _NOW + timedelta(minutes=5)
        row.started_at = _NOW
        row.attempt = 1
    with factory() as session:
        with pytest.raises(AppError) as running_error:
            ai_service.authorize_job(session, settings, actor, job_id)
        assert running_error.value.code == "STATE_ILLEGAL"
        session.rollback()
    with _tx(factory) as session:
        row = session.get(AgentJob, job_id)
        assert row is not None
        row.status = "succeeded"
        row.finished_at = _NOW

    # Disabled config/unbound current user/tampered secrets block authorization.
    disabled_settings, disabled_ai, _ = _create_local_config(
        factory, tmp_path / "disabled", user_id, enabled=False
    )
    with _tx(factory) as session:
        disabled_job = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material_id,
            user_id=user_id,
            enqueue_key=f"{_PREFIX}disabled",
            payload={"material_id": str(material_id)},
        )
    with factory() as session:
        with pytest.raises(AppError) as disabled_error:
            ai_service.authorize_job(session, disabled_settings, other, disabled_job.id)
        assert disabled_error.value.code == "OVERREACH"
        session.rollback()
        with pytest.raises(AppError) as unbound_error:
            ai_service.authorize_job(session, disabled_settings, actor, disabled_job.id)
        assert unbound_error.value.code == "STATE_ILLEGAL"
        session.rollback()
    # Bound to another user's local config must not authorize this actor's job.
    other_settings, _other_ai, _ = _create_local_config(
        factory, tmp_path / "other-config", _make_user(factory)
    )
    with factory() as session:
        with pytest.raises(AppError) as wrong_binding:
            ai_service.authorize_job(session, other_settings, actor, disabled_job.id)
        assert wrong_binding.value.code == "STATE_ILLEGAL"
        session.rollback()


def test_claim_layer_requires_explicit_authorization_generation_and_cleanup_is_independent(
    factory: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id = _make_user(factory)
    actor = _current(factory, user_id)
    material_id, _property_id = _material_world(factory, user_id)
    settings, ai_settings, _blob = _create_local_config(factory, tmp_path, user_id)
    model_job = _enqueue_material_job(factory, user_id, material_id, key=f"{_PREFIX}model")
    cleanup_job = _enqueue_cleanup_job(factory, user_id, material_id, key=f"{_PREFIX}cleanup")

    now = _NOW
    # Unauthorized model job is never claimed, even by a scoped Worker.
    with _tx(factory) as session:
        assert (
            claim(
                session,
                "worker-a",
                ("extract_material",),
                now,
                authorized_user_id=user_id,
                authorization_generation=ai_settings.config_generation,
            )
            is None
        )
    # Cleanup remains claimable without any AI configuration/authorization.
    with _tx(factory) as session:
        claimed_cleanup = claim(
            session,
            "worker-cleanup",
            ("cleanup_material_file", "extract_material"),
            now,
        )
        assert claimed_cleanup is not None
        assert claimed_cleanup.id == cleanup_job
    with _tx(factory) as session:
        assert (
            claim(
                session,
                "worker-cleanup",
                ("cleanup_material_file", "extract_material"),
                now,
            )
            is None
        )

    with factory() as session:
        ai_service.authorize_job(session, settings, actor, model_job, now=now)
        session.commit()
        row = session.get(AgentJob, model_job)
        assert row is not None
        generation = row.authorization_generation

    # Wrong generation or wrong bound user cannot claim the authorized job.
    with _tx(factory) as session:
        assert (
            claim(
                session,
                "worker-b",
                ("extract_material",),
                now,
                authorized_user_id=user_id,
                authorization_generation="wrong-generation",
            )
            is None
        )
    other_user = _make_user(factory)
    with _tx(factory) as session:
        assert (
            claim(
                session,
                "worker-b",
                ("extract_material",),
                now,
                authorized_user_id=other_user,
                authorization_generation=generation,
            )
            is None
        )
    with _tx(factory) as session:
        claimed = claim(
            session,
            "worker-good",
            ("extract_material",),
            now,
            authorized_user_id=user_id,
            authorization_generation=generation,
        )
        assert claimed is not None
        assert claimed.id == model_job
        assert claimed.authorized_by == user_id
        assert claimed.authorization_generation == generation
        assert claimed.authorization_fingerprint is not None

    # An unauthorized running job is skipped by the reaper instead of being retried/auto-claimed.
    rogue_id = uuid.uuid4()
    rogue_target = uuid.uuid4()
    with _tx(factory) as session:
        session.add(
            AgentJob(
                id=rogue_id,
                user_id=user_id,
                plan_id=None,
                task_type="extract_material",
                target_type="material",
                target_id=rogue_target,
                status="running",
                attempt=1,
                max_attempts=3,
                payload={"material_id": str(rogue_target)},
                enqueue_key=f"{_PREFIX}rogue",
                worker_id="legacy-worker",
                lease_expires_at=now - timedelta(minutes=1),
                started_at=now - timedelta(minutes=10),
            )
        )
    with _tx(factory) as session:
        reap_expired(session, now, task_types=("extract_material",))
    with factory() as session:
        rogue = session.get(AgentJob, rogue_id)
        assert rogue is not None
        assert rogue.status == "running"
        assert rogue.attempt == 1


def test_managed_preflight_blocks_changed_content_and_invalid_config_before_model(
    factory: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id = _make_user(factory)
    actor = _current(factory, user_id)
    material_id, _property_id = _material_world(factory, user_id)
    settings, ai_settings, _blob = _create_local_config(factory, tmp_path, user_id)
    job_id = _enqueue_material_job(factory, user_id, material_id)
    now = _NOW
    with factory() as session:
        ai_service.authorize_job(session, settings, actor, job_id, now=now)
        session.commit()
    with _tx(factory) as session:
        claimed = claim(
            session,
            "worker-managed",
            ("extract_material",),
            now,
            authorized_user_id=user_id,
            authorization_generation=ai_settings.config_generation,
        )
        assert claimed is not None
    state = load_managed_state(factory, settings)
    assert state.valid is True
    assert state.bound_user_id == user_id
    preflight = make_managed_preflight(factory, settings)
    assert preflight(claimed) is None

    # Content change after authorization must fail without calling a model handler.
    with _tx(factory) as session:
        material = session.get(Material, material_id)
        assert material is not None
        material.parsed_text = "月租金4800元"
        material.content_text = "月租金4800元"
    result = preflight(claimed)
    assert result is not None
    assert result.action == "failure"
    assert result.error_code == "authorization_mismatch"
    assert result.retryable is False

    calls = {"handler": 0, "callback": 0}

    def handler(*_args: object, **_kwargs: object) -> HandlerResult:
        calls["handler"] += 1
        raise AssertionError("model handler must not run when preflight fails")

    def callback(*_args: object, **_kwargs: object) -> None:
        calls["callback"] += 1

    status = execute_claimed(
        factory,
        claimed,
        {"material_id": str(material_id)},
        handler,
        callback,
        source_text="",
        clock=lambda: now,
        preflight=preflight,
    )
    assert status.outcome == "failed"
    assert calls == {"handler": 0, "callback": 0}
    with factory() as session:
        row = session.get(AgentJob, job_id)
        assert row is not None
        assert row.status == "failed"
        assert row.error_code == "authorization_mismatch"
        assert row.attempt == 1

    # Changing local config generation/secret invalidates the authorization scope.
    config_path = Path(settings.ai_config_dir)
    ai_store.write_ai_settings(
        config_path,
        ai_store.AiSettings.from_dict(
            {
                **ai_settings.to_dict(),
                "config_generation": str(uuid.uuid4()),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ),
    )
    second_job_id = _enqueue_material_job(factory, user_id, material_id, key=f"{PREFIX_NEW}")
    # Manually mark second job authorized with the old generation for preflight test.
    with _tx(factory) as session:
        row = session.get(AgentJob, second_job_id)
        assert row is not None
        row.authorized_at = now
        row.authorized_by = user_id
        row.authorization_fingerprint = "b" * 64
        row.authorization_generation = ai_settings.config_generation
    with _tx(factory) as session:
        claimed2 = claim(
            session,
            "worker-managed",
            ("extract_material",),
            now,
            authorized_user_id=user_id,
            authorization_generation=ai_settings.config_generation,
        )
        assert claimed2 is not None and claimed2.id == second_job_id
    result2 = preflight(claimed2)
    assert result2 is not None
    assert result2.action == "failure"
    assert result2.error_code == "authorization_invalid"
    assert result2.retryable is False


PREFIX_NEW = f"{_PREFIX}second"


def _api_app(
    factory: sessionmaker[Session],
    settings: Settings,
    user_id: uuid.UUID,
) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings
    app.state.session_factory = factory
    register_exception_handlers(app)
    app.include_router(ai_router, prefix="/api/v1")
    app.include_router(job_router, prefix="/api/v1")
    actor = _current(factory, user_id)

    async def fake_current_user() -> CurrentUser:
        return actor

    app.dependency_overrides[get_current_user] = fake_current_user
    return app


def _csrf_client(app: FastAPI) -> TestClient:
    client = TestClient(app)
    client.cookies.set("csrf_token", "test-csrf-p32a")
    return client


def test_ai_api_binding_status_and_authorization_flow(
    factory: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id = _make_user(factory)
    settings = _base_settings(tmp_path)
    app = _api_app(factory, settings, user_id)
    client = _csrf_client(app)
    headers = {"X-CSRF-Token": "test-csrf-p32a"}

    status_response = client.get("/api/v1/ai/status")
    assert status_response.status_code == 200
    assert status_response.json()["state"] == "unconfigured"
    assert _FAKE_KEY not in status_response.text

    assert client.post("/api/v1/ai/binding-codes").status_code == 403
    code_response = client.post("/api/v1/ai/binding-codes", headers=headers)
    assert code_response.status_code == 200, code_response.text
    code = code_response.json()["code"]
    assert len(code.replace("-", "")) == 12

    config_dir = Path(settings.ai_config_dir)
    secrets_file = ai_store.secrets_path(config_dir, settings.ai_secrets_dir)
    blob = ai_store.new_secrets_blob(api_key=_FAKE_KEY)
    ai_store.save_secrets(secrets_file, blob)
    installation_id = str(uuid.uuid4())
    bind = client.post(
        "/api/v1/ai/bind",
        json={
            "code": code,
            "installation_id": installation_id,
            "installation_secret": blob["installation_secret"],
        },
    )
    assert bind.status_code == 200, bind.text
    assert bind.json()["bound_user"]["email"] == _current(factory, user_id).email
    assert blob["installation_secret"] not in bind.text
    assert _FAKE_KEY not in bind.text

    # Reusing a code fails validation.
    reuse = client.post(
        "/api/v1/ai/bind",
        json={
            "code": code,
            "installation_id": installation_id,
            "installation_secret": blob["installation_secret"],
        },
    )
    assert reuse.status_code == 422

    # Write local settings bound to the installation and a fresh Worker heartbeat.
    digest = hashlib.sha256(secrets_file.read_bytes()).hexdigest()
    actor = _current(factory, user_id)
    ai_settings = ai_store.AiSettings.from_dict(
        {
            **ai_store.new_ai_settings(
                installation_id=installation_id,
                enabled=True,
                key_configured=True,
                secrets_digest=digest,
                bound_user_id=str(user_id),
                bound_email=actor.email,
                bound_display_name=actor.display_name,
                bound_at=datetime.now(timezone.utc).isoformat(),
            ).to_dict(),
        }
    )
    ai_store.write_ai_settings(config_dir, ai_settings)
    _write_heartbeat(tmp_path)
    ready = client.get("/api/v1/ai/status")
    assert ready.status_code == 200
    assert ready.json()["state"] == "ready"
    assert _FAKE_KEY not in ready.text

    material_id, _property_id = _material_world(factory, user_id)
    job_id = _enqueue_material_job(factory, user_id, material_id)

    # CSRF required for authorize; replay is idempotent; cleanup target rejected.
    no_csrf = client.post(f"/api/v1/jobs/{job_id}/authorize")
    assert no_csrf.status_code == 403
    authorized = client.post(f"/api/v1/jobs/{job_id}/authorize", headers=headers)
    assert authorized.status_code == 200, authorized.text
    assert authorized.json()["authorized"] is True
    assert authorized.json()["replayed"] is False
    replay = client.post(f"/api/v1/jobs/{job_id}/authorize", headers=headers)
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    job_view = client.get(f"/api/v1/jobs/{job_id}")
    assert job_view.status_code == 200
    assert job_view.json()["authorized"] is True
    assert "api_key" not in job_view.text
    assert _FAKE_KEY not in job_view.text

    # Admin cannot authorize for a normal user and gets ineligible status.
    admin_id = _make_user(factory, role="admin")
    admin_app = _api_app(factory, settings, admin_id)
    admin_client = _csrf_client(admin_app)
    admin_status = admin_client.get("/api/v1/ai/status")
    assert admin_status.status_code == 200
    assert admin_status.json()["state"] == "ineligible"
    admin_authorize = admin_client.post(
        f"/api/v1/jobs/{job_id}/authorize", headers=headers
    )
    assert admin_authorize.status_code in {403, 404}
    assert admin_authorize.json()["code"] == "OVERREACH"

def _rewrite_secrets(
    settings: Settings,
    ai_settings: ai_store.AiSettings,
    *,
    api_key: str | None = None,
    installation_secret: str | None = None,
    update_generation: bool = False,
) -> ai_store.AiSettings:
    config_dir = Path(settings.ai_config_dir)
    secrets_file = ai_store.secrets_path(config_dir, settings.ai_secrets_dir)
    blob = ai_store.load_secrets(secrets_file)
    blob = {
        **blob,
        "api_key": blob.get("api_key") if api_key is None else api_key,
        "installation_secret": (
            blob.get("installation_secret")
            if installation_secret is None
            else installation_secret
        ),
    }
    ai_store.save_secrets(secrets_file, blob)
    digest = hashlib.sha256(secrets_file.read_bytes()).hexdigest()
    data = {
        **ai_settings.to_dict(),
        "secrets_digest": digest,
    }
    if update_generation:
        data["config_generation"] = str(uuid.uuid4())
    updated = ai_store.AiSettings.from_dict(data)
    ai_store.write_ai_settings(config_dir, updated)
    return updated


def test_managed_state_official_url_policy_and_explicit_mock_isolation(
    factory: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id = _make_user(factory)
    settings, ai_settings, blob = _create_local_config(factory, tmp_path, user_id)

    formal = load_managed_state(factory, settings)
    assert formal.valid is True
    assert formal.base_url == ai_store.DEFAULT_BASE_URL
    assert formal.mock_test_mode is False

    # Ordinary config file carrying a loopback URL is corrupt / fails closed.
    config_dir = Path(settings.ai_config_dir)
    forged = {**ai_settings.to_dict(), "base_url": "http://127.0.0.1:55442"}
    json_path = ai_store.settings_path(config_dir)
    json_path.write_text(json.dumps(forged, ensure_ascii=False), encoding="utf-8")
    assert load_managed_state(factory, settings).code == "config_invalid"
    ai_store.write_ai_settings(config_dir, ai_settings)

    # Explicit mock test override requires APP_ENV=test + loopback + synthetic key.
    loopback = "http://127.0.0.1:55442"
    assert (
        load_managed_state(factory, settings, test_mock_base_url=loopback).code
        == "config_invalid"
    )
    test_settings = settings.model_copy(update={"app_env": "test"})
    mock_state = load_managed_state(
        factory, test_settings, test_mock_base_url=loopback
    )
    assert mock_state.valid is True
    assert mock_state.mock_test_mode is True
    assert mock_state.base_url == loopback
    for bad_url in (
        "http://localhost:55442",
        "https://127.0.0.1:55442",
        "http://127.0.0.1:55442/v1",
        "https://api.deepseek.com",
    ):
        assert (
            load_managed_state(
                factory, test_settings, test_mock_base_url=bad_url
            ).code
            == "config_invalid"
        )

    # Mock mode rejects a non-synthetic credential even with an explicit flag.
    _rewrite_secrets(
        settings,
        ai_settings,
        api_key="sk-not-a-synthetic-key",
        update_generation=True,
    )
    assert (
        load_managed_state(
            factory, test_settings, test_mock_base_url=loopback
        ).code
        == "config_invalid"
    )
    _ = blob


def test_managed_state_verifies_installation_secret_identity_and_cleanup_stays_independent(
    factory: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id = _make_user(factory)
    actor = _current(factory, user_id)
    model_material, _property_id = _material_world(factory, user_id)
    cleanup_material, _cleanup_property = _material_world(
        factory, user_id, text_value="清理材料"
    )
    settings, ai_settings, blob = _create_local_config(factory, tmp_path, user_id)
    assert load_managed_state(factory, settings).valid is True

    job_id = _enqueue_material_job(factory, user_id, model_material)
    cleanup_job_id = _enqueue_cleanup_job(factory, user_id, cleanup_material)
    with factory() as session:
        ai_service.authorize_job(session, settings, actor, job_id, now=_NOW)
        session.commit()
    with _tx(factory) as session:
        session.execute(
            text("UPDATE materials SET deleted_at = now(), content_text = NULL, parsed_text = NULL, storage_key = NULL WHERE id = :id"),
            {"id": cleanup_material},
        )

    # Match checks: corrupt/missing secrets fail closed with safe codes.
    secrets_file = ai_store.secrets_path(
        Path(settings.ai_config_dir), settings.ai_secrets_dir
    )
    good_bytes = secrets_file.read_bytes()
    secrets_file.write_bytes(b"corrupt")
    assert load_managed_state(factory, settings).code == "key_unreadable"
    secrets_file.unlink()
    assert load_managed_state(factory, settings).code == "key_unreadable"
    secrets_file.write_bytes(good_bytes)

    # Tamper the decrypted installation secret AND update the file digest so
    # only the DB installation_secret_hash check can catch the mismatch.
    wrong_secret = "t" * 64
    updated = _rewrite_secrets(
        settings,
        ai_settings,
        installation_secret=wrong_secret,
        update_generation=True,
    )
    assert updated.secrets_digest is not None
    state = load_managed_state(factory, settings)
    assert state.valid is False
    assert state.code == "binding_invalid"
    rendered = repr(state)
    assert wrong_secret not in rendered
    assert blob["installation_secret"] not in rendered
    assert updated.secrets_digest not in rendered

    # With an invalid identity the managed worker runs cleanup only and leaves
    # the authorized model job untouched (never claimed/executed).
    preflight = make_managed_preflight(factory, settings)
    register_worker_handlers(settings, factory)
    run_managed_iteration(
        factory,
        "worker-identity-invalid",
        _NOW,
        state=state,
        preflight=preflight,
    )
    with factory() as session:
        model_row = session.get(AgentJob, job_id)
        cleanup_row = session.get(AgentJob, cleanup_job_id)
        assert model_row is not None and model_row.status == "queued"
        assert model_row.attempt == 0
        assert cleanup_row is not None and cleanup_row.status == "succeeded"

    # Restore the original valid local secret.
    secrets_file.write_bytes(good_bytes)
    ai_store.write_ai_settings(Path(settings.ai_config_dir), ai_settings)
    assert load_managed_state(factory, settings).valid is True

    other_id = _make_user(factory)
    other = _current(factory, other_id)
    # Local installation_id / bound_user_id mismatch against the DB row is
    # rejected even though the local secret decrypts and the digest matches.
    ai_store.write_ai_settings(
        Path(settings.ai_config_dir),
        ai_store.AiSettings.from_dict(
            {**ai_settings.to_dict(), "installation_id": str(uuid.uuid4())}
        ),
    )
    assert load_managed_state(factory, settings).code == "binding_invalid"
    ai_store.write_ai_settings(
        Path(settings.ai_config_dir),
        ai_store.AiSettings.from_dict(
            {
                **ai_settings.to_dict(),
                "bound_user_id": str(other_id),
                "bound_email": other.email,
                "bound_display_name": other.display_name,
            }
        ),
    )
    assert load_managed_state(factory, settings).code == "binding_invalid"
    ai_store.write_ai_settings(Path(settings.ai_config_dir), ai_settings)

    # Rebinding the installation to another active normal user invalidates the
    # old local settings until the local binding is updated accordingly.
    with _tx(factory) as session:
        code, _expires = ai_service.create_binding_code(session, other, now=_NOW)
    with _tx(factory) as session:
        rebound = ai_service.claim_binding(
            session,
            code=code,
            installation_id=ai_settings.installation_id,
            installation_secret=blob["installation_secret"],
            confirm_rebind=True,
            now=_NOW + timedelta(seconds=1),
        )
    assert rebound.rebound is True
    assert load_managed_state(factory, settings).code == "binding_invalid"
    new_generation = str(uuid.uuid4())
    ai_store.write_ai_settings(
        Path(settings.ai_config_dir),
        ai_store.AiSettings.from_dict(
            {
                **ai_settings.to_dict(),
                "bound_user_id": str(other_id),
                "bound_email": other.email,
                "bound_display_name": other.display_name,
                "config_generation": new_generation,
            }
        ),
    )
    after_rebind = load_managed_state(factory, settings)
    assert after_rebind.valid is True
    assert after_rebind.bound_user_id == other_id
    assert after_rebind.config_generation == new_generation


def _task_world(
    factory: sessionmaker[Session],
    tmp_path: Path,
    task_type: str,
) -> tuple[Settings, ai_store.AiSettings, uuid.UUID, uuid.UUID, uuid.UUID, dict[str, object], callable]:
    user_id = _make_user(factory)
    actor = _current(factory, user_id)
    settings, ai_settings, _blob = _create_local_config(
        factory, tmp_path / task_type, user_id
    )
    material_id, property_id = _material_world(factory, user_id)
    version_id: uuid.UUID | None = None
    viewing_id: uuid.UUID | None = None
    info_item_id: uuid.UUID | None = None
    contract_material_id = material_id

    with _tx(factory) as session:
        if task_type == "extract_material":
            job = enqueue(
                session,
                task_type="extract_material",
                target_type="material",
                target_id=material_id,
                user_id=user_id,
                enqueue_key=f"{_PREFIX}r3-mat-{uuid.uuid4().hex}",
                payload={"material_id": str(material_id)},
            )
            job_id = job.id
        elif task_type == "extract_commitments":
            info_item = InformationItem(
                property_id=property_id,
                name="租金",
                category="cost",
                nature="fact",
                value_text="4500元",
                confirm_status="pending",
            )
            session.add(info_item)
            session.flush()
            info_item_id = info_item.id
            record = create_communication(
                session,
                user_id,
                property_id,
                CommunicationCreate(
                    occurred_at=_NOW,
                    counterparty="房东",
                    channel=None,
                    content="房东说租金每月4500元",
                ),
            )
            loaded = CommunicationQuery.get_current_version(session, user_id, record.id)
            version_id = loaded.id
            job = session.scalar(
                select(AgentJob).where(
                    AgentJob.target_id == version_id,
                    AgentJob.task_type == "extract_commitments",
                )
            )
            assert job is not None
            job_id = job.id
        elif task_type == "organize_observation":
            viewing = create_viewing(
                session,
                actor,
                property_id,
                _NOW,
                "看房记录",
                ChecklistSnapshot(items=(), generated_at=_NOW),
            )
            viewing_id = viewing.id
            add_observation(
                session,
                actor,
                viewing_id,
                ObservationCreate(content="客厅采光良好"),
            )
            job = enqueue(
                session,
                task_type="organize_observation",
                target_type="viewing_record",
                target_id=viewing_id,
                user_id=user_id,
                enqueue_key=f"{_PREFIX}r3-view-{uuid.uuid4().hex}",
                payload={"viewing_record_id": str(viewing_id)},
            )
            job_id = job.id
        elif task_type == "extract_contract_items":
            contract_material = Material(
                plan_id=session.get(Property, property_id).plan_id,
                title="contract.txt",
                material_type="text",
                origin="upload",
                content_text="合同：每月租金4500元。",
                parsed_text="合同：每月租金4500元。",
                mime_type="text/plain",
                byte_size=10,
                parse_status="parsed",
                uploaded_by=user_id,
            )
            session.add(contract_material)
            session.flush()
            session.add(
                MaterialLink(
                    material_id=contract_material.id,
                    target_type="property",
                    target_id=property_id,
                    linked_by=user_id,
                )
            )
            session.flush()
            contract_material_id = contract_material.id
            created = verification_service.create_task(
                session,
                actor,
                property_id,
                contract_material_id,
                f"{_PREFIX}r3-contract-{uuid.uuid4().hex}",
            )
            job_id = created.job_id
        else:
            raise AssertionError(task_type)

    with factory() as session:
        ai_service.authorize_job(session, settings, actor, job_id, now=_NOW)
        session.commit()
    with factory() as session:
        payload = session.execute(
            text("SELECT payload FROM agent_jobs WHERE id = :id"), {"id": job_id}
        ).scalar_one()
    with _tx(factory) as session:
        claimed = claim(
            session,
            "worker-managed-r3",
            (task_type,),
            _NOW,
            authorized_user_id=user_id,
            authorization_generation=ai_settings.config_generation,
        )
        assert claimed is not None and claimed.id == job_id

    if task_type == "extract_material":
        def mutate() -> None:
            with _tx(factory) as session:
                row = session.get(Material, material_id)
                assert row is not None
                row.parsed_text = "月租金9999元（未授权新内容）"
                row.content_text = "月租金9999元（未授权新内容）"
    elif task_type == "extract_commitments":
        assert info_item_id is not None
        def mutate() -> None:
            with _tx(factory) as session:
                row = session.get(InformationItem, info_item_id)
                assert row is not None
                row.value_text = "9999元（未授权新内容）"
    elif task_type == "organize_observation":
        assert viewing_id is not None
        def mutate() -> None:
            with _tx(factory) as session:
                session.add(
                    ViewingObservation(
                        viewing_record_id=viewing_id,
                        content="未授权新增观察：墙面有裂缝",
                        observed_at=_NOW + timedelta(seconds=5),
                    )
                )
    else:
        def mutate() -> None:
            with _tx(factory) as session:
                row = session.get(Material, contract_material_id)
                assert row is not None
                row.parsed_text = "合同：每月租金9999元（未授权新内容）"
                row.content_text = "合同：每月租金9999元（未授权新内容）"
    return settings, ai_settings, job_id, user_id, material_id, payload, mutate


def _r3_model_payload(task_type: str) -> dict[str, object]:
    if task_type == "extract_material":
        return {"candidates": []}
    if task_type in {"extract_commitments", "organize_observation"}:
        return {"claims": []}
    return {
        "items": [
            {"item_code": item.item_code, "found": False}
            for item in FORMAL_CONTRACT_DEFINITIONS
        ]
    }


def _r3_handler(task_type: str, factory: sessionmaker[Session], gateway: AgentGateway):
    if task_type == "extract_material":
        return make_extract_material_handler(factory, gateway)
    if task_type == "extract_commitments":
        return make_extract_commitments_handler(M06CommunicationSource(factory), gateway)
    if task_type == "organize_observation":
        return make_organize_observation_handler(factory, gateway)
    return make_extract_contract_items_handler(M08ContractSource(factory), gateway)


def _r3_gateway(
    factory: sessionmaker[Session],
    settings: Settings,
    model: FakeMaterialModel,
) -> AgentGateway:
    runtime_settings = settings.model_copy(
        update={
            "llm_enabled": True,
            "llm_provider": "deepseek",
            "llm_api_key": _FAKE_KEY,
            "llm_model": "deepseek-flash",
            "llm_base_url": ai_store.DEFAULT_BASE_URL,
            "llm_max_calls_per_job": 1,
        }
    )
    return AgentGateway(
        runtime_settings,
        model,
        budget_factory=lambda job: PostgresJobCallBudget(factory, job, 1),
        allow_mock_base_url=False,
        request_guard=make_managed_request_guard(factory, settings),
    )


@pytest.mark.parametrize(
    "task_type",
    [
        "extract_material",
        "extract_commitments",
        "organize_observation",
        "extract_contract_items",
    ],
)
def test_r3_final_input_consistency_blocks_changed_content_for_all_four_tasks(
    factory: sessionmaker[Session], tmp_path: Path, task_type: str
) -> None:
    settings, _ai_settings, job_id, _user_id, _material_id, payload, mutate = _task_world(
        factory, tmp_path, task_type
    )
    real_preflight = make_managed_preflight(factory, settings)
    model = FakeMaterialModel([_r3_model_payload(task_type)])
    gateway = _r3_gateway(factory, settings, model)
    handler = _r3_handler(task_type, factory, gateway)
    callback_calls: list[object] = []

    def callback(_db: Session, _job: object, output: object) -> None:
        callback_calls.append(output)

    def mutating_preflight(claimed: object) -> HandlerResult | None:
        result = real_preflight(claimed)  # type: ignore[arg-type]
        if result is None:
            mutate()
        return result

    setattr(mutating_preflight, "take_snapshot", real_preflight.take_snapshot)
    with factory() as session:
        claimed = session.scalar(
            select(AgentJob).where(AgentJob.id == job_id)
        )
        assert claimed is not None and claimed.status == "running"
    with factory() as db_session:
        row = db_session.execute(
            text(
                "SELECT id, user_id, task_type, target_type, target_id, status, attempt, "
                "max_attempts, worker_id, lease_expires_at, started_at, enqueue_key, "
                "authorized_at, authorized_by, authorization_fingerprint, "
                "authorization_generation FROM agent_jobs WHERE id = :id"
            ),
            {"id": job_id},
        ).mappings().one()
    claimed_job = ClaimedJob(**dict(row))
    status = execute_claimed(
        factory,
        claimed_job,
        payload,
        handler,
        callback,
        source_text="",
        clock=lambda: _NOW,
        preflight=mutating_preflight,
    )
    assert status.outcome == "failed"
    assert model.calls == []
    assert callback_calls == []
    with factory() as session:
        row = session.get(AgentJob, job_id)
        assert row is not None
        assert row.status == "failed"
        assert row.error_code == "authorization_mismatch"
        assert row.attempt == 1
        assert "_model_calls" not in row.payload


@pytest.mark.parametrize(
    "task_type",
    [
        "extract_material",
        "extract_commitments",
        "organize_observation",
        "extract_contract_items",
    ],
)
def test_r3_normal_authorized_tasks_still_execute_once(
    factory: sessionmaker[Session], tmp_path: Path, task_type: str
) -> None:
    settings, _ai_settings, job_id, _user_id, _material_id, payload, _mutate = _task_world(
        factory, tmp_path / "normal", task_type
    )
    real_preflight = make_managed_preflight(factory, settings)
    model = FakeMaterialModel([_r3_model_payload(task_type)])
    gateway = _r3_gateway(factory, settings, model)
    handler = _r3_handler(task_type, factory, gateway)
    callback_calls: list[object] = []

    def callback(_db: Session, _job: object, output: object) -> None:
        callback_calls.append(output)

    with factory() as db_session:
        row = db_session.execute(
            text(
                "SELECT id, user_id, task_type, target_type, target_id, status, attempt, "
                "max_attempts, worker_id, lease_expires_at, started_at, enqueue_key, "
                "authorized_at, authorized_by, authorization_fingerprint, "
                "authorization_generation FROM agent_jobs WHERE id = :id"
            ),
            {"id": job_id},
        ).mappings().one()
    claimed_job = ClaimedJob(**dict(row))
    status = execute_claimed(
        factory,
        claimed_job,
        payload,
        handler,
        callback,
        source_text="",
        clock=lambda: _NOW,
        preflight=real_preflight,
    )
    assert status.outcome == "succeeded"
    assert len(model.calls) == 1
    assert len(callback_calls) == 1
    with factory() as session:
        row = session.get(AgentJob, job_id)
        assert row is not None and row.status == "succeeded"
        assert row.payload.get("_model_calls") == 1


@pytest.mark.parametrize("change", ["disabled", "key_updated", "account_rebound"])
def test_r3_preflight_to_handler_rechecks_config_binding_and_key_invalidation(
    factory: sessionmaker[Session], tmp_path: Path, change: str
) -> None:
    settings, ai_settings, job_id, user_id, _material_id, payload, _mutate = _task_world(
        factory, tmp_path / change, "extract_material"
    )
    real_preflight = make_managed_preflight(factory, settings)
    model = FakeMaterialModel([_r3_model_payload("extract_material")])
    gateway = _r3_gateway(factory, settings, model)
    handler = _r3_handler("extract_material", factory, gateway)
    callback_calls: list[object] = []

    def callback(_db: Session, _job: object, output: object) -> None:
        callback_calls.append(output)

    def mutate_config() -> None:
        if change == "disabled":
            ai_store.write_ai_settings(
                Path(settings.ai_config_dir),
                ai_store.AiSettings.from_dict(
                    {
                        **ai_settings.to_dict(),
                        "enabled": False,
                        "config_generation": str(uuid.uuid4()),
                    }
                ),
            )
        elif change == "key_updated":
            _rewrite_secrets(
                settings,
                ai_settings,
                api_key="sk-synthetic-p32a-new-key",
                update_generation=True,
            )
        else:
            other_id = _make_user(factory)
            other = _current(factory, other_id)
            with _tx(factory) as session:
                installation = session.get(
                    AiInstallation, uuid.UUID(ai_settings.installation_id)
                )
                assert installation is not None
                installation.user_id = other_id
            # Local binding is also updated below to model a real rebind.
            ai_store.write_ai_settings(
                Path(settings.ai_config_dir),
                ai_store.AiSettings.from_dict(
                    {
                        **ai_settings.to_dict(),
                        "bound_user_id": str(other_id),
                        "bound_email": other.email,
                        "bound_display_name": other.display_name,
                        "config_generation": str(uuid.uuid4()),
                    }
                ),
            )

    def mutating_preflight(claimed: object) -> HandlerResult | None:
        result = real_preflight(claimed)  # type: ignore[arg-type]
        if result is None:
            mutate_config()
        return result

    setattr(mutating_preflight, "take_snapshot", real_preflight.take_snapshot)
    with factory() as db_session:
        row = db_session.execute(
            text(
                "SELECT id, user_id, task_type, target_type, target_id, status, attempt, "
                "max_attempts, worker_id, lease_expires_at, started_at, enqueue_key, "
                "authorized_at, authorized_by, authorization_fingerprint, "
                "authorization_generation FROM agent_jobs WHERE id = :id"
            ),
            {"id": job_id},
        ).mappings().one()
    claimed_job = ClaimedJob(**dict(row))
    status = execute_claimed(
        factory,
        claimed_job,
        payload,
        handler,
        callback,
        source_text="",
        clock=lambda: _NOW,
        preflight=mutating_preflight,
    )
    assert status.outcome == "failed"
    assert model.calls == []
    assert callback_calls == []
    with factory() as session:
        row = session.get(AgentJob, job_id)
        assert row is not None
        assert row.status == "failed"
        assert row.error_code == "authorization_invalid"
        assert row.attempt == 1
        assert "_model_calls" not in row.payload
