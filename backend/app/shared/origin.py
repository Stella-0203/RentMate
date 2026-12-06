"""Origin/Referer allowlist validation for unsafe HTTP methods.

The browser sets ``Origin`` on cross-site (and same-site) unsafe requests.  This
module validates only the request headers; it never trusts ``Forwarded``,
``X-Forwarded-Host`` or similar proxy headers.  The allowlist contains exact
``scheme://host[:port]`` origins.  Paths, queries and fragments are not part of
an origin, and matching is exact after normalization (never substring/prefix).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.shared.errors import error_body
from app.shared.request_context import (
    new_request_id,
    request_id_from_scope,
    set_error_code,
)

logger = logging.getLogger("rentmate.security")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_MISSING_MESSAGE = "跨站请求校验失败"
_INVALID_ORIGIN = "invalid origin"
_INVALID_REFERER = "invalid referer"
_MISMATCH = "origin/referer mismatch"
_MISSING = "missing origin and referer"
_DUPLICATE = "duplicate origin/referer header"


def normalize_origin(value: str | None, *, allow_path: bool = False) -> str | None:
    """Return a normalized origin or ``None`` when the value is invalid.

    ``allow_path`` is used for ``Referer``: its path/query/fragment are ignored
    and only the origin part is returned.  For ``Origin`` and allowlist entries
    a non-empty path is rejected because it is not a valid origin.
    """

    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.lower() == "null":
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        return None
    if not parts.netloc or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if not allow_path:
        if parts.path not in {"", "/"} or parts.query or parts.fragment:
            return None
    try:
        port = parts.port
        host = parts.hostname.lower()
    except ValueError:
        return None
    if port is not None and not 1 <= port <= 65535:
        return None
    default_port = 80 if scheme == "http" else 443
    if port == default_port:
        port = None
    host_part = f"[{host}]" if ":" in host else host
    suffix = "" if port is None else f":{port}"
    return f"{scheme}://{host_part}{suffix}"


def parse_allowed_origins(raw: str) -> tuple[str, ...]:
    """Parse the comma-separated allowlist; raise on any invalid entry."""

    if not raw:
        return ()
    origins: list[str] = []
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        normalized = normalize_origin(candidate)
        if normalized is None:
            raise ValueError(f"invalid allowed origin: {candidate!r}")
        if normalized not in origins:
            origins.append(normalized)
    return tuple(origins)


def origin_failure_reason(
    origin: str | None,
    referer: str | None,
    allowed_origins: Iterable[str],
) -> str | None:
    """Return a stable reason when the request origin is not trusted."""

    allowed = frozenset(allowed_origins)
    origin_value = origin.strip() if isinstance(origin, str) else origin
    referer_value = referer.strip() if isinstance(referer, str) else referer
    if origin_value is not None:
        normalized_origin = normalize_origin(origin_value)
        if normalized_origin is None or normalized_origin not in allowed:
            return _INVALID_ORIGIN
        if referer_value is not None:
            normalized_referer = normalize_origin(referer_value, allow_path=True)
            if normalized_referer is None:
                return _INVALID_REFERER
            if normalized_referer != normalized_origin:
                return _MISMATCH
        return None
    if referer_value is not None:
        normalized_referer = normalize_origin(referer_value, allow_path=True)
        if normalized_referer is None or normalized_referer not in allowed:
            return _INVALID_REFERER
        return None
    return _MISSING


def _single_header(scope: Scope, name: bytes) -> tuple[str | None, bool]:
    values = [
        value.decode("latin-1")
        for key, value in scope.get("headers", ())
        if key.lower() == name
    ]
    if not values:
        return None, False
    if len(values) != 1:
        return None, True
    text = values[0].strip()
    if not text:
        return None, True
    return text, False


class OriginValidationMiddleware:
    """Reject unsafe requests whose Origin/Referer is not explicitly allowed."""

    def __init__(self, app: ASGIApp, allowed_origins: tuple[str, ...]) -> None:
        self.app = app
        self.allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "")).upper()
        if method in SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        origin, duplicate_origin = _single_header(scope, b"origin")
        referer, duplicate_referer = _single_header(scope, b"referer")
        if duplicate_origin or duplicate_referer:
            reason = _DUPLICATE
        else:
            reason = origin_failure_reason(origin, referer, self.allowed_origins)
        if reason is None:
            await self.app(scope, receive, send)
            return

        request_id = request_id_from_scope(scope) or new_request_id()
        set_error_code("CSRF_INVALID")
        logger.warning(
            "cross-site request rejected method=%s path=%s reason=%s",
            method,
            scope.get("path", ""),
            reason,
        )
        response = JSONResponse(
            status_code=403,
            content=error_body("CSRF_INVALID", _MISSING_MESSAGE, None, request_id),
        )
        response.headers["X-Request-Id"] = request_id
        await response(scope, receive, send)
