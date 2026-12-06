"""Claim HTTP boundary: current/history lists and M07-C disposition."""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.extraction import service
from app.modules.extraction.queries import ClaimQuery
from app.modules.extraction.schemas import ClaimDisposeIn, ClaimDisposeOut, ClaimPage
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.shared.errors import AppError

router = APIRouter(tags=["claims"])


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


@router.post("/claims/{clid}/dispose", response_model=ClaimDisposeOut)
async def dispose_claim(
    clid: uuid.UUID,
    payload: ClaimDisposeIn,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ClaimDisposeOut:
    _require_csrf(request)
    result = service.dispose(db, user, clid, payload)
    commit_or_compensate(db, request)
    return result


@router.get("/communications/{cid}/claims", response_model=ClaimPage)
async def list_communication_claims(
    cid: uuid.UUID,
    disposition: str | None = None,
    job_id: uuid.UUID | None = None,
    include_history: bool = False,
    version_id: uuid.UUID | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ClaimPage:
    """COMM-05: current round by default; history is opt-in."""

    return ClaimQuery.communication_page(
        db,
        user,
        cid,
        disposition=disposition,
        job_id=job_id,
        include_history=include_history,
        version_id=version_id,
    )


@router.get("/viewings/{vid}/claims", response_model=ClaimPage)
async def list_viewing_claims(
    vid: uuid.UUID,
    disposition: str | None = None,
    job_id: uuid.UUID | None = None,
    include_history: bool = False,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ClaimPage:
    """VIEW-07: current round by default; history is opt-in."""

    return ClaimQuery.viewing_page(
        db,
        user,
        vid,
        disposition=disposition,
        job_id=job_id,
        include_history=include_history,
    )
