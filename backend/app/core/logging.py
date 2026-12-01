"""Logging setup shared by the API and worker processes."""

import json
import logging
from collections.abc import Mapping


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )


def log_request(event: Mapping[str, object]) -> None:
    """Write one request as a JSON line. The caller chooses the fields."""

    logging.getLogger("rentmate.request").info(json.dumps(dict(event), ensure_ascii=False))
