"""Append-only protection for information_history."""

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.maintenance import allow_history_maintenance
from app.modules.archive.item_models import InformationHistory
from tests.test_information_items import _api, _create, _open, _seed


def test_committed_history_cannot_be_changed_without_the_maintenance_flag(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        _user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        history_id = _history_id(client, created["id"])
        with _open(client.app) as session:
            _refused(session, "UPDATE information_history SET reason = 'changed' WHERE id = :id", history_id)
        with _open(client.app) as session:
            _refused(session, "DELETE FROM information_history WHERE id = :id", history_id)
        with _open(client.app) as session:
            stored = session.get(InformationHistory, history_id)
            assert stored is not None
            assert stored.reason is None

        with _open(client.app) as session:
            allow_history_maintenance(session)
            session.execute(text("DELETE FROM information_history WHERE id = :id"), {"id": history_id})
            session.commit()
        with _open(client.app) as session:
            assert session.get(InformationHistory, history_id) is None

        replacement = _create(client, property_id, name="另一项", value_text="4800")
        replacement_id = _history_id(client, replacement["id"])
        with _open(client.app) as session:
            allow_history_maintenance(session)
            session.commit()
            _refused(session, "DELETE FROM information_history WHERE id = :id", replacement_id)

        with _open(client.app) as session:
            allow_history_maintenance(session)
            session.add(
                InformationHistory(
                    item_id=uuid.UUID(replacement["id"]),
                    event_type="source_revised",
                    actor_type="user",
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
        with _open(client.app) as session:
            added = (
                session.query(InformationHistory)
                .filter_by(item_id=uuid.UUID(replacement["id"]), event_type="source_revised")
                .one()
            )
            _refused(session, "UPDATE information_history SET reason = 'changed' WHERE id = :id", added.id)


def _history_id(client, item_id: str) -> int:
    with _open(client.app) as session:
        row = session.query(InformationHistory).filter_by(item_id=item_id, event_type="created").one()
        return row.id


def _refused(session, statement: str, history_id: int) -> None:
    with pytest.raises(DBAPIError, match="append-only"):
        session.execute(text(statement), {"id": history_id})
    session.rollback()
