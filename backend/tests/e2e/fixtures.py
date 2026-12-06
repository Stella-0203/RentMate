"""Synthetic materials and isolated-database fixtures for the W2 E2E session.

All three samples are synthetic. Each world is created explicitly and its
``material_id``/``job_id`` is returned, so the worker never has to guess which
queued job to claim. Cleanup deletes only the ids created here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.jobs import enqueue
from app.modules.archive.models import Material, MaterialLink
from app.db.maintenance import allow_history_maintenance
from app.modules.identity.models import User
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property

_SAMPLE_ONE_TEXT = (
    "房屋租赁补充说明\n"
    "月租金：4500 元/月。\n"
    "押金：4500 元。\n"
    "付款方式：押一付三。\n"
)

_SAMPLE_TWO_TEXT = (
    "租赁费用及支付约定\n"
    "1. 房屋月租金为 5200 元，租金按月支付。\n"
    "2. 承租方应于每月 5 日前支付当月租金。\n"
    "3. 押金为一个月租金，即 5200 元，租赁期满无违约情形时无息退还。\n"
    "4. 物业费由出租方承担，标准为 2.8 元/平方米/月。\n"
    "5. 网络及有线电视费由承租方自行承担，按实际账单缴纳。\n"
    "6. 水、电、燃气费用按实际用量由承租方承担，抄表后 7 日内结清。\n"
    "7. 若承租方逾期支付租金超过 7 日，每日按应付租金的 0.05% 支付违约金。\n"
)

_SAMPLE_THREE_TEXT = (
    "看房沟通记录（转述）\n"
    "房东说租金大概五千左右，具体以签合同为准。\n"
    "押金还没谈好，可能按惯例收。\n"
    "物业费谁承担没有明确说。\n"
    "入住时间待定。\n"
)


@dataclass(frozen=True)
class SyntheticMaterial:
    key: str
    title: str
    text: str
    goal: str
    expected: dict[str, Any]


SAMPLE_ONE = SyntheticMaterial(
    key="simple",
    title="w2-e2e-simple.txt",
    text=_SAMPLE_ONE_TEXT,
    goal="基准：基本租金、押金、付款方式能否准确提取",
    expected={
        "rent_monthly": {"number": 4500, "unit": "元/月", "excerpt": "月租金：4500 元/月。"},
        "deposit_amount": {"number": 4500, "unit": "元", "excerpt": "押金：4500 元。"},
        "payment_terms": {"text": "押一付三", "excerpt": "付款方式：押一付三。"},
    },
)

SAMPLE_TWO = SyntheticMaterial(
    key="medium",
    title="w2-e2e-medium.txt",
    text=_SAMPLE_TWO_TEXT,
    goal="多费用与付款条件是否混淆：同额租金/押金、单价、费率、两个时间条件",
    expected={
        "rent_monthly": {
            "item_code": "rent_monthly",
            "name": "月租金",
            "number": 5200,
            "unit": "元/月",
            "excerpt": "房屋月租金为 5200 元",
        },
        "deposit_amount": {
            "item_code": "deposit_amount",
            "name": "押金",
            "number": 5200,
            "unit": "元",
            "excerpt": "押金为一个月租金，即 5200 元",
        },
        "payment_terms": {
            "item_code": "payment_terms",
            "name": "付款方式",
            "text": "租金按月支付",
            "excerpt": "租金按月支付。",
        },
        "payment_terms_due": {
            "item_code": "payment_terms",
            "name": "付款方式",
            "text": "承租方应于每月 5 日前支付当月租金",
            "excerpt": "承租方应于每月 5 日前支付当月租金。",
        },
        "property_fee": {
            "item_code": "new",
            "name": "物业费",
            "text": "由出租方承担，标准为 2.8 元/平方米/月",
            "excerpt": "物业费由出租方承担，标准为 2.8 元/平方米/月。",
        },
        "internet_fee": {
            "item_code": "new",
            "name": "网络及有线电视费",
            "text": "由承租方自行承担，按实际账单缴纳",
            "excerpt": "网络及有线电视费由承租方自行承担，按实际账单缴纳。",
        },
        "utility_fee": {
            "item_code": "new",
            "name": "水、电、燃气费用",
            "text": "按实际用量由承租方承担，抄表后 7 日内结清",
            "excerpt": "水、电、燃气费用按实际用量由承租方承担，抄表后 7 日内结清。",
        },
        "late_fee": {
            "item_code": "new",
            "name": "逾期支付违约金",
            "text": "每日按应付租金的 0.05% 支付违约金",
            "condition_label": "逾期支付租金超过 7 日",
            "excerpt": "若承租方逾期支付租金超过 7 日，每日按应付租金的 0.05% 支付违约金。",
        },
    },
)

SAMPLE_THREE = SyntheticMaterial(
    key="ambiguous",
    title="w2-e2e-ambiguous.txt",
    text=_SAMPLE_THREE_TEXT,
    goal="歧义与缺失：不得把“大概/没谈好/没说”补成确定事实",
    expected={
        "_rule": "允许空 candidates；不得输出确定的租金数字、押金金额、物业费承担方或入住日期",
    },
)

MATERIALS: tuple[SyntheticMaterial, ...] = (SAMPLE_ONE, SAMPLE_TWO, SAMPLE_THREE)


@dataclass(frozen=True)
class MaterialWorld:
    key: str
    user_id: uuid.UUID
    plan_id: uuid.UUID
    property_id: uuid.UUID
    material_id: uuid.UUID
    job_id: uuid.UUID


def _tx(factory: sessionmaker[Session]):
    session = factory()
    return session


def create_material_world(
    factory: sessionmaker[Session],
    material: SyntheticMaterial,
    *,
    prefix: str,
    created_at: datetime,
) -> MaterialWorld:
    """Insert one owned plan/property/material/link/Job in the isolated DB."""

    session = _tx(factory)
    try:
        user = User(
            email=f"{prefix}-{material.key}-{uuid.uuid4().hex}@example.com",
            password_hash="not-used",
            display_name=f"e2e-{material.key}",
        )
        session.add(user)
        session.flush()
        plan = RentalPlan(user_id=user.id, name=f"{prefix}-{material.key}")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name=f"{prefix}-{material.key}-room")
        session.add(prop)
        session.flush()
        body = material.text
        record = Material(
            plan_id=plan.id,
            title=material.title,
            material_type="text",
            origin="upload",
            content_text=body,
            parsed_text=body,
            mime_type="text/plain",
            byte_size=len(body.encode("utf-8")),
            parse_status="parsed",
            uploaded_by=user.id,
        )
        session.add(record)
        session.flush()
        session.add(
            MaterialLink(
                material_id=record.id,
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
            target_id=record.id,
            user_id=user.id,
            enqueue_key=f"{prefix}-{material.key}-{uuid.uuid4().hex}",
            payload={"material_id": str(record.id)},
        )
        # now() is the transaction timestamp; three inserts in one transaction
        # would otherwise share created_at and make the production claim order
        # ambiguous. Distinct explicit values keep the order deterministic.
        session.execute(
            text("UPDATE agent_jobs SET created_at = :created_at WHERE id = :job_id"),
            {"created_at": created_at, "job_id": job.id},
        )
        session.commit()
        return MaterialWorld(
            key=material.key,
            user_id=user.id,
            plan_id=plan.id,
            property_id=prop.id,
            material_id=record.id,
            job_id=job.id,
        )
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_materials(
    factory: sessionmaker[Session],
    materials: tuple[SyntheticMaterial, ...] = MATERIALS,
    *,
    prefix: str,
    base: datetime | None = None,
) -> list[MaterialWorld]:
    """Create the sample worlds with a strictly increasing job order."""

    start = base or (datetime.now(timezone.utc) - timedelta(minutes=5))
    return [
        create_material_world(
            factory,
            material,
            prefix=prefix,
            created_at=start + timedelta(seconds=index),
        )
        for index, material in enumerate(materials)
    ]


def _json_value(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (uuid.UUID,)):
        return str(value)
    return value


def snapshot_world(engine: Any, world: MaterialWorld) -> dict[str, Any]:
    """Read the persisted business result through a fresh connection."""

    with engine.connect() as connection:
        material = (
            connection.execute(
                text(
                    "SELECT parse_status, parse_error, deleted_at, byte_size "
                    "FROM materials WHERE id = :material_id"
                ),
                {"material_id": world.material_id},
            )
            .mappings()
            .one()
        )
        job = (
            connection.execute(
                text(
                    "SELECT status, attempt, max_attempts, error_code, model, "
                    "prompt_version, tokens_in, tokens_out, latency_ms, "
                    "started_at, finished_at, last_error "
                    "FROM agent_jobs WHERE id = :job_id"
                ),
                {"job_id": world.job_id},
            )
            .mappings()
            .one()
        )
        assertions = (
            connection.execute(
                text(
                    "SELECT a.id::text AS assertion_id, a.item_id::text AS item_id, "
                    "a.source_type, a.material_id::text AS material_id, a.excerpt, "
                    "a.locator, a.content_text, a.content_num::text AS content_num, "
                    "a.unit, a.condition_label, a.source_status, "
                    "a.agent_job_id::text AS agent_job_id, a.dedupe_key, "
                    "i.item_code, i.name, i.category, i.nature, i.confirm_status, "
                    "i.version, i.value_text, i.value_num::text AS value_num "
                    "FROM source_assertions a "
                    "JOIN information_items i ON i.id = a.item_id "
                    "WHERE a.material_id = :material_id "
                    "ORDER BY a.created_at, a.id"
                ),
                {"material_id": world.material_id},
            )
            .mappings()
            .all()
        )
        history_count = connection.execute(
            text(
                "SELECT count(*) FROM information_history h "
                "JOIN information_items i ON i.id = h.item_id "
                "WHERE i.property_id = :property_id"
            ),
            {"property_id": world.property_id},
        ).scalar_one()
    return {
        "material": {key: _json_value(value) for key, value in material.items()},
        "job": {key: _json_value(value) for key, value in job.items()},
        "assertions": [
            {key: _json_value(value) for key, value in row.items()} for row in assertions
        ],
        "assertion_count": len(assertions),
        "history_count": int(history_count),
    }


def _delete_user_graph(session: Session, user_ids: list[uuid.UUID]) -> None:
    """Delete one synthetic user's graph; history needs the maintenance flag."""

    allow_history_maintenance(session)
    params = {"user_ids": list(user_ids)}
    for statement in (
        """
        DELETE FROM information_history WHERE item_id IN (
          SELECT id FROM information_items WHERE property_id IN (
            SELECT id FROM properties WHERE plan_id IN (
              SELECT id FROM rental_plans WHERE user_id = ANY(:user_ids))))
        """,
        """
        DELETE FROM source_assertions WHERE material_id IN (
          SELECT id FROM materials WHERE uploaded_by = ANY(:user_ids))
        """,
        """
        DELETE FROM information_items WHERE property_id IN (
          SELECT id FROM properties WHERE plan_id IN (
            SELECT id FROM rental_plans WHERE user_id = ANY(:user_ids)))
        """,
        "DELETE FROM agent_jobs WHERE user_id = ANY(:user_ids)",
        """
        DELETE FROM material_links WHERE material_id IN (
          SELECT id FROM materials WHERE uploaded_by = ANY(:user_ids))
        """,
        "DELETE FROM materials WHERE uploaded_by = ANY(:user_ids)",
        """
        DELETE FROM properties WHERE plan_id IN (
          SELECT id FROM rental_plans WHERE user_id = ANY(:user_ids))
        """,
        "DELETE FROM rental_plans WHERE user_id = ANY(:user_ids)",
        "DELETE FROM user_sessions WHERE user_id = ANY(:user_ids)",
        "DELETE FROM users WHERE id = ANY(:user_ids)",
    ):
        session.execute(text(statement), params)


