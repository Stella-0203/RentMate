"""Register, login, logout, and session resolution."""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.core.settings import Settings
from app.modules.identity.models import User, UserSession
from app.modules.identity.passwords import dummy_password_hash, hash_password, verify_password
from app.modules.identity.repo import find_session_user, find_user_by_email
from app.modules.identity.schemas import CurrentUser, LoginIn, RegisterIn
from app.modules.identity.sessions import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    IssuedCredentials,
    absolute_deadline_reached,
    csrf_matches,
    expires_at_for,
    idle_deadline_reached,
    new_credentials,
    token_hash,
)
from app.shared.errors import AppError

LOGIN_FAILURE = "邮箱或密码不正确"
_DUPLICATE_EMAIL = [{"field": "email", "issue": "duplicate"}]


@dataclass(frozen=True)
class LoadedSession:
    """Read-only authentication result; renewal happens outside this session."""

    current: CurrentUser
    session_id: uuid.UUID
    session_version: int
    last_seen_at: datetime | None


def register_user(
    db: Session,
    payload: RegisterIn,
    request: Request,
    settings: Settings,
) -> tuple[CurrentUser, IssuedCredentials]:
    if not settings.allow_register:
        raise AppError("REGISTRATION_DISABLED", "当前未开放注册")
    if find_user_by_email(db, payload.email) is not None:
        raise _duplicate_email()
    user = User(
        email=payload.email,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        role="user",
        status="active",
        session_version=0,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        if _is_duplicate_email(exc):
            raise _duplicate_email() from None
        raise
    db.refresh(user)
    issued = _issue_session(db, user, request, settings)
    return _to_current(user), issued


def login_user(
    db: Session,
    payload: LoginIn,
    request: Request,
    settings: Settings,
) -> tuple[CurrentUser, IssuedCredentials]:
    user = find_user_by_email(db, payload.email)
    if user is None:
        verify_password(payload.password, dummy_password_hash())
        raise AppError("AUTH_REQUIRED", LOGIN_FAILURE)
    password_ok = verify_password(payload.password, user.password_hash)
    if not password_ok or user.status != "active":
        raise AppError("AUTH_REQUIRED", LOGIN_FAILURE)
    now = _now()
    user.last_login_at = now
    user.updated_at = now
    issued = _issue_session(db, user, request, settings)
    return _to_current(user), issued


def logout_user(db: Session, request: Request, settings: Settings) -> uuid.UUID:
    user, row = _resolve(db, request, settings)
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")
    row.revoked_at = _now()
    db.flush()
    return user.id


def load_current_user(db: Session, request: Request, settings: Settings) -> LoadedSession:
    """Validate the session and return read-only renewal metadata.

    This function deliberately does not write ``last_seen_at``. The caller renews
    the row in a separate short transaction after the request-level checks pass.
    """

    user, row = _resolve(db, request, settings)
    return LoadedSession(
        current=_to_current(user),
        session_id=row.id,
        session_version=row.session_version,
        last_seen_at=row.last_seen_at,
    )


def _resolve(db: Session, request: Request, settings: Settings) -> tuple[User, UserSession]:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        raise AppError("AUTH_REQUIRED", "请先登录")
    found = find_session_user(db, token_hash(raw))
    if found is None:
        raise AppError("AUTH_REQUIRED", "请先登录")
    row, user = found
    now = _now()
    if row.revoked_at is not None or user.status != "active" or row.session_version != user.session_version:
        raise AppError("AUTH_EXPIRED", "登录已失效")
    if absolute_deadline_reached(row.expires_at, now) or idle_deadline_reached(
        row.last_seen_at,
        now,
        settings.session_idle_ttl_seconds,
    ):
        raise AppError("AUTH_EXPIRED", "登录已失效")
    return user, row


def _issue_session(db: Session, user: User, request: Request, settings: Settings) -> IssuedCredentials:
    issued = new_credentials(settings.session_absolute_ttl_seconds)
    now = _now()
    db.add(
        UserSession(
            user_id=user.id,
            refresh_token_hash=token_hash(issued.session_token),
            session_version=user.session_version,
            user_agent=_user_agent(request),
            ip_hash=_ip_hash(request),
            expires_at=expires_at_for(now, settings.session_absolute_ttl_seconds),
            last_seen_at=now,
        )
    )
    db.flush()
    return issued


def _to_current(user: User) -> CurrentUser:
    return CurrentUser(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        created_at=user.created_at,
    )


def _duplicate_email() -> AppError:
    return AppError("VALIDATION_FAILED", "该邮箱已注册", details=_DUPLICATE_EMAIL)


def _is_duplicate_email(exc: IntegrityError) -> bool:
    orig = exc.orig
    constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if constraint == "ux_users_email_lower":
        return True
    return "ux_users_email_lower" in str(orig).lower()


def _user_agent(request: Request) -> str | None:
    raw = request.headers.get("user-agent", "").strip()
    if not raw:
        return None
    return raw[:300]


def _ip_hash(request: Request) -> str | None:
    host = request.client.host if request.client is not None else ""
    if not host:
        return None
    return hashlib.sha256(host.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)
