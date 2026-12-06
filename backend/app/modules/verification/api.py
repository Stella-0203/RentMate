"""M08 verification HTTP routes. Business rules stay in service.py."""

import uuid

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.modules.verification import service
from app.modules.verification.schemas import (
    ArchiveLinkRequest,
    DispositionRequest,
    VerificationCreateRequest,
    VerificationCreateResponse,
    VerificationItemView,
    VerificationTaskList,
    VerificationTaskView,
)
from app.shared.errors import AppError

router = APIRouter(tags=["verifications"])


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


@router.get(
    "/properties/{pid}/verifications",
    response_model=VerificationTaskList,
)
async def list_verifications(
    pid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationTaskList:
    return VerificationTaskList(items=service.list_tasks(db, user, pid))


@router.post(
    "/properties/{pid}/verifications",
    status_code=202,
    response_model=VerificationCreateResponse,
    responses={200: {"model": VerificationCreateResponse, "description": "重复提交，replayed=true"}},
)
async def create_verification(
    pid: uuid.UUID,
    payload: VerificationCreateRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationCreateResponse:
    _require_csrf(request)
    created = service.create_task(
        db,
        user,
        pid,
        payload.material_id,
        request.headers.get("idempotency-key", ""),
    )
    commit_or_compensate(db, request)
    response.status_code = 200 if created.replayed else 202
    return VerificationCreateResponse(
        verification_id=created.task_id,
        job_id=created.job_id,
        replayed=created.replayed,
    )


@router.post(
    "/verifications/{vid}/recheck",
    status_code=202,
    response_model=VerificationCreateResponse,
    responses={200: {"model": VerificationCreateResponse, "description": "同一重核 Key 重放"}},
)
async def recheck_verification(
    vid: uuid.UUID,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationCreateResponse:
    _require_csrf(request)
    created = service.recheck_task(
        db,
        user,
        vid,
        request.headers.get("idempotency-key", ""),
    )
    commit_or_compensate(db, request)
    response.status_code = 200 if created.replayed else 202
    return VerificationCreateResponse(
        verification_id=created.task_id,
        job_id=created.job_id,
        replayed=created.replayed,
    )


@router.get("/verifications/{vid}", response_model=VerificationTaskView)
async def get_verification(
    vid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationTaskView:
    return service.get_task(db, user, vid)


@router.get("/verification-items/{viid}", response_model=VerificationItemView)
async def get_verification_item(
    viid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationItemView:
    return service.get_item(db, user, viid)


@router.post(
    "/verification-items/{viid}/disposition",
    response_model=VerificationItemView,
)
async def dispose_verification_item(
    viid: uuid.UUID,
    payload: DispositionRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationItemView:
    _require_csrf(request)
    result = service.dispose_item(
        db,
        user,
        viid,
        payload.action,
        payload.excerpt,
        payload.note,
    )
    commit_or_compensate(db, request)
    return result


@router.post(
    "/verification-items/{viid}/archive-link",
    response_model=VerificationItemView,
)
async def link_verification_archive(
    viid: uuid.UUID,
    payload: ArchiveLinkRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationItemView:
    _require_csrf(request)
    result = service.link_archive_item(db, user, viid, payload.archive_item_id)
    commit_or_compensate(db, request)
    return result


@router.delete(
    "/verification-items/{viid}/archive-link",
    response_model=VerificationItemView,
)
async def clear_verification_archive(
    viid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VerificationItemView:
    _require_csrf(request)
    result = service.clear_archive_item(db, user, viid)
    commit_or_compensate(db, request)
    return result
