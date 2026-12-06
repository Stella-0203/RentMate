"""MAT-08: GET /materials/{mid}/claims lists the candidate items one material produced.

API-level checks against the local test database. Candidates are written through
the M04 function the extraction callback uses, so the rows match production. The
hand-written contract is compared with the OpenAPI the application generates.
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.maintenance import allow_history_maintenance
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.modules.agent.jobs import enqueue
from app.modules.agent.schemas import MaterialCandidate
from app.modules.archive.item_schemas import ItemCreate, ItemDTO
from app.modules.archive.items_service import (
    confirm_item,
    create_manual_item,
    exclude_item,
    persist_material_candidates,
)
from app.modules.archive.models import Material, MaterialLink
from app.modules.archive.service import delete_material
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property

_PASSWORD = "demo12345"
_CLAIMS = "/api/v1/materials/{mid}/claims"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_TEXT = "月租金4500元，押一付三"
_USERS = "(SELECT id FROM users WHERE email LIKE 'm04c-%@example.com')"
_PLANS = f"(SELECT id FROM rental_plans WHERE user_id IN {_USERS})"
_ITEMS = f"(SELECT id FROM information_items WHERE property_id IN (SELECT id FROM properties WHERE plan_id IN {_PLANS}))"


class _World(NamedTuple):
    user_id: uuid.UUID
    plan_id: uuid.UUID
    property_id: uuid.UUID
    material_id: uuid.UUID
    job_id: uuid.UUID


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


def test_owner_lists_every_candidate_with_its_confirm_status(
    db: sessionmaker[Session], tmp_path: Path
) -> None:
    with _api(tmp_path) as client:
        world = _world(db, _register(client))
        _persist(
            db,
            world,
            _candidate("rent_monthly", "月租金", number=4500, unit="元/月"),
            _candidate("deposit_amount", "押金", number=4500, unit="元"),
        )

        body = _claims(client, world.material_id)

        assert set(body) == {"items"}
        # Same order as ITEM-01: one category, then item code.
        assert [item["name"] for item in body["items"]] == ["押金", "月租金"]
        assert [item["confirm_status"] for item in body["items"]] == ["pending", "pending"]
        # Each row is the ItemDTO ITEM-01 returns: not a claim and not a reduced view.
        assert set(body["items"][0]) == set(ItemDTO.model_fields)
        assert "disposition" not in body["items"][0]
        listing = client.get(f"/api/v1/properties/{world.property_id}/items").json()
        by_id = {item["id"]: item for item in listing["items"]}
        assert [item["id"] for item in listing["items"]] == [item["id"] for item in body["items"]]
        assert body["items"] == [by_id[item["id"]] for item in body["items"]]


def test_confirmed_and_excluded_candidates_are_still_listed(
    db: sessionmaker[Session], tmp_path: Path
) -> None:
    with _api(tmp_path) as client:
        world = _world(db, _register(client))
        _persist(
            db,
            world,
            _candidate("rent_monthly", "月租金", number=4500, unit="元/月"),
            _candidate("deposit_amount", "押金", number=9000, unit="元"),
        )
        ids = {item["name"]: uuid.UUID(item["id"]) for item in _claims(client, world.material_id)["items"]}

        with _tx(db) as session:
            user = _current(world.user_id)
            confirm_item(session, user, ids["月租金"], 1, None)
            exclude_item(session, user, ids["押金"], 1)

        statuses = {item["name"]: item["confirm_status"] for item in _claims(client, world.material_id)["items"]}
        assert statuses == {"月租金": "confirmed", "押金": "excluded"}
        # Confirming and excluding keep the material link, so both stay listed.
        with _tx(db) as session:
            linked = session.execute(
                text(
                    "SELECT count(*) FROM source_assertions "
                    "WHERE material_id = :material_id AND source_status = 'available'"
                ),
                {"material_id": world.material_id},
            ).scalar_one()
        assert linked == 2


def test_only_this_material_is_listed_and_no_candidates_is_an_empty_list(
    db: sessionmaker[Session], tmp_path: Path
) -> None:
    with _api(tmp_path) as client:
        user_id = _register(client)
        first = _world(db, user_id)
        assert _claims(client, first.material_id) == {"items": []}

        # A manual item carries no material, so it is never listed under one.
        with _tx(db) as session:
            create_manual_item(
                session,
                _current(user_id),
                first.property_id,
                ItemCreate(name="备注", category="other", nature="fact", value_type="text", value_text="手填"),
            )
        assert _claims(client, first.material_id) == {"items": []}

        second = _material(db, user_id, plan_id=first.plan_id, property_id=first.property_id)
        _persist(db, first, _candidate("rent_monthly", "月租金", number=4500, unit="元/月"))
        _persist(db, second, _candidate("payment_terms", "付款方式", number=1, unit="月"))

        first_names = [item["name"] for item in _claims(client, first.material_id)["items"]]
        second_names = [item["name"] for item in _claims(client, second.material_id)["items"]]
        assert first_names == ["月租金"]
        assert second_names == ["付款方式"]


def test_missing_foreign_unauthenticated_and_deleted_materials(
    db: sessionmaker[Session], tmp_path: Path
) -> None:
    with _api(tmp_path) as client:
        denied = client.get(_CLAIMS.format(mid=uuid.uuid4()))
        assert denied.status_code == 401
        assert denied.json()["code"] == "AUTH_REQUIRED"

        stranger = _world(db, _register(client))
        _persist(db, stranger, _candidate("rent_monthly", "月租金", number=4500, unit="元/月"))
        owner = _world(db, _register(client))
        _persist(db, owner, _candidate("rent_monthly", "月租金", number=5000, unit="元/月"))

        # Another user's material answers exactly like an unknown id.
        foreign = client.get(_CLAIMS.format(mid=stranger.material_id))
        missing = client.get(_CLAIMS.format(mid=uuid.uuid4()))
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["code"] == missing.json()["code"] == "OVERREACH"
        assert _claims(client, owner.material_id)["items"][0]["value_number"] == 5000.0

        # A deleted material keeps the read semantics of the material detail: the owner
        # can still call it, and nothing is left to list because deletion retired its sources.
        with _tx(db) as session:
            delete_material(session, _current(owner.user_id), owner.material_id)
        detail = client.get(f"/api/v1/materials/{owner.material_id}")
        assert detail.status_code == 200
        assert detail.json()["is_deleted"] is True
        assert _claims(client, owner.material_id) == {"items": []}


def test_contract_matches_the_generated_openapi(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        generated = client.get("/openapi.json").json()
    written = yaml.safe_load((_REPO_ROOT / "API_OPENAPI_V1.yaml").read_text("utf-8"))

    operation = written["paths"]["/materials/{mid}/claims"]["get"]
    assert "本轮" not in operation["summary"] and "历史" not in operation["summary"]
    assert operation["responses"]["401"]["$ref"] == "#/components/responses/Unauthorized"
    assert operation["responses"]["404"]["$ref"] == "#/components/responses/NotFound"
    # No round or status filter is part of the contract, hand-written or generated.
    assert not [p for p in operation.get("parameters", []) if p.get("in") == "query"]
    live_operation = generated["paths"][_CLAIMS]["get"]
    assert not [p for p in live_operation.get("parameters", []) if p.get("in") == "query"]

    body = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert body["$ref"] == "#/components/schemas/MaterialClaims"
    written_list = written["components"]["schemas"]["MaterialClaims"]
    generated_list = generated["components"]["schemas"]["MaterialClaims"]
    assert written_list["required"] == generated_list["required"] == ["items"]
    assert written_list["properties"]["items"]["type"] == generated_list["properties"]["items"]["type"] == "array"
    # The rows are the Item schema ITEM-01 returns, which mirrors ItemDTO.
    assert written_list["properties"]["items"]["items"]["$ref"] == "#/components/schemas/Item"
    item_page = written["paths"]["/properties/{pid}/items"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert item_page["allOf"][1]["properties"]["items"]["items"]["$ref"] == "#/components/schemas/Item"
    assert set(written["components"]["schemas"]["Item"]["properties"]) == set(ItemDTO.model_fields)
    assert "confirm_status" in written["components"]["schemas"]["Item"]["required"]


@contextmanager
def _api(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        storage_dir=str(tmp_path / "uploads"),
        llm_enabled=False,
        allow_register=True,
        cookie_secure=False,
    )
    with TestClient(create_app(settings), headers={"Origin": "http://testserver"}) as client:
        yield client


def _register(client: TestClient) -> uuid.UUID:
    """Register a user. The client is signed in as that user afterwards."""
    response = client.post(
        "/api/v1/auth/register",
        json={"email": f"m04c-{uuid.uuid4().hex}@example.com", "password": _PASSWORD, "display_name": "Stella"},
    )
    assert response.status_code == 200, response.text
    return uuid.UUID(response.json()["id"])


def _world(db: sessionmaker[Session], user_id: uuid.UUID) -> _World:
    """A plan, a property, and one parsed text material linked to it."""
    return _material(db, user_id)


def _material(
    db: sessionmaker[Session],
    user_id: uuid.UUID,
    *,
    plan_id: uuid.UUID | None = None,
    property_id: uuid.UUID | None = None,
) -> _World:
    """One parsed text material linked to a property, with a queued extraction job."""
    with _tx(db) as session:
        if plan_id is None:
            plan = RentalPlan(user_id=user_id, name="plan")
            session.add(plan)
            session.flush()
            plan_id = plan.id
        if property_id is None:
            prop = Property(plan_id=plan_id, name="room")
            session.add(prop)
            session.flush()
            property_id = prop.id
        material = Material(
            plan_id=plan_id,
            title="m04c-note.txt",
            material_type="text",
            origin="upload",
            content_text=_TEXT,
            mime_type="text/plain",
            byte_size=len(_TEXT.encode()),
            parse_status="parsed",
            uploaded_by=user_id,
        )
        session.add(material)
        session.flush()
        session.add(
            MaterialLink(
                material_id=material.id,
                target_type="property",
                target_id=property_id,
                linked_by=user_id,
            )
        )
        session.flush()
        job = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material.id,
            user_id=user_id,
            enqueue_key=f"m04c-{uuid.uuid4().hex}",
            payload={"material_id": str(material.id)},
        )
        return _World(user_id, plan_id, property_id, material.id, job.id)


def _candidate(code: str, name: str, *, number: float, unit: str) -> MaterialCandidate:
    return MaterialCandidate.model_validate(
        {
            "target_item_code": code,
            "name": name,
            "category": "cost",
            "nature": "fact",
            "value": {"text": f"{number}{unit}", "number": number, "unit": unit},
            "excerpt": f"{name}{number}{unit}",
            "locator": {"page": 1, "char_start": 0, "char_end": 8},
            "relation_to_existing": "new",
            "confidence": 0.8,
            "uncertainty_note": "",
        }
    )


def _persist(db: sessionmaker[Session], world: _World, *candidates: MaterialCandidate) -> None:
    with _tx(db) as session:
        persist_material_candidates(
            session,
            _current(world.user_id),
            world.job_id,
            world.material_id,
            world.property_id,
            list(candidates),
        )


def _current(user_id: uuid.UUID) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        email="m04c@example.com",
        display_name="Stella",
        role="user",
        created_at=datetime.now(timezone.utc),
    )


def _claims(client: TestClient, material_id: uuid.UUID) -> dict:
    response = client.get(_CLAIMS.format(mid=material_id))
    assert response.status_code == 200, response.text
    return response.json()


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
    statements = [
        # A confirmed item must keep a baseline, so release it the way the other archive tests do.
        (
            f"UPDATE information_items SET baseline_assertion_id = NULL, confirm_status = 'pending' "
            f"WHERE id IN {_ITEMS}"
        ),
        f"DELETE FROM information_history WHERE item_id IN {_ITEMS}",
        (
            f"DELETE FROM source_assertions WHERE item_id IN {_ITEMS} OR material_id IN "
            f"(SELECT id FROM materials WHERE uploaded_by IN {_USERS})"
        ),
        f"DELETE FROM information_items WHERE id IN {_ITEMS}",
        f"DELETE FROM agent_jobs WHERE user_id IN {_USERS}",
        f"DELETE FROM material_links WHERE material_id IN (SELECT id FROM materials WHERE uploaded_by IN {_USERS})",
        f"DELETE FROM materials WHERE uploaded_by IN {_USERS}",
        f"DELETE FROM properties WHERE plan_id IN {_PLANS}",
        f"DELETE FROM rental_plans WHERE user_id IN {_USERS}",
        f"DELETE FROM user_sessions WHERE user_id IN {_USERS}",
        "DELETE FROM users WHERE email LIKE 'm04c-%@example.com'",
    ]
    session = factory()
    try:
        allow_history_maintenance(session)
        for statement in statements:
            session.execute(text(statement))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
