"""M08 state-change service: disposition, completion and archive links."""

import os
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import import_all_models
from app.db.session import create_db_engine
from app.modules.identity.schemas import CurrentUser
from app.modules.verification import repo, service
from app.shared.errors import AppError
from tests.test_verification_create_service import _create, _seed

import_all_models()


@pytest.fixture
def env() -> Iterator[tuple[Session, CurrentUser, dict[str, uuid.UUID]]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    ids = {
        name: uuid.uuid4()
        for name in (
            "user",
            "plan",
            "property",
            "material",
            "unlinked_material",
            "other_plan",
            "other_property",
            "other_material",
            "archive_item",
            "communication",
            "version",
            "job",
        )
    }
    try:
        _seed(session, ids)
        user = CurrentUser(
            id=ids["user"],
            email=f"m08-state-{ids['user']}@example.com",
            display_name="M08 State",
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        yield session, user, ids
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def _by_code(session: Session, task_id: uuid.UUID, code: str):
    return next(
        item for item in repo.items_for_task(session, task_id) if item.item_code == code
    )


def _confirm_rent(session: Session, task_id: uuid.UUID) -> None:
    rent = _by_code(session, task_id, "rent")
    rent.found = True
    rent.excerpt = "月租金4500元"
    rent.text_match = "match"
    snapshot = dict(rent.archive_value_snapshot or {})
    snapshot["confirm_status"] = "confirmed"
    rent.archive_value_snapshot = snapshot
    session.flush()


def _mark_terminal(
    session: Session, task_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    now = datetime.now(timezone.utc)
    for item in repo.items_for_task(session, task_id):
        repo.update_disposition(
            session,
            item.id,
            disposition="accepted",
            manual_excerpt=None,
            disposition_note=None,
            disposed_by=user_id,
            disposed_at=now,
            text_match=None,
            now=now,
        )
    session.flush()


def test_dispose_modify_manual_accept_and_terminal_guard(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-dispose-0001")
    _confirm_rent(session, created.task.id)
    rent = _by_code(session, created.task.id, "rent")

    modified = service.dispose_item(
        session, user, rent.id, "modify", "4500", "用户修改"
    )
    assert modified.disposition == "modified"
    assert modified.manual_excerpt == "4500"
    assert modified.excerpt == "月租金4500元"
    assert modified.text_match == "match"
    assert modified.disposition_note == "用户修改"

    deposit = _by_code(session, created.task.id, "deposit")
    manual = service.dispose_item(
        session, user, deposit.id, "manual", "补充押金条款", None
    )
    assert manual.disposition == "modified"
    assert manual.manual_excerpt == "补充押金条款"
    assert manual.excerpt is None
    assert manual.text_match is None

    repair = _by_code(session, created.task.id, "repair")
    accepted = service.dispose_item(session, user, repair.id, "accept", None, None)
    assert accepted.disposition == "accepted"
    assert accepted.text_match is None

    with pytest.raises(AppError) as raised:
        service.dispose_item(session, user, repair.id, "accept", None, None)
    assert raised.value.code == "STATE_ILLEGAL"


def test_dispose_found_false_forces_null_text_match(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-found-0001")
    rent = _by_code(session, created.task.id, "rent")
    rent.text_match = "match"
    session.flush()

    view = service.dispose_item(session, user, rent.id, "accept", None, None)
    assert view.found is False
    assert view.text_match is None


def test_complete_requires_all_items_and_repeat_is_409(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-complete-0001")
    items = repo.items_for_task(session, created.task.id)

    for item in items[:-1]:
        service.dispose_item(session, user, item.id, "accept", None, None)

    with pytest.raises(AppError) as raised:
        service.complete_task(session, user, created.task.id)
    assert raised.value.code == "STATE_ILLEGAL"
    assert repo.task_by_id(session, created.task.id).completed_at is None

    service.dispose_item(session, user, items[-1].id, "accept", None, None)
    assert service.get_task(session, user, created.task.id).status == "completed"

    with pytest.raises(AppError) as repeated:
        service.complete_task(session, user, created.task.id)
    assert repeated.value.code == "STATE_ILLEGAL"


def test_complete_legal_explicit_and_repeat(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-explicit-0001")
    _mark_terminal(session, created.task.id, user.id)
    session.refresh(created.task)
    assert created.task.completed_at is None

    view = service.complete_task(session, user, created.task.id)
    assert view.status == "completed"
    with pytest.raises(AppError) as raised:
        service.complete_task(session, user, created.task.id)
    assert raised.value.code == "STATE_ILLEGAL"


def test_complete_count_mismatch_is_internal_error(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-count-0001")

    with pytest.raises(AppError) as raised:
        with session.begin_nested():
            session.delete(repo.items_for_task(session, created.task.id)[0])
            session.flush()
            service.complete_task(session, user, created.task.id)
    assert raised.value.code == "INTERNAL_ERROR"
    assert len(repo.items_for_task(session, created.task.id)) == 10


def test_archive_link_first_change_and_clear(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-link-0001")
    deposit = _by_code(session, created.task.id, "deposit")
    second_archive = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO information_items "
            "(id,property_id,item_code,name,category,nature,value_text,confirm_status,version) "
            "VALUES (:id,:pid,'deposit','第二押金','cost','fact','4600','pending',1)"
        ),
        {"id": second_archive, "pid": ids["property"]},
    )
    session.flush()

    first = service.link_archive_item(session, user, deposit.id, ids["archive_item"])
    assert first.archive_link_status == "linked"
    assert first.archive_item_id == ids["archive_item"]
    assert first.text_match is None

    changed = service.link_archive_item(session, user, deposit.id, second_archive)
    assert changed.archive_item_id == second_archive
    stored = repo.item_by_id(session, deposit.id)
    assert stored is not None
    assert stored.archive_value_snapshot is not None
    assert stored.archive_value_snapshot["item_id"] == str(second_archive)
    assert changed.text_match is None

    cleared = service.clear_archive_item(session, user, deposit.id)
    assert cleared.archive_link_status == "unlinked"
    assert cleared.archive_item_id is None
    assert cleared.archive_value is None
    assert cleared.text_match is None


def test_archive_link_rejects_terminal_and_cross_scope(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-link-reject-0001")
    deposit = _by_code(session, created.task.id, "deposit")
    service.dispose_item(session, user, deposit.id, "accept", None, None)

    with pytest.raises(AppError) as terminal:
        service.link_archive_item(session, user, deposit.id, ids["archive_item"])
    assert terminal.value.code == "STATE_ILLEGAL"

    other_item = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO information_items "
            "(id,property_id,item_code,name,category,nature,value_text,confirm_status,version) "
            "VALUES (:id,:pid,'rent','其他房源租金','cost','fact','4500','pending',1)"
        ),
        {"id": other_item, "pid": ids["other_property"]},
    )
    session.flush()
    pending_item = _by_code(session, created.task.id, "repair")
    with pytest.raises(AppError) as cross:
        service.link_archive_item(session, user, pending_item.id, other_item)
    assert cross.value.code == "OVERREACH"

    stranger = CurrentUser(
        id=uuid.uuid4(),
        email="m08-state-stranger@example.com",
        display_name="Stranger",
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AppError) as foreign:
        service.link_archive_item(session, stranger, pending_item.id, ids["archive_item"])
    assert foreign.value.code == "OVERREACH"


def test_archive_fk_set_null_is_blocked_by_consistency_check(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-fk-0001")
    deposit = _by_code(session, created.task.id, "deposit")
    linked = service.link_archive_item(session, user, deposit.id, ids["archive_item"])
    assert linked.archive_link_status == "linked"

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.execute(
                text("DELETE FROM information_items WHERE id=:id"),
                {"id": ids["archive_item"]},
            )
            session.flush()

    session.expire_all()
    current = repo.item_by_id(session, deposit.id)
    assert current is not None
    assert current.archive_link_status == "linked"
    assert current.archive_item_id == ids["archive_item"]


def test_disposed_by_set_null_is_blocked_by_consistency_check(env) -> None:
    """W3-C D-W3C-04: deleting a disposer must not leave a disposed null."""
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-disposed-fk-0001")
    deposit = _by_code(session, created.task.id, "deposit")
    disposed_user = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO users (id,email,password_hash,display_name,role,status) "
            "VALUES (:id,:email,'test-only-not-a-real-hash','Disposer','user','active')"
        ),
        {"id": disposed_user, "email": f"m08-state-disposed-{disposed_user}@example.com"},
    )
    session.execute(
        text(
            "UPDATE verification_items "
            "SET disposition='accepted', manual_excerpt=NULL, disposition_note=NULL, "
            "disposed_by=:uid, disposed_at=now() "
            "WHERE id=:id"
        ),
        {"uid": disposed_user, "id": deposit.id},
    )
    session.flush()

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.execute(
                text("DELETE FROM users WHERE id=:id"),
                {"id": disposed_user},
            )
            session.flush()

    session.expire_all()
    current = repo.item_by_id(session, deposit.id)
    assert current is not None
    assert current.disposition == "accepted"
    assert current.disposed_by == disposed_user


def test_archive_link_failure_rolls_back_link_fields(env, monkeypatch) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-link-rollback-0001")
    deposit = _by_code(session, created.task.id, "deposit")

    def fail(*_args, **_kwargs):
        raise RuntimeError("link write failed")

    monkeypatch.setattr(repo, "set_archive_link", fail)
    with pytest.raises(RuntimeError):
        with session.begin_nested():
            service.link_archive_item(session, user, deposit.id, ids["archive_item"])
    session.expire_all()
    current = repo.item_by_id(session, deposit.id)
    assert current is not None
    assert current.archive_link_status == "unlinked"
    assert current.archive_item_id is None
    assert current.archive_value_snapshot is None
    assert current.text_match is None


def test_disposition_failure_rolls_back_item_state(env, monkeypatch) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-state-dispose-rollback-0001")
    rent = _by_code(session, created.task.id, "rent")

    def fail(*_args, **_kwargs):
        raise RuntimeError("disposition write failed")

    monkeypatch.setattr(repo, "update_disposition", fail)
    with pytest.raises(RuntimeError):
        with session.begin_nested():
            service.dispose_item(session, user, rent.id, "accept", None, None)
    session.expire_all()
    current = repo.item_by_id(session, rent.id)
    assert current is not None
    assert current.disposition == "pending"
    assert current.disposed_by is None
    assert current.disposed_at is None


def test_concurrent_disposition_one_wins() -> None:
    """Two sessions race on one item; task/item locks make one a 409."""

    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    ids = {
        name: uuid.uuid4()
        for name in (
            "user",
            "plan",
            "property",
            "material",
            "unlinked_material",
            "other_plan",
            "other_property",
            "other_material",
            "archive_item",
            "communication",
            "version",
            "job",
        )
    }
    setup = factory()
    try:
        _seed(setup, ids)
        user = CurrentUser(
            id=ids["user"],
            email=f"m08-state-race-{ids['user']}@example.com",
            display_name="M08 Race",
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        created = _create(setup, user, ids, "m08-state-race-0001")
        item = _by_code(setup, created.task.id, "rent")
        item_id = item.id
        setup.commit()
    finally:
        setup.close()

    barrier = threading.Barrier(2)

    def run(action: str) -> str:
        session = factory()
        try:
            barrier.wait(timeout=10)
            with session.begin():
                service.dispose_item(session, user, item_id, action, None, None)
            return "ok"
        except AppError as exc:
            session.rollback()
            return exc.code
        finally:
            session.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(run, ("accept", "ignore")))
        assert sorted(outcomes) == ["STATE_ILLEGAL", "ok"]
        check = factory()
        try:
            item = repo.item_by_id(check, item_id)
            assert item is not None
            assert item.disposition in {"accepted", "ignored"}
            assert item.disposed_at is not None
        finally:
            check.close()
    finally:
        cleanup = factory()
        try:
            cleanup.begin()
            cleanup.execute(
                text("DELETE FROM verification_tasks WHERE property_id=:pid"),
                {"pid": ids["property"]},
            )
            cleanup.execute(
                text("DELETE FROM material_links WHERE material_id=:mid"),
                {"mid": ids["material"]},
            )
            cleanup.execute(
                text("DELETE FROM extracted_claims WHERE property_id=:pid"),
                {"pid": ids["property"]},
            )
            cleanup.execute(
                text("DELETE FROM agent_jobs WHERE user_id=:uid"),
                {"uid": ids["user"]},
            )
            cleanup.execute(
                text("SELECT set_config('rentmate.history_maintenance','on',true)")
            )
            cleanup.execute(
                text("DELETE FROM communication_versions WHERE record_id=:cid"),
                {"cid": ids["communication"]},
            )
            cleanup.execute(
                text("DELETE FROM communication_records WHERE id=:cid"),
                {"cid": ids["communication"]},
            )
            cleanup.execute(
                text("DELETE FROM information_items WHERE property_id=:pid"),
                {"pid": ids["property"]},
            )
            cleanup.execute(
                text("DELETE FROM materials WHERE plan_id IN (:plan,:other)"),
                {"plan": ids["plan"], "other": ids["other_plan"]},
            )
            cleanup.execute(
                text("DELETE FROM properties WHERE plan_id IN (:plan,:other)"),
                {"plan": ids["plan"], "other": ids["other_plan"]},
            )
            cleanup.execute(
                text("DELETE FROM rental_plans WHERE id IN (:plan,:other)"),
                {"plan": ids["plan"], "other": ids["other_plan"]},
            )
            cleanup.execute(
                text("DELETE FROM users WHERE id=:uid"), {"uid": ids["user"]}
            )
            cleanup.commit()
        finally:
            cleanup.close()
            engine.dispose()
