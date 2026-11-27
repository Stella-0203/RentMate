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


def test_database_url_must_be_postgresql() -> None:
    with pytest.raises(ValueError):
        database_url_or_raise("sqlite:///tmp.db")
