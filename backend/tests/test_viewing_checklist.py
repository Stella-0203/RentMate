"""Checklist generation for a new viewing record.

Viewing tables are not migrated. Tests create them in a throwaway schema and
drop it afterwards. Requirements and archive rows are written to the existing
tables and removed with the fixture user.
"""

import inspect
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import create_db_engine
from app.modules.archive.item_models import DifferenceRecord
from app.modules.identity.models import User
from app.modules.identity.passwords import hash_password
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan, Requirement
from app.modules.property.models import Property
import app.modules.viewing.checklist as checklist_module
from app.modules.viewing.checklist import create_viewing_with_checklist, generate_checklist
from app.modules.viewing.models import ViewingRecord
from app.modules.viewing.schemas import ChecklistItem
from app.modules.viewing.service import create_viewing, get_viewing, list_viewings
from app.shared.errors import AppError
from tests.test_information_items import _baseline, _stored_item

_PASSWORD = "demo12345"
_EMAIL_PREFIX = "m05c-"
_TABLES = """
CREATE TABLE viewing_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id uuid NOT NULL REFERENCES public.properties(id) ON DELETE RESTRICT,
    viewed_at timestamptz NOT NULL,
    remark text,
    checklist jsonb NOT NULL DEFAULT '[]'::jsonb,
    checklist_generated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_viewing_records_checklist CHECK (jsonb_typeof(checklist) = 'array')
);
CREATE INDEX ix_viewing_records_property_id_viewed_at
    ON viewing_records (property_id, viewed_at DESC);
CREATE TABLE viewing_observations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    viewing_record_id uuid NOT NULL REFERENCES viewing_records(id) ON DELETE CASCADE,
    content text NOT NULL,
    observed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_viewing_observations_viewing_record_id_observed_at
    ON viewing_observations (viewing_record_id, observed_at);
"""
_PROPERTY_SCOPE = """
property_id IN (
    SELECT id FROM properties
    WHERE plan_id IN (
        SELECT id FROM rental_plans
        WHERE user_id IN (SELECT id FROM users WHERE email LIKE :prefix)
    )
)
"""


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    connection = engine.connect()
    schema = f"m05c_{uuid.uuid4().hex}"
    factory = sessionmaker(bind=connection, autoflush=False, autocommit=False, expire_on_commit=False)
    connection.execute(text(f"CREATE SCHEMA {schema}"))
    connection.execute(text(f"SET search_path TO {schema}, public"))
    connection.execute(text(_TABLES))
    connection.commit()
    try:
        yield factory
    finally:
        try:
            _purge(factory)
        finally:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.commit()
            public_records = connection.execute(text("SELECT to_regclass('public.viewing_records')")).scalar()
            public_observations = connection.execute(
                text("SELECT to_regclass('public.viewing_observations')")
            ).scalar()
            assert public_records is not None
            assert public_observations is not None
            connection.close()
            engine.dispose()


