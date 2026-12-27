"""M08 production contract source and callback boundary tests."""

import os
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.models import import_all_models
from app.db.session import create_db_engine
from app.modules.agent.contract import FORMAL_CONTRACT_DEFINITIONS
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import ClaimedJob, register_handler
from app.modules.agent.schemas import ContractItem, ContractItems
from app.modules.identity.schemas import CurrentUser
from app.modules.verification import repo, service
from app.modules.verification.agent_callback import persist_contract_items
from app.modules.verification.agent_source import M08ContractSource
from _ai_auth_support import TEST_GENERATION, authorize_job
from app.worker_main import register_extract_contract_items_handler, run_contract_iteration
from app.shared.errors import AppError
from tests.test_verification_create_service import _create, _seed

import_all_models()


@pytest.fixture
def env() -> Iterator[tuple[sessionmaker[Session], CurrentUser, dict[str, uuid.UUID]]]:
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
            email=f"m08-agent-{ids['user']}@example.com",
            display_name="M08 Agent",
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        _create(session, user, ids, f"m08-agent-{uuid.uuid4()}")
        session.commit()
        yield factory, user, ids
    finally:
        cleanup = factory()
        try:
            cleanup.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
            cleanup.execute(
                text("DELETE FROM verification_tasks WHERE property_id IN (:p1, :p2)"),
                {"p1": ids["property"], "p2": ids["other_property"]},
            )
            cleanup.execute(
                text(
                    "DELETE FROM material_links WHERE material_id IN "
                    "(:m1, :m2, :m3)"
                ),
                {
                    "m1": ids["material"],
                    "m2": ids["unlinked_material"],
                    "m3": ids["other_material"],
                },
            )
            cleanup.execute(
                text("DELETE FROM extracted_claims WHERE property_id IN (:p1, :p2)"),
                {"p1": ids["property"], "p2": ids["other_property"]},
            )
            cleanup.execute(
                text(
                    "DELETE FROM information_history WHERE item_id IN "
                    "(SELECT id FROM information_items WHERE property_id IN (:p1, :p2))"
                ),
                {"p1": ids["property"], "p2": ids["other_property"]},
            )
            cleanup.execute(
                text(
                    "DELETE FROM source_assertions WHERE item_id IN "
                    "(SELECT id FROM information_items WHERE property_id IN (:p1, :p2))"
                ),
                {"p1": ids["property"], "p2": ids["other_property"]},
            )
            cleanup.execute(
                text("DELETE FROM information_items WHERE property_id IN (:p1, :p2)"),
                {"p1": ids["property"], "p2": ids["other_property"]},
            )
            cleanup.execute(text("DELETE FROM agent_jobs WHERE user_id=:uid"), {"uid": ids["user"]})
            cleanup.execute(
                text("DELETE FROM communication_versions WHERE record_id=:cid"),
                {"cid": ids["communication"]},
            )
            cleanup.execute(
                text("DELETE FROM communication_records WHERE id=:cid"),
                {"cid": ids["communication"]},
            )
            cleanup.execute(
                text("DELETE FROM properties WHERE id IN (:p1, :p2)"),
                {"p1": ids["property"], "p2": ids["other_property"]},
            )
            cleanup.execute(
                text("DELETE FROM materials WHERE plan_id IN (:plan, :other)"),
                {"plan": ids["plan"], "other": ids["other_plan"]},
            )
            cleanup.execute(
                text("DELETE FROM rental_plans WHERE id IN (:plan, :other)"),
                {"plan": ids["plan"], "other": ids["other_plan"]},
            )
            cleanup.execute(text("DELETE FROM users WHERE id=:uid"), {"uid": ids["user"]})
            cleanup.commit()
        except Exception:
            cleanup.rollback()
            raise
        finally:
            cleanup.close()
            session.rollback()
            session.close()
            engine.dispose()


def _first_task(session: Session, ids: dict[str, uuid.UUID]):
    return session.scalar(
        text(
            "SELECT id FROM verification_tasks WHERE property_id=:pid "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"pid": ids["property"]},
    )


def _claimed_job(session: Session, task_id: uuid.UUID, user_id: uuid.UUID) -> ClaimedJob:
    row = session.execute(
        text(
            "SELECT id, enqueue_key FROM agent_jobs "
            "WHERE task_type='extract_contract_items' AND target_id=:tid"
        ),
        {"tid": task_id},
    ).mappings().one()
    now = datetime.now(timezone.utc)
    return ClaimedJob(
        id=row["id"],
        user_id=user_id,
        task_type="extract_contract_items",
        target_type="verification_task",
        target_id=task_id,
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="worker-test",
        lease_expires_at=now,
        started_at=now,
        enqueue_key=row["enqueue_key"],
    )


def test_unparsed_material_is_not_an_empty_agent_match_and_stays_manual(env) -> None:
    factory, user, ids = env
    with factory() as session:
        task_id = _first_task(session, ids)
        session.execute(
            text(
                "UPDATE materials SET parse_status='parse_failed', parsed_text=NULL, "
                "content_text='合同原文（解析失败）' WHERE id=:mid"
            ),
            {"mid": ids["material"]},
        )
        session.commit()

        source = M08ContractSource(factory)
        assert source.load(user.id, task_id) is None

        items = repo.items_for_task(session, task_id)
        assert all(item.found is False and item.disposition == "pending" for item in items)
        task = repo.task_by_id(session, task_id)
        assert task is not None and task.completed_at is None and task.closed_at is None

        # The manual fallback remains available: an item can be filled and
        # disposed without pretending the Agent returned an empty match.
        service.dispose_item(
            session,
            user,
            items[0].id,
            "manual",
            "用户手填条款",
            None,
        )
        session.commit()
        view = service.get_item(session, user, items[0].id)
        assert view.disposition == "modified"
        assert view.manual_excerpt == "用户手填条款"


