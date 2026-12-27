"""Material and material-link reads and writes. Callers own the transaction."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.models import import_all_models
from app.modules.archive.models import Material, MaterialLink

import_all_models()


def get_material(db: Session, material_id: uuid.UUID) -> Material | None:
    return db.get(Material, material_id)


def insert_material(db: Session, material: Material) -> Material:
    db.add(material)
    db.flush()
    db.refresh(material)
    return material


def save_parse_result(
    db: Session,
    material: Material,
    *,
    parse_status: str,
    parsed_text: str | None,
    parse_error: str | None,
    updated_at: datetime,
) -> None:
    material.parse_status = parse_status
    material.parsed_text = parsed_text
    material.parse_error = parse_error
    material.updated_at = updated_at
    db.flush()


def list_materials_for_plan(
    db: Session,
    plan_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
) -> tuple[list[Material], int]:
    total = db.scalar(select(func.count()).select_from(Material).where(Material.plan_id == plan_id))
    rows = db.scalars(
        select(Material)
        .where(Material.plan_id == plan_id)
        .order_by(Material.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total or 0)


def list_materials_for_property(
    db: Session,
    property_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
) -> tuple[list[Material], int]:
    active = (
        select(MaterialLink.material_id)
        .where(
            MaterialLink.target_type == "property",
            MaterialLink.target_id == property_id,
            MaterialLink.unlinked_at.is_(None),
        )
        .subquery()
    )
    total = db.scalar(select(func.count()).select_from(Material).where(Material.id.in_(select(active.c.material_id))))
    rows = db.scalars(
        select(Material)
        .where(Material.id.in_(select(active.c.material_id)))
        .order_by(Material.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total or 0)


def property_record(db: Session, property_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None:
    """Return property id, plan id, and plan owner. No row when the property is absent."""

    row = (
        db.execute(
            text(
                """
                SELECT properties.id, properties.plan_id, rental_plans.user_id
                FROM properties
                JOIN rental_plans ON rental_plans.id = properties.plan_id
                WHERE properties.id = :id
                """
            ),
            {"id": property_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return row["id"], row["plan_id"], row["user_id"]


def communication_record(
    db: Session, communication_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None:
    """Return communication id, plan id, and plan owner. No row when absent."""

    row = (
        db.execute(
            text(
                """
                SELECT communication_records.id, properties.plan_id, rental_plans.user_id
                FROM communication_records
                JOIN properties ON properties.id = communication_records.property_id
                JOIN rental_plans ON rental_plans.id = properties.plan_id
                WHERE communication_records.id = :id
                """
            ),
            {"id": communication_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return row["id"], row["plan_id"], row["user_id"]


def viewing_record_target(
    db: Session, viewing_record_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None:
    """Return viewing-record id, plan id, and plan owner. No row when absent."""

    row = (
        db.execute(
            text(
                """
                SELECT viewing_records.id, properties.plan_id, rental_plans.user_id
                FROM viewing_records
                JOIN properties ON properties.id = viewing_records.property_id
                JOIN rental_plans ON rental_plans.id = properties.plan_id
                WHERE viewing_records.id = :id
                """
            ),
            {"id": viewing_record_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return row["id"], row["plan_id"], row["user_id"]


def viewing_observation_target(
    db: Session, observation_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None:
    """Return observation id, plan id, and plan owner. No row when absent."""

    row = (
        db.execute(
            text(
                """
                SELECT viewing_observations.id, properties.plan_id, rental_plans.user_id
                FROM viewing_observations
                JOIN viewing_records ON viewing_records.id = viewing_observations.viewing_record_id
                JOIN properties ON properties.id = viewing_records.property_id
                JOIN rental_plans ON rental_plans.id = properties.plan_id
                WHERE viewing_observations.id = :id
                """
            ),
            {"id": observation_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return row["id"], row["plan_id"], row["user_id"]


def issue_target(
    db: Session, issue_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None:
    """Return issue id, plan id, and plan owner. No row when absent."""

    row = (
        db.execute(
            text(
                """
                SELECT issues.id, properties.plan_id, rental_plans.user_id
                FROM issues
                JOIN properties ON properties.id = issues.property_id
                JOIN rental_plans ON rental_plans.id = properties.plan_id
                WHERE issues.id = :id
                """
            ),
            {"id": issue_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return row["id"], row["plan_id"], row["user_id"]


def plan_owner(db: Session, plan_id: uuid.UUID) -> uuid.UUID | None:
    return db.execute(
        text("SELECT user_id FROM rental_plans WHERE id = :id"),
        {"id": plan_id},
    ).scalar_one_or_none()


def tombstone_material(db: Session, material_id: uuid.UUID, deleted_at: datetime) -> bool:
    """Clear content and mark the tombstone in one update. False when already deleted."""

    found = db.execute(
        text(
            """
            UPDATE materials
            SET deleted_at = :deleted_at,
                content_deleted_at = :deleted_at,
                content_text = NULL,
                parsed_text = NULL,
                storage_key = NULL,
                updated_at = :deleted_at
            WHERE id = :id AND deleted_at IS NULL
            RETURNING id
            """
        ),
        {"id": material_id, "deleted_at": deleted_at},
    ).first()
    return found is not None


def insert_link(db: Session, link: MaterialLink) -> MaterialLink:
    db.add(link)
    db.flush()
    db.refresh(link)
    return link


def get_active_link(
    db: Session,
    material_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
) -> MaterialLink | None:
    return db.scalar(
        select(MaterialLink).where(
            MaterialLink.material_id == material_id,
            MaterialLink.target_type == target_type,
            MaterialLink.target_id == target_id,
            MaterialLink.unlinked_at.is_(None),
        )
    )


def list_active_links(db: Session, material_id: uuid.UUID) -> list[MaterialLink]:
    return list(
        db.scalars(
            select(MaterialLink)
            .where(MaterialLink.material_id == material_id, MaterialLink.unlinked_at.is_(None))
            .order_by(MaterialLink.linked_at)
        ).all()
    )


def unlink_active(
    db: Session,
    material_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    unlinked_at: datetime,
) -> bool:
    found = db.execute(
        text(
            """
            UPDATE material_links
            SET unlinked_at = :unlinked_at
            WHERE material_id = :material_id
              AND target_type = :target_type
              AND target_id = :target_id
              AND unlinked_at IS NULL
            RETURNING id
            """
        ),
        {
            "material_id": material_id,
            "target_type": target_type,
            "target_id": target_id,
            "unlinked_at": unlinked_at,
        },
    ).first()
    return found is not None


def unlink_all_active(db: Session, material_id: uuid.UUID, unlinked_at: datetime) -> int:
    result = db.execute(
        text(
            """
            UPDATE material_links
            SET unlinked_at = :unlinked_at
            WHERE material_id = :material_id AND unlinked_at IS NULL
            """
        ),
        {"material_id": material_id, "unlinked_at": unlinked_at},
    )
    return int(result.rowcount or 0)


def property_name(db: Session, property_id: uuid.UUID) -> str | None:
    return db.execute(
        text("SELECT name FROM properties WHERE id = :id"),
        {"id": property_id},
    ).scalar_one_or_none()


def latest_extract_job(db: Session, material_id: uuid.UUID) -> dict[str, Any] | None:
    row = (
        db.execute(
            text(
                """
                SELECT id, user_id, task_type, status, target_type, target_id, attempt, max_attempts,
                       error_code, last_error, result_json, created_at, started_at, finished_at,
                       authorized_at, authorized_by, authorization_generation
                FROM agent_jobs
                WHERE target_type = 'material'
                  AND target_id = :material_id
                  AND task_type = 'extract_material'
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {"material_id": material_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return dict(row)


def lock_material_key(db: Session, material_id: uuid.UUID) -> dict[str, Any] | None:
    row = (
        db.execute(
            text(
                """
                SELECT id, plan_id, storage_key, deleted_at, parse_status
                FROM materials
                WHERE id = :id
                FOR UPDATE
                """
            ),
            {"id": material_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return dict(row)
