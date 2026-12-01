"""Test defaults. Schema is never created with metadata.create_all().

Defaults point at the dedicated test database (rentmate_test), never at the
development database. 03_测试方案与用例 §5 and 阶段六 §8 require tests to run
on a separate test DB built by migrations; pointing at `rentmate` let a bare
`pytest` write into the development data.
"""

import os
from collections.abc import Iterator

import pytest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate_test",
)
os.environ.setdefault(
    "DATABASE_URL_MIGRATOR",
    "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate_test",
)


@pytest.fixture(autouse=True)
def _isolate_job_handlers() -> Iterator[None]:
    """Drop handler registrations left by another test in this process."""

    from app.modules.agent.jobs import clear_handlers

    clear_handlers()
    yield
    clear_handlers()
