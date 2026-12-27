"""Fail-closed test database target guard (F2)."""

import os

import pytest

from sqlalchemy.engine import make_url

from tests.conftest import TEST_DATABASE_NAME, verify_test_database


def test_default_test_database_is_accepted() -> None:
    assert os.environ["DATABASE_URL"].endswith(f"/{TEST_DATABASE_NAME}")
    assert verify_test_database(os.environ["DATABASE_URL"]) == TEST_DATABASE_NAME


def test_explicit_correct_test_database_is_accepted() -> None:
    url = (
        make_url(os.environ["DATABASE_URL"])
        .set(database=TEST_DATABASE_NAME)
        .render_as_string(hide_password=False)
    )
    assert verify_test_database(url) == TEST_DATABASE_NAME


@pytest.mark.parametrize(
    "database",
    ["rentmate", "rentmate_llm_e2e", "rentmate_test_other", "postgres"],
)
def test_non_test_database_is_rejected_before_connect(database: str) -> None:
    url = f"postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/{database}"
    with pytest.raises(pytest.UsageError, match="must target the dedicated test database"):
        verify_test_database(url)
