"""M08 data layer: ORM, constraints, snapshots, repository, concurrency.

The test database is rentmate_test at 0012_verification_recheck or newer. Most tests run inside
one transaction and roll back; the partial-unique concurrency test commits a
unique seed and cleans it up explicitly.
"""

import os
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.checks import (
    VERIFICATION_ARCHIVE_LINK_ID_CHECK,
    VERIFICATION_ARCHIVE_LINK_SNAPSHOT_CHECK,
    VERIFICATION_ARCHIVE_LINK_STATUS_CHECK,
    VERIFICATION_DISPOSED_CHECK,
    VERIFICATION_DISPOSITION_CHECK,
    VERIFICATION_FOUND_EXCERPT_CHECK,
    VERIFICATION_ITEM_CODE_CHECK,
    VERIFICATION_TEXT_MATCH_CHECK,
    VERIFICATION_UNLINKED_TEXT_MATCH_CHECK,
)
from app.db.models import import_all_models
from app.db.session import create_db_engine
from app.modules.verification import repo
from app.modules.verification.constants import (
    VERIFICATION_ITEM_CODES,
    VERIFICATION_ITEMS,
)
from app.modules.verification.models import VerificationItem, VerificationTask

import_all_models()

_PREFIX = "m08-data-"


@pytest.fixture
def env() -> Iterator[tuple[Session, dict[str, uuid.UUID]]]:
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
            "archive_item",
        )
    }
    try:
        _seed(session, ids)
        session.flush()
        yield session, ids
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def _seed(session: Session, ids: dict[str, uuid.UUID]) -> None:
    session.execute(
        text(
            "INSERT INTO users (id,email,password_hash,display_name,role,status) "
            "VALUES (:id,:email,'test-only-not-a-real-hash','M08 Data','user','active')"
        ),
        {"id": ids["user"], "email": f"{_PREFIX}{ids['user']}@example.com"},
    )
    session.execute(
        text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m08-data')"),
        {"id": ids["plan"], "uid": ids["user"]},
    )
    session.execute(
        text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m08-data')"),
        {"id": ids["property"], "pid": ids["plan"]},
    )
    session.execute(
        text(
            "INSERT INTO materials "
            "(id,plan_id,title,material_type,origin,content_text,parsed_text,"
            "mime_type,byte_size,checksum_sha256,parse_status,uploaded_by) "
            "VALUES (:id,:plan,'contract.txt','text','upload','合同原文','合同原文',"
            "'text/plain',8,:hash,'parsed',:uid)"
        ),
        {
            "id": ids["material"],
            "plan": ids["plan"],
            "hash": uuid.uuid4().hex + uuid.uuid4().hex,
            "uid": ids["user"],
        },
    )
    session.execute(
        text(
            "INSERT INTO information_items "
            "(id,property_id,item_code,name,category,nature,value_text,confirm_status,version) "
            "VALUES (:id,:pid,'rent','租金','cost','fact','4500','pending',1)"
        ),
        {"id": ids["archive_item"], "pid": ids["property"]},
    )


def _task(
    session: Session,
    ids: dict[str, uuid.UUID],
    *,
    material_id: uuid.UUID | None = None,
    completed_at: datetime | None = None,
    unlinked: list[object] | None = None,
) -> VerificationTask:
    task = VerificationTask(
        property_id=ids["property"],
        contract_material_id=material_id or ids["material"],
        created_by=ids["user"],
        completed_at=completed_at,
        unlinked_claim_snapshot=unlinked if unlinked is not None else [],
        unlinked_claim_snapshot_version=1,
    )
    repo.insert_task(session, task)
    return task


def _item(
    session: Session,
    task: VerificationTask,
    code: str = "rent",
    *,
    found: bool = False,
    excerpt: str | None = None,
    **kwargs: object,
) -> VerificationItem:
    item = VerificationItem(
        task_id=task.id,
        item_code=code,
        found=found,
        excerpt=excerpt,
        **kwargs,
    )
    repo.insert_items(session, [item])
    return item


def _now() -> datetime:
    return datetime.now(timezone.utc)


