"""Session tokens, cookie attributes, CSRF comparison, and expiry rules."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from starlette.responses import Response

from app.db.infinity import POSITIVE_INFINITY, TimestamptzInfinity

SESSION_COOKIE = "session"
CSRF_COOKIE = "csrf_token"
CSRF_HEADER = "x-csrf-token"


@dataclass(frozen=True)
class IssuedCredentials:
    session_token: str
    csrf_token: str
    max_age: int | None

    def __repr__(self) -> str:
        return f"IssuedCredentials(max_age={self.max_age!r})"


def new_credentials(max_age: int | None) -> IssuedCredentials:
    session_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    if csrf_token == session_token:
        csrf_token = secrets.token_urlsafe(32)
    return IssuedCredentials(session_token=session_token, csrf_token=csrf_token, max_age=max_age)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def expires_at_for(now: datetime, absolute_ttl_seconds: int | None) -> datetime | TimestamptzInfinity:
    """Return a finite deadline, or PostgreSQL infinity when no absolute TTL is configured."""

    if absolute_ttl_seconds is None:
        return POSITIVE_INFINITY
    return _aware(now) + timedelta(seconds=absolute_ttl_seconds)


def absolute_deadline_reached(expires_at: object, now: datetime) -> bool:
    if isinstance(expires_at, TimestamptzInfinity):
        return False
    if not isinstance(expires_at, datetime):
        return True
    return _aware(expires_at) <= _aware(now)


def idle_deadline_reached(
    last_seen_at: datetime | None,
    now: datetime,
    idle_ttl_seconds: int | None,
) -> bool:
    if idle_ttl_seconds is None or last_seen_at is None:
        return False
    return _aware(now) - _aware(last_seen_at) >= timedelta(seconds=idle_ttl_seconds)


def csrf_matches(header: str | None, cookie: str | None) -> bool:
    if not header or not cookie:
        return False
    return secrets.compare_digest(header, cookie)


def apply_auth_cookies(response: Response, credentials: IssuedCredentials, *, secure: bool) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=credentials.session_token,
        max_age=credentials.max_age,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    response.set_cookie(
        key=CSRF_COOKIE,
        value=credentials.csrf_token,
        max_age=credentials.max_age,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def clear_auth_cookies(response: Response, *, secure: bool) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=secure, httponly=False, samesite="lax")


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
