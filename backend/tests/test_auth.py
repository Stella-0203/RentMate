"""M01 authentication checks against the local PostgreSQL database."""

import hashlib
import logging
import os
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db.infinity import POSITIVE_INFINITY
from app.main import create_app
from app.modules.identity import service as identity_service
from app.modules.identity.api import require_admin, require_same_user
from app.modules.identity.models import User, UserSession
from app.modules.identity.passwords import hash_password, verify_password
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import csrf_matches, token_hash
from app.shared.errors import AppError

_CREATED_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00")
_PASSWORD = "demo12345"


@contextmanager
def api_client(tmp_path: Path, **overrides: object) -> Iterator[TestClient]:
    values: dict[str, object] = {
        "database_url": os.environ["DATABASE_URL"],
        "storage_dir": str(tmp_path / "uploads"),
        "llm_enabled": False,
        "allow_register": True,
        "cookie_secure": False,
        "session_absolute_ttl_seconds": None,
        "session_idle_ttl_seconds": None,
    }
    values.update(overrides)
    application = create_app(Settings(_env_file=None, **values))
    with TestClient(application, headers={"Origin": "http://testserver"}) as client:
        try:
            yield client
        finally:
            _purge(application)


def test_password_hash_is_argon2id() -> None:
    encoded = hash_password(_PASSWORD)
    assert encoded.startswith("$argon2id$")
    assert _PASSWORD not in encoded
    assert len(encoded) <= 255
    assert verify_password(_PASSWORD, encoded) is True
    assert verify_password("other-password", encoded) is False


def test_session_token_hash_is_sha256() -> None:
    token = "opaque-session-token"
    digest = token_hash(token)
    assert digest != token
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == hashlib.sha256(token.encode("utf-8")).hexdigest()


def test_csrf_match_rejects_missing_and_mismatch() -> None:
    assert csrf_matches(None, "token") is False
    assert csrf_matches("token", None) is False
    assert csrf_matches("token", "other") is False
    assert csrf_matches("token", "token") is True


def test_register_commit_failure_does_not_return_success_or_leave_a_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = _email("CommitFailure")
    with api_client(tmp_path) as client:
        original = Session.commit
        armed = {"on": False}

        def commit(self: Session) -> None:
            if armed["on"]:
                raise RuntimeError("db commit failed")
            original(self)

        monkeypatch.setattr(Session, "commit", commit)
        armed["on"] = True
        failed = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": _PASSWORD, "display_name": "Stella"},
        )
        assert failed.status_code == 500
        assert failed.json()["code"] == "INTERNAL_ERROR"
        assert "db commit failed" not in failed.text
        armed["on"] = False
        with client.app.state.session_factory() as session:
            assert session.execute(
                text("SELECT count(*) FROM users WHERE lower(email)=lower(:email)"),
                {"email": email},
            ).scalar_one() == 0


def test_register_success_sets_both_cookies(tmp_path: Path) -> None:
    email = _email("User")
    with api_client(tmp_path) as client:
        response = _register(client, email, display_name=" Stella ", role="admin")
        body = _assert_user(response, email, "Stella")
        session_header = _cookie_header(response, "session")
        csrf_header = _cookie_header(response, "csrf_token")
        session_token = _cookie_value(session_header)
        csrf_token = _cookie_value(csrf_header)
        assert session_token != csrf_token
        _assert_cookie_flags(session_header, httponly=True, secure=False, max_age=None)
        _assert_cookie_flags(csrf_header, httponly=False, secure=False, max_age=None)

        me = client.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["id"] == body["id"]
        assert me.json()["email"] == email

        digest = token_hash(session_token)
        row = _one(
            client.app,
            """
            SELECT u.password_hash, u.role, u.status, s.refresh_token_hash,
                   s.expires_at::text AS expires_text,
                   s.expires_at = 'infinity'::timestamptz AS is_infinity,
                   (SELECT count(*) FROM rental_plans p WHERE p.user_id = u.id) AS plans
            FROM users u
            JOIN user_sessions s ON s.user_id = u.id
            WHERE u.id = :user_id
            """,
            {"user_id": body["id"]},
        )
        assert row.password_hash.startswith("$argon2id$")
        assert _PASSWORD not in row.password_hash
        assert len(row.password_hash) <= 255
        assert row.role == "user"
        assert row.status == "active"
        assert row.refresh_token_hash == digest
        assert row.refresh_token_hash != session_token
        assert row.expires_text == "infinity"
        assert row.is_infinity is True
        assert "9999" not in row.expires_text
        assert row.plans == 0
        _assert_infinity_round_trip(client.app, digest)


