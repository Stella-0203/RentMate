"""M04 material-candidate persistence. The caller owns the transaction."""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.db.maintenance import allow_history_maintenance
from app.db.session import create_db_engine, create_session_factory
from app.modules.agent.jobs import enqueue
from app.modules.agent.schemas import MaterialCandidate
from app.modules.archive.items_service import (
    confirm_item,
    create_manual_item,
    mark_extraction_failed,
    persist_material_candidates,
)
from app.modules.archive.item_schemas import ItemCreate
from app.modules.archive.models import Material, MaterialLink
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.shared.errors import AppError

_PREFIX = "m11c-"


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = create_session_factory(engine)
    _purge(factory)
    try:
        yield factory
    finally:
        _purge(factory)
        engine.dispose()


def test_persist_creates_a_pending_material_assertion(db: sessionmaker[Session]) -> None:
    user, prop, material, job = _world(db)
    with _tx(db) as session:
        result = persist_material_candidates(
            session, user, job, material, prop, [_candidate()]
        )
    assert result.created == 1
    assert result.skipped == 0
    rows = _assertions(db, material)
    assert len(rows) == 1
    row = rows[0]
    assert row["confirm_status"] == "pending"
    assert row["source_type"] == "material"
    assert row["material_id"] == material
    assert row["agent_job_id"] == job
    assert row["origin_claim_id"] is None
    assert row["locator"] == {"page": 1, "char_start": 0, "char_end": 8}
    assert row["manual_count"] == 0


def test_same_evidence_is_skipped_across_jobs_and_locators_differ(db: sessionmaker[Session]) -> None:
    user, prop, material, first_job = _world(db)
    second_job = _job(db, user.id, material, "again")
    with _tx(db) as session:
        first = persist_material_candidates(session, user, first_job, material, prop, [_candidate()])
    with _tx(db) as session:
        repeat = persist_material_candidates(session, user, first_job, material, prop, [_candidate()])
    with _tx(db) as session:
        reextract = persist_material_candidates(
            session, user, second_job, material, prop, [_candidate()]
        )
    with _tx(db) as session:
        moved = persist_material_candidates(
            session,
            user,
            first_job,
            material,
            prop,
            [_candidate(page=2)],
        )
    assert (first.created, first.skipped) == (1, 0)
    assert (repeat.created, repeat.skipped) == (0, 1)
    assert (reextract.created, reextract.skipped) == (0, 1)
    assert (moved.created, moved.skipped) == (1, 0)
    rows = _assertions(db, material)
    assert len(rows) == 2
    assert {row["agent_job_id"] for row in rows} == {first_job}
    assert {row["locator"]["page"] for row in rows} == {1, 2}
    assert all(row["source_type"] == "material" and row["origin_claim_id"] is None for row in rows)


def test_unrelated_property_material_or_job_is_rejected(db: sessionmaker[Session]) -> None:
    user, prop, material, job = _world(db)
    stranger, stranger_prop, _other_material, _other_job = _world(db, prefix="other")
    unlinked = _property(db, user.id)
    with _tx(db) as session:
        with pytest.raises(AppError) as other_user:
            persist_material_candidates(session, stranger, job, material, prop, [_candidate()])
        with pytest.raises(AppError) as other_property:
            persist_material_candidates(session, user, job, material, stranger_prop, [_candidate()])
        with pytest.raises(AppError) as unlinked_property:
            persist_material_candidates(session, user, job, material, unlinked, [_candidate()])
        with pytest.raises(AppError) as other_job:
            persist_material_candidates(session, user, _other_job, material, prop, [_candidate()])
    assert other_user.value.code == "OVERREACH"
    assert other_property.value.code == "OVERREACH"
    assert unlinked_property.value.code == "OVERREACH"
    assert other_job.value.code == "OVERREACH"
    assert _assertions(db, material) == []


def test_failed_batch_rolls_back_without_an_orphan_item(db: sessionmaker[Session]) -> None:
    user, prop, material, job = _world(db)
    session = db()
    try:
        with pytest.raises(AppError) as raised:
            persist_material_candidates(
                session,
                user,
                job,
                material,
                prop,
                [_candidate(), _candidate(name="月" * 121)],
            )
        assert raised.value.code == "VALIDATION_FAILED"
        session.rollback()
    finally:
        session.close()
    assert _assertions(db, material) == []


