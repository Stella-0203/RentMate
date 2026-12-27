"""Production run_worker_round orchestration for contract jobs."""

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.settings import Settings
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import enqueue, register_handler
from app.modules.verification.agent_callback import persist_contract_items
from app.modules.verification.agent_source import M08ContractSource
from _ai_auth_support import active_scope, authorize_job
from app.worker_main import register_extract_contract_items_handler, run_worker_round
from tests import _m08_support as support


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m08_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _headers() -> dict[str, str]:
    return dict(support.csrf_headers())


def _seed_task(client: TestClient, user) -> tuple[str, str, str, str]:
    plan = client.post(
        "/api/v1/plans",
        json={"name": f"m08-api-plan-{uuid.uuid4().hex[:8]}"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert plan.status_code == 201, plan.text
    prop = client.post(
        f"/api/v1/plans/{plan.json()['id']}/properties",
        json={"name": f"m08-worker-{uuid.uuid4().hex[:8]}"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert prop.status_code == 201, prop.text
    property_id = prop.json()["id"]
    material = client.post(
        f"/api/v1/properties/{property_id}/materials",
        json={"content_text": "合同：月租金 4500 元"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert material.status_code == 202, material.text
    material_id = material.json()["material"]["id"]
    created = client.post(
        f"/api/v1/properties/{property_id}/verifications",
        json={"material_id": material_id},
        headers=dict(_headers(), **{"Idempotency-Key": f"m08-worker-{uuid.uuid4()}"}),
        cookies=support.csrf_cookies(),
    )
    assert created.status_code == 202, created.text
    body = created.json()
    with client.app.state.session_factory() as db:
        authorize_job(db, uuid.UUID(body["job_id"]), user.id)
        db.commit()
    return property_id, material_id, body["verification_id"], body["job_id"]


def _settings(client: TestClient) -> Settings:
    return Settings(
        _env_file=None,
        database_url=client.app.state.settings.database_url,
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake",
    )


def _gateway(client: TestClient, model) -> AgentGateway:
    return AgentGateway(_settings(client), model)


def _contract_output() -> dict:
    from app.modules.agent.contract import FORMAL_CONTRACT_DEFINITIONS

    return {
        "items": [
            {
                "item_code": definition.item_code,
                "found": definition.item_code == "rent",
                "excerpt": "合同：月租金 4500 元"
                if definition.item_code == "rent"
                else None,
            }
            for definition in FORMAL_CONTRACT_DEFINITIONS
        ]
    }


def _register_contract(client: TestClient, model) -> None:
    register_extract_contract_items_handler(
        M08ContractSource(client.app.state.session_factory),
        _gateway(client, model),
    )


def _run_round(client: TestClient, *, contract_callback):
    owner_id, generation = active_scope(
        client.app.state.session_factory, ("extract_contract_items",)
    )
    return run_worker_round(
        client.app.state.session_factory,
        "worker-m08",
        datetime.now(timezone.utc),
        contract_callback=contract_callback,
        authorized_user_id=owner_id,
        authorization_generation=generation,
    )


def _job(client: TestClient, job_id: str) -> dict:
    with client.app.state.session_factory() as db:
        return dict(
            db.execute(
                text("SELECT status, attempt, error_code FROM agent_jobs WHERE id=:id"),
                {"id": job_id},
            ).mappings().one()
        )


def test_round_claims_contract_job_and_persists_with_callback(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _property_id, _material_id, task_id, job_id = _seed_task(client, user)
        _register_contract(client, FakeMaterialModel([_contract_output()]))

        assert _run_round(client, contract_callback=persist_contract_items) is None
        assert _job(client, job_id)["status"] == "succeeded"
        with client.app.state.session_factory() as db:
            rent = db.execute(
                text(
                    "SELECT found, excerpt FROM verification_items "
                    "WHERE task_id=:tid AND item_code='rent'"
                ),
                {"tid": task_id},
            ).mappings().one()
        assert rent["found"] is True
        assert rent["excerpt"] == "合同：月租金 4500 元"


def test_round_without_contract_callback_does_not_claim(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _property_id, _material_id, _task_id, job_id = _seed_task(client, user)
        _register_contract(client, FakeMaterialModel([_contract_output()]))

        assert _run_round(client, contract_callback=None) is None
        assert _job(client, job_id)["status"] == "queued"
        assert _job(client, job_id)["attempt"] == 0


def test_round_failure_retries_contract_job_without_writing_items(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _property_id, _material_id, task_id, job_id = _seed_task(client, user)
        from app.modules.agent.llm import FAILURE_SERVER, ModelCallError

        _register_contract(
            client,
            FakeMaterialModel([ModelCallError(FAILURE_SERVER)]),
        )

        assert _run_round(client, contract_callback=persist_contract_items) is None
        row = _job(client, job_id)
        assert row["status"] == "queued"
        assert row["attempt"] == 1
        assert row["error_code"] == FAILURE_SERVER
        with client.app.state.session_factory() as db:
            assert db.execute(
                text(
                    "SELECT count(*) FROM verification_items "
                    "WHERE task_id=:tid AND found=true"
                ),
                {"tid": task_id},
            ).scalar_one() == 0


def test_round_does_not_cross_cleanup_and_contract_handlers(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _property_id, material_id, _task_id, contract_job = _seed_task(client, user)
        with client.app.state.session_factory() as db:
            enqueue(
                db,
                task_type="cleanup_material_file",
                target_type="material",
                target_id=uuid.UUID(material_id),
                user_id=user.id,
                enqueue_key=f"m08-cleanup-{uuid.uuid4()}",
                payload={},
            )
            db.commit()
        seen = {"cleanup": 0, "contract": 0}
        register_handler("cleanup_material_file", lambda _payload: seen.__setitem__("cleanup", seen["cleanup"] + 1))
        _register_contract(
            client,
            FakeMaterialModel([_contract_output()]),
        )

        assert _run_round(client, contract_callback=persist_contract_items) is None
        assert seen == {"cleanup": 1, "contract": 0}
        assert _job(client, contract_job)["status"] == "succeeded"
        with client.app.state.session_factory() as db:
            cleanup_status = db.execute(
                text(
                    "SELECT status FROM agent_jobs WHERE task_type='cleanup_material_file' "
                    "AND target_id=:mid"
                ),
                {"mid": material_id},
            ).scalar_one()
        assert cleanup_status == "succeeded"
