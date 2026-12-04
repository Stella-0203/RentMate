"""M08 read service: snapshot evidence, unlinked claims and count invariant."""

import os
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from sqlalchemy import text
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
            email=f"m08-read-{ids['user']}@example.com",
            display_name="M08 Reader",
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        yield session, user, ids
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def _confirmed_item(session: Session, task_id: uuid.UUID) -> None:
    rent = next(
        item for item in repo.items_for_task(session, task_id) if item.item_code == "rent"
    )
    rent.found = True
    rent.excerpt = "月租金4500元"
    rent.text_match = "match"
    snapshot = dict(rent.archive_value_snapshot or {})
    snapshot["confirm_status"] = "confirmed"
    rent.archive_value_snapshot = snapshot
    session.flush()


def test_linked_pending_archive_uses_archive_priority_hint(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-read-pending-0001")
    view = service.get_task(session, user, created.task.id)
    rent = view.items[0]
    assert rent.archive_link_status == "linked"
    assert rent.archive_value is None
    assert rent.text_match is None
    assert rent.display_hint == "档案信息待确认，无法对照"
    # The exact communication claim remains visible even while the archive item
    # is pending; it is not used to turn text_match into a value.
    assert [evidence.role for evidence in rent.evidence] == ["communication_claim"]


def test_get_task_assembles_snapshot_evidence_and_unlinked_claims(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-read-task-0001")
    _confirmed_item(session, created.task.id)

    view = service.get_task(session, user, created.task.id)
    assert view.status == "processing"
    assert len(view.items) == 10
    assert [item.item_code for item in view.items] == [
        "rent",
        "deposit",
        "payment_cycle",
        "other_fees",
        "lease_term",
        "handover",
        "repair",
        "usage_limit",
        "early_exit",
        "deposit_refund",
    ]
    rent = view.items[0]
    assert rent.archive_link_status == "linked"
    assert rent.archive_value == "4500"
    assert rent.archive_item_id == ids["archive_item"]
    assert rent.text_match == "match"
    assert rent.display_hint is None
    assert [evidence.role for evidence in rent.evidence] == [
        "archive",
        "communication_claim",
    ]
    assert rent.evidence[1].label == "沟通记录中的单方陈述"

    deposit = view.items[1]
    assert deposit.archive_link_status == "unlinked"
    assert deposit.archive_value is None
    assert deposit.text_match is None
    assert deposit.evidence == []

    assert len(view.unlinked_claims) == 1
    assert view.unlinked_claims[0].target_item_code == "rent_monthly"
    assert view.unlinked_claims[0].reason == "no_exact_verification_item_code"


def test_get_item_and_unlinked_display_rule(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-read-item-0001")
    _confirmed_item(session, created.task.id)
    deposit = next(
        item for item in repo.items_for_task(session, created.task.id) if item.item_code == "deposit"
    )
    deposit.found = True
    deposit.excerpt = "押金4500元"
    session.flush()

    view = service.get_item(session, user, deposit.id)
    assert view.archive_link_status == "unlinked"
    assert view.archive_value is None
    assert view.text_match is None
    assert view.display_hint == "未关联档案信息"
    assert view.evidence == []

    rent = next(
        item for item in repo.items_for_task(session, created.task.id) if item.item_code == "rent"
    )
    rent_view = service.get_item(session, user, rent.id)
    assert rent_view.archive_value == "4500"
    assert rent_view.text_match == "match"


def test_read_never_re_queries_m04_or_m07(env, monkeypatch) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-read-boundary-0001")
    _confirmed_item(session, created.task.id)

    def fail(*_args, **_kwargs):
        raise AssertionError("read path must use snapshots only")

    monkeypatch.setattr(service.archive_items, "list_items", fail)
    monkeypatch.setattr(service.archive_service, "get_owned_material", fail)
    monkeypatch.setattr(service.ClaimQuery, "list_available", fail)

    view = service.get_task(session, user, created.task.id)
    assert view.items[0].archive_value == "4500"


def test_snapshot_survives_live_archive_change(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-read-snapshot-0001")
    _confirmed_item(session, created.task.id)

    session.execute(
        text("UPDATE information_items SET value_text='9999' WHERE id=:id"),
        {"id": ids["archive_item"]},
    )
    session.flush()

    view = service.get_task(session, user, created.task.id)
    assert view.items[0].archive_value == "4500"


def test_get_task_count_mismatch_is_internal_error(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-read-count-0001")

    with pytest.raises(AppError) as raised:
        with session.begin_nested():
            item = repo.items_for_task(session, created.task.id)[0]
            session.delete(item)
            session.flush()
            service.get_task(session, user, created.task.id)
    assert raised.value.code == "INTERNAL_ERROR"
    assert len(repo.items_for_task(session, created.task.id)) == 10


def test_get_task_rejects_other_user(env) -> None:
    session, _user, ids = env
    created = _create(
        session,
        CurrentUser(
            id=ids["user"],
            email=f"m08-read-{ids['user']}@example.com",
            display_name="Owner",
            role="user",
            created_at=datetime.now(timezone.utc),
        ),
        ids,
        "m08-read-owner-0001",
    )
    stranger = CurrentUser(
        id=uuid.uuid4(),
        email="m08-read-stranger@example.com",
        display_name="Stranger",
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AppError) as raised:
        service.get_task(session, stranger, created.task.id)
    assert raised.value.code == "OVERREACH"


def test_completed_task_status_is_derived(env) -> None:
    session, user, ids = env
    created = _create(session, user, ids, "m08-read-completed-0001")
    created.task.completed_at = datetime.now(timezone.utc)
    session.flush()

    assert service.get_task(session, user, created.task.id).status == "completed"
