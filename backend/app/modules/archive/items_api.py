"""Information-item HTTP routes. State changes stay in the item service."""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db.session import commit_or_compensate, get_db
from app.modules.archive.item_schemas import (
    ConfirmIn,
    DifferencePage,
    HistoryPage,
    ItemCreate,
    ItemDTO,
    ItemDetail,
    ItemPage,
    RecheckIn,
    RecheckResult,
    ResolveIn,
    ResolveResult,
    VersionIn,
)
from app.modules.archive.difference_service import resolve_difference
from app.modules.archive.recheck_service import resolve_recheck
from app.modules.archive.items_service import (
    confirm_item,
    create_manual_item,
    exclude_item,
    get_item,
    list_differences,
    list_history,
    list_items,
    restore_item,
)
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.shared.errors import AppError

router = APIRouter(tags=["items"])
_STATUSES = frozenset({"pending", "confirmed", "recheck", "excluded"})
_PAGE_ERROR = [{"field": "page", "issue": "invalid"}]


async def create_item(
    pid: uuid.UUID,
    payload: ItemCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    _require_csrf(request)
    return create_manual_item(db, user, pid, payload)


async def list_property_items(
    pid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ItemPage:
    page, size = _page(request)
    status = request.query_params.get("confirm_status")
    category = request.query_params.get("category")
    if status is not None and status not in _STATUSES:
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "confirm_status", "issue": "invalid"}],
        )
    if category is not None and not category.strip():
        raise AppError(
            "VALIDATION_FAILED",
            "请求参数不正确",
            details=[{"field": "category", "issue": "invalid"}],
        )
    rows, total = list_items(
        db,
        user,
        pid,
        confirm_status=status,
        category=category.strip() if category is not None else None,
        page=page,
        size=size,
    )
    return ItemPage(items=rows, page=page, size=size, total=total)


async def read_item(
    iid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ItemDetail:
    return get_item(db, user, iid)


async def confirm(
    iid: uuid.UUID,
    payload: ConfirmIn,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    _require_csrf(request)
    result = confirm_item(db, user, iid, payload.version, payload.value)
    commit_or_compensate(db, request)
    return result


async def exclude(
    iid: uuid.UUID,
    payload: VersionIn,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    _require_csrf(request)
    result = exclude_item(db, user, iid, payload.version)
    commit_or_compensate(db, request)
    return result


async def restore(
    iid: uuid.UUID,
    payload: VersionIn,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    _require_csrf(request)
    result = restore_item(db, user, iid, payload.version)
    commit_or_compensate(db, request)
    return result


async def read_history(
    iid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> HistoryPage:
    return HistoryPage(items=list_history(db, user, iid))


async def read_differences(
    iid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> DifferencePage:
    return DifferencePage(items=list_differences(db, user, iid))


async def recheck(
    iid: uuid.UUID,
    payload: RecheckIn,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> RecheckResult:
    _require_csrf(request)
    result = resolve_recheck(db, user, iid, payload.outcome, payload.version, payload.payload)
    commit_or_compensate(db, request)
    return result


async def resolve(
    did: uuid.UUID,
    payload: ResolveIn,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ResolveResult:
    _require_csrf(request)
    result = resolve_difference(
        db,
        user,
        did,
        payload.outcome,
        payload.version,
        payload.note,
        payload.conditions,
    )
    commit_or_compensate(db, request)
    return result


def _require_csrf(request: Request) -> None:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")


def _page(request: Request) -> tuple[int, int]:
    raw_page = request.query_params.get("page", "1")
    raw_size = request.query_params.get("size", "20")
    if not raw_page.isdigit() or not raw_size.isdigit():
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=_PAGE_ERROR)
    page = int(raw_page)
    size = int(raw_size)
    if page < 1 or not 1 <= size <= 100:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=_PAGE_ERROR)
    return page, size


router.add_api_route("/properties/{pid}/items", list_property_items, methods=["GET"], response_model=ItemPage)
router.add_api_route(
    "/properties/{pid}/items",
    create_item,
    methods=["POST"],
    response_model=ItemDTO,
    status_code=201,
)
router.add_api_route("/items/{iid}", read_item, methods=["GET"], response_model=ItemDetail)
router.add_api_route("/items/{iid}/confirm", confirm, methods=["POST"], response_model=ItemDTO)
router.add_api_route("/items/{iid}/exclude", exclude, methods=["POST"], response_model=ItemDTO)
router.add_api_route("/items/{iid}/restore", restore, methods=["POST"], response_model=ItemDTO)
router.add_api_route("/items/{iid}/recheck", recheck, methods=["POST"], response_model=RecheckResult)
router.add_api_route("/items/{iid}/history", read_history, methods=["GET"], response_model=HistoryPage)
router.add_api_route("/items/{iid}/differences", read_differences, methods=["GET"], response_model=DifferencePage)
router.add_api_route(
    "/differences/{did}/resolve",
    resolve,
    methods=["POST"],
    response_model=ResolveResult,
)
