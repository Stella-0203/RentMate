"""BUG-005 renewal: throttle, independent transaction, and session safety."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.main import create_app
from app.modules.identity.renewal import needs_touch, touch_session

_PASSWORD = "renewal12345"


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
        "session_touch_interval_seconds": 60,
    }
    values.update(overrides)
    application = create_app(Settings(_env_file=None, **values))
    with TestClient(application, headers={"Origin": "http://testserver"}) as client:
        try:
            yield client
        finally:
            _purge(application)


def _register(client: TestClient) -> str:
    email = f"m01-renewal-{uuid.uuid4().hex}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _PASSWORD, "display_name": "Renewal"},
    )
    assert response.status_code == 200, response.text
    return email


def _open(app) -> Session:
    return app.state.session_factory()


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


def _session_row(app, email: str):
    db = _open(app)
    try:
        return db.execute(
            text(
                """
                SELECT s.id, s.session_version, s.last_seen_at, s.revoked_at, s.expires_at
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE u.email = :email
                """
            ),
            {"email": email},
        ).one()
    finally:
        db.close()


def _backdate(app, email: str, seconds: int) -> None:
    _execute(
        app,
        """
        UPDATE user_sessions s
           SET last_seen_at = now() - make_interval(secs => :seconds)
          FROM users u
         WHERE u.id = s.user_id AND u.email = :email
        """,
        {"seconds": seconds, "email": email},
    )


def _purge(app) -> None:
    _execute(
        app,
        "DELETE FROM users WHERE email ILIKE 'm01-renewal-%@example.com'",
        {},
    )


def _assert_error(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


def test_needs_touch_window_boundaries() -> None:
    now = datetime.now(timezone.utc)
    assert needs_touch(None, now, 60) is True
    assert needs_touch(now - timedelta(seconds=59), now, 60) is False
    assert needs_touch(now - timedelta(seconds=60), now, 60) is True


def test_touch_interval_must_fit_idle_ttl() -> None:
    base = {
        "_env_file": None,
        "database_url": os.environ["DATABASE_URL"],
    }
    with pytest.raises(ValidationError):
        Settings(
            **base,
            session_idle_ttl_seconds=60,
            session_touch_interval_seconds=60,
        )
    settings = Settings(
        **base,
        session_idle_ttl_seconds=60,
        session_touch_interval_seconds=12,
    )
    assert settings.session_touch_interval_seconds == 12


def test_first_renewal_updates_last_seen_and_releases_connection(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _backdate(client.app, email, 120)
        before = _session_row(client.app, email).last_seen_at

        response = client.get("/api/v1/auth/me")
        assert response.status_code == 200, response.text

        after = _session_row(client.app, email).last_seen_at
        assert after > before
        assert after - before >= timedelta(seconds=60)
        assert client.app.state.engine.pool.checkedout() == 0


def test_within_window_does_not_update_again(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _backdate(client.app, email, 120)
        assert client.get("/api/v1/auth/me").status_code == 200
        first = _session_row(client.app, email).last_seen_at

        assert client.get("/api/v1/auth/me").status_code == 200
        second = _session_row(client.app, email).last_seen_at
        assert second == first


def test_after_window_renews_again(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _backdate(client.app, email, 120)
        assert client.get("/api/v1/auth/me").status_code == 200
        first = _session_row(client.app, email).last_seen_at

        _backdate(client.app, email, 120)
        assert client.get("/api/v1/auth/me").status_code == 200
        second = _session_row(client.app, email).last_seen_at
        assert second > first


def test_concurrent_renewal_collapses_to_one_update(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _backdate(client.app, email, 120)
        row = _session_row(client.app, email)

        def renew() -> bool:
            return touch_session(
                client.app.state.engine,
                row.id,
                row.session_version,
                60,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: renew(), range(2)))

        assert sum(1 for value in results if value) == 1
        assert client.app.state.engine.pool.checkedout() == 0


def test_revoked_session_is_rejected_and_not_renewed(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _execute(
            client.app,
            """
            UPDATE user_sessions s SET revoked_at = now()
              FROM users u WHERE u.id = s.user_id AND u.email = :email
            """,
            {"email": email},
        )
        _backdate(client.app, email, 120)
        before = _session_row(client.app, email).last_seen_at

        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_EXPIRED")
        after = _session_row(client.app, email).last_seen_at
        assert after == before


def test_expired_session_is_rejected_and_not_renewed(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _execute(
            client.app,
            """
            UPDATE user_sessions s SET expires_at = now() - interval '1 second'
              FROM users u WHERE u.id = s.user_id AND u.email = :email
            """,
            {"email": email},
        )
        _backdate(client.app, email, 120)
        before = _session_row(client.app, email).last_seen_at

        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_EXPIRED")
        after = _session_row(client.app, email).last_seen_at
        assert after == before


def test_touch_skips_revoked_row(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _execute(
            client.app,
            """
            UPDATE user_sessions s SET revoked_at = now()
              FROM users u WHERE u.id = s.user_id AND u.email = :email
            """,
            {"email": email},
        )
        _backdate(client.app, email, 120)
        row = _session_row(client.app, email)
        before = row.last_seen_at

        assert touch_session(
            client.app.state.engine,
            row.id,
            row.session_version,
            60,
        ) is False
        assert _session_row(client.app, email).last_seen_at == before


def test_concurrent_revoke_and_renewal_does_not_resurrect(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _backdate(client.app, email, 120)
        row = _session_row(client.app, email)
        barrier = threading.Barrier(2)

        def renew() -> bool:
            barrier.wait()
            return touch_session(
                client.app.state.engine,
                row.id,
                row.session_version,
                60,
            )

        def revoke() -> None:
            db = _open(client.app)
            try:
                barrier.wait()
                db.execute(
                    text("UPDATE user_sessions SET revoked_at = now() WHERE id = :id"),
                    {"id": row.id},
                )
                db.commit()
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            renew_future = pool.submit(renew)
            revoke_future = pool.submit(revoke)
            revoke_future.result()
            renew_future.result()

        final = _session_row(client.app, email)
        assert final.revoked_at is not None
        _assert_error(client.get("/api/v1/auth/me"), 401, "AUTH_EXPIRED")


def test_renewal_failure_does_not_bypass_auth(tmp_path: Path) -> None:
    with api_client(tmp_path) as client:
        email = _register(client)
        _backdate(client.app, email, 120)
        row = _session_row(client.app, email)
        before = row.last_seen_at

        locker = _open(client.app)
        try:
            locker.execute(
                text("SELECT id FROM user_sessions WHERE id = :id FOR UPDATE"),
                {"id": row.id},
            )
            response = client.get("/api/v1/auth/me")
            assert response.status_code == 200, response.text
            assert _session_row(client.app, email).last_seen_at == before
        finally:
            locker.rollback()
            locker.close()

        # Releasing the lock allows the next request to renew normally.
        assert client.get("/api/v1/auth/me").status_code == 200
        assert _session_row(client.app, email).last_seen_at > before
        assert client.app.state.engine.pool.checkedout() == 0
