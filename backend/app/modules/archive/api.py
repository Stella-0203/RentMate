"""Material HTTP routes. Business rules stay in the archive service."""

import uuid
from collections.abc import Callable

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db.session import commit_or_compensate, get_db, register_storage_compensation
from app.modules.archive.item_schemas import MaterialClaims
from app.modules.archive.schemas import (
    ExtractAccepted,
    ExtractIn,
    ImpactLink,
    ImpactOut,
    AffectedItems,
    LinkIn,
    LinkOut,
    MaterialPage,
    PasteIn,
    UploadAccepted,
    material_dto,
)
from app.modules.archive.service import (
    create_link,
    delete_material,
    get_owned_material,
    impact_for,
    latest_job,
    list_property_materials,
    material_candidates,
    persist_prepared_upload,
    prepare_upload_file,
    read_content,
    reextract,
    remove_link,
    upload_text,
)
from app.modules.archive.uploads import read_json_body, read_upload
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.ports.storage import LocalStorage, StoragePort
from app.shared.errors import AppError

router = APIRouter(tags=["materials"])
_MISSING = "资源不存在"
_PAGE_ERROR = [{"field": "page", "issue": "invalid"}]
_UPLOAD_REQUEST_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file"],
                "properties": {
                    "file": {"type": "string", "format": "binary"},
                },
            }
        },
        "application/json": {
            "schema": {
                "type": "object",
                "required": ["content_text"],
                "properties": {
                    "content_text": {"type": "string", "maxLength": 20000},
                    "original_filename": {"type": "string", "maxLength": 200},
                },
            }
        },
    },
}


async def upload_material(
    pid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> UploadAccepted:
    _require_csrf(request)
    storage = _storage(request)
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        try:
            raw = await read_json_body(request, _settings(request).max_upload_bytes)
            payload = PasteIn.model_validate_json(raw)
        except ValidationError as exc:
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "content_text", "issue": "invalid"}],
            ) from exc
        material, job = upload_text(
            db,
            user,
            pid,
            payload.content_text,
            payload.original_filename,
        )
    else:
        filename, declared, data = await read_upload(request, _settings(request).max_upload_bytes)
        prepared = prepare_upload_file(
            db, _settings(request), user, pid, filename, declared, data
        )
        if prepared.material_type == "image":
            outcome = None
        else:
            # End the read-only auth/ownership transaction before waiting for a
            # parse slot or parsing. No database connection is held while the
            # bounded parse pool works.
            db.rollback()
            outcome = await request.app.state.parse_pool.parse(
                prepared.material_type, data
            )
        material, job = persist_prepared_upload(
            db,
            storage,
            user,
            pid,
            prepared,
            data,
            outcome,
            _arm(request, storage),
        )
    commit_or_compensate(db, request)
    return UploadAccepted(material=material_dto(material, job), job=job)


async def list_materials(
    pid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> MaterialPage:
    page, size = _page(request)
    rows, total = list_property_materials(db, user, pid, page=page, size=size)
    return MaterialPage(
        items=[material_dto(row, latest_job(db, row.id)) for row in rows],
        page=page,
        size=size,
        total=total,
    )


async def get_material(
    mid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    material = get_owned_material(db, user, mid)
    return material_dto(material, latest_job(db, material.id))


async def download_content(
    mid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> Response:
    body, mime = read_content(db, _storage(request), user, mid)
    return Response(content=body, media_type=mime)


async def get_impact(
    mid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> ImpactOut:
    material, links, labels, impact = impact_for(db, user, mid)
    will_clear, will_keep, will_clear_assertions = impact
    return ImpactOut(
        material_id=material.id,
        links=[
            ImpactLink(target_type=link.target_type, target_id=link.target_id, label=labels.get(link.target_id))
            for link in links
        ],
        affected_items=AffectedItems(will_clear=will_clear, will_keep=will_keep),
        will_clear_assertions=will_clear_assertions,
    )


async def get_material_claims(
    mid: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> MaterialClaims:
    return MaterialClaims(items=material_candidates(db, user, mid))


async def delete_one(
    mid: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> Response:
    _require_csrf(request)
    delete_material(db, user, mid)
    commit_or_compensate(db, request)
    return Response(status_code=204)


async def extract_again(
    mid: uuid.UUID,
    request: Request,
    payload: ExtractIn | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> Response:
    _require_csrf(request)
    header = request.headers.get("idempotency-key")
    if header is None:
        raise AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": "Idempotency-Key", "issue": "required"}])
    job_id, replayed = reextract(
        db,
        user,
        mid,
        header,
        payload.property_id if payload is not None else None,
    )
    commit_or_compensate(db, request)
    body = ExtractAccepted(job_id=job_id, replayed=replayed)
    return Response(
        content=body.model_dump_json(),
        media_type="application/json",
        status_code=200 if replayed else 202,
    )


async def add_link(
    mid: uuid.UUID,
    payload: LinkIn,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> LinkOut:
    _require_csrf(request)
    link = create_link(db, user, mid, payload.target_type, payload.target_id)
    result = LinkOut(
        id=link.id,
        material_id=link.material_id,
        target_type=link.target_type,
        target_id=link.target_id,
        linked_at=link.linked_at,
    )
    commit_or_compensate(db, request)
    return result


async def drop_link(
    mid: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> Response:
    _require_csrf(request)
    remove_link(db, user, mid, target_type, target_id)
    commit_or_compensate(db, request)
    return Response(status_code=204)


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


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _storage(request: Request) -> StoragePort:
    return LocalStorage(_settings(request).storage_path)


def _arm(request: Request, storage: StoragePort) -> Callable[[str], None]:
    def arm(key: str) -> None:
        register_storage_compensation(request, storage.delete, key)

    return arm


router.add_api_route("/properties/{pid}/materials", list_materials, methods=["GET"], response_model=MaterialPage)
router.add_api_route(
    "/properties/{pid}/materials",
    upload_material,
    methods=["POST"],
    response_model=UploadAccepted,
    status_code=202,
    openapi_extra={"requestBody": _UPLOAD_REQUEST_BODY},
)
router.add_api_route("/materials/{mid}", get_material, methods=["GET"])
router.add_api_route("/materials/{mid}/content", download_content, methods=["GET"])
router.add_api_route("/materials/{mid}/impact", get_impact, methods=["GET"], response_model=ImpactOut)
router.add_api_route(
    "/materials/{mid}/claims",
    get_material_claims,
    methods=["GET"],
    response_model=MaterialClaims,
)
router.add_api_route("/materials/{mid}", delete_one, methods=["DELETE"], status_code=204)
router.add_api_route(
    "/materials/{mid}/extract",
    extract_again,
    methods=["POST"],
    response_model=ExtractAccepted,
)
router.add_api_route(
    "/materials/{mid}/links",
    add_link,
    methods=["POST"],
    response_model=LinkOut,
    status_code=201,
)
router.add_api_route(
    "/materials/{mid}/links/{target_type}/{target_id}",
    drop_link,
    methods=["DELETE"],
    status_code=204,
)
