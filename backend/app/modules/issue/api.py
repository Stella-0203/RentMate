"""M09 HTTP routes. Business rules stay in service.py; SQL stays in repo.py.

Router prefix is deliberately omitted so the project owner can mount it at
/api/v1 together with the other modules in app/main.py.
"""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.modules.issue import repo, service
from app.modules.issue.schemas import (
    IssueCreate,
    IssueDTO,
    IssueStatus,
    IssueUpdate,
    LinkCreate,
    LogCreate,
    issue_dto,
)
from app.shared.errors import AppError

router = APIRouter(tags=["issue"])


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


def _dto(db: Session, row) -> IssueDTO:
    return issue_dto(
        db,
        row,
        links=repo.list_links(db, row.id),
        logs=repo.list_logs(db, row.id),
    )


@router.get("/properties/{property_id}/issues")
async def list_issues(
    property_id: uuid.UUID,
    request: Request,
    status: IssueStatus | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    page, size = _page(request)
    rows, total = service.list_issues(db, property_id, user.id, page, size, status)
    return {
        "items": [_dto(db, row) for row in rows],
        "page": page,
        "size": size,
        "total": total,
    }


@router.post("/properties/{property_id}/issues", status_code=201, response_model=IssueDTO)
async def create_issue(
    property_id: uuid.UUID,
    payload: IssueCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> IssueDTO:
    _require_csrf(request)
    row = service.create_issue(db, user.id, property_id, payload)
    return _dto(db, row)


@router.get("/issues/{issue_id}", response_model=IssueDTO)
async def get_issue(
    issue_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> IssueDTO:
    row = service.get_issue(db, issue_id, user.id)
    return _dto(db, row)


@router.patch("/issues/{issue_id}", response_model=IssueDTO)
async def update_issue(
    issue_id: uuid.UUID,
    payload: IssueUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> IssueDTO:
    _require_csrf(request)
    row = service.update_status(db, issue_id, user.id, payload)
    return _dto(db, row)


@router.post("/issues/{issue_id}/logs", status_code=201, response_model=dict)
async def append_log(
    issue_id: uuid.UUID,
    payload: LogCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    _require_csrf(request)
    row = service.append_log(db, issue_id, user.id, payload)
    return {"id": row.id, "content": row.content, "created_at": row.created_at}


@router.post("/issues/{issue_id}/links", status_code=201, response_model=dict)
async def add_link(
    issue_id: uuid.UUID,
    payload: LinkCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    _require_csrf(request)
    row = service.add_link(db, issue_id, user.id, payload)
    return {
        "target_type": row.target_type,
        "target_id": row.target_id,
    }
