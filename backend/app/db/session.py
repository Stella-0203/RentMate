"""Engine and session factory. Schema changes go through Alembic."""

import logging
from collections.abc import Callable, Iterator

from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.db.infinity import register_timestamptz_infinity

logger = logging.getLogger("rentmate.db")
_COMPENSATIONS = "storage_compensations"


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
    engine = create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )

    @event.listens_for(engine, "connect")
    def _register_infinity(dbapi_connection: object, _connection_record: object) -> None:
        register_timestamptz_infinity(dbapi_connection)

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def create_health_engine(url: str) -> Engine:
    """Isolated health probe engine with bounded connect/query time.

    NullPool keeps probes out of the business pool and a per-connection
    statement_timeout prevents a stalled database from holding /healthz open.
    """

    database_url_or_raise(url)
    return create_engine(
        url,
        poolclass=NullPool,
        connect_args={
            "connect_timeout": 2,
            "options": "-c statement_timeout=2000",
        },
    )


def register_storage_compensation(
    request: Request,
    delete: Callable[[str], None],
    key: str,
) -> None:
    """Remember a stored object to delete if this request does not commit."""

    pending = getattr(request.state, _COMPENSATIONS, None)
    if pending is None:
        pending = []
        setattr(request.state, _COMPENSATIONS, pending)
    pending.append((delete, key))


def commit_or_compensate(session: Session, request: Request) -> None:
    """Commit the request. On failure, roll back and delete files armed for this request."""

    try:
        session.commit()
    except Exception:
        _rollback_quietly(session)
        _compensate(request)
        raise
    else:
        # The transaction is durable; a later response-serialization failure
        # must not delete files that are now referenced by committed rows.
        setattr(request.state, _COMPENSATIONS, [])


def get_db(request: Request) -> Iterator[Session]:
    """Yield a request-scoped session. Commit on success and roll back on error."""

    session = request.app.state.session_factory()
    setattr(request.state, _COMPENSATIONS, [])
    try:
        yield session
        commit_or_compensate(session, request)
    except Exception:
        _rollback_quietly(session)
        _compensate(request)
        raise
    finally:
        session.close()


def _rollback_quietly(session: Session) -> None:
    try:
        session.rollback()
    except Exception:
        logger.error("request rollback failed")


def _compensate(request: Request) -> None:
    pending = getattr(request.state, _COMPENSATIONS, None) or []
    setattr(request.state, _COMPENSATIONS, [])
    for delete, key in pending:
        try:
            delete(key)
        except Exception:
            logger.error("storage compensation failed storage_key=%s", key)
