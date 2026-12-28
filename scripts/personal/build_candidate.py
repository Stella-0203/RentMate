"""Build a repeatable RentMate Windows runtime package.

Two modes share one explicit delivery whitelist:

* Candidate directory (backward compatible):
    python scripts/personal/build_candidate.py --output <empty-dir> --dist <frontend-dist>
* Formal release package (runtime directory + deterministic ZIP + SHA-256):
    python scripts/personal/build_candidate.py --release --formal-release --output <empty-parent> --dist <frontend-dist>
    -> <empty-parent>/RentMate-<version>-Windows-x64/
    -> <empty-parent>/RentMate-<version>-Windows-x64.zip
    -> <empty-parent>/RentMate-<version>-Windows-x64.zip.sha256
    -> release-info.json release_status = "formal-release"

``--release`` without ``--formal-release`` keeps the existing candidate build
semantics (``release_status`` = "delivery-candidate-unreleased"), so a regular
candidate package is never mislabeled as a formal release.

The product version is read from the repository ``VERSION`` file and must match
``backend/pyproject.toml``, ``frontend/package.json`` and the FastAPI fallback
version in ``backend/app/application.py``. The script never calls npm; build the
frontend separately (``cd frontend && npm ci && npm run build``) and pass its dist
directory. Nothing is written outside the requested output directory, and any
failure removes partial artifacts instead of leaving an apparently valid package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
ZIP_FIXED_DATE = (2020, 1, 1, 0, 0, 0)
RELEASE_STATUS_CANDIDATE = "delivery-candidate-unreleased"
RELEASE_STATUS_FORMAL = "formal-release"
RELEASE_STATUSES = (RELEASE_STATUS_CANDIDATE, RELEASE_STATUS_FORMAL)
GIT_COMMIT_RE = re.compile(r"[0-9a-f]{40}")

BAT_ENTRIES = ("Install.bat", "Start.bat", "Stop.bat", "Check.bat", "ConfigureAI.bat")
USER_DOCS = (
    "Windows安装指南.md",
    "用户使用手册.md",
    "智能识别配置指南.md",
    "常见问题及故障排查.md",
    "数据管理与安全说明.md",
)
PROMPT_FILES = (
    "extract_commitments.md",
    "extract_contract_items.md",
    "extract_material.md",
    "organize_observation.md",
)
REQUIRED_RUNTIME_PACKAGES = (
    "alembic",
    "argon2-cffi",
    "fastapi",
    "openai",
    "psycopg",
    "psycopg-binary",
    "pydantic",
    "pydantic-settings",
    "pypdf",
    "python-docx",
    "python-multipart",
    "sqlalchemy",
    "uvicorn",
)

FORBIDDEN_SEGMENTS = frozenset(
    {
        ".git",
        ".idea",
        ".pytest_cache",
        ".venv",
        "__pycache__",
        "_review",
        "backups",
        "data",
        "logs",
        "node_modules",
        "secrets",
        "tests",
        "uploads",
        "venv",
    }
)
FORBIDDEN_SUFFIXES = frozenset(
    {
        ".backup",
        ".dpapi",
        ".dump",
        ".key",
        ".log",
        ".map",
        ".p12",
        ".pem",
        ".pfx",
        ".pyc",
        ".pyo",
        ".sqlite",
        ".sqlite3",
    }
)
SECRET_PATTERNS = (
    ("api-key-like token", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "database URL with literal password",
        re.compile(r"postgresql(?:\+[a-z0-9]+)?://[^/\s:@]+:([^@\s/]+)@"),
    ),
)
PLACEHOLDER_PASSWORD_MARKERS = ("<", ">", "{", "***", "change-me", "example", "password")


class BuildError(RuntimeError):
    """Fatal packaging error; no valid package may be left behind."""


@dataclass(frozen=True)
class ReleaseResult:
    package_name: str
    package_dir: Path
    zip_path: Path
    sha256_path: Path
    sha256: str
    file_count: int
    total_bytes: int
    version: str
    release_status: str


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_file(src: Path, dst: Path) -> None:
    if not src.is_file():
        raise BuildError(f"missing required source file: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _copy_tree(src: Path, dst: Path) -> None:
    if not src.is_dir():
        raise BuildError(f"missing required source directory: {src}")
    ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        "*.pyo",
        ".pytest_cache",
        ".DS_Store",
        "Thumbs.db",
    )
    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


def _read_version(repo_root: Path) -> str:
    version_file = repo_root / "VERSION"
    if not version_file.is_file():
        raise BuildError(f"missing version source file: {version_file}")
    raw = version_file.read_text(encoding="utf-8").strip()
    if not VERSION_RE.fullmatch(raw):
        raise BuildError(f"VERSION must contain a semantic product version (x.y.z), got {raw!r}")
    return raw


def _check_version_consistency(repo_root: Path, version: str) -> None:
    problems: list[str] = []
    pyproject = (repo_root / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    if match is None or match.group(1) != version:
        problems.append(
            f"backend/pyproject.toml version {match.group(1) if match else 'missing'!r} != VERSION {version!r}"
        )
    package_json = json.loads((repo_root / "frontend" / "package.json").read_text(encoding="utf-8"))
    if package_json.get("version") != version:
        problems.append(
            f"frontend/package.json version {package_json.get('version')!r} != VERSION {version!r}"
        )
    package_lock = repo_root / "frontend" / "package-lock.json"
    if package_lock.is_file():
        lock = json.loads(package_lock.read_text(encoding="utf-8"))
        root_version = (lock.get("packages", {}).get("", {}) or {}).get("version")
        if lock.get("version") != version or root_version != version:
            problems.append(
                f"frontend/package-lock.json version ({lock.get('version')!r}/{root_version!r}) "
                f"!= VERSION {version!r}"
            )
    application_py = (repo_root / "backend" / "app" / "application.py").read_text(encoding="utf-8")
    fallback = re.search(r'^_FALLBACK_VERSION\s*=\s*"([^"]+)"', application_py, re.MULTILINE)
    if fallback is None or fallback.group(1) != version:
        problems.append(
            "backend/app/application.py _FALLBACK_VERSION "
            f"{fallback.group(1) if fallback else 'missing'!r} != VERSION {version!r}"
        )
    if problems:
        raise BuildError("version consistency check failed: " + "; ".join(problems))


def _migration_head(repo_root: Path) -> str:
    versions_dir = repo_root / "backend" / "alembic" / "versions"
    revisions: set[str] = set()
    downs: set[str] = set()
    for path in sorted(versions_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        revision = re.search(r'^revision\s*(?::[^=]+)?=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
        down = re.search(r'^down_revision\s*(?::[^=]+)?=\s*(.+)$', text, re.MULTILINE)
        if revision is None or down is None:
            raise BuildError(f"cannot parse Alembic revision metadata in {path.name}")
        rev = revision.group(1)
        revisions.add(rev)
        raw_down = down.group(1).strip()
        if raw_down not in {"None", "null"}:
            for token in re.findall(r"[\"']([^\"']+)[\"']", raw_down):
                downs.add(token)
    heads = sorted(revisions - downs)
    if len(heads) != 1:
        raise BuildError(f"expected exactly one Alembic head, found {heads}")
    head = heads[0]
    runtime = (repo_root / "scripts" / "personal" / "rentmate_personal.py").read_text(encoding="utf-8")
    expected = re.search(r'^EXPECTED_ALEMBIC_HEAD\s*=\s*["\']([^"\']+)["\']', runtime, re.MULTILINE)
    if expected is None or expected.group(1) != head:
        raise BuildError(
            "rentmate_personal.EXPECTED_ALEMBIC_HEAD "
            f"{expected.group(1) if expected else 'missing'!r} != migration head {head!r}"
        )
    return head


def _prompt_version(repo_root: Path) -> str:
    path = repo_root / "backend" / "app" / "modules" / "agent" / "prompting.py"
    text = path.read_text(encoding="utf-8")
    match = re.search(r'^PROMPT_VERSION\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    if match is None:
        raise BuildError("PROMPT_VERSION not found in backend/app/modules/agent/prompting.py")
    return match.group(1)


def _api_openapi_version(repo_root: Path) -> str:
    path = repo_root / "API_OPENAPI_V1.yaml"
    if not path.is_file():
        raise BuildError(f"missing API contract file: {path}")
    text = path.read_text(encoding="utf-8")
    info_block = re.search(r"^info:\s*$(.*?)(?=^\S)", text, re.MULTILINE | re.DOTALL)
    if info_block is None:
        raise BuildError("cannot locate info block in API_OPENAPI_V1.yaml")
    version = re.search(r'^[ \t]+version:\s*"([^"]+)"', info_block.group(1), re.MULTILINE)
    if version is None:
        raise BuildError("cannot locate info.version in API_OPENAPI_V1.yaml")
    return version.group(1)


def _git_commit(repo_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    value = (result.stdout or "").strip()
    if result.returncode != 0 or not GIT_COMMIT_RE.fullmatch(value):
        return "unknown"
    return value


def _validate_dist(dist: Path) -> dict[str, object]:
    if not dist.is_dir():
        raise BuildError(f"frontend dist directory does not exist: {dist}")
    index = dist / "index.html"
    if not index.is_file():
        raise BuildError(f"frontend dist is missing index.html: {dist}")
    assets = dist / "assets"
    if not assets.is_dir() or not any(p.is_file() for p in assets.iterdir()):
        raise BuildError(f"frontend dist is missing a non-empty assets/ directory: {dist}")
    # Production assets must not leak source maps or mock fixtures.
    for path in dist.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(dist).as_posix()
        if path.suffix.lower() == ".map":
            raise BuildError(f"frontend dist must not contain source maps: {rel}")
        if "fixture" in rel.lower() or "mock" in path.name.lower():
            raise BuildError(f"frontend dist must not contain mock fixtures: {rel}")
    html = index.read_text(encoding="utf-8")
    references = sorted(
        set(re.findall(r'(?:src|href)="/([^"?#]+)"', html))
    )
    if not any(ref.startswith("assets/") for ref in references):
        raise BuildError("frontend index.html does not reference any built assets/ file")
    for ref in references:
        if not (dist / ref).is_file():
            raise BuildError(f"frontend index.html references missing file: /{ref}")
    asset_names = {p.name for p in (dist / "assets").iterdir() if p.is_file()}
    for path in dist.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".js", ".css", ".html"}:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "sourceMappingURL" in text:
            raise BuildError(f"frontend dist contains sourceMappingURL: {path.name}")
        for ref in re.findall(r'(?:assets/|\./)([A-Za-z0-9_.-]+\.(?:js|css|svg|woff2?))', text):
            if ref not in asset_names:
                raise BuildError(f"frontend {path.name} references missing asset: {ref}")
    return {"files": len([p for p in dist.rglob("*") if p.is_file()])}


def _files_in(root: Path) -> list[Path]:
    return sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.relative_to(root).as_posix())


def _populate(package_dir: Path, dist: Path, repo_root: Path) -> None:
    _validate_dist(dist)
    for name in BAT_ENTRIES:
        _copy_file(repo_root / name, package_dir / name)
    for name in ("请先阅读.txt", "README.md", "CHANGELOG.md", "VERSION"):
        _copy_file(repo_root / name, package_dir / name)
    for name in USER_DOCS:
        _copy_file(repo_root / "docs" / name, package_dir / "docs" / name)
    for name in ("entry.ps1", "rentmate_personal.py", "configure_ai.py"):
        _copy_file(
            repo_root / "scripts" / "personal" / name,
            package_dir / "scripts" / "personal" / name,
        )
    _copy_file(
        repo_root / "ops" / "personal" / "docker-compose.yml",
        package_dir / "ops" / "personal" / "docker-compose.yml",
    )
    _copy_file(
        repo_root / "ops" / "personal" / "personal.env.example",
        package_dir / "ops" / "personal" / "personal.env.example",
    )
    backend = repo_root / "backend"
    _copy_tree(backend / "app", package_dir / "backend" / "app")
    _copy_tree(backend / "alembic", package_dir / "backend" / "alembic")
    _copy_file(backend / "alembic.ini", package_dir / "backend" / "alembic.ini")
    _copy_file(backend / "pyproject.toml", package_dir / "backend" / "pyproject.toml")
    _copy_file(
        backend / "requirements-runtime.lock.txt",
        package_dir / "backend" / "requirements-runtime.lock.txt",
    )
    # requirements-dev.lock.txt is intentionally excluded: Install.bat only installs
    # requirements-runtime.lock.txt and never uses pytest/Pygments/dev additions.
    for script_rel in ("scripts/__init__.py", "scripts/create_admin.py"):
        if (backend / script_rel).is_file():
            _copy_file(backend / script_rel, package_dir / "backend" / script_rel)
    _copy_tree(dist, package_dir / "frontend" / "dist")


def _required_files(package_dir: Path, version: str, *, include_manifest: bool = True) -> tuple[str, ...]:
    required = [
        *BAT_ENTRIES,
        "请先阅读.txt",
        "README.md",
        "CHANGELOG.md",
        "VERSION",
        "release-info.json",
        *[f"docs/{name}" for name in USER_DOCS],
        "scripts/personal/entry.ps1",
        "scripts/personal/rentmate_personal.py",
        "scripts/personal/configure_ai.py",
        "ops/personal/docker-compose.yml",
        "ops/personal/personal.env.example",
        "backend/alembic.ini",
        "backend/alembic/env.py",
        "backend/alembic/script.py.mako",
        "backend/pyproject.toml",
        "backend/requirements-runtime.lock.txt",
        "backend/app/application.py",
        "backend/app/main.py",
        "backend/app/production.py",
        "backend/app/worker_main.py",
        "backend/app/shared/ai_store.py",
        "backend/app/modules/agent/prompting.py",
        *[f"backend/app/modules/agent/prompts/{name}" for name in PROMPT_FILES],
        "frontend/dist/index.html",
        "frontend/dist/favicon.svg",
    ]
    if include_manifest:
        required.append("release-manifest.json")
    versions_dir = package_dir / "backend" / "alembic" / "versions"
    version_files = sorted(versions_dir.glob("0*.py")) if versions_dir.is_dir() else []
    required.extend(f"backend/alembic/versions/{path.name}" for path in version_files)
    if not any(path.startswith("backend/alembic/versions/0018_") for path in required):
        raise BuildError("expected migration 0018 to be present in the package")
    return tuple(required)


def _validate_runtime_lock(package_dir: Path) -> None:
    lock = package_dir / "backend" / "requirements-runtime.lock.txt"
    pins: dict[str, str] = {}
    for raw in lock.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "==" not in line or line.startswith("-"):
            raise BuildError(f"runtime lock contains a non-pinned line: {line!r}")
        name, ver = line.split("==", 1)
        pins[name.strip().lower()] = ver.strip()
    missing = [name for name in REQUIRED_RUNTIME_PACKAGES if name not in pins]
    if missing:
        raise BuildError(
            "runtime lock is missing required packages: " + ", ".join(sorted(missing))
        )
    for dev_only in ("pytest", "pygments", "iniconfig", "pluggy"):
        if dev_only in pins:
            raise BuildError(f"runtime lock unexpectedly contains dev-only package {dev_only!r}")


def _scan_text_files(package_dir: Path) -> None:
    """Reject forbidden names, non-UTF8 assets and obvious credential material."""

    for path in _files_in(package_dir):
        rel = path.relative_to(package_dir).as_posix()
        parts = rel.split("/")
        for segment in parts[:-1]:
            if segment in FORBIDDEN_SEGMENTS:
                raise BuildError(f"forbidden directory in package: {rel}")
        name = path.name
        if name in FORBIDDEN_SEGMENTS or name.startswith(".") and name not in {".env.example"}:
            raise BuildError(f"forbidden file in package: {rel}")
        if name in {"personal.env", "worker.env", "effective.env", "compose.env", "ai-secrets.dpapi"}:
            raise BuildError(f"forbidden runtime credential file in package: {rel}")
        if name == "requirements-dev.lock.txt":
            raise BuildError(f"development-only lockfile must not be packaged: {rel}")
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            raise BuildError(f"environment file must not be packaged: {rel}")
        if path.suffix.lower() in FORBIDDEN_SUFFIXES:
            raise BuildError(f"forbidden file type in package: {rel}")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise BuildError(f"unexpected non-text/binary file in package: {rel}") from exc
        for label, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                if label == "database URL with literal password":
                    password = match.group(1)
                    if any(marker in password.lower() for marker in PLACEHOLDER_PASSWORD_MARKERS):
                        continue
                raise BuildError(f"possible secret ({label}) detected in package file: {rel}")


def _write_release_info(
    package_dir: Path,
    repo_root: Path,
    version: str,
    package_name: str,
    release_status: str,
) -> None:
    if release_status not in RELEASE_STATUSES:
        raise BuildError(f"unsupported release status: {release_status!r}")
    info = {
        "product": "RentMate",
        "package": package_name,
        "version": version,
        "platform": "windows-x64",
        "api_contract": "v1",
        "api_openapi_version": _api_openapi_version(repo_root),
        "database_migration_head": _migration_head(repo_root),
        "prompt_version": _prompt_version(repo_root),
        "source_git_commit": _git_commit(repo_root),
        "release_status": release_status,
    }
    (package_dir / "release-info.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _validate_package(package_dir: Path, version: str, release_status: str) -> None:
    required = _required_files(package_dir, version, include_manifest=False)
    missing = [rel for rel in required if not (package_dir / rel).is_file()]
    if missing:
        raise BuildError("package is incomplete; missing: " + ", ".join(missing))
    empty = [rel for rel in required if (package_dir / rel).stat().st_size == 0]
    if empty:
        raise BuildError("package contains empty required files: " + ", ".join(empty))
    if (package_dir / "VERSION").read_text(encoding="utf-8").strip() != version:
        raise BuildError("packaged VERSION does not match the release version")
    info = json.loads((package_dir / "release-info.json").read_text(encoding="utf-8"))
    if info.get("version") != version or info.get("package") != f"RentMate-{version}-Windows-x64":
        raise BuildError("release-info.json does not match the package/version")
    if info.get("release_status") != release_status:
        raise BuildError(
            "release-info.json release_status "
            f"{info.get('release_status')!r} != expected {release_status!r}"
        )
    commit = info.get("source_git_commit")
    if release_status == RELEASE_STATUS_FORMAL:
        if not isinstance(commit, str) or not GIT_COMMIT_RE.fullmatch(commit):
            raise BuildError("formal release requires an exact source_git_commit")
    elif not isinstance(commit, str) or (commit != "unknown" and not GIT_COMMIT_RE.fullmatch(commit)):
        raise BuildError("release-info.json contains an invalid source_git_commit")
    _check_version_consistency_in_package(package_dir, version)
    _validate_runtime_lock(package_dir)
    _validate_dist(package_dir / "frontend" / "dist")
    for name in USER_DOCS:
        if not (package_dir / "docs" / name).read_text(encoding="utf-8").strip():
            raise BuildError(f"user document is empty: docs/{name}")
    _scan_text_files(package_dir)


def _check_version_consistency_in_package(package_dir: Path, version: str) -> None:
    pyproject = (package_dir / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    if f'version = "{version}"' not in pyproject:
        raise BuildError("packaged backend pyproject version does not match VERSION")
    application_py = (package_dir / "backend" / "app" / "application.py").read_text(encoding="utf-8")
    if f'_FALLBACK_VERSION = "{version}"' not in application_py:
        raise BuildError("packaged application fallback version does not match VERSION")


def _write_manifest(package_dir: Path, version: str, package_name: str) -> None:
    files = []
    for path in _files_in(package_dir):
        rel = path.relative_to(package_dir).as_posix()
        if rel == "release-manifest.json":
            continue
        files.append(
            {
                "path": rel,
                "size": path.stat().st_size,
                "sha256": _sha256_file(path),
            }
        )
    manifest = {
        "schema": 1,
        "package": package_name,
        "version": version,
        "file_count": len(files),
        "total_bytes": sum(item["size"] for item in files),
        "files": files,
    }
    (package_dir / "release-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _verify_manifest(package_dir: Path) -> tuple[int, int]:
    manifest_path = package_dir / "release-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    listed = {item["path"]: item for item in manifest["files"]}
    actual = {
        path.relative_to(package_dir).as_posix()
        for path in _files_in(package_dir)
        if path.name != "release-manifest.json"
    }
    if set(listed) != actual:
        extra = sorted(actual - set(listed))
        lost = sorted(set(listed) - actual)
        raise BuildError(
            f"manifest mismatch (extra={extra[:5]}, missing={lost[:5]})"
        )
    for rel, item in listed.items():
        path = package_dir / rel
        if path.stat().st_size != item["size"] or _sha256_file(path) != item["sha256"]:
            raise BuildError(f"manifest checksum mismatch: {rel}")
    if manifest.get("file_count") != len(listed):
        raise BuildError("manifest file_count mismatch")
    if manifest.get("total_bytes") != sum(item["size"] for item in listed.values()):
        raise BuildError("manifest total_bytes mismatch")
    return len(listed) + 1, manifest["total_bytes"] + manifest_path.stat().st_size


def build(output: Path, dist: Path) -> tuple[int, int]:
    """Build the runtime directory into ``output`` (which must be empty)."""

    output = output.resolve()
    repo = REPO_ROOT.resolve()
    if output == repo or repo.is_relative_to(output):
        raise BuildError("output directory must not be the repository root or one of its parents")
    if output.exists() and any(output.iterdir()):
        raise BuildError(f"output directory must be empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    version = _read_version(repo)
    _check_version_consistency(repo, version)
    package_name = f"RentMate-{version}-Windows-x64"
    _populate(output, dist, repo)
    _write_release_info(output, repo, version, package_name, RELEASE_STATUS_CANDIDATE)
    _validate_package(output, version, RELEASE_STATUS_CANDIDATE)
    _write_manifest(output, version, package_name)
    _verify_manifest(output)
    files = _files_in(output)
    return len(files), sum(path.stat().st_size for path in files)


def _write_deterministic_zip(package_dir: Path, zip_path: Path, root_name: str) -> None:
    files = _files_in(package_dir)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            rel = path.relative_to(package_dir).as_posix()
            arcname = f"{root_name}/{rel}"
            info = zipfile.ZipInfo(arcname, date_time=ZIP_FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 0
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def _verify_zip(zip_path: Path, package_dir: Path, root_name: str) -> None:
    expected = {f"{root_name}/{p.relative_to(package_dir).as_posix()}" for p in _files_in(package_dir)}
    with zipfile.ZipFile(zip_path, "r") as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise BuildError("ZIP contains duplicate entries")
        if set(names) != expected:
            raise BuildError("ZIP entry list does not match the runtime directory")
        for name in names:
            if not name.startswith(root_name + "/") or "\\" in name or ".." in name.split("/"):
                raise BuildError(f"ZIP entry escapes the single top-level directory: {name!r}")
        bad = archive.testzip()
        if bad is not None:
            raise BuildError(f"ZIP integrity check failed at {bad}")
    # Re-open and verify index.html is present at the expected location.
    with zipfile.ZipFile(zip_path, "r") as archive:
        if f"{root_name}/frontend/dist/index.html" not in archive.namelist():
            raise BuildError("ZIP is missing the production frontend index.html")


def _build_release_tree(
    output_parent: Path, dist: Path, version: str, release_status: str
) -> tuple[Path, int, int]:
    repo = REPO_ROOT.resolve()
    package_name = f"RentMate-{version}-Windows-x64"
    tree = output_parent / package_name
    tree.mkdir(parents=True, exist_ok=False)
    _populate(tree, dist, repo)
    _write_release_info(tree, repo, version, package_name, release_status)
    _validate_package(tree, version, release_status)
    _write_manifest(tree, version, package_name)
    count, total = _verify_manifest(tree)
    return tree, count, total


def build_release(
    output_parent: Path,
    dist: Path,
    *,
    verify_reproducible: bool = False,
    formal_release: bool = False,
) -> ReleaseResult:
    """Build a fresh release directory, deterministic ZIP and SHA-256 file.

    Without ``formal_release`` the package remains a delivery candidate
    (``release_status`` = "delivery-candidate-unreleased"). With
    ``formal_release`` it is marked as a formal release (``"formal-release"``)
    and must carry an exact 40-hex source git commit.
    ``output_parent`` must be empty (or not exist). On any error, partial
    artifacts are removed and a BuildError is raised.
    """

    output_parent = output_parent.resolve()
    repo = REPO_ROOT.resolve()
    if output_parent == repo or repo.is_relative_to(output_parent):
        raise BuildError("output directory must not be the repository root or one of its parents")
    if output_parent.exists() and any(output_parent.iterdir()):
        raise BuildError(f"output directory must be empty: {output_parent}")
    version = _read_version(repo)
    _check_version_consistency(repo, version)
    release_status = RELEASE_STATUS_FORMAL if formal_release else RELEASE_STATUS_CANDIDATE
    package_name = f"RentMate-{version}-Windows-x64"
    output_parent.mkdir(parents=True, exist_ok=True)
    staging = output_parent / f".{package_name}.staging"
    zip_tmp = output_parent / f".{package_name}.zip.tmp"
    created_paths: list[Path] = []
    try:
        if staging.exists():
            raise BuildError(f"staging directory already exists: {staging}")
        _validate_dist(dist)
        staging.mkdir(parents=False, exist_ok=False)
        created_paths.append(staging)
        # Populate directly into staging, then validate and finalize metadata.
        _populate(staging, dist, repo)
        _write_release_info(staging, repo, version, package_name, release_status)
        _validate_package(staging, version, release_status)
        _write_manifest(staging, version, package_name)
        count, total = _verify_manifest(staging)
        _write_deterministic_zip(staging, zip_tmp, package_name)
        created_paths.append(zip_tmp)
        _verify_zip(zip_tmp, staging, package_name)
        digest = _sha256_file(zip_tmp)
        if verify_reproducible:
            with tempfile.TemporaryDirectory(prefix="rentmate-repro-") as temp_dir:
                second_parent = Path(temp_dir) / "out"
                second_parent.mkdir()
                second_tree, _, _ = _build_release_tree(second_parent, dist, version, release_status)
                second_zip = Path(temp_dir) / f"{package_name}.zip"
                _write_deterministic_zip(second_tree, second_zip, package_name)
                second_digest = _sha256_file(second_zip)
                if second_digest != digest:
                    raise BuildError(
                        "reproducibility check failed: two builds produced different ZIP SHA-256 "
                        f"({digest} vs {second_digest})"
                    )
        final_dir = output_parent / package_name
        final_zip = output_parent / f"{package_name}.zip"
        final_sha = output_parent / f"{package_name}.zip.sha256"
        for target in (final_dir, final_zip, final_sha):
            if target.exists():
                raise BuildError(f"output artifact already exists: {target}")
        os.replace(staging, final_dir)
        created_paths.remove(staging)
        created_paths.append(final_dir)
        os.replace(zip_tmp, final_zip)
        created_paths.remove(zip_tmp)
        created_paths.append(final_zip)
        sha_line = f"{digest}  {final_zip.name}\n"
        final_sha.write_text(sha_line, encoding="utf-8", newline="\n")
        created_paths.append(final_sha)
        return ReleaseResult(
            package_name=package_name,
            package_dir=final_dir,
            zip_path=final_zip,
            sha256_path=final_sha,
            sha256=digest,
            file_count=count,
            total_bytes=total,
            version=version,
            release_status=release_status,
        )
    except Exception:
        # Cleanup only the artifacts this invocation created (all inside the fresh output dir).
        for path in reversed(created_paths):
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                elif path.exists():
                    path.unlink()
            except OSError:
                pass
        for leftover in (staging, zip_tmp):
            try:
                if leftover.is_dir():
                    shutil.rmtree(leftover)
                elif leftover.exists():
                    leftover.unlink()
            except OSError:
                pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a RentMate Windows personal runtime package.")
    parser.add_argument(
        "--output",
        required=True,
        help=(
            "Candidate mode: empty directory for the runtime itself. "
            "Release mode (--release): empty parent directory that receives the runtime "
            "directory, ZIP and .sha256."
        ),
    )
    parser.add_argument(
        "--dist",
        default=str(REPO_ROOT / "frontend" / "dist"),
        help="Built frontend dist directory (default: frontend/dist).",
    )
    parser.add_argument(
        "--release",
        action="store_true",
        help=(
            "Build the RentMate-<version>-Windows-x64 directory, deterministic ZIP and SHA-256 "
            "(candidate status unless --formal-release is given)."
        ),
    )
    parser.add_argument(
        "--formal-release",
        action="store_true",
        help=(
            "With --release: mark release-info.json release_status as "
            f"'{RELEASE_STATUS_FORMAL}'. Without it, packages stay '{RELEASE_STATUS_CANDIDATE}'."
        ),
    )
    parser.add_argument(
        "--verify-reproducible",
        action="store_true",
        help="With --release: rebuild in a temporary directory and require identical ZIP SHA-256.",
    )
    args = parser.parse_args(argv)
    try:
        if args.release:
            result = build_release(
                Path(args.output),
                Path(args.dist),
                verify_reproducible=args.verify_reproducible,
                formal_release=args.formal_release,
            )
            print(f"Release package built: {result.package_dir}")
            print(f"Release status: {result.release_status}")
            print(f"ZIP: {result.zip_path}")
            print(f"ZIP size: {result.zip_path.stat().st_size} bytes")
            print(f"SHA-256: {result.sha256}")
            print(f"SHA-256 file: {result.sha256_path}")
            print(f"Files: {result.file_count}, runtime bytes: {result.total_bytes}")
            print("Entry points: " + ", ".join(BAT_ENTRIES))
            return 0
        if args.verify_reproducible:
            raise BuildError("--verify-reproducible requires --release")
        if args.formal_release:
            raise BuildError("--formal-release requires --release")
        count, total = build(Path(args.output), Path(args.dist))
        print(f"Candidate runtime built: {Path(args.output).resolve()}")
        print(f"Files: {count}, bytes: {total}")
        print("Entry points: " + ", ".join(BAT_ENTRIES))
        return 0
    except BuildError as exc:
        print(f"[build] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
