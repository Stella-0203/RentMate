"""Delete the object named by a cleanup_material_file payload.

The handler does not touch the database, register itself, or retry.
"""

import logging
from collections.abc import Callable, Mapping
from typing import Any

from app.ports.storage import StoragePort

logger = logging.getLogger("rentmate.agent.cleanup")


def make_cleanup_handler(storage: StoragePort) -> Callable[[Mapping[str, Any]], None]:
    """Return a handler closed over the given storage port."""

    def handle(payload: Mapping[str, Any]) -> None:
        material_id = payload.get("material_id")
        key = _deletable_storage_key(payload)
        if key is None:
            logger.info("cleanup skipped empty storage key material_id=%s", material_id)
            return
        storage.delete(key)
        logger.info(
            "cleanup deleted storage object material_id=%s storage_key=%s",
            material_id,
            key,
        )

    return handle


def _deletable_storage_key(payload: Mapping[str, Any]) -> str | None:
    """Return a key to delete, or None when the payload has nothing to delete.

    Missing, ``None``, and blank strings skip deletion. Any other string is
    passed through unchanged. A non-string value is a caller error.
    """

    if "storage_key" not in payload:
        return None
    key = payload["storage_key"]
    if key is None:
        return None
    if not isinstance(key, str):
        raise TypeError("storage_key must be a string")
    if not key.strip():
        return None
    return key
