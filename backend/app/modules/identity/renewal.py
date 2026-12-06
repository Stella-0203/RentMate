"""Session renewal in a short, independent transaction.

The request-scoped session must only read ``user_sessions``. Renewal writes
``last_seen_at`` through a separate session/transaction so the row lock can
never span the response. The UPDATE is conditional, so concurrent renewals
collapse to one write and revoked or version-invalidated sessions are skipped.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

_LOCK_TIMEOUT = "1s"

_RENEW = text(
    """
    UPDATE user_sessions
       SET last_seen_at = now()
     WHERE id = :session_id
       AND revoked_at IS NULL
       AND session_version = :session_version
       AND (last_seen_at IS NULL
            OR last_seen_at < now() - make_interval(secs => :window_seconds))
    """
)


def needs_touch(
    last_seen_at: datetime | None,
    now: datetime,
    window_seconds: int,
) -> bool:
    """Return True when the request may need to renew the session row."""

    if last_seen_at is None:
        return True
    if last_seen_at.tzinfo is None:
        last_seen_at = last_seen_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now - last_seen_at >= timedelta(seconds=window_seconds)


def touch_session(
    engine: Engine,
    session_id: uuid.UUID,
    session_version: int,
    window_seconds: int,
) -> bool:
    """Renew one session in its own transaction.

    Returns True when this call performed the UPDATE. A False return means the
    window is still fresh, the row was revoked, or the session version changed.
    Any database error is re-raised after rollback/close so the caller can log
    it without changing the authentication outcome.
    """

    session = Session(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        session.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
        result = session.execute(
            _RENEW,
            {
                "session_id": session_id,
                "session_version": session_version,
                "window_seconds": window_seconds,
            },
        )
        session.commit()
        return result.rowcount == 1
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
