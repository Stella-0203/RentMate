"""P3.2-A AI configuration binding and status endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.agent import ai_service
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.shared.errors import AppError

router = APIRouter(prefix="/ai", tags=["ai"])


class BindingCodeOut(BaseModel):
    code: str
    expires_at: datetime


class BindIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64)
    installation_id: str = Field(min_length=1, max_length=64)
    installation_secret: str = Field(min_length=32, max_length=256)
    confirm_rebind: bool = False


class BoundUserOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str


class BindOut(BaseModel):
    installation_id: uuid.UUID
    bound_user: BoundUserOut
    bound_at: datetime
    rebound: bool


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


@router.post("/binding-codes", response_model=BindingCodeOut)
async def create_binding_code(
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> BindingCodeOut:
    _require_csrf(request)
    code, expires_at = ai_service.create_binding_code(db, user)
    commit_or_compensate(db, request)
    return BindingCodeOut(code=code, expires_at=expires_at)


@router.post("/bind", response_model=BindOut)
async def bind_installation(
    payload: BindIn,
    request: Request,
    db: Session = Depends(get_db),
) -> BindOut:
    result = ai_service.claim_binding(
        db,
        code=payload.code,
        installation_id=payload.installation_id,
        installation_secret=payload.installation_secret,
        confirm_rebind=payload.confirm_rebind,
    )
    commit_or_compensate(db, request)
    return BindOut(
        installation_id=result.installation_id,
        bound_user=BoundUserOut(
            id=result.user_id,
            email=result.email,
            display_name=result.display_name,
        ),
        bound_at=result.bound_at,
        rebound=result.rebound,
    )


@router.get("/status")
async def ai_status(
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    return ai_service.read_local_ai_status(
        db,
        request.app.state.settings,
        user,
    )
