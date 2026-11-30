"""Cleanup handler checks. No database and no worker loop."""

import pytest

from app.modules.agent.cleanup import make_cleanup_handler


class FakeStorage:
    def __init__(self, error: Exception | None = None) -> None:
        self.deleted: list[str] = []
        self.error = error

    def write_bytes(self, key: str, data: bytes) -> None:
        raise AssertionError("write_bytes")

    def read_bytes(self, key: str) -> bytes:
        raise AssertionError("read_bytes")

    def delete(self, key: str) -> None:
        if self.error is not None:
            raise self.error
        self.deleted.append(key)


def test_delete_is_called_once_for_a_storage_key() -> None:
    storage = FakeStorage()
    handle = make_cleanup_handler(storage)
    handle({"material_id": "m-1", "storage_key": "materials/file.txt"})
    assert storage.deleted == ["materials/file.txt"]


@pytest.mark.parametrize(
    "payload",
    [
        {"material_id": "m-1"},
        {"material_id": "m-1", "storage_key": None},
        {"material_id": "m-1", "storage_key": ""},
        {"material_id": "m-1", "storage_key": "   "},
        {"material_id": "m-1", "storage_key": "\t\n"},
    ],
)
def test_blank_storage_key_does_not_call_delete(payload: dict[str, object]) -> None:
    storage = FakeStorage()
    make_cleanup_handler(storage)(payload)
    assert storage.deleted == []


def test_successful_delete_returns_none() -> None:
    storage = FakeStorage()
    assert make_cleanup_handler(storage)({"storage_key": "materials/file.txt"}) is None
    assert storage.deleted == ["materials/file.txt"]


def test_delete_exception_propagates() -> None:
    storage = FakeStorage(error=OSError("disk"))
    with pytest.raises(OSError, match="disk"):
        make_cleanup_handler(storage)({"material_id": "m-1", "storage_key": "materials/file.txt"})
    assert storage.deleted == []
