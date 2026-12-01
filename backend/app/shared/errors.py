"""Unified API error envelope. Callers raise AppError; this module owns the HTTP status."""

from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.shared.request_context import new_request_id, request_id_from_scope, set_error_code

# Non-2xx codes only. IDEMPOTENT_REPLAY and JOB_FAILED stay success bodies.
ERROR_STATUS: dict[str, int] = {
    "AUTH_REQUIRED": 401,
    "AUTH_EXPIRED": 401,
    "REGISTRATION_DISABLED": 403,
    "CSRF_INVALID": 403,
    "OVERREACH": 404,
    "NOT_FOUND": 404,
    "VERSION_CONFLICT": 409,
    "STATE_ILLEGAL": 409,
    "PAYLOAD_TOO_LARGE": 413,
    "UNSUPPORTED_FORMAT": 415,
    "VALIDATION_FAILED": 422,
    "INTERNAL_ERROR": 500,
}

_SUCCESS_ONLY_CODES = frozenset({"IDEMPOTENT_REPLAY", "JOB_FAILED"})
_LOC_PREFIXES = frozenset({"body", "query", "path", "header", "cookie"})
_VALIDATION_MESSAGE = "请求参数不正确"
_NOT_FOUND_MESSAGE = "资源不存在"
_INTERNAL_MESSAGE = "系统繁忙"

Details = list[Any] | dict[str, Any] | None


class AppError(Exception):
    """Business or request error with a frozen code and status."""

    def __init__(
        self,
        code: str,
        message: str,
        http_status: int | None = None,
        details: Details = None,
    ) -> None:
        if code in _SUCCESS_ONLY_CODES or code not in ERROR_STATUS:
            raise ValueError(f"unknown error code: {code}")
        expected = ERROR_STATUS[code]
        if http_status is not None and http_status != expected:
            raise ValueError(f"status for {code} must be {expected}")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("error message must be a non-empty string")
        if details is not None and not isinstance(details, (list, dict)):
            raise ValueError("details must be an array, object, or null")
        self.code = code
        self.message = message
        self.http_status = expected
        self.details = details
        super().__init__(code)


def error_body(code: str, message: str, details: Details, request_id: str) -> dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "details": details,
        "request_id": request_id,
    }


def error_response(request: Request, code: str, message: str, details: Details) -> JSONResponse:
    request_id = _request_id(request)
    set_error_code(code)
    response = JSONResponse(
        status_code=ERROR_STATUS[code],
        content=error_body(code, message, details, request_id),
    )
    response.headers["X-Request-Id"] = request_id
    return response


def internal_error_response(request_id: str) -> JSONResponse:
    response = JSONResponse(
        status_code=500,
        content=error_body("INTERNAL_ERROR", _INTERNAL_MESSAGE, None, request_id),
    )
    response.headers["X-Request-Id"] = request_id
    return response


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(HTTPException, _http_exception_handler)


async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return error_response(request, exc.code, exc.message, exc.details)


async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    details: list[dict[str, str]] = []
    for item in exc.errors():
        if not isinstance(item, Mapping):
            continue
        details.append(
            {
                "field": _field_name(item.get("loc")),
                "issue": "required" if item.get("type") == "missing" else "invalid",
            }
        )
    if not details:
        details = [{"field": "body", "issue": "invalid"}]
    return error_response(request, "VALIDATION_FAILED", _VALIDATION_MESSAGE, details)


async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    if exc.status_code == 404:
        return error_response(request, "NOT_FOUND", _NOT_FOUND_MESSAGE, None)
    # 405 and any other framework status keep Starlette/FastAPI's detail body.
    headers = getattr(exc, "headers", None)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)


def _request_id(request: Request) -> str:
    found = request_id_from_scope(request.scope)
    if found is not None:
        return found
    return new_request_id()


def _field_name(loc: object) -> str:
    if not isinstance(loc, Sequence) or isinstance(loc, (str, bytes)):
        return "body"
    parts = [part for part in loc if part not in _LOC_PREFIXES]
    while parts and isinstance(parts[-1], int):
        parts.pop()
    if not parts:
        return "body"
    return str(parts[-1])