def test_persist_does_not_confirm_or_change_an_existing_item(db: sessionmaker[Session]) -> None:
    user, prop, material, job = _world(db)
    with _tx(db) as session:
        manual = create_manual_item(
            session,
            user,
            prop,
            ItemCreate(name="押金", category="cost", nature="fact", value_type="text", value_text="押一付三"),
        )
        confirmed = confirm_item(session, user, manual.id, manual.version, None)
    with _tx(db) as session:
        persist_material_candidates(session, user, job, material, prop, [_candidate()])
    manual_row = _item(db, manual.id)
    assert manual_row["confirm_status"] == "confirmed"
    assert manual_row["version"] == confirmed.version
    extracted = [row for row in _assertions(db, material)]
    assert extracted[0]["confirm_status"] == "pending"
    with _tx(db) as session:
        done = confirm_item(session, user, extracted[0]["item_id"], 1, None)
    assert done.confirm_status == "confirmed"


def test_mark_extraction_failed_keeps_text_and_ignores_other_materials(db: sessionmaker[Session]) -> None:
    user, _prop, material, job = _world(db, parsed_text="月租金4500元")
    _user, _prop, other, _job = _world(db, prefix="side", parsed_text="另一份")
    with _tx(db) as session:
        mark_extraction_failed(session, material, job)
    first = _material(db, material)
    assert first["parse_status"] == "extraction_failed"
    assert first["parsed_text"] == "月租金4500元"
    assert first["storage_key"] is None
    with _tx(db) as session:
        mark_extraction_failed(session, material, job)
    second = _material(db, material)
    assert second["parse_status"] == "extraction_failed"
    assert second["parsed_text"] == "月租金4500元"
    assert second["updated_at"] == first["updated_at"]
    assert _material(db, other)["parse_status"] == "parsed"
    assert _material(db, other)["parsed_text"] == "另一份"


def test_mark_extraction_failed_rejects_missing_or_foreign_targets(db: sessionmaker[Session]) -> None:
    user, _prop, material, job = _world(db, parsed_text="保留")
    _stranger, _prop, other, other_job = _world(db, prefix="foreign", parsed_text="别人的")
    with _tx(db) as session:
        with pytest.raises(AppError) as missing:
            mark_extraction_failed(session, uuid.uuid4(), job)
        with pytest.raises(AppError) as foreign_job:
            mark_extraction_failed(session, material, other_job)
        with pytest.raises(AppError) as foreign_material:
            mark_extraction_failed(session, other, job)
    assert missing.value.code == "OVERREACH"
    assert foreign_job.value.code == "OVERREACH"
    assert foreign_material.value.code == "OVERREACH"
    assert _material(db, material)["parse_status"] == "parsed"
    assert _material(db, material)["parsed_text"] == "保留"
    assert _material(db, other)["parse_status"] == "parsed"
    assert user.id != _stranger.id


def test_mark_extraction_failed_rolls_back_with_the_caller(db: sessionmaker[Session]) -> None:
    _user, _prop, material, job = _world(db, parsed_text="原文")
    session = db()
    try:
        mark_extraction_failed(session, material, job)
        session.rollback()
    finally:
        session.close()
    assert _material(db, material)["parse_status"] == "parsed"
    assert _material(db, material)["parsed_text"] == "原文"


def _candidate(*, page: int = 1, name: str = "月租金") -> MaterialCandidate:
    return MaterialCandidate.model_validate(
        {
            "target_item_code": "rent_monthly",
            "name": name,
            "category": "cost",
            "nature": "fact",
            "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
            "excerpt": "月租金4500元",
            "locator": {"page": page, "char_start": 0, "char_end": 8},
            "relation_to_existing": "new",
            "confidence": 0.8,
            "uncertainty_note": "",
        }
    )


