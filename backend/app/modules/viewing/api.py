"""Viewing HTTP routes. Business rules stay in the viewing service."""

import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.modules.viewing.checklist import create_viewing_with_checklist
from app.modules.viewing.schemas import (
    ObservationCreate,
    ObservationDTO,
    ViewingCreate,
    ViewingDTO,
    ViewingList,
    ViewingUpdate,
)
from app.modules.viewing.service import (
    add_observation,
    enqueue_observation_organization,
    get_viewing,
    list_viewings,
    update_viewing,
)
from app.shared.errors import AppError

router = APIRouter(tags=["viewings"])


class OrganizeAccepted(BaseModel):
    job_id: uuid.UUID
    replayed: bool


async def list_property_viewings(
    pid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ViewingList:
    return ViewingList(items=list_viewings(db, user, pid))


async def create_property_viewing(
    pid: uuid.UUID,
    payload: ViewingCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ViewingDTO:
    _require_csrf(request)
    result = create_viewing_with_checklist(db, user, pid, payload.viewed_at, payload.remark)
    commit_or_compensate(db, request)
    return result


async def read_viewing(
    vid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ViewingDTO:
    return get_viewing(db, user, vid)


async def patch_viewing(
    vid: uuid.UUID,
    payload: ViewingUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ViewingDTO:
    _require_csrf(request)
    result = update_viewing(db, user, vid, payload)
    commit_or_compensate(db, request)
    return result


async def create_observation(
    vid: uuid.UUID,
    payload: ObservationCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ObservationDTO:
    _require_csrf(request)
    result = add_observation(db, user, vid, payload)
    commit_or_compensate(db, request)
    return result


async def organize_viewing(
    vid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> JSONResponse:
    _require_csrf(request)
    header = request.headers.get("idempotency-key")
    if header is None:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "Idempotency-Key", "issue": "required"}],
        )
    result = enqueue_observation_organization(db, user, vid, header)
    commit_or_compensate(db, request)
    body = OrganizeAccepted(job_id=result.job_id, replayed=result.replayed)
    return JSONResponse(
        content=body.model_dump(mode="json"),
        status_code=200 if result.replayed else 202,
    )


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


router.add_api_route(
    "/properties/{pid}/viewings",
    list_property_viewings,
    methods=["GET"],
    response_model=ViewingList,
)
router.add_api_route(
    "/properties/{pid}/viewings",
    create_property_viewing,
    methods=["POST"],
    response_model=ViewingDTO,
    status_code=201,
)
router.add_api_route("/viewings/{vid}", read_viewing, methods=["GET"], response_model=ViewingDTO)
router.add_api_route("/viewings/{vid}", patch_viewing, methods=["PATCH"], response_model=ViewingDTO)
router.add_api_route(
    "/viewings/{vid}/observations",
    create_observation,
    methods=["POST"],
    response_model=ObservationDTO,
    status_code=201,
)
router.add_api_route("/viewings/{vid}/organize", organize_viewing, methods=["POST"])
