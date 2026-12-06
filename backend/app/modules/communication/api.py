"""M06 HTTP routes. Business rules stay in service.py; SQL stays in repo.py.

COMM-01..04. Router prefix is deliberately omitted so the project owner can
mount it at /api/v1 together with the other modules in app/main.py.
COMM-05 (GET /communications/{cid}/claims) belongs to M07.
"""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.communication import repo, service
from app.modules.communication.schemas import (
    CommunicationCreate,
    CommunicationDTO,
    VersionCreate,
    VersionDTO,
    communication_dto,
    version_dto,
)
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.shared.errors import AppError

router = APIRouter(tags=["communication"])


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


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


def _dto(db: Session, record) -> CommunicationDTO:
    return communication_dto(
        record,
        versions=repo.list_versions(db, record.id),
        attachments=repo.list_attachments(db, record.id),
    )


@router.get("/properties/{pid}/communications")
async def list_communications(
    pid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    page, size = _page(request)
    rows, total = service.list_communications(db, pid, user.id, page, size)
    return {
        "items": [_dto(db, row) for row in rows],
        "page": page,
        "size": size,
        "total": total,
    }


@router.post(
    "/properties/{pid}/communications",
    status_code=201,
    response_model=CommunicationDTO,
)
async def create_communication(
    pid: uuid.UUID,
    payload: CommunicationCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> CommunicationDTO:
    _require_csrf(request)
    record = service.create_communication(db, user.id, pid, payload)
    result = _dto(db, record)
    commit_or_compensate(db, request)
    return result


@router.get("/communications/{cid}", response_model=CommunicationDTO)
async def get_communication(
    cid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> CommunicationDTO:
    record = service.get_communication(db, cid, user.id)
    return _dto(db, record)


@router.post(
    "/communications/{cid}/versions",
    status_code=201,
    response_model=VersionDTO,
)
async def append_version(
    cid: uuid.UUID,
    payload: VersionCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> VersionDTO:
    _require_csrf(request)
    version = service.append_version(db, user.id, cid, payload)
    result = version_dto(version)
    commit_or_compensate(db, request)
    return result
