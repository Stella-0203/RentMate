"""Authentication routes and dependencies reused by later modules.

Import ``get_current_user``, ``require_same_user``, and ``require_admin`` from
this module. ``shared`` does not import identity.
"""

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from app.core.settings import Settings
from app.db.session import commit_or_compensate, get_db
from app.modules.identity.renewal import needs_touch, touch_session
from app.modules.identity.schemas import CurrentUser, LoginIn, RegisterIn, UserDTO, user_dto
from app.modules.identity.service import load_current_user, login_user, logout_user, register_user
from app.modules.identity.sessions import apply_auth_cookies, clear_auth_cookies
from app.shared.errors import AppError
from app.shared.request_context import bind_request_context

router = APIRouter(prefix="/auth", tags=["auth"])
_MISSING = "资源不存在"
logger = logging.getLogger("rentmate.identity")


async def get_current_user(request: Request, db: Session = Depends(get_db)) -> CurrentUser:
    """Resolve the caller and renew the session outside the request transaction."""

    settings = _settings(request)
    loaded = load_current_user(db, request, settings)
    bind_request_context(user_id=str(loaded.current.id))
    if needs_touch(
        loaded.last_seen_at,
        datetime.now(timezone.utc),
        settings.session_touch_interval_seconds,
    ):
        engine = getattr(request.app.state, "engine", None)
        if engine is not None:
            try:
                await run_in_threadpool(
                    touch_session,
                    engine,
                    loaded.session_id,
                    loaded.session_version,
                    settings.session_touch_interval_seconds,
                )
            except Exception as exc:  # noqa: BLE001 - renewal is best effort
                # The session was already validated. A renewal failure must not
                # turn into an authentication bypass or a failed request.
                logger.warning(
                    "session renewal failed session_id=%s error=%s",
                    loaded.session_id,
                    type(exc).__name__,
                )
    return loaded.current


def require_same_user(resource_user_id: uuid.UUID, current_user: CurrentUser) -> None:
    """Reject a resource owned by someone other than the current user.

    The calling module loads the resource and passes its ``user_id``. This
    function does not query plans, properties, or other business tables.
    """

    if resource_user_id != current_user.id:
        raise AppError("OVERREACH", _MISSING)


def require_admin(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    """Allow an admin session through. Anyone else receives 404 OVERREACH."""

    if current_user.role != "admin":
        raise AppError("OVERREACH", _MISSING)
    return current_user


@router.post("/register", response_model=UserDTO)
async def register(
    payload: RegisterIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> UserDTO:
    bind_request_context(module="identity", action="register")
    current, issued = register_user(db, payload, request, _settings(request))
    commit_or_compensate(db, request)
    apply_auth_cookies(response, issued, secure=_settings(request).cookie_secure)
    bind_request_context(user_id=str(current.id))
    return user_dto(current)


@router.post("/login", response_model=UserDTO)
async def login(
    payload: LoginIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> UserDTO:
    bind_request_context(module="identity", action="login")
    current, issued = login_user(db, payload, request, _settings(request))
    commit_or_compensate(db, request)
    apply_auth_cookies(response, issued, secure=_settings(request).cookie_secure)
    bind_request_context(user_id=str(current.id))
    return user_dto(current)


@router.post("/logout", status_code=204)
async def logout(request: Request, db: Session = Depends(get_db)) -> Response:
    bind_request_context(module="identity", action="logout")
    user_id = logout_user(db, request, _settings(request))
    commit_or_compensate(db, request)
    bind_request_context(user_id=str(user_id))
    response = Response(status_code=204)
    clear_auth_cookies(response, secure=_settings(request).cookie_secure)
    return response


@router.get("/me", response_model=UserDTO)
async def me(current: CurrentUser = Depends(get_current_user)) -> UserDTO:
    bind_request_context(module="identity", action="me")
    return user_dto(current)


def _settings(request: Request) -> Settings:
    return request.app.state.settings
