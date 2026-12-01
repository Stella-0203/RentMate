"""Test defaults. Schema is never created with metadata.create_all()."""

import os
from collections.abc import Iterator

import pytest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
)
os.environ.setdefault(
    "DATABASE_URL_MIGRATOR",
    "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
)


@pytest.fixture(autouse=True)
def _isolate_job_handlers() -> Iterator[None]:
    """Drop handler registrations left by another test in this process."""

    from app.modules.agent.jobs import clear_handlers

    clear_handlers()
    yield
    clear_handlers()
