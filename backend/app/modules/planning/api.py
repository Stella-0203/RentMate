"""M02 HTTP routes. Business rules stay in service.py; SQL stays in repo.py.

Router prefix is deliberately omitted here so the project owner can mount it
at /api/v1 together with the other modules in app/main.py.
"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.modules.planning import service
from app.modules.planning.schemas import (
    PlanCreate,
    PlanDTO,
    PlanUpdate,
    RequirementCreate,
    RequirementDTO,
    RequirementUpdate,
    plan_dto,
    requirement_dto,
)
from app.shared.errors import AppError

router = APIRouter(tags=["planning"])


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


def _dto(db, row):
    counts = service.plan_counts(db, row.id)
    return plan_dto(row, requirement_count=counts[0], property_count=counts[1])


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


@router.get("/plans")
async def list_plans(
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    page, size = _page(request)
    rows, total = service.list_plans(db, user.id, page, size)
    items = [
        _dto(db, row) for row in rows
    ]
    return {"items": items, "page": page, "size": size, "total": total}


@router.post("/plans", status_code=201, response_model=PlanDTO)
async def create_plan(
    payload: PlanCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> PlanDTO:
    _require_csrf(request)
    row = service.create_plan(db, user.id, payload)
    return _dto(db, row)


@router.get("/plans/{plan_id}", response_model=PlanDTO)
async def get_plan(
    plan_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> PlanDTO:
    row = service.get_owned_plan(db, plan_id, user.id)
    return _dto(db, row)


@router.patch("/plans/{plan_id}", response_model=PlanDTO)
async def update_plan(
    plan_id: uuid.UUID,
    payload: PlanUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> PlanDTO:
    _require_csrf(request)
    row = service.get_owned_plan(db, plan_id, user.id)
    updated = service.update_plan(db, row, payload)
    result = _dto(db, updated)
    commit_or_compensate(db, request)
    return result


@router.get("/plans/{plan_id}/requirements")
async def list_requirements(
    plan_id: uuid.UUID,
    request: Request,
    status: Literal["active", "shelved"] | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    plan = service.get_owned_plan(db, plan_id, user.id)
    page, size = _page(request)
    rows, total = service.list_requirements(db, plan, page, size, status=status)
    return {
        "items": [requirement_dto(row) for row in rows],
        "page": page,
        "size": size,
        "total": total,
    }


@router.post(
    "/plans/{plan_id}/requirements", status_code=201, response_model=RequirementDTO
)
async def create_requirement(
    plan_id: uuid.UUID,
    payload: RequirementCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> RequirementDTO:
    _require_csrf(request)
    plan = service.get_owned_plan(db, plan_id, user.id)
    row = service.create_requirement(db, plan, payload)
    return requirement_dto(row)


@router.patch("/requirements/{rid}", response_model=RequirementDTO)
async def patch_requirement(
    rid: uuid.UUID,
    payload: RequirementUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> RequirementDTO:
    _require_csrf(request)
    row = _owned_requirement(db, rid, user.id)
    updated = service.patch_requirement(db, row, payload)
    result = requirement_dto(updated)
    commit_or_compensate(db, request)
    return result


@router.delete("/requirements/{rid}", status_code=204)
async def delete_requirement(
    rid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    _require_csrf(request)
    row = _owned_requirement(db, rid, user.id)
    service.delete_requirement(db, row)
    commit_or_compensate(db, request)


def _owned_requirement(
    db: Session, requirement_id: uuid.UUID, user_id: uuid.UUID
):
    from app.modules.planning import repo
    from app.shared.errors import AppError

    row = repo.get_owned_requirement(db, requirement_id, user_id)
    if row is None:
        raise AppError("OVERREACH", "资源不存在")
    return row
