from pathlib import Path

import pytest

from app.ports.storage import LocalStorage


def test_local_storage_round_trip(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    storage.write_bytes("material/file.txt", b"hello")
    assert storage.read_bytes("material/file.txt") == b"hello"
    storage.delete("material/file.txt")
    storage.delete("material/missing.txt")


def test_local_storage_rejects_path_escape(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    for key in ("../secret.txt", "..\\secret.txt", "/etc/passwd", "C:/secret.txt", ""):
        with pytest.raises(ValueError):
            storage.resolve(key)