def test_sources_are_classified_in_a_stable_order(db: sessionmaker[Session]) -> None:
    user_id, plan_id, property_id, other_property_id = _seed(db)
    _other_plan, = _plan(db, user_id)
    with _tx(db) as session:
        hard = _requirement(session, plan_id, "a-硬性", "hard", "active", description="月租上限")
        preference = _requirement(session, plan_id, "b-偏好", "preference", "active")
        _requirement(session, plan_id, "s-暂搁", "hard", "shelved")
        _requirement(session, plan_id, "d-删除", "preference", "deleted", deleted_at=_moment(1))
        _requirement(session, _other_plan, "别的计划", "hard", "active")
        confirmed = _stored_item(
            session,
            property_id,
            name="m-已确认",
            value_text="4500",
            condition_label="南向",
        )
        _baseline(session, user_id, confirmed, "4500")
        pending = _stored_item(session, property_id, name="c-待确认", value_text="待核")
        disputed = _stored_item(session, property_id, name="k-有差异", value_text="4800")
        _baseline(session, user_id, disputed, "4800")
        session.add(DifferenceRecord(item_id=disputed.id, status="open"))
        pending_disputed = _stored_item(session, property_id, name="p-待确认但有差异")
        session.add(DifferenceRecord(item_id=pending_disputed.id, status="open"))
        recheck_disputed = _stored_item(session, property_id, name="q-复核且有差异", value_text="5000")
        _baseline(session, user_id, recheck_disputed, "5000")
        recheck_disputed.confirm_status = "recheck"
        session.add(DifferenceRecord(item_id=recheck_disputed.id, status="open"))
        reviewing = _stored_item(session, property_id, name="r-待复核", value_text="5100")
        _baseline(session, user_id, reviewing, "5100")
        reviewing.confirm_status = "recheck"
        _stored_item(
            session,
            property_id,
            name="已排除",
            confirm_status="excluded",
            status_before_exclusion="pending",
        )
        _stored_item(session, other_property_id, name="别的房源", value_text="1")
        hard_id, preference_id = hard.id, preference.id
        confirmed_id, pending_id = confirmed.id, pending.id
        disputed_id, pending_disputed_id = disputed.id, pending_disputed.id
        recheck_disputed_id = recheck_disputed.id

    actor = _actor(user_id)
    with _tx(db) as session:
        first = generate_checklist(session, actor, property_id, generated_at=_moment(2))
        second = generate_checklist(session, actor, property_id, generated_at=_moment(2))

    expected = [
        ("requirement", hard_id, "a-硬性\n月租上限"),
        ("requirement", preference_id, "b-偏好"),
        ("confirmed_item", confirmed_id, "m-已确认\n南向\n4500"),
        ("pending_item", pending_id, "c-待确认\n待核"),
        ("difference_item", disputed_id, "k-有差异\n4800"),
        ("difference_item", pending_disputed_id, "p-待确认但有差异"),
        ("difference_item", recheck_disputed_id, "q-复核且有差异\n5000"),
    ]
    assert _identity(first.items) == expected
    assert _identity(second.items) == expected
    assert [item.order for item in first.items] == list(range(len(expected)))
    assert {item.id for item in first.items}.isdisjoint({item.id for item in second.items})
    assert all(item.checked is False and item.note is None for item in first.items)
    texts = [item.text for item in first.items]
    assert "s-暂搁" not in texts
    assert "d-删除" not in texts
    assert "别的计划" not in texts
    assert "r-待复核" not in texts
    assert "已排除" not in texts
    assert "别的房源" not in texts


def test_empty_sources_store_an_empty_snapshot(db: sessionmaker[Session]) -> None:
    user_id, _plan_id, property_id, _other = _seed(db)
    actor = _actor(user_id)
    generated = _moment(4)
    with _tx(db) as session:
        snapshot = generate_checklist(session, actor, property_id, generated_at=generated)
        created = create_viewing(session, actor, property_id, _moment(5), None, snapshot)
        stored = session.get(ViewingRecord, created.id)
        assert stored is not None
        assert snapshot.items == ()
        assert created.checklist == []
        assert stored.checklist == []
        assert stored.checklist_generated_at == generated
        again = create_viewing_with_checklist(session, actor, property_id, _moment(6), None)
        second = session.get(ViewingRecord, again.id)
        assert second is not None
        assert again.checklist == []
        assert second.checklist_generated_at is not None
        assert second.checklist_generated_at != generated


def test_reading_a_record_does_not_rebuild_its_checklist(db: sessionmaker[Session]) -> None:
    user_id, plan_id, property_id, _other = _seed(db)
    actor = _actor(user_id)
    with _tx(db) as session:
        requirement = _requirement(session, plan_id, "预算", "hard", "active", description="五千以内")
        requirement_id = requirement.id
        created = create_viewing_with_checklist(session, actor, property_id, _moment(1), None)
        viewing_id = created.id
        assert created.checklist[0].source_ref == requirement_id
        assert created.checklist[0].text == "预算\n五千以内"
    with _tx(db) as session:
        stored_requirement = session.get(Requirement, requirement_id)
        assert stored_requirement is not None
        stored_requirement.name = "预算已改"
        session.flush()
        detail = get_viewing(session, actor, viewing_id)
        listed = list_viewings(session, actor, property_id)
        assert detail.checklist[0].text == "预算\n五千以内"
        assert listed[0].checklist[0].text == "预算\n五千以内"
        rebuilt = generate_checklist(session, actor, property_id, generated_at=_moment(2))
        assert rebuilt.items[0].text == "预算已改\n五千以内"


