"""HTTP coverage for viewing routes.

Viewing tables are not migrated. Each test creates them in a throwaway schema
and points the application connections at that schema, then drops it.
Users, plans, properties, requirements, and agent jobs use the migrated
public tables and are removed with the m05f- test accounts.
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db.session import create_db_engine
from app.main import create_app
from app.modules.agent.jobs import get_handler
from app.modules.planning.models import RentalPlan, Requirement
from app.modules.property.models import Property

_PASSWORD = "demo12345"
_EMAIL_PREFIX = "m05f-%@example.com"
_VIEWING_TABLES = """
CREATE TABLE viewing_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id uuid NOT NULL REFERENCES public.properties(id) ON DELETE RESTRICT,
    viewed_at timestamptz NOT NULL,
    remark text,
    checklist jsonb NOT NULL DEFAULT '[]'::jsonb,
    checklist_generated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_viewing_records_checklist CHECK (jsonb_typeof(checklist) = 'array')
);
CREATE TABLE viewing_observations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    viewing_record_id uuid NOT NULL REFERENCES viewing_records(id) ON DELETE CASCADE,
    content text NOT NULL,
    observed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
"""


@pytest.fixture
def api(tmp_path: Path) -> Iterator[TestClient]:
    schema = f"m05f_{uuid.uuid4().hex}"
    setup = create_db_engine(os.environ["DATABASE_URL"])
    with setup.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
        connection.execute(text(f"SET search_path TO {schema}, public"))
        connection.execute(text(_VIEWING_TABLES))
    application = create_app(
        Settings(
            _env_file=None,
            database_url=os.environ["DATABASE_URL"],
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
            allow_register=True,
            cookie_secure=False,
            session_absolute_ttl_seconds=None,
            session_idle_ttl_seconds=None,
        )
    )
    try:
        with TestClient(application, headers={"Origin": "http://testserver"}) as client:
            _use_viewing_schema(application.state.engine, schema)
            client.emails = {}
            try:
                yield client
            finally:
                with _open(application) as session:
                    _purge_owned_rows(session, schema)
                    session.commit()
    finally:
        with setup.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            _purge_public_accounts(connection)
            public_records = connection.execute(text("SELECT to_regclass('public.viewing_records')")).scalar()
            public_observations = connection.execute(
                text("SELECT to_regclass('public.viewing_observations')")
            ).scalar()
            leftover_users = connection.execute(
                text("SELECT count(*) FROM public.users WHERE email ILIKE :prefix"),
                {"prefix": _EMAIL_PREFIX},
            ).scalar()
        assert public_records is not None
        assert public_observations is not None
        assert leftover_users == 0
        setup.dispose()


def test_auth_csrf_and_ownership_errors(api: TestClient) -> None:
    owner_id, property_id, _requirement_id = _seed(api)
    _register(api)
    hidden = api.get(f"/api/v1/properties/{property_id}/viewings")
    assert hidden.status_code == 404
    assert hidden.json()["code"] == "OVERREACH"
    absent_for_stranger = api.get(f"/api/v1/properties/{uuid.uuid4()}/viewings")
    assert absent_for_stranger.status_code == 404
    assert absent_for_stranger.json()["code"] == "NOT_FOUND"
    api.cookies.clear()
    anonymous = api.get(f"/api/v1/properties/{property_id}/viewings")
    assert anonymous.status_code == 401
    assert anonymous.json()["code"] == "AUTH_REQUIRED"
    headers = _login(api, owner_id)
    absent = api.get(f"/api/v1/viewings/{uuid.uuid4()}")
    assert absent.status_code == 404
    assert absent.json()["code"] == "NOT_FOUND"
    no_csrf = api.post(_create_path(property_id), json=_create_body())
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "CSRF_INVALID"
    bad_csrf = api.post(_create_path(property_id), json=_create_body(), headers={"x-csrf-token": "not-the-cookie"})
    assert bad_csrf.status_code == 403
    assert bad_csrf.json()["code"] == "CSRF_INVALID"
    rejected = api.post(
        _create_path(property_id),
        json={**_create_body(), "checklist": []},
        headers=headers,
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "VALIDATION_FAILED"
    assert {"field": "checklist", "issue": "invalid"} in rejected.json()["details"]


def test_create_update_and_reads_keep_the_saved_checklist(api: TestClient) -> None:
    _owner_id, property_id, requirement_id = _seed(api)
    headers = _csrf(api)
    created = api.post(_create_path(property_id), json=_create_body(), headers=headers)
    assert created.status_code == 201
    body = created.json()
    viewing_id = body["id"]
    assert body["remark"] == "上午"
    assert body["viewed_at"].endswith("+08:00")
    assert body["checklist"][0]["text"] == "预算\n五千以内"
    assert body["checklist"][0]["source_type"] == "requirement"
    assert body["checklist"][0]["source_ref"] == str(requirement_id)
    assert "checklist_generated_at" not in body
    generated_at = _stored_generated_at(api, viewing_id)
    assert generated_at is not None
    with _open(api.app) as session:
        requirement = session.get(Requirement, requirement_id)
        assert requirement is not None
        requirement.name = "预算已改"
        session.commit()
    detail = api.get(f"/api/v1/viewings/{viewing_id}")
    assert detail.status_code == 200
    assert detail.json()["checklist"][0]["text"] == "预算\n五千以内"
    listed = api.get(f"/api/v1/properties/{property_id}/viewings")
    assert listed.status_code == 200
    assert set(listed.json()) == {"items"}
    assert listed.json()["items"][0]["checklist"][0]["text"] == "预算\n五千以内"
    replacement = {
        "id": str(uuid.uuid4()),
        "text": "改后的清单",
        "source_type": "confirmed_item",
        "source_ref": str(uuid.uuid4()),
        "checked": True,
        "note": "已看",
        "order": 0,
    }
    updated = api.patch(
        f"/api/v1/viewings/{viewing_id}",
        json={"remark": "改后备注", "checklist": [replacement]},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["remark"] == "改后备注"
    assert updated.json()["checklist"] == [replacement]
    assert _stored_generated_at(api, viewing_id) == generated_at
    reread = api.get(f"/api/v1/viewings/{viewing_id}")
    assert reread.json()["checklist"][0]["text"] == "改后的清单"
    assert api.get(f"/api/v1/properties/{property_id}/viewings").json()["items"][0]["checklist"][0]["text"] == "改后的清单"


def test_observations_and_organize(api: TestClient) -> None:
    owner_id, property_id, _requirement_id = _seed(api)
    headers = _csrf(api)
    assert get_handler("organize_observation") is None
    created = api.post(_create_path(property_id), json=_create_body(), headers=headers)
    assert created.status_code == 201
    viewing_id = created.json()["id"]
    saved_checklist = created.json()["checklist"]
    no_csrf = api.post(f"/api/v1/viewings/{viewing_id}/observations", json={"content": "窗边有潮渍"})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "CSRF_INVALID"
    timed = api.post(
        f"/api/v1/viewings/{viewing_id}/observations",
        json={"content": "窗边有潮渍", "observed_at": "2026-11-30T10:00:00+08:00"},
        headers=headers,
    )
    assert timed.status_code == 422
    assert {"field": "observed_at", "issue": "invalid"} in timed.json()["details"]
    first = api.post(
        f"/api/v1/viewings/{viewing_id}/observations",
        json={"content": "窗边有潮渍"},
        headers=headers,
    )
    assert first.status_code == 201
    assert set(first.json()) == {"id", "content", "created_at"}
    assert first.json()["content"] == "窗边有潮渍"
    assert first.json()["created_at"].endswith("+08:00")
    second = api.post(
        f"/api/v1/viewings/{viewing_id}/observations",
        json={"content": "门锁灵活"},
        headers=headers,
    )
    assert second.status_code == 201
    detail = api.get(f"/api/v1/viewings/{viewing_id}")
    assert [row["content"] for row in detail.json()["observations"]] == ["窗边有潮渍", "门锁灵活"]
    assert detail.json()["observations"][0]["id"] == first.json()["id"]
    assert detail.json()["checklist"] == saved_checklist
    missing_key = api.post(f"/api/v1/viewings/{viewing_id}/organize", headers=headers)
    assert missing_key.status_code == 422
    assert missing_key.json()["details"] == [{"field": "Idempotency-Key", "issue": "required"}]
    for key in ("short", "k" * 129):
        rejected = api.post(
            f"/api/v1/viewings/{viewing_id}/organize",
            headers={**headers, "Idempotency-Key": key},
        )
        assert rejected.status_code == 422
        assert rejected.json()["details"] == [{"field": "Idempotency-Key", "issue": "invalid"}]
    assert _job_count(api, owner_id) == 0
    first_job = api.post(
        f"/api/v1/viewings/{viewing_id}/organize",
        headers={**headers, "Idempotency-Key": "m05f-key-one"},
    )
    assert first_job.status_code == 202
    assert first_job.json() == {"job_id": first_job.json()["job_id"], "replayed": False}
    replay = api.post(
        f"/api/v1/viewings/{viewing_id}/organize",
        headers={**headers, "Idempotency-Key": "m05f-key-one"},
    )
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert replay.json()["job_id"] == first_job.json()["job_id"]
    other_key = api.post(
        f"/api/v1/viewings/{viewing_id}/organize",
        headers={**headers, "Idempotency-Key": "m05f-key-two"},
    )
    assert other_key.status_code == 202
    assert other_key.json()["replayed"] is False
    assert other_key.json()["job_id"] != first_job.json()["job_id"]
    before = _job_count(api, owner_id)
    missing_viewing = api.post(
        f"/api/v1/viewings/{uuid.uuid4()}/organize",
        headers={**headers, "Idempotency-Key": "m05f-missing"},
    )
    assert missing_viewing.status_code == 404
    assert missing_viewing.json()["code"] == "NOT_FOUND"
    stranger_id = _register(api)
    stranger_headers = _login(api, stranger_id)
    hidden = api.post(
        f"/api/v1/viewings/{viewing_id}/organize",
        headers={**stranger_headers, "Idempotency-Key": "m05f-hidden1"},
    )
    assert hidden.status_code == 404
    assert hidden.json()["code"] == "OVERREACH"
    assert _job_count(api, owner_id) == before
    assert _job_count(api, stranger_id) == 0
    assert get_handler("organize_observation") is None


def test_create_update_observation_commit_failure_rolls_back(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user_id, property_id, _requirement_id = _seed(api)
    headers = _csrf(api)
    original = Session.commit
    armed = {"on": False}

    def commit(self: Session) -> None:
        if armed["on"]:
            raise RuntimeError("db commit failed")
        original(self)

    monkeypatch.setattr(Session, "commit", commit)
    armed["on"] = True
    failed = api.post(
        f"/api/v1/properties/{property_id}/viewings",
        json=_create_body(),
        headers=headers,
    )
    assert failed.status_code == 500
    assert failed.json()["code"] == "INTERNAL_ERROR"
    armed["on"] = False
    with _open(api.app) as session:
        assert session.execute(
            text("SELECT count(*) FROM viewing_records WHERE property_id=:pid"),
            {"pid": property_id},
        ).scalar_one() == 0

    created = api.post(
        f"/api/v1/properties/{property_id}/viewings",
        json=_create_body(),
        headers=headers,
    )
    assert created.status_code == 201, created.text
    viewing_id = created.json()["id"]
    assert created.json()["remark"] == "上午"

    armed["on"] = True
    failed_patch = api.patch(
        f"/api/v1/viewings/{viewing_id}",
        json={"remark": "changed"},
        headers=headers,
    )
    assert failed_patch.status_code == 500
    armed["on"] = False
    assert api.get(f"/api/v1/viewings/{viewing_id}").json()["remark"] == "上午"

    armed["on"] = True
    failed_observation = api.post(
        f"/api/v1/viewings/{viewing_id}/observations",
        json={"content": "新观察"},
        headers=headers,
    )
    assert failed_observation.status_code == 500
    armed["on"] = False
    assert api.get(f"/api/v1/viewings/{viewing_id}").json()["observations"] == []


def _create_path(property_id: uuid.UUID) -> str:
    return f"/api/v1/properties/{property_id}/viewings"


def _create_body() -> dict[str, str]:
    return {"viewed_at": "2026-11-30T01:00:00Z", "remark": "上午"}


def _seed(client: TestClient) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    user_id = _register(client)
    _login(client, user_id)
    with _open(client.app) as session:
        plan = RentalPlan(user_id=user_id, name="plan")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        session.add(prop)
        session.flush()
        requirement = Requirement(
            plan_id=plan.id,
            name="预算",
            dimension="rent",
            description="五千以内",
            constraint_type="hard",
            status="active",
        )
        session.add(requirement)
        session.commit()
        return user_id, prop.id, requirement.id


def _register(client: TestClient) -> uuid.UUID:
    email = f"m05f-{uuid.uuid4().hex}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _PASSWORD, "display_name": "Stella"},
    )
    assert response.status_code == 200, response.text
    client.emails[response.json()["id"]] = email
    return uuid.UUID(response.json()["id"])


def _login(client: TestClient, user_id: uuid.UUID) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": client.emails[str(user_id)], "password": _PASSWORD},
    )
    assert response.status_code == 200, response.text
    token = client.cookies.get("csrf_token")
    assert token
    return {"x-csrf-token": token}


def _csrf(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token
    return {"x-csrf-token": token}


def _stored_generated_at(client: TestClient, viewing_id: str):
    with _open(client.app) as session:
        return session.execute(
            text("SELECT checklist_generated_at FROM viewing_records WHERE id = :viewing_id"),
            {"viewing_id": viewing_id},
        ).scalar_one()


def _job_count(client: TestClient, user_id: uuid.UUID) -> int:
    with _open(client.app) as session:
        found = session.scalar(
            text("SELECT count(*) FROM agent_jobs WHERE user_id = :user_id"),
            {"user_id": user_id},
        )
    return int(found or 0)


def _use_viewing_schema(engine, schema: str) -> None:
    def _set_search_path(dbapi_connection, _record) -> None:
        dbapi_connection.execute(f"SET search_path TO {schema}, public")

    event.listen(engine, "connect", _set_search_path)
    engine.dispose()


def _purge_owned_rows(session: Session, schema: str) -> None:
    session.execute(text(f"DELETE FROM {schema}.viewing_observations"))
    session.execute(text(f"DELETE FROM {schema}.viewing_records"))
    _purge_public_accounts(session)


def _purge_public_accounts(connection) -> None:
    users = "SELECT id FROM public.users WHERE email ILIKE :prefix"
    prefix = {"prefix": _EMAIL_PREFIX}
    connection.execute(text(f"DELETE FROM public.agent_jobs WHERE user_id IN ({users})"), prefix)
    connection.execute(
        text(
            f"""
            DELETE FROM public.requirements
            WHERE plan_id IN (SELECT id FROM public.rental_plans WHERE user_id IN ({users}))
            """
        ),
        prefix,
    )
    connection.execute(
        text(
            f"""
            DELETE FROM public.properties
            WHERE plan_id IN (SELECT id FROM public.rental_plans WHERE user_id IN ({users}))
            """
        ),
        prefix,
    )
    connection.execute(text(f"DELETE FROM public.rental_plans WHERE user_id IN ({users})"), prefix)
    connection.execute(text(f"DELETE FROM public.user_sessions WHERE user_id IN ({users})"), prefix)
    connection.execute(text("DELETE FROM public.users WHERE email ILIKE :prefix"), prefix)


@contextmanager
def _open(app) -> Iterator[Session]:
    session = app.state.session_factory()
    try:
        yield session
    finally:
        session.close()
