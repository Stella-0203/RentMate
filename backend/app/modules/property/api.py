"""M03 HTTP routes. Business rules stay in service.py; SQL stays in repo.py.

Router prefix is deliberately omitted so the project owner can mount it at
/api/v1 together with the other modules in app/main.py.
"""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.modules.property import service
from app.modules.property.schemas import (
    PropertyCreate,
    PropertyDTO,
    PropertyOverviewDTO,
    PropertyUpdate,
    overview_dto,
    property_dto,
)
from app.shared.errors import AppError

router = APIRouter(tags=["property"])


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


def _dto(db, row):
    counts = service.derived_counts(db, row)
    return property_dto(
        row,
        material_count=counts[0],
        pending_item_count=counts[1],
        open_issue_count=counts[2],
    )


def _page(request: Request) -> tuple[int, int]:
    raw_page = request.query_params.get("page", "1")
    raw_size = request.query_params.get("size", "20")
    if not raw_page.isdigit() or not raw_size.isdigit():
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "page", "issue": "invalid"}],
        )
    page, size = int(raw_page), int(raw_size)
    if page < 1 or size < 1 or size > 100:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "page", "issue": "invalid"}],
        )
    return page, size


@router.get("/plans/{plan_id}/properties")
async def list_properties(
    plan_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    plan = service.get_owned_plan(db, plan_id, user.id)
    page, size = _page(request)
    rows, total = service.list_properties(db, plan, page, size)
    return {
        "items": [_dto(db, row) for row in rows],
        "page": page,
        "size": size,
        "total": total,
    }


@router.post(
    "/plans/{plan_id}/properties", status_code=201, response_model=PropertyDTO
)
async def create_property(
    plan_id: uuid.UUID,
    payload: PropertyCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> PropertyDTO:
    _require_csrf(request)
    plan = service.get_owned_plan(db, plan_id, user.id)
    row = service.create_property(db, plan, payload)
    return _dto(db, row)


@router.get("/properties/{pid}", response_model=PropertyDTO)
async def get_property(
    pid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> PropertyDTO:
    row = service.get_owned_property(db, pid, user.id)
    return _dto(db, row)


@router.patch("/properties/{pid}", response_model=PropertyDTO)
async def update_property(
    pid: uuid.UUID,
    payload: PropertyUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> PropertyDTO:
    _require_csrf(request)
    row = service.get_owned_property(db, pid, user.id)
    updated = service.update_property(db, row, payload)
    result = _dto(db, updated)
    commit_or_compensate(db, request)
    return result


@router.get("/properties/{pid}/overview", response_model=PropertyOverviewDTO)
async def property_overview(
    pid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> PropertyOverviewDTO:
    row = service.get_owned_property(db, pid, user.id)
    sections, badges = service.overview_counts(db, row)
    return overview_dto(row.id, sections=sections, badges=badges)