def test_orm_columns_and_constraints_match_design() -> None:
    task_table = VerificationTask.__table__
    item_table = VerificationItem.__table__

    assert {column.name for column in task_table.columns} == {
        "id",
        "property_id",
        "contract_material_id",
        "created_by",
        "completed_at",
        "closed_at",
        "closed_reason",
        "supersedes_task_id",
        "unlinked_claim_snapshot",
        "unlinked_claim_snapshot_version",
        "created_at",
    }
    assert {column.name for column in item_table.columns} == {
        "id",
        "task_id",
        "item_code",
        "found",
        "excerpt",
        "locator",
        "archive_item_id",
        "archive_link_status",
        "archive_value_snapshot",
        "claim_snapshot",
        "snapshot_version",
        "text_match",
        "disposition",
        "manual_excerpt",
        "disposition_note",
        "disposed_by",
        "disposed_at",
        "created_at",
        "updated_at",
    }
    assert item_table.c.found.nullable is False
    assert item_table.c.text_match.nullable is True
    assert item_table.c.archive_link_status.nullable is False
    assert item_table.c.disposition.nullable is False
    assert item_table.c.claim_snapshot.nullable is False
    assert task_table.c.unlinked_claim_snapshot.nullable is False

    checks = {
        constraint.name
        for constraint in item_table.constraints
        if constraint.name and constraint.name.startswith("ck_")
    }
    assert checks == {
        "ck_verification_items_item_code",
        "ck_verification_items_archive_link_status",
        "ck_verification_items_archive_link_id",
        "ck_verification_items_archive_link_snapshot",
        "ck_verification_items_unlinked_text_match",
        "ck_verification_items_text_match",
        "ck_verification_items_disposition",
        "ck_verification_items_found_excerpt",
        "ck_verification_items_disposed",
    }
    # Keep the expected SQL text visible so a check cannot be renamed away.
    assert VERIFICATION_ITEM_CODE_CHECK in {str(c.sqltext) for c in item_table.constraints if hasattr(c, "sqltext")}
    for expected in (
        VERIFICATION_ARCHIVE_LINK_STATUS_CHECK,
        VERIFICATION_ARCHIVE_LINK_ID_CHECK,
        VERIFICATION_ARCHIVE_LINK_SNAPSHOT_CHECK,
        VERIFICATION_UNLINKED_TEXT_MATCH_CHECK,
        VERIFICATION_TEXT_MATCH_CHECK,
        VERIFICATION_DISPOSITION_CHECK,
        VERIFICATION_FOUND_EXCERPT_CHECK,
        VERIFICATION_DISPOSED_CHECK,
    ):
        assert expected in {str(c.sqltext) for c in item_table.constraints if hasattr(c, "sqltext")}

    unique = next(
        constraint
        for constraint in item_table.constraints
        if constraint.name == "uq_verification_items_task_id_item_code"
    )
    assert [column.name for column in unique.columns] == ["task_id", "item_code"]

    partial = next(
        index
        for index in task_table.indexes
        if index.name == "ux_verification_tasks_unfinished_material"
    )
    assert partial.unique is True
    assert "completed_at IS NULL" in str(partial.dialect_options["postgresql"]["where"])
    assert "closed_at IS NULL" in str(partial.dialect_options["postgresql"]["where"])

    foreign_actions = {
        fk.parent.name: (fk.column.table.name, fk.ondelete)
        for fk in item_table.foreign_keys
    }
    assert foreign_actions == {
        "task_id": ("verification_tasks", "CASCADE"),
        "archive_item_id": ("information_items", "SET NULL"),
        "disposed_by": ("users", "SET NULL"),
    }


def test_database_schema_matches_orm() -> None:
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {"verification_tasks", "verification_items"} <= tables
        for model in (VerificationTask, VerificationItem):
            table = model.__table__
            actual = {column["name"] for column in inspector.get_columns(table.name)}
            assert actual == {column.name for column in table.columns}
            actual_checks = {
                check["name"] for check in inspector.get_check_constraints(table.name)
            }
            expected_checks = {
                constraint.name
                for constraint in table.constraints
                if constraint.name and constraint.name.startswith("ck_")
            }
            assert actual_checks == expected_checks
        task_indexes = {
            index["name"]: index for index in inspector.get_indexes("verification_tasks")
        }
        assert task_indexes["ux_verification_tasks_unfinished_material"]["unique"] is True
        assert "completed_at IS NULL" in str(
            task_indexes["ux_verification_tasks_unfinished_material"]["dialect_options"][
                "postgresql_where"
            ]
        ) and "closed_at IS NULL" in str(
            task_indexes["ux_verification_tasks_unfinished_material"]["dialect_options"][
                "postgresql_where"
            ]
        )
        assert "ix_verification_items_archive_item_id" in {
            index["name"] for index in inspector.get_indexes("verification_items")
        }
    finally:
        engine.dispose()


