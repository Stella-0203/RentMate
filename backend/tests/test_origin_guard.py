"""HTTP-level Origin/Referer guard tests.

The guard is installed by ``create_app``.  Module-specific test apps built with
``FastAPI()`` directly do not install it; these tests use the production factory.
"""

import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core.settings import Settings
from app.main import create_app

_ALLOWED = "http://allowed.test"
_OTHER_ALLOWED = "http://other.test:8080"
_PREFIX = "w1-origin-"
_PASSWORD = "w1-origin-password"


def _settings(tmp_path, **overrides) -> Settings:
    values = {
        "database_url": os.environ["DATABASE_URL"],
        "storage_dir": str(tmp_path / "uploads"),
        "llm_enabled": False,
        "allow_register": True,
        "cookie_secure": False,
        "session_absolute_ttl_seconds": None,
        "session_idle_ttl_seconds": None,
        "allowed_origins": f"{_ALLOWED},{_OTHER_ALLOWED}",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _client(tmp_path, **overrides) -> TestClient:
    return TestClient(create_app(_settings(tmp_path, **overrides)))


def _headers(origin: str | None = None, referer: str | None = None, **extra: str) -> dict[str, str]:
    headers = dict(extra)
    if origin is not None:
        headers["Origin"] = origin
    if referer is not None:
        headers["Referer"] = referer
    return headers


def _email(label: str = "user") -> str:
    return f"{_PREFIX}{label}-{uuid.uuid4().hex[:10]}@example.com"


def _register(client: TestClient, email: str | None = None, headers: dict[str, str] | None = None):
    return client.post(
        "/api/v1/auth/register",
        headers=headers if headers is not None else _headers(_ALLOWED),
        json={"email": email or _email(), "password": _PASSWORD, "display_name": "Origin"},
    )


def _csrf(client: TestClient) -> str:
    return client.cookies.get("csrf_token")


@pytest.fixture(autouse=True)
def _cleanup():
    _purge()
    yield
    _purge()


def _purge() -> None:
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.begin() as db:
            users = db.execute(
                text("SELECT id FROM users WHERE email LIKE :p"), {"p": f"{_PREFIX}%"}
            ).scalars().all()
            if users:
                db.execute(
                    text("DELETE FROM user_sessions WHERE user_id = ANY(:ids)"),
                    {"ids": users},
                )
                db.execute(
                    text("DELETE FROM rental_plans WHERE user_id = ANY(:ids)"),
                    {"ids": users},
                )
                db.execute(text("DELETE FROM users WHERE id = ANY(:ids)"), {"ids": users})
    finally:
        engine.dispose()


def test_allowed_origin_register_login_logout_and_business_write(tmp_path):
    with _client(tmp_path) as client:
        email = _email("ok")
        registered = _register(client, email, _headers(_ALLOWED))
        assert registered.status_code == 200
        assert client.cookies.get("session")
        csrf = _csrf(client)
        assert csrf

        created = client.post(
            "/api/v1/plans",
            headers=_headers(_ALLOWED, **{"X-CSRF-Token": csrf}),
            json={"name": "W1 origin"},
        )
        assert created.status_code == 201, created.text

        logged_out = client.post(
            "/api/v1/auth/logout",
            headers=_headers(_ALLOWED, **{"X-CSRF-Token": csrf}),
        )
        assert logged_out.status_code == 204

        # login again with an allowed origin
        logged_in = client.post(
            "/api/v1/auth/login",
            headers=_headers(_ALLOWED),
            json={"email": email, "password": _PASSWORD},
        )
        assert logged_in.status_code == 200


def test_disallowed_origin_is_rejected_before_auth_and_business_logic(tmp_path):
    with _client(tmp_path) as client:
        email = _email("blocked")
        register = _register(client, email, _headers("http://evil.test"))
        assert register.status_code == 403
        assert register.json()["code"] == "CSRF_INVALID"
        assert register.headers["x-request-id"] == register.json()["request_id"]
        assert client.cookies.get("session") is None

        # A valid session + CSRF does not rescue a bad Origin.
        registered = _register(client, email)
        assert registered.status_code == 200
        csrf = _csrf(client)
        plan = client.post(
            "/api/v1/plans",
            headers=_headers("http://evil.test", **{"X-CSRF-Token": csrf}),
            json={"name": "must not exist"},
        )
        assert plan.status_code == 403
        assert plan.json()["code"] == "CSRF_INVALID"


def test_referer_fallback_and_mismatch(tmp_path):
    with _client(tmp_path) as client:
        # No Origin, allowed Referer: reaches the route (401 without a session).
        fallback = client.post(
            "/api/v1/plans",
            headers=_headers(None, f"{_ALLOWED}/login"),
            json={"name": "fallback"},
        )
        assert fallback.status_code == 401
        assert fallback.json()["code"] == "AUTH_REQUIRED"

        same = client.post(
            "/api/v1/plans",
            headers=_headers(_ALLOWED, f"{_ALLOWED}/login"),
            json={"name": "same"},
        )
        assert same.status_code == 401
        assert same.json()["code"] == "AUTH_REQUIRED"

        # Origin and Referer must describe the same origin.
        mismatch = client.post(
            "/api/v1/plans",
            headers=_headers(_ALLOWED, f"{_OTHER_ALLOWED}/login"),
            json={"name": "mismatch"},
        )
        assert mismatch.status_code == 403
        assert mismatch.json()["code"] == "CSRF_INVALID"

        invalid_referer = client.post(
            "/api/v1/plans",
            headers=_headers(None, "about:client"),
            json={"name": "invalid"},
        )
        assert invalid_referer.status_code == 403


def test_missing_origin_and_referer_is_rejected(tmp_path):
    with _client(tmp_path) as client:
        response = client.post("/api/v1/plans", json={"name": "missing"})
        assert response.status_code == 403
        assert response.json()["code"] == "CSRF_INVALID"


def test_malformed_and_lookalike_origins_are_rejected(tmp_path):
    with _client(tmp_path) as client:
        cases = [
            "null",
            f"{_ALLOWED}.evil.test",
            f"http://evil{_ALLOWED}",
            f"{_ALLOWED}/path",
            f"{_ALLOWED}?x=1",
            "ftp://allowed.test",
            "http://user:pass@allowed.test",
            f"{_ALLOWED}, {_OTHER_ALLOWED}",
        ]
        for origin in cases:
            response = client.post(
                "/api/v1/plans",
                headers=_headers(origin),
                json={"name": "bad"},
            )
            assert response.status_code == 403, (origin, response.text)


def test_protocol_port_and_default_port_normalization(tmp_path):
    with _client(tmp_path) as client:
        # default port is equivalent
        default_port = client.post(
            "/api/v1/plans",
            headers=_headers("http://allowed.test:80"),
            json={"name": "port"},
        )
        assert default_port.status_code == 401

        # https is a different origin
        https = client.post(
            "/api/v1/plans",
            headers=_headers("https://allowed.test"),
            json={"name": "https"},
        )
        assert https.status_code == 403

        # different port is a different origin
        wrong_port = client.post(
            "/api/v1/plans",
            headers=_headers("http://allowed.test:8080"),
            json={"name": "port"},
        )
        assert wrong_port.status_code == 403


def test_safe_methods_are_not_blocked(tmp_path):
    with _client(tmp_path) as client:
        response = client.get("/healthz", headers=_headers("http://evil.test"))
        assert response.status_code in {200, 503}
        assert response.status_code != 403


def test_auth_endpoints_require_origin_but_not_new_csrf(tmp_path):
    with _client(tmp_path) as client:
        # login/register have no CSRF requirement, but do have an Origin check.
        blocked_login = client.post(
            "/api/v1/auth/login",
            headers=_headers("http://evil.test"),
            json={"email": _email(), "password": _PASSWORD},
        )
        assert blocked_login.status_code == 403

        email = _email("auth")
        registered = _register(client, email)
        assert registered.status_code == 200
        csrf = _csrf(client)

        # Logout keeps the existing Service-layer CSRF check.
        blocked_logout = client.post(
            "/api/v1/auth/logout",
            headers=_headers(_ALLOWED),
        )
        assert blocked_logout.status_code == 403
        assert blocked_logout.json()["code"] == "CSRF_INVALID"
        # session was not revoked by the failed logout
        assert client.get("/api/v1/auth/me", headers=_headers(_ALLOWED)).status_code == 200

        assert (
            client.post(
                "/api/v1/auth/logout",
                headers=_headers(_ALLOWED, **{"X-CSRF-Token": csrf}),
            ).status_code
            == 204
        )


def test_empty_allowlist_fails_startup(tmp_path):
    with pytest.raises(RuntimeError, match="ALLOWED_ORIGINS"):
        create_app(_settings(tmp_path, allowed_origins=""))


def test_csrf_still_required_after_origin_passes(tmp_path):
    with _client(tmp_path) as client:
        _register(client)
        missing_csrf = client.post(
            "/api/v1/plans",
            headers=_headers(_ALLOWED),
            json={"name": "no csrf"},
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "CSRF_INVALID"

        wrong_csrf = client.post(
            "/api/v1/plans",
            headers=_headers(_ALLOWED, **{"X-CSRF-Token": "wrong"}),
            json={"name": "wrong csrf"},
        )
        assert wrong_csrf.status_code == 403
        assert wrong_csrf.json()["code"] == "CSRF_INVALID"