def test_generation_and_create_share_one_uncommitted_session(db: sessionmaker[Session]) -> None:
    session = db()
    commits = {"count": 0}

    def _forbid(*_args: object, **_kwargs: object) -> None:
        commits["count"] += 1
        raise AssertionError("service committed")

    session.commit = _forbid  # type: ignore[method-assign]
    try:
        user = User(
            email=f"{_EMAIL_PREFIX}{uuid.uuid4().hex}@example.com",
            password_hash=hash_password(_PASSWORD),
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
        requirement = _requirement(session, plan.id, "采光", "preference", "active")
        actor = _actor(user.id)
        with pytest.raises(AppError) as missing:
            create_viewing_with_checklist(session, actor, uuid.uuid4(), _moment(1), None)
        assert missing.value.code == "NOT_FOUND"
        created = create_viewing_with_checklist(session, actor, prop.id, _moment(1), "同事务")
        stored = session.get(ViewingRecord, created.id)
        assert stored is not None
        assert stored.remark == "同事务"
        assert stored.checklist_generated_at is not None
        assert created.checklist[0].source_ref == requirement.id
        assert commits["count"] == 0
        viewing_id = created.id
        session.rollback()
    finally:
        session.close()

    with _tx(db) as other:
        assert other.get(ViewingRecord, viewing_id) is None


def test_another_user_cannot_generate_a_checklist(db: sessionmaker[Session]) -> None:
    user_id, _plan_id, property_id, _other = _seed(db)
    stranger_id, _stranger_plan, _stranger_property, _unused = _seed(db)
    with _tx(db) as session:
        with pytest.raises(AppError) as caught:
            generate_checklist(session, _actor(stranger_id), property_id, generated_at=_moment(1))
        assert caught.value.code == "OVERREACH"
        assert user_id


def test_checklist_does_not_import_requirement_orm() -> None:
    source = inspect.getsource(checklist_module)
    assert "from app.modules.planning.models import Requirement" not in source
    assert "select(Requirement)" not in source
    assert "RequirementQuery.for_plan" in source


def test_checklist_calls_requirement_query_with_plan_and_user(
    db: sessionmaker[Session], monkeypatch
) -> None:
    user_id, plan_id, property_id, _other = _seed(db)
    with _tx(db) as session:
        _requirement(session, plan_id, "查询需求", "hard", "active")

    calls: list[tuple[uuid.UUID, uuid.UUID]] = []
    original = checklist_module.RequirementQuery.for_plan

    def spy(session: Session, query_plan_id: uuid.UUID, query_user_id: uuid.UUID):
        calls.append((query_plan_id, query_user_id))
        return original(session, query_plan_id, query_user_id)

    monkeypatch.setattr(
        checklist_module.RequirementQuery, "for_plan", staticmethod(spy)
    )
    actor = _actor(user_id)
    with _tx(db) as session:
        snapshot = generate_checklist(
            session, actor, property_id, generated_at=_moment(2)
        )

    assert calls == [(plan_id, user_id)]
    assert [item.text for item in snapshot.items] == ["查询需求"]


def test_query_overreach_does_not_create_snapshot(
    db: sessionmaker[Session], monkeypatch
) -> None:
    user_id, _plan_id, property_id, _other = _seed(db)
    actor = _actor(user_id)

    def deny(_session: Session, _plan_id: uuid.UUID, _user_id: uuid.UUID):
        raise AppError("OVERREACH", "资源不存在")

    monkeypatch.setattr(
        checklist_module.RequirementQuery, "for_plan", staticmethod(deny)
    )
    session = db()
    try:
        with pytest.raises(AppError) as caught:
            create_viewing_with_checklist(
                session, actor, property_id, _moment(1), None
            )
        assert caught.value.code == "OVERREACH"
        assert session.scalar(select(func.count()).select_from(ViewingRecord)) == 0
        assert not session.new
    finally:
        session.rollback()
        session.close()


def _identity(items: tuple[ChecklistItem, ...]) -> list[tuple[str, uuid.UUID | None, str]]:
    return [(item.source_type, item.source_ref, item.text) for item in items]


def _requirement(
    session: Session,
    plan_id: uuid.UUID,
    name: str,
    constraint_type: str,
    status: str,
    *,
    description: str | None = None,
    deleted_at: datetime | None = None,
) -> Requirement:
    row = Requirement(
        plan_id=plan_id,
        name=name,
        dimension="rent",
        description=description,
        constraint_type=constraint_type,
        status=status,
        deleted_at=deleted_at,
    )
    session.add(row)
    session.flush()
    return row


def _seed(factory: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    with _tx(factory) as session:
        user = User(
            email=f"{_EMAIL_PREFIX}{uuid.uuid4().hex}@example.com",
            password_hash=hash_password(_PASSWORD),
            display_name="Stella",
        )
        session.add(user)
        session.flush()
        plan = RentalPlan(user_id=user.id, name="plan")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        other = Property(plan_id=plan.id, name="other")
        session.add(prop)
        session.add(other)
        session.flush()
        return user.id, plan.id, prop.id, other.id


def _plan(factory: sessionmaker[Session], user_id: uuid.UUID) -> tuple[uuid.UUID]:
    with _tx(factory) as session:
        plan = RentalPlan(user_id=user_id, name="other-plan")
        session.add(plan)
        session.flush()
        return (plan.id,)


def _actor(user_id: uuid.UUID) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        email="m05c@example.com",
        display_name="Stella",
        role="user",
        created_at=_moment(0),
    )


def _moment(hour: int) -> datetime:
    return datetime(2026, 11, 30, hour, 0, tzinfo=timezone.utc)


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


def _purge(factory: sessionmaker[Session]) -> None:
    session = factory()
    prefix = {"prefix": f"{_EMAIL_PREFIX}%"}
    try:
        session.execute(text("DELETE FROM viewing_observations"))
        session.execute(text("DELETE FROM viewing_records"))
        session.execute(
            text(f"DELETE FROM information_history WHERE item_id IN (SELECT id FROM information_items WHERE {_PROPERTY_SCOPE})"),
            prefix,
        )
        session.execute(
            text(
                "DELETE FROM difference_record_assertions "
                f"WHERE item_id IN (SELECT id FROM information_items WHERE {_PROPERTY_SCOPE})"
            ),
            prefix,
        )
        session.execute(
            text(
                "DELETE FROM difference_records "
                f"WHERE item_id IN (SELECT id FROM information_items WHERE {_PROPERTY_SCOPE})"
            ),
            prefix,
        )
        session.execute(
            text(
                "DELETE FROM source_assertions "
                f"WHERE item_id IN (SELECT id FROM information_items WHERE {_PROPERTY_SCOPE})"
            ),
            prefix,
        )
        session.execute(text(f"DELETE FROM information_items WHERE {_PROPERTY_SCOPE}"), prefix)
        session.execute(
            text(
                """
                DELETE FROM requirements
                WHERE plan_id IN (
                    SELECT id FROM rental_plans
                    WHERE user_id IN (SELECT id FROM users WHERE email LIKE :prefix)
                )
                """
            ),
            prefix,
        )
        session.execute(
            text(
                """
                DELETE FROM properties
                WHERE plan_id IN (
                    SELECT id FROM rental_plans
                    WHERE user_id IN (SELECT id FROM users WHERE email LIKE :prefix)
                )
                """
            ),
            prefix,
        )
        session.execute(
            text(
                """
                DELETE FROM rental_plans
                WHERE user_id IN (SELECT id FROM users WHERE email LIKE :prefix)
                """
            ),
            prefix,
        )
        session.execute(text("DELETE FROM users WHERE email LIKE :prefix"), prefix)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