def test_duplicate_email_is_case_insensitive(tmp_path: Path) -> None:
    email = _email("Case.User")
    with api_client(tmp_path) as client:
        assert _register(client, email).status_code == 200
        again = _register(client, email.swapcase())
        _assert_error(
            again,
            422,
            "VALIDATION_FAILED",
            [{"field": "email", "issue": "duplicate"}],
        )
        count = _scalar(
            client.app,
            "SELECT count(*) FROM users WHERE lower(email) = lower(:email)",
            {"email": email},
        )
        assert count == 1


def test_registration_disabled_still_allows_login(tmp_path: Path) -> None:
    email = _email("keep")
    with api_client(tmp_path) as client:
        assert _register(client, email).status_code == 200
        client.app.state.settings.allow_register = False
        denied = _register(client, _email("new"))
        _assert_error(denied, 403, "REGISTRATION_DISABLED")
        logged = _login(client, email)
        assert logged.status_code == 200
        assert logged.json()["email"] == email
        assert _cookie_value(_cookie_header(logged, "session"))


def test_logout_revokes_the_session(tmp_path: Path) -> None:
    email = _email("bye")
    with api_client(tmp_path) as client:
        registered = _register(client, email)
        session_token = _cookie_value(_cookie_header(registered, "session"))
        csrf_token = _cookie_value(_cookie_header(registered, "csrf_token"))
        logged_out = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf_token})
        assert logged_out.status_code == 204
        assert logged_out.content == b""
        cleared = {_cookie_name(item): item for item in logged_out.headers.get_list("set-cookie")}
        _assert_cookie_flags(cleared["session"], httponly=True, secure=False, max_age=0)
        _assert_cookie_flags(cleared["csrf_token"], httponly=False, secure=False, max_age=0)
        revoked_at = _scalar(
            client.app,
            "SELECT revoked_at FROM user_sessions WHERE refresh_token_hash = :digest",
            {"digest": token_hash(session_token)},
        )
        assert revoked_at is not None
        client.cookies.clear()
        again = client.get("/api/v1/auth/me", cookies={"session": session_token})
        _assert_error(again, 401, "AUTH_EXPIRED")


def test_logout_without_session_is_auth_required(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        _assert_error(client.post("/api/v1/auth/logout"), 401, "AUTH_REQUIRED")


def test_csrf_failure_does_not_revoke(tmp_path: Path) -> None:
    email = _email("csrf")
    with api_client(tmp_path) as client:
        registered = _register(client, email)
        session_token = _cookie_value(_cookie_header(registered, "session"))
        missing = client.post("/api/v1/auth/logout")
        _assert_error(missing, 403, "CSRF_INVALID")
        wrong = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "not-the-token"})
        _assert_error(wrong, 403, "CSRF_INVALID")
        revoked_at = _scalar(
            client.app,
            "SELECT revoked_at FROM user_sessions WHERE refresh_token_hash = :digest",
            {"digest": token_hash(session_token)},
        )
        assert revoked_at is None
        me = client.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["email"] == email