def cleanup_world(factory: sessionmaker[Session], world: MaterialWorld) -> None:
    """Delete exactly the rows created for this world, in FK-safe order."""

    session = factory()
    try:
        _delete_user_graph(session, [world.user_id])
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def cleanup_materials(factory: sessionmaker[Session], worlds: list[MaterialWorld]) -> None:
    for world in worlds:
        cleanup_world(factory, world)


def cleanup_leftovers(factory: sessionmaker[Session], prefix: str = "w2e2e-") -> int:
    """Remove synthetic users left by an interrupted earlier run.

    Only users whose email starts with the session prefix are removed; rows
    owned by anyone else are never touched.
    """

    session = factory()
    try:
        user_ids = [
            row[0]
            for row in session.execute(
                text("SELECT id FROM users WHERE email LIKE :pattern"),
                {"pattern": f"{prefix}%@example.com"},
            )
        ]
        if user_ids:
            _delete_user_graph(session, user_ids)
        session.commit()
        return len(user_ids)
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def business_row_counts(engine: Any) -> dict[str, int]:
    """Return ``{table: rows}`` for every public table except alembic_version."""

    with engine.connect() as connection:
        tables = [
            row[0]
            for row in connection.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version' "
                    "ORDER BY tablename"
                )
            )
        ]
        counts: dict[str, int] = {}
        for table in tables:
            counts[table] = int(
                connection.execute(text(f'SELECT count(*) FROM public."{table}"')).scalar_one()
            )
    return counts


def engine_for(url: str):
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