def test_source_reads_m08_snapshot_and_m04_text(env) -> None:
    factory, user, ids = env
    with factory() as session:
        task_id = _first_task(session, ids)
        source = M08ContractSource(factory)
        context = source.load(user.id, task_id)
        assert context is not None
        assert "合同原文" in context.contract_text
        assert tuple(item.item_code for item in context.definitions) == tuple(
            item.item_code for item in FORMAL_CONTRACT_DEFINITIONS
        )

        # A foreign user cannot obtain the task context.
        assert source.load(uuid.uuid4(), task_id) is None

        session.execute(
            text("UPDATE verification_tasks SET completed_at=now() WHERE id=:id"),
            {"id": task_id},
        )
        session.commit()
        assert source.load(user.id, task_id) is None


def test_source_rejects_closed_task_and_missing_material(env) -> None:
    factory, user, ids = env
    with factory() as session:
        task_id = _first_task(session, ids)
        session.execute(
            text("UPDATE verification_tasks SET closed_at=now(), closed_reason='user_recheck' WHERE id=:id"),
            {"id": task_id},
        )
        session.commit()
        source = M08ContractSource(factory)
        assert source.load(user.id, task_id) is None

        session.execute(
            text("UPDATE verification_tasks SET closed_at=NULL, closed_reason=NULL WHERE id=:id"),
            {"id": task_id},
        )
        session.execute(
            text("UPDATE materials SET deleted_at=now(), content_text=NULL, parsed_text=NULL WHERE id=:id"),
            {"id": ids["material"]},
        )
        session.commit()
        assert source.load(user.id, task_id) is None


def test_callback_persists_only_pending_items_and_never_dispositions(env) -> None:
    factory, user, ids = env
    with factory() as session:
        task_id = _first_task(session, ids)
        job = _claimed_job(session, task_id, user.id)
        items = [
            ContractItem(
                item_code=definition.item_code,
                found=definition.item_code == "rent",
                excerpt="合同原文" if definition.item_code == "rent" else None,
                locator=None,
            )
            for definition in FORMAL_CONTRACT_DEFINITIONS
        ]
        persist_contract_items(session, job, ContractItems(items=items))
        session.commit()
        rows = repo.items_for_task(session, task_id)
        rent = next(row for row in rows if row.item_code == "rent")
        assert rent.found is True
        assert rent.excerpt == "合同原文"
        assert rent.disposition == "pending"
        assert all(row.disposition == "pending" for row in rows)

        # A repeated callback is safe and does not create dispositions.
        persist_contract_items(session, job, ContractItems(items=items))
        session.commit()
        assert all(row.disposition == "pending" for row in repo.items_for_task(session, task_id))


def test_callback_rejects_wrong_target_and_does_not_write_closed_task(env) -> None:
    factory, user, ids = env
    with factory() as session:
        task_id = _first_task(session, ids)
        job = _claimed_job(session, task_id, user.id)
        wrong = ClaimedJob(
            id=job.id,
            user_id=job.user_id,
            task_type=job.task_type,
            target_type=job.target_type,
            target_id=uuid.uuid4(),
            status=job.status,
            attempt=job.attempt,
            max_attempts=job.max_attempts,
            worker_id=job.worker_id,
            lease_expires_at=job.lease_expires_at,
            started_at=job.started_at,
            enqueue_key=job.enqueue_key,
        )
        items = [
            ContractItem(item_code=definition.item_code, found=False)
            for definition in FORMAL_CONTRACT_DEFINITIONS
        ]
        with pytest.raises((RuntimeError, AppError)):
            persist_contract_items(session, wrong, ContractItems(items=items))
        session.rollback()

        # Closing the task makes a late valid callback a no-op.
        repo.close_task(session, task_id, "user_recheck", datetime.now(timezone.utc))
        session.commit()
        persist_contract_items(session, job, ContractItems(items=items))
        session.commit()
        assert all(row.found is False for row in repo.items_for_task(session, task_id))

def test_production_worker_contract_path_persists_result(env) -> None:
    factory, user, ids = env
    with factory() as session:
        task_id = _first_task(session, ids)
    register_handler("extract_contract_items", lambda *_args: None)
    settings = Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake",
        llm_max_calls_per_job=3,
    )
    model = FakeMaterialModel([
        {
            "items": [
                {
                    "item_code": definition.item_code,
                    "found": definition.item_code == "rent",
                    "excerpt": "合同原文" if definition.item_code == "rent" else None,
                }
                for definition in FORMAL_CONTRACT_DEFINITIONS
            ]
        }
    ])
    register_extract_contract_items_handler(
        M08ContractSource(factory),
        AgentGateway(settings, model),
    )
    with factory() as session:
        job_id = session.scalar(
            text(
                "SELECT id FROM agent_jobs WHERE task_type='extract_contract_items' "
                "AND target_id=:tid"
            ),
            {"tid": task_id},
        )
        assert job_id is not None
        authorize_job(session, job_id, ids["user"])
        session.commit()
    status = run_contract_iteration(
        factory,
        "worker-contract-m08",
        datetime.now(timezone.utc),
        callback=persist_contract_items,
        authorized_user_id=ids["user"],
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None and status.outcome == "succeeded"
    with factory() as session:
        rows = repo.items_for_task(session, task_id)
        assert next(row for row in rows if row.item_code == "rent").found is True
        job = session.execute(
            text(
                "SELECT status FROM agent_jobs WHERE task_type='extract_contract_items' "
                "AND target_id=:tid"
            ),
            {"tid": task_id},
        ).scalar_one()
        assert job == "succeeded"
