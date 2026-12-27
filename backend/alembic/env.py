"""Alembic environment. The database URL comes from application settings.

Personal/production migrations set ``RENTMATE_ALEMBIC_ENV_FILE`` to an explicit
config file; that file is authoritative and the repository ``.env`` is not read.
Development invocations without the variable keep the existing get_settings()
behavior.
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.settings import Settings, get_settings, load_settings_from_file
from app.db.base import Base
from app.db.models import import_all_models
from app.db.session import database_url_or_raise

import_all_models()

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_ALEMBIC_ENV_FILE = "RENTMATE_ALEMBIC_ENV_FILE"


def _load_settings() -> Settings:
    explicit = os.environ.get(_ALEMBIC_ENV_FILE)
    if explicit:
        return load_settings_from_file(explicit)
    return get_settings()


def _database_url() -> str:
    settings = _load_settings()
    if not settings.database_url_migrator:
        raise RuntimeError(
            "DATABASE_URL_MIGRATOR is required for Alembic; "
            "the application URL is not a migration connection"
        )
    return database_url_or_raise(settings.database_url_migrator)


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": 3},
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
