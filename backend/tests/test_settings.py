from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.settings import Settings
from app.db.session import database_url_or_raise


def test_session_ttl_stays_unset_without_configuration(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        storage_dir=str(tmp_path / "uploads"),
    )
    assert settings.session_absolute_ttl_seconds is None
    assert settings.session_idle_ttl_seconds is None
    assert settings.allow_register is True
    assert settings.llm_enabled is False
    assert settings.llm_api_key == ""
    assert settings.cookie_secure is False
    assert settings.llm_max_calls_per_job == 1
    assert "csrf_enabled" not in Settings.model_fields
    assert "disable_csrf" not in Settings.model_fields


def test_relative_storage_dir_resolves_from_repository_root() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        storage_dir="./data/uploads",
    )
    assert settings.storage_path.name == "uploads"
    assert settings.storage_path.parent.name == "data"
    assert settings.max_upload_bytes == 20 * 1024 * 1024


def test_rejects_non_positive_session_ttl() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
            session_absolute_ttl_seconds=0,
        )


@pytest.mark.parametrize("value", [0, -1, 21])
def test_rejects_an_invalid_model_call_budget(value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
            llm_max_calls_per_job=value,
        )


def test_database_url_must_be_postgresql() -> None:
    with pytest.raises(ValueError):
        database_url_or_raise("sqlite:///tmp.db")


def test_allowed_origins_are_normalized_and_deduplicated(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        storage_dir=str(tmp_path / "uploads"),
        allowed_origins=" HTTP://Example.TEST:80/ , https://example.test:443, http://example.test ",
    )
    assert settings.allowed_origin_list == ("http://example.test", "https://example.test")


def test_empty_allowed_origins_parse_to_empty_tuple(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        storage_dir=str(tmp_path / "uploads"),
        allowed_origins="",
    )
    assert settings.allowed_origin_list == ()


def test_invalid_allowed_origin_is_rejected(tmp_path: Path) -> None:
    for value in ("*", "http://example.test/path", "ftp://example.test", "null"):
        with pytest.raises(ValidationError):
            Settings(
                _env_file=None,
                database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
                storage_dir=str(tmp_path / "uploads"),
                allowed_origins=value,
            )
