"""M10 comparison routes (CMP-01 to CMP-09).

CMP-04/05/06/07 write, so they require CSRF. CMP-07 runs in its own
REPEATABLE READ session; every other route uses the request-scoped session.
"""

import uuid

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.comparison import service
from app.modules.comparison.schemas import (
    ComparisonDimensionReplace,
    ComparisonPlanCreate,
    ComparisonPlanDTO,
    ComparisonPlanList,
    ComparisonPropertyAdd,
    GeneratedResultDTO,
    ResultDTO,
    ResultList,
)
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.shared.errors import AppError

router = APIRouter(tags=["comparisons"])


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


@router.get("/plans/{plan_id}/comparisons", response_model=ComparisonPlanList)
async def list_comparisons(
    plan_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ComparisonPlanList:
    return ComparisonPlanList(items=service.list_plans(db, user, plan_id))


@router.post(
    "/plans/{plan_id}/comparisons",
    status_code=201,
    response_model=ComparisonPlanDTO,
)
async def create_comparison(
    plan_id: uuid.UUID,
    payload: ComparisonPlanCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ComparisonPlanDTO:
    _require_csrf(request)
    return service.create_plan(db, user, plan_id, payload)


@router.get("/comparisons/{cid}", response_model=ComparisonPlanDTO)
async def get_comparison(
    cid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ComparisonPlanDTO:
    return service.get_plan(db, user, cid)


@router.patch("/comparisons/{cid}", response_model=ComparisonPlanDTO)
async def replace_dimensions(
    cid: uuid.UUID,
    payload: ComparisonDimensionReplace,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ComparisonPlanDTO:
    _require_csrf(request)
    result = service.replace_dimensions(db, user, cid, payload.dimensions)
    commit_or_compensate(db, request)
    return result


@router.post("/comparisons/{cid}/properties", response_model=ComparisonPlanDTO)
async def add_property(
    cid: uuid.UUID,
    payload: ComparisonPropertyAdd,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ComparisonPlanDTO:
    _require_csrf(request)
    result = service.add_property(db, user, cid, payload)
    commit_or_compensate(db, request)
    return result


@router.delete("/comparisons/{cid}/properties/{property_id}", status_code=204)
async def remove_property(
    cid: uuid.UUID,
    property_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> Response:
    _require_csrf(request)
    service.remove_property(db, user, cid, property_id)
    commit_or_compensate(db, request)
    return Response(status_code=204)


@router.post(
    "/comparisons/{cid}/generate",
    response_model=GeneratedResultDTO,
)
async def generate(
    cid: uuid.UUID,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: CurrentUser = Depends(get_current_user),
) -> GeneratedResultDTO:
    _require_csrf(request)
    # CMP-07 is the synchronous generation transaction. Use a dedicated
    # REPEATABLE READ session so all M02/M03/M04/M09 reads share one snapshot
    # after the advisory lock; the request-scoped auth session stays separate.
    engine = request.app.state.engine.execution_options(
        isolation_level="REPEATABLE READ"
    )
    session = Session(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        result = service.generate(session, user, cid, idempotency_key)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@router.get("/comparisons/{cid}/results", response_model=ResultList)
async def list_results(
    cid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ResultList:
    return service.list_results(db, user, cid)


@router.get("/results/{rid}", response_model=ResultDTO)
async def get_result(
    rid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ResultDTO:
    return service.get_result(db, user, rid)
