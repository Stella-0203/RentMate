"""Production static frontend hosting for the FastAPI process.

The built Vite output is mounted on the same origin as the API:

* ``/assets/*`` serves real files from ``<dist>/assets`` with immutable caching
  and explicit JS/CSS/SVG MIME types. Missing files stay 404 (never index.html).
* ``/favicon.svg`` serves the built icon when present.
* GET/HEAD page navigations return ``<dist>/index.html`` with ``Cache-Control:
  no-cache`` so upgrades pick up new hashed assets; Vue Router keeps handling
  the client-side 404 page.
* ``/api/*``, ``/healthz``, ``/livez``, ``/docs``, ``/redoc`` and
  ``/openapi.json`` are never intercepted, so existing API/health/Origin/CSRF/
  request-id semantics stay intact.
* Non-GET/HEAD requests and file-like paths never fall back to index.html.

Only the configured dist directory is exposed; the repository root, source
trees, data/uploads, logs, backups and dotfiles are rejected or never served.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.settings import Settings, _REPO_ROOT

_HTML_CACHE_CONTROL = "no-cache, max-age=0, must-revalidate"
_ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"
_STATIC_LIKE_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}$")

# Reserved backend / non-page namespaces must never receive the SPA fallback.
_RESERVED_PREFIXES = frozenset(
    {
        "api",
        "assets",
        "healthz",
        "livez",
        "docs",
        "redoc",
        "openapi.json",
        "data",
        "uploads",
        "logs",
        "backups",
        "backend",
        "frontend",
        "mock",
    }
)

_ASSET_MEDIA_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".map": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".wasm": "application/wasm",
    ".txt": "text/plain; charset=utf-8",
}


@dataclass(frozen=True)
class FrontendStatic:
    dist_dir: Path
    index_file: Path
    assets_dir: Path
    favicon_file: Path | None


def require_frontend_static(settings: Settings) -> FrontendStatic:
    """Validate the configured production frontend directory or fail startup."""

    try:
        return _validate_frontend_dist(settings.frontend_dist_path)
    except ValueError as exc:
        raise RuntimeError(
            f"frontend production assets are unavailable: {exc}. "
            "Build the frontend (`npm run build`) and point FRONTEND_DIST_DIR at "
            "the built dist/web directory."
        ) from exc


def _validate_frontend_dist(dist_dir: Path) -> FrontendStatic:
    resolved = dist_dir.resolve()
    repo_root = _REPO_ROOT.resolve()
    if resolved == repo_root or repo_root.is_relative_to(resolved):
        raise ValueError(
            "FRONTEND_DIST_DIR must not be the repository root or one of its parents "
            f"({resolved})"
        )
    forbidden = {
        repo_root / "frontend",
        repo_root / "backend",
        repo_root / "data",
        repo_root / "mock",
    }
    if resolved in forbidden:
        raise ValueError(
            "FRONTEND_DIST_DIR must be a built dist/web directory, not project source "
            f"({resolved})"
        )
    if not resolved.is_dir():
        raise ValueError(f"directory does not exist: {resolved}")
    index_file = resolved / "index.html"
    if not index_file.is_file():
        raise ValueError(f"missing index.html: {resolved}")
    assets_dir = resolved / "assets"
    if not assets_dir.is_dir():
        raise ValueError(f"missing assets/ directory: {resolved}")
    if not any(child.is_file() for child in assets_dir.iterdir()):
        raise ValueError(f"assets/ directory is empty: {resolved}")
    favicon = resolved / "favicon.svg"
    return FrontendStatic(
        dist_dir=resolved,
        index_file=index_file,
        assets_dir=assets_dir,
        favicon_file=favicon if favicon.is_file() else None,
    )


class FrontendAssetFiles(StaticFiles):
    """Hashed production assets: explicit MIME types and long-lived caching."""

    def __init__(self, *, directory: Path) -> None:
        super().__init__(directory=str(directory), html=False, check_dir=True)

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            media_type = _ASSET_MEDIA_TYPES.get(Path(path).suffix.lower())
            if media_type is not None:
                response.headers["content-type"] = media_type
        response.headers["cache-control"] = _ASSET_CACHE_CONTROL
        response.headers["x-content-type-options"] = "nosniff"
        return response


def _index_response(frontend: FrontendStatic) -> FileResponse:
    return FileResponse(
        frontend.index_file,
        media_type="text/html; charset=utf-8",
        headers={
            "cache-control": _HTML_CACHE_CONTROL,
            "x-content-type-options": "nosniff",
        },
    )


def _is_frontend_page_path(path: str) -> bool:
    if path in ("/", "/index.html"):
        return True
    if not path.startswith("/") or "\x00" in path or "\\" in path:
        return False
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return True
    for segment in segments:
        if segment.startswith(".") or segment == "__pycache__":
            return False
    if segments[0].lower() in _RESERVED_PREFIXES:
        return False
    if _STATIC_LIKE_EXTENSION.search(segments[-1]):
        return False
    return True


class FrontendSpaMiddleware:
    """Serve index.html only for GET/HEAD frontend page navigations."""

    def __init__(self, app: ASGIApp, *, frontend: FrontendStatic) -> None:
        self.app = app
        self.frontend = frontend

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "")).upper()
        path = str(scope.get("path", ""))
        if method not in ("GET", "HEAD") or not _is_frontend_page_path(path):
            await self.app(scope, receive, send)
            return
        response = _index_response(self.frontend)
        await response(scope, receive, send)


def mount_frontend_static(app: FastAPI, frontend: FrontendStatic) -> None:
    """Register the asset mount and favicon route (SPA middleware is added separately)."""

    app.mount(
        "/assets",
        FrontendAssetFiles(directory=frontend.assets_dir),
        name="frontend-assets",
    )

    async def favicon() -> Response:
        if frontend.favicon_file is None:
            raise HTTPException(status_code=404)
        return FileResponse(
            frontend.favicon_file,
            media_type="image/svg+xml",
            headers={
                "cache-control": _HTML_CACHE_CONTROL,
                "x-content-type-options": "nosniff",
            },
        )

    app.add_api_route(
        "/favicon.svg",
        favicon,
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
