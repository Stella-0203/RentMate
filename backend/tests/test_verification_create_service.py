"""M08 create-task service: ownership, snapshots, claims, job and rollback."""

import hashlib
import os
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import import_all_models
from app.db.session import create_db_engine
from app.modules.agent.models import AgentJob
from app.modules.archive import items_service as archive_items
from app.modules.archive.models import MaterialLink
from app.modules.extraction.models import ExtractedClaim
from app.modules.identity.schemas import CurrentUser
from app.modules.verification import repo, service
from app.modules.verification.constants import VERIFICATION_ITEM_CODES
from app.shared.errors import AppError

import_all_models()

_PREFIX = "m08-create-"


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
            email=f"{_PREFIX}{ids['user']}@example.com",
            display_name="M08 Creator",
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        yield session, user, ids
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def _seed(session: Session, ids: dict[str, uuid.UUID]) -> None:
    session.execute(
        text(
            "INSERT INTO users (id,email,password_hash,display_name,role,status) "
            "VALUES (:id,:email,'test-only-not-a-real-hash','M08 Creator','user','active')"
        ),
        {"id": ids["user"], "email": f"{_PREFIX}{ids['user']}@example.com"},
    )
    session.execute(
        text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m08-create')"),
        {"id": ids["plan"], "uid": ids["user"]},
    )
    session.execute(
        text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m08-create')"),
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
            "INSERT INTO material_links (id,material_id,target_type,target_id,linked_by) "
            "VALUES (:id,:mid,'property',:pid,:uid)"
        ),
        {"id": uuid.uuid4(), "mid": ids["material"], "pid": ids["property"], "uid": ids["user"]},
    )
    session.execute(
        text(
            "INSERT INTO materials "
            "(id,plan_id,title,material_type,origin,content_text,parsed_text,"
            "mime_type,byte_size,checksum_sha256,parse_status,uploaded_by) "
            "VALUES (:id,:plan,'unlinked.txt','text','upload','未关联','未关联',"
            "'text/plain',6,:hash,'parsed',:uid)"
        ),
        {
            "id": ids["unlinked_material"],
            "plan": ids["plan"],
            "hash": uuid.uuid4().hex + uuid.uuid4().hex,
            "uid": ids["user"],
        },
    )
    session.execute(
        text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m08-other')"),
        {"id": ids["other_plan"], "uid": ids["user"]},
    )
    session.execute(
        text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m08-other')"),
        {"id": ids["other_property"], "pid": ids["other_plan"]},
    )
    session.execute(
        text(
            "INSERT INTO materials "
            "(id,plan_id,title,material_type,origin,content_text,parsed_text,"
            "mime_type,byte_size,checksum_sha256,parse_status,uploaded_by) "
            "VALUES (:id,:plan,'other.txt','text','upload','其他计划','其他计划',"
            "'text/plain',6,:hash,'parsed',:uid)"
        ),
        {
            "id": ids["other_material"],
            "plan": ids["other_plan"],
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
    session.execute(
        text(
            "INSERT INTO communication_records "
            "(id,property_id,occurred_at,current_version_no) "
            "VALUES (:id,:pid,now(),1)"
        ),
        {"id": ids["communication"], "pid": ids["property"]},
    )
    session.execute(
        text(
            "INSERT INTO communication_versions "
            "(id,record_id,version_no,content,change_type,created_by) "
            "VALUES (:id,:rid,1,'沟通原文','create',:uid)"
        ),
        {"id": ids["version"], "rid": ids["communication"], "uid": ids["user"]},
    )
    session.execute(
        text(
            "INSERT INTO agent_jobs "
            "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,"
            "enqueue_key,finished_at) "
            "VALUES (:id,:uid,:plan,'extract_commitments','communication_version',"
            ":target,'succeeded','{}'::jsonb,:key,now())"
        ),
        {
            "id": ids["job"],
            "uid": ids["user"],
            "plan": ids["plan"],
            "target": ids["version"],
            "key": f"{_PREFIX}claims",
        },
    )
    _claim(session, ids, target_code="rent", content="租金承诺")
    _claim(session, ids, target_code="rent_monthly", content="月租承诺")


def _claim(
    session: Session,
    ids: dict[str, uuid.UUID],
    *,
    target_code: str,
    content: str,
) -> None:
    now = datetime.now(timezone.utc)
    session.add(
        ExtractedClaim(
            property_id=ids["property"],
            source_type="communication",
            communication_version_id=ids["version"],
            viewing_observation_id=None,
            claim_type="commitment",
            content=content,
            excerpt=f"{content}原文",
            target_item_code=target_code,
            target_item_name=None,
            condition_label=None,
            disposition="kept",
            resulting_item_id=None,
            resulting_assertion_id=None,
            resulting_issue_id=None,
            disposed_by=ids["user"],
            disposed_at=now,
            agent_job_id=ids["job"],
            content_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            created_at=now,
            updated_at=now,
        )
    )
    session.flush()


def _create(session, user, ids, key: str = "m08-create-key-0001"):
    return service.create_task(session, user, ids["property"], ids["material"], key)


def _task_count(session: Session, ids: dict[str, uuid.UUID]) -> int:
    return int(
        session.scalar(
            text("SELECT count(*) FROM verification_tasks WHERE property_id=:pid"),
            {"pid": ids["property"]},
        )
        or 0
    )


def _job_by_key(session: Session, key: str) -> AgentJob | None:
    return session.scalar(select(AgentJob).where(AgentJob.enqueue_key == key))


def test_insert_conflict_is_converted_to_state_illegal(env, monkeypatch) -> None:
    """Simulate a race where the advisory pre-check sees no unfinished task."""

    session, user, ids = env
    _create(session, user, ids, "m08-create-race-first-0001")
    original = service.repo.unfinished_task_for_material
    calls = {"count": 0}

    def flaky(db, material_id, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return original(db, material_id, **kwargs)

    monkeypatch.setattr(service.repo, "unfinished_task_for_material", flaky)
    with pytest.raises(AppError) as raised:
        with session.begin_nested():
            _create(session, user, ids, "m08-create-race-second-0001")
    assert raised.value.code == "STATE_ILLEGAL"
    assert _job_by_key(session, "m08-create-race-second-0001") is None
    assert _task_count(session, ids) == 1


def test_create_task_snapshots_claims_job_and_link(env) -> None:
    session, user, ids = env
    result = _create(session, user, ids)

    assert result.replayed is False
    assert result.task.id == result.task_id
    assert result.task.property_id == ids["property"]
    assert result.task.contract_material_id == ids["material"]
    assert result.task.completed_at is None
    assert result.task.unlinked_claim_snapshot_version == 1
    assert [row["target_item_code"] for row in result.task.unlinked_claim_snapshot] == [
        "rent_monthly"
    ]

    items = repo.items_for_task(session, result.task.id)
    assert [item.item_code for item in items] == list(VERIFICATION_ITEM_CODES)
    assert all(item.found is False for item in items)
    assert all(item.text_match is None for item in items)
    assert all(item.disposition == "pending" for item in items)

    rent = next(item for item in items if item.item_code == "rent")
    assert rent.archive_link_status == "linked"
    assert rent.archive_item_id == ids["archive_item"]
    assert rent.archive_value_snapshot is not None
    assert rent.archive_value_snapshot["item_id"] == str(ids["archive_item"])
    assert rent.archive_value_snapshot["confirm_status"] == "pending"
    assert rent.claim_snapshot[0]["target_item_code"] == "rent"
    assert rent.claim_snapshot[0]["label"] == "沟通记录中的单方陈述"

    other = next(item for item in items if item.item_code == "deposit")
    assert other.archive_link_status == "unlinked"
    assert other.archive_item_id is None
    assert other.archive_value_snapshot is None
    assert other.claim_snapshot == []

    job = session.get(AgentJob, result.job_id)
    assert job is not None
    assert job.status == "queued"
    assert job.task_type == "extract_contract_items"
    assert job.target_type == "verification_task"
    assert job.target_id == result.task.id
    assert job.enqueue_key == "m08-create-key-0001"

    link = session.scalar(
        select(MaterialLink).where(
            MaterialLink.material_id == ids["material"],
            MaterialLink.target_type == "verification_task",
            MaterialLink.target_id == result.task.id,
            MaterialLink.unlinked_at.is_(None),
        )
    )
    assert link is not None


def test_snapshot_items_is_single_statement_and_has_no_page_limit(env) -> None:
    """W3-C D-W3C-02: >500 items are read by one statement, not paged offsets."""
    session, user, ids = env
    session.execute(
        text(
            "INSERT INTO information_items "
            "(property_id, name, category, nature, confirm_status) "
            "VALUES (:pid, :name, 'fact', 'assertion', 'pending')"
        ),
        [{"pid": ids["property"], "name": f"m08-bulk-{index}"} for index in range(501)],
    )

    statements: list[str] = []

    def record(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        rows = archive_items.property_snapshot_items(session, ids["property"])
    finally:
        event.remove(bind, "before_cursor_execute", record)

    assert len(rows) == 502
    selects = [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
    ]
    assert len(selects) == 1


def test_idempotency_replay_returns_same_task_and_job(env) -> None:
    session, user, ids = env
    first = _create(session, user, ids, "m08-create-replay-0001")
    second = _create(session, user, ids, "m08-create-replay-0001")

    assert second.replayed is True
    assert second.task.id == first.task.id
    assert second.job_id == first.job_id
    assert _task_count(session, ids) == 1
    jobs = list(
        session.scalars(
            select(AgentJob).where(AgentJob.enqueue_key == "m08-create-replay-0001")
        )
    )
    assert len(jobs) == 1


def test_same_material_second_create_is_state_illegal(env) -> None:
    session, user, ids = env
    first = _create(session, user, ids, "m08-create-first-0001")

    with pytest.raises(AppError) as raised:
        with session.begin_nested():
            _create(session, user, ids, "m08-create-second-0001")
    assert raised.value.code == "STATE_ILLEGAL"

    assert _task_count(session, ids) == 1
    assert _job_by_key(session, "m08-create-second-0001") is None
    assert session.get(type(first.task), first.task.id) is not None


def test_material_must_belong_to_property_and_plan(env) -> None:
    session, user, ids = env

    with pytest.raises(AppError) as not_linked:
        with session.begin_nested():
            service.create_task(
                session,
                user,
                ids["property"],
                ids["unlinked_material"],
                "m08-create-notlinked-0001",
            )
    assert not_linked.value.code == "VALIDATION_FAILED"

    with pytest.raises(AppError) as cross_plan:
        with session.begin_nested():
            service.create_task(
                session,
                user,
                ids["property"],
                ids["other_material"],
                "m08-create-crossplan-0001",
            )
    assert cross_plan.value.code == "VALIDATION_FAILED"


def test_create_rejects_other_user_property(env) -> None:
    session, _user, ids = env
    stranger = CurrentUser(
        id=uuid.uuid4(),
        email="stranger@example.com",
        display_name="Stranger",
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AppError) as raised:
        with session.begin_nested():
            service.create_task(
                session,
                stranger,
                ids["property"],
                ids["material"],
                "m08-create-stranger-0001",
            )
    assert raised.value.code == "OVERREACH"


def test_ambiguous_archive_code_is_not_auto_linked(env) -> None:
    session, user, ids = env
    session.execute(
        text(
            "INSERT INTO information_items "
            "(id,property_id,item_code,name,category,nature,value_text,confirm_status,version) "
            "VALUES (:id,:pid,'rent','第二租金','cost','fact','4600','pending',1)"
        ),
        {"id": uuid.uuid4(), "pid": ids["property"]},
    )
    session.flush()

    result = _create(session, user, ids, "m08-create-ambiguous-0001")
    rent = next(
        item
        for item in repo.items_for_task(session, result.task.id)
        if item.item_code == "rent"
    )
    assert rent.archive_link_status == "unlinked"
    assert rent.archive_item_id is None
    assert rent.archive_value_snapshot is None
    assert rent.claim_snapshot[0]["target_item_code"] == "rent"


def test_count_mismatch_rolls_back_task_items_link_and_job(env, monkeypatch) -> None:
    session, user, ids = env
    original = service.repo.insert_items

    def insert_nine(db, items):
        return original(db, items[:-1])

    monkeypatch.setattr(service.repo, "insert_items", insert_nine)
    with pytest.raises(AppError) as raised:
        with session.begin_nested():
            _create(session, user, ids, "m08-create-count-0001")
    assert raised.value.code == "INTERNAL_ERROR"

    assert _task_count(session, ids) == 0
    assert _job_by_key(session, "m08-create-count-0001") is None
    assert session.scalar(
        text("SELECT count(*) FROM verification_items WHERE task_id IS NOT NULL")
    ) == 0


def test_link_failure_rolls_back_task_items_and_job(env, monkeypatch) -> None:
    session, user, ids = env

    def fail_link(*_args, **_kwargs):
        raise RuntimeError("link failed")

    monkeypatch.setattr(service.archive_service, "link_verification_material", fail_link)
    with pytest.raises(RuntimeError):
        with session.begin_nested():
            _create(session, user, ids, "m08-create-linkfail-0001")

    assert _task_count(session, ids) == 0
    assert _job_by_key(session, "m08-create-linkfail-0001") is None
    assert session.scalar(
        text("SELECT count(*) FROM verification_items WHERE task_id IS NOT NULL")
    ) == 0