def test_repository_create_read_and_snapshot_roundtrip(env) -> None:
    session, ids = env
    unlinked = [
        {
            "claim_id": str(uuid.uuid4()),
            "claim_type": "commitment",
            "content": "房东同意免租",
            "excerpt": "免租一个月",
            "target_item_code": "rent_monthly",
            "target_item_name": "月租金",
            "condition_label": None,
            "source_kind": "communication",
            "source_id": str(uuid.uuid4()),
            "participation": "communication_claim",
            "label": "沟通记录中的单方陈述",
            "reason": "no_exact_verification_item_code",
        }
    ]
    task = _task(session, ids, unlinked=unlinked)
    items = [_item(session, task, code) for code in VERIFICATION_ITEM_CODES]

    assert repo.task_by_id(session, task.id) is task
    assert repo.count_items(session, task.id) == 10
    assert [item.item_code for item in repo.items_for_task(session, task.id)] == list(
        VERIFICATION_ITEM_CODES
    )
    assert [task.id for task in repo.list_tasks_for_property(session, ids["property"])] == [
        task.id
    ]
    assert repo.unfinished_task_for_material(session, ids["material"]) is task
    assert repo.item_by_id(session, items[0].id) is items[0]

    session.refresh(task)
    session.refresh(items[0])
    assert task.unlinked_claim_snapshot == unlinked
    assert task.unlinked_claim_snapshot_version == 1
    assert items[0].claim_snapshot == []
    assert items[0].archive_link_status == "unlinked"
    assert items[0].text_match is None
    assert items[0].disposition == "pending"
    assert items[0].snapshot_version == 1


def test_archive_link_status_and_text_match_constraints(env) -> None:
    session, ids = env
    task = _task(session, ids)
    item = _item(session, task)
    session.refresh(item)
    assert item.archive_link_status == "unlinked"
    assert item.text_match is None

    changed = repo.set_archive_link(
        session,
        item.id,
        archive_link_status="linked",
        archive_item_id=ids["archive_item"],
        archive_value_snapshot={"value_type": "text", "value_text": "4500"},
        text_match="match",
        now=_now(),
    )
    assert changed == 1
    session.refresh(item)
    assert item.archive_link_status == "linked"
    assert item.archive_item_id == ids["archive_item"]
    assert item.text_match == "match"

    # Unlinked + text_match is rejected.
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.execute(
                text(
                    "UPDATE verification_items SET archive_link_status='unlinked', "
                    "archive_item_id=NULL, archive_value_snapshot=NULL, text_match='match' "
                    "WHERE id=:id"
                ),
                {"id": item.id},
            )

    # Linked without item/snapshot is rejected.
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.execute(
                text(
                    "UPDATE verification_items SET archive_link_status='linked', "
                    "archive_item_id=NULL, archive_value_snapshot=NULL, text_match='match' "
                    "WHERE id=:id"
                ),
                {"id": item.id},
            )

    # Invalid text_match is rejected.
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.execute(
                text("UPDATE verification_items SET text_match='same' WHERE id=:id"),
                {"id": item.id},
            )


def test_item_code_unique_and_task_cascade(env) -> None:
    session, ids = env
    task = _task(session, ids)
    _item(session, task, "rent")

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            _item(session, task, "rent")

    assert repo.count_items(session, task.id) == 1
    session.delete(task)
    session.flush()
    assert repo.count_items(session, task.id) == 0


def test_partial_unique_unfinished_material(env) -> None:
    session, ids = env
    first = _task(session, ids)

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            _task(session, ids)

    first.completed_at = _now()
    session.flush()
    second = _task(session, ids)
    assert repo.unfinished_task_for_material(session, ids["material"]) is second

    # Completed task remains historical; another unfinished task is still blocked.
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            _task(session, ids)