def _world(
    factory: sessionmaker[Session],
    *,
    prefix: str = "main",
    parsed_text: str | None = None,
) -> tuple[CurrentUser, uuid.UUID, uuid.UUID, uuid.UUID]:
    with _tx(factory) as session:
        user = User(
            email=f"{_PREFIX}{prefix}-{uuid.uuid4().hex}@example.com",
            password_hash="not-used",
            display_name="Stella",
        )
        session.add(user)
        session.flush()
        plan = RentalPlan(user_id=user.id, name="plan")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        session.add(prop)
        session.flush()
        material = Material(
            plan_id=plan.id,
            title="note.txt",
            material_type="text",
            origin="upload",
            content_text="月租金4500元",
            parsed_text=parsed_text,
            mime_type="text/plain",
            byte_size=len("月租金4500元".encode()),
            parse_status="parsed",
            uploaded_by=user.id,
        )
        session.add(material)
        session.flush()
        session.add(
            MaterialLink(
                material_id=material.id,
                target_type="property",
                target_id=prop.id,
                linked_by=user.id,
            )
        )
        session.flush()
        job = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material.id,
            user_id=user.id,
            enqueue_key=f"{prefix}-{uuid.uuid4().hex}",
            payload={"material_id": str(material.id)},
        )
        current = CurrentUser(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        return current, prop.id, material.id, job.id


def _property(factory: sessionmaker[Session], user_id: uuid.UUID) -> uuid.UUID:
    with _tx(factory) as session:
        plan_id = session.execute(
            text("SELECT id FROM rental_plans WHERE user_id = :user_id"),
            {"user_id": user_id},
        ).scalar_one()
        prop = Property(plan_id=plan_id, name="other")
        session.add(prop)
        session.flush()
        return prop.id


def _job(factory: sessionmaker[Session], user_id: uuid.UUID, material_id: uuid.UUID, key: str) -> uuid.UUID:
    with _tx(factory) as session:
        result = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material_id,
            user_id=user_id,
            enqueue_key=key,
            payload={"material_id": str(material_id)},
        )
    return result.id


@contextmanager
def _tx(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _assertions(factory: sessionmaker[Session], material_id: uuid.UUID) -> list[dict]:
    session = factory()
    try:
        rows = session.execute(
            text(
                """
                SELECT item.id AS item_id, item.confirm_status, assertion.source_type,
                       assertion.material_id, assertion.agent_job_id, assertion.origin_claim_id,
                       assertion.locator,
                       (
                           SELECT count(*)
                           FROM source_assertions manual
                           WHERE manual.item_id = item.id AND manual.source_type = 'manual'
                       ) AS manual_count
                FROM source_assertions AS assertion
                JOIN information_items AS item ON item.id = assertion.item_id
                WHERE assertion.material_id = :material_id
                ORDER BY assertion.created_at, item.id
                """
            ),
            {"material_id": material_id},
        ).mappings()
        return [dict(row) for row in rows]
    finally:
        session.close()


def _item(factory: sessionmaker[Session], item_id: uuid.UUID) -> dict:
    session = factory()
    try:
        row = session.execute(
            text("SELECT confirm_status, version FROM information_items WHERE id = :id"),
            {"id": item_id},
        ).mappings().one()
    finally:
        session.close()
    return dict(row)


def _material(factory: sessionmaker[Session], material_id: uuid.UUID) -> dict:
    session = factory()
    try:
        row = session.execute(
            text(
                """
                SELECT parse_status, parsed_text, storage_key, updated_at
                FROM materials
                WHERE id = :id
                """
            ),
            {"id": material_id},
        ).mappings().one()
    finally:
        session.close()
    return dict(row)


def _purge(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        allow_history_maintenance(session)
        session.execute(
            text(
                """
                DELETE FROM information_history
                WHERE item_id IN (
                    SELECT id FROM information_items
                    WHERE property_id IN (
                        SELECT id FROM properties
                        WHERE plan_id IN (
                            SELECT id FROM rental_plans
                            WHERE user_id IN (
                                SELECT id FROM users WHERE email LIKE 'm11c-%@example.com'
                            )
                        )
                    )
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM source_assertions
                WHERE material_id IN (
                    SELECT id FROM materials
                    WHERE uploaded_by IN (SELECT id FROM users WHERE email LIKE 'm11c-%@example.com')
                )
                OR item_id IN (
                    SELECT id FROM information_items
                    WHERE property_id IN (
                        SELECT id FROM properties
                        WHERE plan_id IN (
                            SELECT id FROM rental_plans
                            WHERE user_id IN (
                                SELECT id FROM users WHERE email LIKE 'm11c-%@example.com'
                            )
                        )
                    )
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM information_items
                WHERE property_id IN (
                    SELECT id FROM properties
                    WHERE plan_id IN (
                        SELECT id FROM rental_plans
                        WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11c-%@example.com')
                    )
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM agent_jobs
                WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11c-%@example.com')
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM material_links
                WHERE material_id IN (
                    SELECT id FROM materials
                    WHERE uploaded_by IN (SELECT id FROM users WHERE email LIKE 'm11c-%@example.com')
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM materials
                WHERE uploaded_by IN (SELECT id FROM users WHERE email LIKE 'm11c-%@example.com')
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM properties
                WHERE plan_id IN (
                    SELECT id FROM rental_plans
                    WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11c-%@example.com')
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM rental_plans
                WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11c-%@example.com')
                """
            )
        )
        session.execute(text("DELETE FROM users WHERE email LIKE 'm11c-%@example.com'"))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
