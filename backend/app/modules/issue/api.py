"""M09 HTTP routes. Business rules stay in service.py; SQL stays in repo.py.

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


@router.get("/properties/{pid}/issues")
async def list_issues(
    pid: uuid.UUID,
    request: Request,
    status: IssueStatus | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    page, size = _page(request)
    rows, total = service.list_issues(db, pid, user.id, page, size, status)
    return {
        "items": [_dto(db, row) for row in rows],
        "page": page,
        "size": size,
        "total": total,
    }


@router.post("/properties/{pid}/issues", status_code=201, response_model=IssueDTO)
async def create_issue(
    pid: uuid.UUID,
    payload: IssueCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> IssueDTO:
    _require_csrf(request)
    row = service.create_issue(db, user.id, pid, payload)
    result = _dto(db, row)
    commit_or_compensate(db, request)
    return result


@router.get("/issues/{iid}", response_model=IssueDTO)
async def get_issue(
    iid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> IssueDTO:
    row = service.get_issue(db, iid, user.id)
    return _dto(db, row)


@router.patch("/issues/{iid}", response_model=IssueDTO)
async def update_issue(
    iid: uuid.UUID,
    payload: IssueUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> IssueDTO:
    _require_csrf(request)
    row = service.update_status(db, iid, user.id, payload)
    result = _dto(db, row)
    commit_or_compensate(db, request)
    return result


@router.post("/issues/{iid}/logs", status_code=201, response_model=dict)
async def append_log(
    iid: uuid.UUID,
    payload: LogCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    _require_csrf(request)
    row = service.append_log(db, iid, user.id, payload)
    result = {"id": row.id, "content": row.content, "created_at": row.created_at}
    commit_or_compensate(db, request)
    return result


@router.post("/issues/{iid}/links", status_code=201, response_model=dict)
async def add_link(
    iid: uuid.UUID,
    payload: LinkCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    _require_csrf(request)
    row = service.add_link(db, iid, user.id, payload)
    result = {
        "target_type": row.target_type,
        "target_id": row.target_id,
    }
    commit_or_compensate(db, request)
    return result
