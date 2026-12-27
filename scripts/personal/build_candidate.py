"""Build a repeatable RentMate candidate runtime directory for Windows personal use.

The output folder contains the four BAT entry points, the personal orchestrator,
the FastAPI backend runtime files, the Docker Compose file and prebuilt frontend
assets. It never calls npm; build the frontend separately on the build machine
(`cd frontend && npm ci && npm run build`) and pass its dist directory here.

Usage:
    python scripts/personal/build_candidate.py --output <empty-dir> --dist <frontend-dist>
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _copy_file(src: Path, dst: Path) -> None:
    if not src.is_file():
        raise SystemExit(f"missing required source file: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _copy_tree(src: Path, dst: Path, *, ignore_names: set[str] | None = None) -> None:
    if not src.is_dir():
        raise SystemExit(f"missing required source directory: {src}")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache")
    if ignore_names:
        existing = ignore
        names = tuple(sorted(ignore_names))
        ignore = lambda directory, entries: set(existing(directory, entries)) | {n for n in entries if n in names}
    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


def _validate_dist(dist: Path) -> None:
    if not dist.is_dir():
        raise SystemExit(f"frontend dist directory does not exist: {dist}")
    if not (dist / "index.html").is_file():
        raise SystemExit(f"frontend dist is missing index.html: {dist}")
    assets = dist / "assets"
    if not assets.is_dir() or not any(p.is_file() for p in assets.iterdir()):
        raise SystemExit(f"frontend dist is missing a non-empty assets/ directory: {dist}")


def build(output: Path, dist: Path) -> tuple[int, int]:
    output = output.resolve()
    repo = REPO_ROOT.resolve()
    if output == repo or repo.is_relative_to(output):
        raise SystemExit("output directory must not be the repository root or one of its parents")
    if output.exists() and any(output.iterdir()):
        raise SystemExit(f"output directory must be empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    _validate_dist(dist)

    copy_names = [
        "Install.bat",
        "Start.bat",
        "Stop.bat",
        "Check.bat",
        "ConfigureAI.bat",
        "scripts/__init__.py",
    ]
    for rel in copy_names:
        src = REPO_ROOT / rel
        if src.exists():
            _copy_file(src, output / rel)

    _copy_file(REPO_ROOT / "scripts/personal/entry.ps1", output / "scripts/personal/entry.ps1")
    _copy_file(
        REPO_ROOT / "scripts/personal/rentmate_personal.py",
        output / "scripts/personal/rentmate_personal.py",
    )
    _copy_file(
        REPO_ROOT / "scripts/personal/configure_ai.py",
        output / "scripts/personal/configure_ai.py",
    )
    _copy_file(REPO_ROOT / "ops/personal/docker-compose.yml", output / "ops/personal/docker-compose.yml")
    _copy_file(
        REPO_ROOT / "ops/personal/personal.env.example",
        output / "ops/personal/personal.env.example",
    )

    backend = REPO_ROOT / "backend"
    _copy_tree(backend / "app", output / "backend/app")
    _copy_tree(backend / "alembic", output / "backend/alembic", ignore_names={"__pycache__"})
    _copy_file(backend / "alembic.ini", output / "backend/alembic.ini")
    _copy_file(backend / "pyproject.toml", output / "backend/pyproject.toml")
    _copy_file(
        backend / "requirements-runtime.lock.txt",
        output / "backend/requirements-runtime.lock.txt",
    )
    _copy_file(
        backend / "requirements-dev.lock.txt",
        output / "backend/requirements-dev.lock.txt",
    )
    for script_rel in ("scripts/__init__.py", "scripts/create_admin.py"):
        if (backend / script_rel).is_file():
            _copy_file(backend / script_rel, output / "backend" / script_rel)

    _copy_tree(dist, output / "frontend/dist")

    files = [p for p in output.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    return len(files), total_bytes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a RentMate Windows personal runtime candidate directory.")
    parser.add_argument("--output", required=True, help="Empty output directory for the candidate runtime.")
    parser.add_argument(
        "--dist",
        default=str(REPO_ROOT / "frontend" / "dist"),
        help="Built frontend dist directory (default: frontend/dist).",
    )
    args = parser.parse_args(argv)
    count, total = build(Path(args.output), Path(args.dist))
    print(f"Candidate runtime built: {Path(args.output).resolve()}")
    print(f"Files: {count}, bytes: {total}")
    print("Entry points: Install.bat, Start.bat, Stop.bat, Check.bat, ConfigureAI.bat")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
