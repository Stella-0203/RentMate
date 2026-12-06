"""ExtractedClaim persistence queries. Callers own the transaction."""

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import import_all_models
from app.modules.agent.models import AgentJob
from app.modules.communication.models import CommunicationVersion
from app.modules.extraction.models import ExtractedClaim
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.modules.viewing.models import ViewingObservation

import_all_models()


def claim_by_job_hash(
    db: Session,
    job_id: uuid.UUID,
    content_hash: str,
) -> ExtractedClaim | None:
    return db.scalar(
        select(ExtractedClaim).where(
            ExtractedClaim.agent_job_id == job_id,
            ExtractedClaim.content_hash == content_hash,
        )
    )


def jobs_for_source(
    db: Session,
    *,
    task_type: str,
    target_type: str,
    target_id: uuid.UUID,
) -> list[AgentJob]:
    return list(
        db.scalars(
            select(AgentJob).where(
                AgentJob.task_type == task_type,
                AgentJob.target_type == target_type,
                AgentJob.target_id == target_id,
            )
        )
    )


def jobs_for_targets(
    db: Session,
    *,
    task_type: str,
    target_type: str,
    target_ids: Sequence[uuid.UUID],
) -> list[AgentJob]:
    """Jobs for many source targets in one query; empty input returns []."""

    if not target_ids:
        return []
    return list(
        db.scalars(
            select(AgentJob).where(
                AgentJob.task_type == task_type,
                AgentJob.target_type == target_type,
                AgentJob.target_id.in_(tuple(target_ids)),
            )
        )
    )


def claims_for_property(db: Session, property_id: uuid.UUID) -> list[ExtractedClaim]:
    """All claims for one property, oldest first. Uses the property indexes."""
    return list(
        db.scalars(
            select(ExtractedClaim)
            .where(ExtractedClaim.property_id == property_id)
            .order_by(ExtractedClaim.created_at.asc(), ExtractedClaim.id.asc())
        )
    )


def claims_for_job(db: Session, job_id: uuid.UUID) -> list[ExtractedClaim]:
    return list(
        db.scalars(
            select(ExtractedClaim)
            .where(ExtractedClaim.agent_job_id == job_id)
            .order_by(ExtractedClaim.created_at.asc(), ExtractedClaim.id.asc())
        )
    )


def add_claim(db: Session, row: ExtractedClaim) -> None:
    db.add(row)
    db.flush()


def get_owned_claim(
    db: Session, claim_id: uuid.UUID, user_id: uuid.UUID
) -> ExtractedClaim | None:
    """Read one claim through property -> plan -> user ownership."""
    return db.scalar(
        select(ExtractedClaim)
        .join(Property, Property.id == ExtractedClaim.property_id)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(ExtractedClaim.id == claim_id, RentalPlan.user_id == user_id)
    )


def claim_for_update(db: Session, claim_id: uuid.UUID) -> ExtractedClaim | None:
    return db.scalar(
        select(ExtractedClaim)
        .where(ExtractedClaim.id == claim_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def claims_for_communication_record(
    db: Session, record_id: uuid.UUID
) -> list[ExtractedClaim]:
    """All claims carried by versions of one communication record."""

    return list(
        db.scalars(
            select(ExtractedClaim)
            .join(
                CommunicationVersion,
                CommunicationVersion.id == ExtractedClaim.communication_version_id,
            )
            .where(CommunicationVersion.record_id == record_id)
            .order_by(ExtractedClaim.created_at.asc(), ExtractedClaim.id.asc())
        )
    )


def claims_for_viewing_record(
    db: Session, record_id: uuid.UUID
) -> list[ExtractedClaim]:
    """All claims carried by observations of one viewing record."""

    return list(
        db.scalars(
            select(ExtractedClaim)
            .join(
                ViewingObservation,
                ViewingObservation.id == ExtractedClaim.viewing_observation_id,
            )
            .where(ViewingObservation.viewing_record_id == record_id)
            .order_by(ExtractedClaim.created_at.asc(), ExtractedClaim.id.asc())
        )
    )
