"""Production server entry: FastAPI serves the built frontend and API on one origin.

Usage (from ``backend/``, using the backend virtualenv)::

    python -m app.production --env-file D:\\path\\to\\production.env

Defaults: ``--host 127.0.0.1``, ``--port 8000``, revision-free single process,
no worker, no migrations, no LLM. Configuration comes only from explicit
process environment variables and the explicit ``--env-file``; the repository
root ``.env`` is intentionally never read, so a missing personal/production
configuration fails closed instead of inheriting development settings.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from pydantic import ValidationError

from app.application import create_app
from app.core.settings import Settings, load_settings_from_file

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def load_production_settings(env_file: str | Path | None = None) -> Settings:
    """Load production settings from explicit env/file sources only.

    When ``env_file`` is supplied it is authoritative: process environment
    variables (for example inherited DATABASE_URL / LLM_ENABLED) are ignored.
    """

    try:
        if env_file is not None:
            path = Path(env_file)
            if not path.is_file():
                raise FileNotFoundError(f"production env file not found: {path}")
            settings = load_settings_from_file(path, app_env="production")
        else:
            settings = Settings(
                _env_file=None,
                _env_file_encoding="utf-8",
                app_env="production",
            )
    except ValidationError as exc:
        fields = sorted(
            {
                str(error["loc"][0])
                for error in exc.errors()
                if error.get("loc")
            }
        )
        raise RuntimeError(
            "production configuration is incomplete or invalid"
            + (f" ({', '.join(fields)})" if fields else "")
            + ". The production entry never reads the repository root .env; "
            "provide explicit environment variables or --env-file."
        ) from exc
    if settings.llm_enabled:
        raise RuntimeError(
            "LLM_ENABLED=true is not supported by the P1.2 production server entry; "
            "the server does not start workers or model calls. Set LLM_ENABLED=false."
        )
    return settings


def create_production_app(
    *,
    env_file: str | Path | None = None,
    web_dir: str | Path | None = None,
) -> FastAPI:
    settings = load_production_settings(env_file)
    if web_dir is not None:
        settings = settings.model_copy(
            update={"frontend_dist_dir": str(Path(web_dir).resolve())}
        )
    return create_app(settings)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.production",
        description=(
            "Run the RentMate API and built frontend on one origin without Vite. "
            "Never reads the repository root .env."
        ),
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Explicit production env file (repository .env is never loaded).",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Listen address (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Listen port (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--web-dir",
        default=None,
        help="Optional override for FRONTEND_DIST_DIR (built dist or web directory).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if not 1 <= args.port <= 65535:
        print(
            f"RentMate production startup failed: invalid port {args.port!r}",
            file=sys.stderr,
        )
        return 2
    try:
        app = create_production_app(env_file=args.env_file, web_dir=args.web_dir)
    except Exception as exc:
        print(f"RentMate production startup failed: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        reload=False,
        workers=1,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