def test_repository_agent_updates_respect_pending_and_disposition(env) -> None:
    session, ids = env
    task = _task(session, ids)
    item = _item(session, task, found=True, excerpt="月租金4500元")
    now = _now()

    assert (
        repo.set_archive_link(
            session,
            item.id,
            archive_link_status="linked",
            archive_item_id=ids["archive_item"],
            archive_value_snapshot={"value_text": "4500"},
            text_match=None,
            now=now,
        )
        == 1
    )
    assert (
        repo.update_agent_result(
            session,
            item.id,
            found=True,
            excerpt="月租金4500元",
            locator={"page": 1},
            text_match="undetermined",
            now=now,
        )
        == 1
    )
    session.refresh(item)
    assert item.excerpt == "月租金4500元"
    assert item.text_match == "undetermined"
    assert item.archive_link_status == "linked"

    assert (
        repo.update_disposition(
            session,
            item.id,
            disposition="accepted",
            manual_excerpt=None,
            disposition_note="接受",
            disposed_by=ids["user"],
            disposed_at=now,
            text_match="undetermined",
            now=now,
        )
        == 1
    )
    session.refresh(item)
    assert item.disposition == "accepted"
    assert item.disposed_by == ids["user"]

    assert (
        repo.update_agent_result(
            session,
            item.id,
            found=False,
            excerpt=None,
            locator=None,
            text_match=None,
            now=now,
        )
        == 0
    )
    assert (
        repo.set_archive_link(
            session,
            item.id,
            archive_link_status="linked",
            archive_item_id=ids["archive_item"],
            archive_value_snapshot={"value_text": "4500"},
            text_match="match",
            now=now,
        )
        == 0
    )

    assert repo.complete_task(session, task.id, now) == 1
    session.refresh(task)
    assert task.completed_at is not None
    assert repo.complete_task(session, task.id, now) == 0


def test_item_missing_task_and_archive_fk_are_rejected(env) -> None:
    session, ids = env
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                VerificationItem(
                    task_id=uuid.uuid4(),
                    item_code="rent",
                    found=False,
                )
            )
            session.flush()

    task = _task(session, ids)
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                VerificationItem(
                    task_id=task.id,
                    item_code="rent",
                    found=False,
                    archive_link_status="linked",
                    archive_item_id=uuid.uuid4(),
                    archive_value_snapshot={"value_text": "4500"},
                    text_match="match",
                )
            )
            session.flush()


def test_concurrent_unfinished_material_conflict() -> None:
    """Two committed creators race; the partial unique index chooses one."""

    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    ids = {name: uuid.uuid4() for name in ("user", "plan", "property", "material")}
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users (id,email,password_hash,display_name,role,status) "
                    "VALUES (:id,:email,'test-only-not-a-real-hash','M08 Race','user','active')"
                ),
                {"id": ids["user"], "email": f"{_PREFIX}race-{ids['user']}@example.com"},
            )
            connection.execute(
                text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m08-race')"),
                {"id": ids["plan"], "uid": ids["user"]},
            )
            connection.execute(
                text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m08-race')"),
                {"id": ids["property"], "pid": ids["plan"]},
            )
            connection.execute(
                text(
                    "INSERT INTO materials "
                    "(id,plan_id,title,material_type,origin,content_text,parsed_text,"
                    "mime_type,byte_size,checksum_sha256,parse_status,uploaded_by) "
                    "VALUES (:id,:plan,'race.txt','text','upload','合同','合同',"
                    "'text/plain',6,:hash,'parsed',:uid)"
                ),
                {
                    "id": ids["material"],
                    "plan": ids["plan"],
                    "hash": uuid.uuid4().hex + uuid.uuid4().hex,
                    "uid": ids["user"],
                },
            )

        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def create() -> None:
            session = factory()
            try:
                barrier.wait(timeout=10)
                with session.begin():
                    session.add(
                        VerificationTask(
                            property_id=ids["property"],
                            contract_material_id=ids["material"],
                            created_by=ids["user"],
                        )
                    )
                    session.flush()
                outcomes.append("ok")
            except IntegrityError:
                session.rollback()
                outcomes.append("conflict")
            finally:
                session.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: create(), range(2)))

        assert sorted(outcomes) == ["conflict", "ok"]
        with engine.connect() as connection:
            count = connection.execute(
                text(
                    "SELECT count(*) FROM verification_tasks "
                    "WHERE contract_material_id=:mid AND completed_at IS NULL AND closed_at IS NULL"
                ),
                {"mid": ids["material"]},
            ).scalar_one()
        assert count == 1
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM verification_tasks WHERE contract_material_id=:mid"),
                {"mid": ids["material"]},
            )
            connection.execute(
                text("DELETE FROM materials WHERE id=:id"), {"id": ids["material"]}
            )
            connection.execute(
                text("DELETE FROM properties WHERE id=:id"), {"id": ids["property"]}
            )
            connection.execute(
                text("DELETE FROM rental_plans WHERE id=:id"), {"id": ids["plan"]}
            )
            connection.execute(text("DELETE FROM users WHERE id=:id"), {"id": ids["user"]})
        engine.dispose()


def test_ten_item_codes_are_closed_and_unique() -> None:
    assert len(VERIFICATION_ITEM_CODES) == 10
    assert len(set(VERIFICATION_ITEM_CODES)) == 10
    assert tuple(item.item_code for item in VERIFICATION_ITEMS) == VERIFICATION_ITEM_CODES
