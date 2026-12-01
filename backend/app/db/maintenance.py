"""Transaction-local maintenance for append-only tables.

Business services do not import this module. Test cleanup and demo reset set
the flag in the same transaction as the delete, then let the transaction end.
"""

from sqlalchemy import text
from sqlalchemy.orm import Session

_HISTORY_FLAG = "rentmate.history_maintenance"


def allow_history_maintenance(db: Session) -> None:
    """Permit information_history DELETE for the current transaction only."""

    db.execute(text("SELECT set_config(:name, 'on', true)"), {"name": _HISTORY_FLAG})
