"""Local file storage. S3Storage is reserved and is not implemented."""

from pathlib import Path, PurePosixPath
from typing import Protocol


class StoragePort(Protocol):
    def write_bytes(self, key: str, data: bytes) -> None: ...

    def read_bytes(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...


class LocalStorage:
    """Store objects under the configured directory.

    Keys are relative paths such as ``{material_id}/{uuid}_{filename}``.
    The storage root itself is ``STORAGE_DIR``.
    """

    def __init__(self, root: Path) -> None:
        self.root = root

    def resolve(self, key: str) -> Path:
        if not key or key != key.strip() or ":" in key:
            raise ValueError("invalid storage key")
        normalized = PurePosixPath(key.replace("\\", "/"))
        if normalized.is_absolute() or any(part in ("", ".", "..") for part in normalized.parts):
            raise ValueError("invalid storage key")
        root = self.root.resolve()
        candidate = (root.joinpath(*normalized.parts)).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("invalid storage key")
        return candidate

    def write_bytes(self, key: str, data: bytes) -> None:
        path = self.resolve(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def read_bytes(self, key: str) -> bytes:
        return self.resolve(key).read_bytes()

    def delete(self, key: str) -> None:
        self.resolve(key).unlink(missing_ok=True)
