"""Engine and session factory. Schema changes go through Alembic."""

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker


def database_url_or_raise(url: str) -> str:
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL must be a PostgreSQL URL")
    if not parsed.host or not parsed.database:
        raise ValueError("DATABASE_URL must include a host and a database name")
    return url


def public_database_target(url: str) -> str:
    """Return a loggable URL with the password hidden."""
    database_url_or_raise(url)
    return make_url(url).render_as_string(hide_password=True)


def create_db_engine(url: str) -> Engine:
    database_url_or_raise(url)
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