def test_me_without_cookie_is_auth_required(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_REQUIRED")
        unknown = client.get("/api/v1/auth/me", cookies={"session": "missing-token"})
        _assert_error(unknown, 401, "AUTH_REQUIRED")


def test_absolute_ttl_expiry_and_finite_timestamp(tmp_path: Path) -> None:
    email = _email("ttl")
    with api_client(tmp_path, session_absolute_ttl_seconds=120, session_idle_ttl_seconds=None) as client:
        registered = _register(client, email)
        body = _assert_user(registered, email, "Stella")
        header = _cookie_header(registered, "session")
        _assert_cookie_flags(header, httponly=True, secure=False, max_age=120)
        token = _cookie_value(header)
        stored = _one(
            client.app,
            """
            SELECT expires_at, expires_at::text AS expires_text,
                   expires_at = 'infinity'::timestamptz AS is_infinity
            FROM user_sessions WHERE refresh_token_hash = :digest
            """,
            {"digest": token_hash(token)},
        )
        assert stored.is_infinity is False
        assert stored.expires_text != "infinity"
        assert "9999" not in stored.expires_text
        assert isinstance(stored.expires_at, datetime)
        assert stored.expires_at.year < 2100
        created = datetime.now(timezone.utc)
        assert created - timedelta(minutes=1) < stored.expires_at < created + timedelta(seconds=180)

        _execute(
            client.app,
            """
            UPDATE user_sessions
            SET expires_at = now() - interval '1 second'
            WHERE refresh_token_hash = :digest
            """,
            {"digest": token_hash(token)},
        )
        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_EXPIRED")
        created_at = _load_created_at(client.app, body["id"])
        assert isinstance(created_at, datetime)
        assert created_at.year < 2100


def test_idle_ttl_is_independent_of_absolute_ttl(tmp_path: Path) -> None:
    with api_client(
        tmp_path,
        session_absolute_ttl_seconds=3600,
        session_idle_ttl_seconds=60,
        session_touch_interval_seconds=10,
    ) as client:
        idle_email = _email("idle")
        registered = _register(client, idle_email)
        token = _cookie_value(_cookie_header(registered, "session"))
        _execute(
            client.app,
            """
            UPDATE user_sessions
            SET last_seen_at = now() - interval '2 hours'
            WHERE refresh_token_hash = :digest
            """,
            {"digest": token_hash(token)},
        )
        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_EXPIRED")

        client.cookies.clear()
        absolute_email = _email("absolute")
        second = _register(client, absolute_email)
        second_token = _cookie_value(_cookie_header(second, "session"))
        _execute(
            client.app,
            """
            UPDATE user_sessions
            SET expires_at = now() - interval '1 second', last_seen_at = now()
            WHERE refresh_token_hash = :digest
            """,
            {"digest": token_hash(second_token)},
        )
        client.cookies.clear()
        expired = client.get("/api/v1/auth/me", cookies={"session": second_token})
        _assert_error(expired, 401, "AUTH_EXPIRED")


def test_unset_idle_ttl_does_not_expire_old_activity(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        registered = _register(client, _email("stale"))
        token = _cookie_value(_cookie_header(registered, "session"))
        _execute(
            client.app,
            """
            UPDATE user_sessions
            SET last_seen_at = now() - interval '30 days'
            WHERE refresh_token_hash = :digest
            """,
            {"digest": token_hash(token)},
        )
        assert client.get("/api/v1/auth/me").status_code == 200
        expires_text = _scalar(
            client.app,
            "SELECT expires_at::text FROM user_sessions WHERE refresh_token_hash = :digest",
            {"digest": token_hash(token)},
        )
        assert expires_text == "infinity"


def test_disabled_account_session_is_expired(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        registered = _register(client, _email("off"))
        _execute(
            client.app,
            "UPDATE users SET status = 'disabled' WHERE id = :user_id",
            {"user_id": registered.json()["id"]},
        )
        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_EXPIRED")


def test_session_version_mismatch_is_expired(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        registered = _register(client, _email("version"))
        user_id = registered.json()["id"]
        _execute(
            client.app,
            "UPDATE users SET session_version = session_version + 1 WHERE id = :user_id",
            {"user_id": user_id},
        )
        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_EXPIRED")


def test_session_belongs_to_one_user(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        first = _register(client, _email("a"))
        first_token = _cookie_value(_cookie_header(first, "session"))
        client.cookies.clear()
        second = _register(client, _email("b"))
        second_token = _cookie_value(_cookie_header(second, "session"))
        client.cookies.clear()
        as_first = client.get("/api/v1/auth/me", cookies={"session": first_token})
        as_second = client.get("/api/v1/auth/me", cookies={"session": second_token})
        assert as_first.status_code == 200
        assert as_second.status_code == 200
        assert as_first.json()["id"] == first.json()["id"]
        assert as_second.json()["id"] == second.json()["id"]
        assert as_first.json()["email"] != as_second.json()["email"]


def test_login_failures_have_the_same_response(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    email = _email("known")
    calls: list[str] = []
    real = identity_service.verify_password

    def spy(password: str, password_hash: str) -> bool:
        calls.append(password_hash)
        return real(password, password_hash)

    monkeypatch.setattr(identity_service, "verify_password", spy)
    with api_client(tmp_path) as client:
        assert _register(client, email).status_code == 200
        calls.clear()
        unknown = _login(client, _email("missing"), "wrong-password-1")
        wrong = _login(client, email, "wrong-password-1")
        _execute(
            client.app,
            "UPDATE users SET status = 'disabled' WHERE lower(email) = lower(:email)",
            {"email": email},
        )
        disabled = _login(client, email, _PASSWORD)
        unknown_view = _error_view(unknown)
        assert unknown_view == _error_view(wrong) == _error_view(disabled)
        assert unknown_view[0] == 401
        assert unknown_view[1] == "AUTH_REQUIRED"
        assert unknown_view[2] == "邮箱或密码不正确"
        assert unknown_view[3] is None
        assert len(calls) == 3
        assert all(item.startswith("$argon2id$") for item in calls)
        sessions = _scalar(
            client.app,
            """
            SELECT count(*) FROM user_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE lower(u.email) = lower(:email)
            """,
            {"email": email},
        )
        assert sessions == 1


def test_login_updates_last_login_and_updated_at(tmp_path: Path) -> None:
    email = _email("stamp")
    with api_client(tmp_path) as client:
        created = _register(client, email)
        user_id = created.json()["id"]
        before = _one(
            client.app,
            "SELECT last_login_at, updated_at FROM users WHERE id = :user_id",
            {"user_id": user_id},
        )
        assert before.last_login_at is None
        client.cookies.clear()
        assert _login(client, email).status_code == 200
        after = _one(
            client.app,
            "SELECT last_login_at, updated_at FROM users WHERE id = :user_id",
            {"user_id": user_id},
        )
        assert after.last_login_at is not None
        assert after.updated_at == after.last_login_at


def test_logs_omit_secrets(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    email = _email("log")
    password = "pw-Secret-Log-91"
    with api_client(tmp_path) as client:
        root = logging.getLogger()
        if caplog.handler not in root.handlers:
            root.addHandler(caplog.handler)
        with caplog.at_level(logging.INFO):
            response = _register(client, email, password=password)
        assert response.status_code == 200
        session_token = _cookie_value(_cookie_header(response, "session"))
        csrf_token = _cookie_value(_cookie_header(response, "csrf_token"))
        stored_hash = _scalar(
            client.app,
            "SELECT password_hash FROM users WHERE id = :user_id",
            {"user_id": response.json()["id"]},
        )
        logged = caplog.text
        assert "/api/v1/auth/register" in logged
        assert response.json()["id"] in logged
        assert '"module": "identity"' in logged
        assert '"action": "register"' in logged
        for secret in (password, session_token, csrf_token, stored_hash, "$argon2"):
            assert secret not in logged
        assert password not in response.text
        assert stored_hash not in response.text


def test_secure_cookie_flag_follows_configuration(tmp_path: Path) -> None:
    with api_client(tmp_path, cookie_secure=True) as client:
        response = _register(client, _email("secure"))
        header = _cookie_header(response, "session").lower()
        assert "secure" in header
        assert "samesite=lax" in header


def test_register_validation_does_not_echo_the_password(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        response = client.post(
            "/api/v1/auth/register",
            json={"email": _email("bad"), "password": "nope", "display_name": "x" * 41},
        )
        _assert_error(
            response,
            422,
            "VALIDATION_FAILED",
            [
                {"field": "password", "issue": "invalid"},
                {"field": "display_name", "issue": "invalid"},
            ],
        )
        assert "nope" not in response.text


def test_ownership_and_admin_guards() -> None:
    owner = _current("user")
    other = uuid.uuid4()
    require_same_user(owner.id, owner)
    with pytest.raises(AppError) as denied:
        require_same_user(other, owner)
    assert denied.value.code == "OVERREACH"
    assert denied.value.http_status == 404
    admin = _current("admin")
    assert require_admin(admin).role == "admin"
    with pytest.raises(AppError) as forbidden:
        require_admin(owner)
    assert forbidden.value.code == "OVERREACH"
    assert forbidden.value.http_status == 404


def _register(client: TestClient, email: str, password: str = _PASSWORD, display_name: str = "Stella", **extra: object):
    body = {"email": email, "password": password, "display_name": display_name, **extra}
    return client.post("/api/v1/auth/register", json=body)


def _login(client: TestClient, email: str, password: str = _PASSWORD):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def _email(label: str) -> str:
    return f"m01-{label}-{uuid.uuid4().hex}@example.com"


def _assert_user(response, email: str, display_name: str) -> dict:
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "email", "display_name", "role", "created_at"}
    assert body["email"] == email
    assert body["display_name"] == display_name
    assert body["role"] == "user"
    assert _CREATED_AT.fullmatch(body["created_at"])
    uuid.UUID(body["id"])
    return body


def _assert_error(response, status: int, code: str, details=None) -> dict:
    body = response.json()
    assert response.status_code == status
    assert set(body) == {"code", "message", "details", "request_id"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"]
    assert body["request_id"] == response.headers["x-request-id"]
    assert body["request_id"].startswith("req_")
    if details is None:
        assert body["details"] is None
    else:
        assert body["details"] == details
    return body


def _error_view(response) -> tuple:
    body = response.json()
    return response.status_code, body["code"], body["message"], body["details"]


def _cookie_header(response, name: str) -> str:
    matches = [item for item in response.headers.get_list("set-cookie") if _cookie_name(item) == name]
    assert len(matches) == 1
    return matches[0]


def _cookie_name(header: str) -> str:
    return header.split("=", 1)[0]


def _cookie_value(header: str) -> str:
    raw = header.split(";", 1)[0].split("=", 1)[1]
    return raw.strip('"')


def _assert_cookie_flags(header: str, *, httponly: bool, secure: bool, max_age: int | None) -> None:
    lowered = header.lower()
    assert "path=/" in lowered
    assert "samesite=lax" in lowered
    assert ("httponly" in lowered) is httponly
    if secure:
        assert "secure" in lowered
    else:
        assert "secure" not in lowered
    if max_age is None:
        assert "max-age=" not in lowered
    else:
        assert f"max-age={max_age}" in lowered


def _assert_infinity_round_trip(app, digest: str) -> None:
    db = _open(app)
    try:
        loaded = db.scalar(select(UserSession).where(UserSession.refresh_token_hash == digest))
        expires_at = None if loaded is None else loaded.expires_at
        current = db.execute(text("SELECT now()")).scalar_one()
        infinity = db.execute(text("SELECT 'infinity'::timestamptz")).scalar_one()
    finally:
        db.close()
    assert expires_at is POSITIVE_INFINITY
    assert infinity is POSITIVE_INFINITY
    assert isinstance(current, datetime)
    assert current.year < 2100


def _load_created_at(app, user_id: str) -> datetime:
    db = _open(app)
    try:
        user = db.get(User, uuid.UUID(user_id))
        assert user is not None
        return user.created_at
    finally:
        db.close()


def _one(app, sql: str, params: dict):
    db = _open(app)
    try:
        return db.execute(text(sql), params).one()
    finally:
        db.close()


def _scalar(app, sql: str, params: dict):
    db = _open(app)
    try:
        return db.execute(text(sql), params).scalar_one()
    finally:
        db.close()


def _execute(app, sql: str, params: dict) -> None:
    db = _open(app)
    try:
        db.execute(text(sql), params)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _open(app) -> Session:
    return app.state.session_factory()


def _purge(app) -> None:
    db = _open(app)
    try:
        db.execute(text("DELETE FROM users WHERE email ILIKE 'm01-%@example.com'"))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _current(role: str) -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(),
        email="person@example.com",
        display_name="Person",
        role=role,
        created_at=datetime.now(timezone.utc),
    )
