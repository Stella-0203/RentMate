"""M07-A ORM metadata and pure current-round rules. No database connection."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import CHAR, Text

from app.db.base import Base
from app.db.models import import_all_models
from app.modules.archive.item_models import SourceAssertion
from app.modules.extraction.domain import ClaimRoundQuery, ClaimSource, JobRound
from app.modules.extraction.models import ExtractedClaim
from app.modules.extraction.schemas import ClaimDTO

import_all_models()

_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _fk(table, column: str):
    return next(iter(table.c[column].foreign_keys))


def test_extracted_claim_is_registered() -> None:
    assert "extracted_claims" in Base.metadata.tables
    assert ExtractedClaim.__table__ is Base.metadata.tables["extracted_claims"]


def test_extracted_claim_columns_and_types() -> None:
    table = ExtractedClaim.__table__
    assert set(table.c.keys()) == {
        "id",
        "property_id",
        "source_type",
        "communication_version_id",
        "viewing_observation_id",
        "claim_type",
        "content",
        "original_content",
        "excerpt",
        "locator",
        "confidence",
        "uncertainty_note",
        "target_item_code",
        "target_item_name",
        "condition_label",
        "disposition",
        "resulting_item_id",
        "resulting_assertion_id",
        "resulting_issue_id",
        "disposed_by",
        "disposed_at",
        "agent_job_id",
        "content_hash",
        "dedupe_key",
        "created_at",
        "updated_at",
    }
    assert table.c.id.primary_key
    assert table.c.property_id.nullable is False
    assert table.c.source_type.type.length == 24
    assert table.c.claim_type.type.length == 16
    assert table.c.disposition.type.length == 16
    assert str(table.c.disposition.server_default.arg) == "'pending'"
    assert isinstance(table.c.content.type, Text) and not table.c.content.nullable
    assert table.c.original_content.nullable
    assert isinstance(table.c.excerpt.type, Text) and not table.c.excerpt.nullable
    assert table.c.confidence.type.precision == 4 and table.c.confidence.type.scale == 3
    assert table.c.target_item_code.type.length == 64
    assert table.c.target_item_name.type.length == 120
    assert table.c.condition_label.type.length == 200
    assert isinstance(table.c.content_hash.type, CHAR)
    assert table.c.content_hash.type.length == 64
    assert table.c.content_hash.nullable is False
    assert table.c.dedupe_key.type.length == 200
    assert table.c.created_at.type.timezone is True
    assert table.c.updated_at.type.timezone is True


def test_extracted_claim_constraints_and_indexes() -> None:
    table = ExtractedClaim.__table__
    checks = {
        constraint.name
        for constraint in table.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    }
    assert checks == {
        "ck_extracted_claims_source_type",
        "ck_extracted_claims_carrier",
        "ck_extracted_claims_claim_type",
        "ck_extracted_claims_disposition",
        "ck_extracted_claims_disposition_refs",
        "ck_extracted_claims_disposed",
        "ck_extracted_claims_confidence",
    }
    indexes = {index.name: index for index in table.indexes}
    assert {
        "ix_extracted_claims_property_id_disposition",
        "ix_extracted_claims_property_id_created_at",
        "ix_extracted_claims_agent_job_id",
        "ix_extracted_claims_comm_version_job",
        "ix_extracted_claims_view_obs_job",
        "ix_extracted_claims_property_target_code",
        "ux_extracted_claims_comm_job_hash",
        "ux_extracted_claims_view_job_hash",
    } <= set(indexes)
    assert indexes["ux_extracted_claims_comm_job_hash"].unique
    assert indexes["ux_extracted_claims_view_job_hash"].unique


def test_extracted_claim_foreign_keys() -> None:
    table = ExtractedClaim.__table__
    assert _fk(table, "property_id").column.table.name == "properties"
    assert _fk(table, "property_id").ondelete == "RESTRICT"
    assert _fk(table, "communication_version_id").column.table.name == "communication_versions"
    assert _fk(table, "communication_version_id").ondelete == "RESTRICT"
    assert _fk(table, "viewing_observation_id").column.table.name == "viewing_observations"
    assert _fk(table, "viewing_observation_id").ondelete == "RESTRICT"
    assert _fk(table, "resulting_item_id").column.table.name == "information_items"
    assert _fk(table, "resulting_item_id").deferrable is True
    assert _fk(table, "resulting_assertion_id").column.table.name == "source_assertions"
    assert _fk(table, "resulting_assertion_id").deferrable is True
    assert _fk(table, "resulting_issue_id").column.table.name == "issues"
    assert _fk(table, "resulting_issue_id").deferrable is True
    assert _fk(table, "disposed_by").column.table.name == "users"
    assert _fk(table, "disposed_by").ondelete == "SET NULL"
    assert _fk(table, "agent_job_id").column.table.name == "agent_jobs"
    assert _fk(table, "agent_job_id").ondelete == "RESTRICT"


def test_source_assertion_claim_and_observation_links() -> None:
    table = SourceAssertion.__table__
    origin = _fk(table, "origin_claim_id")
    assert origin.column.table.name == "extracted_claims"
    assert origin.deferrable is True
    assert origin.initially == "DEFERRED"
    viewing = _fk(table, "viewing_observation_id")
    assert viewing.column.table.name == "viewing_observations"
    assert viewing.ondelete == "RESTRICT"


def test_claim_dto_derives_the_single_source_id() -> None:
    claim_id = uuid.uuid4()
    property_id = uuid.uuid4()
    version_id = uuid.uuid4()
    row = SimpleNamespace(
        id=claim_id,
        property_id=property_id,
        source_type="communication",
        communication_version_id=version_id,
        viewing_observation_id=None,
        claim_type="commitment",
        content="content",
        original_content=None,
        excerpt="excerpt",
        locator={"page": 1},
        confidence=None,
        uncertainty_note=None,
        target_item_code=None,
        target_item_name=None,
        condition_label=None,
        disposition="pending",
        resulting_item_id=None,
        resulting_assertion_id=None,
        resulting_issue_id=None,
        agent_job_id=None,
        created_at=_NOW,
        updated_at=_NOW,
    )
    dto = ClaimDTO.from_claim(row)
    assert dto.source_id == version_id
    assert dto.source_type == "communication"


def _source(source_type: str = "communication", property_id: uuid.UUID | None = None) -> ClaimSource:
    if source_type == "communication":
        return ClaimSource(
            source_type="communication",
            property_id=property_id or uuid.uuid4(),
            source_id=uuid.uuid4(),
            current_version_id=uuid.uuid4(),
        )
    return ClaimSource(
        source_type="viewing_observation",
        property_id=property_id or uuid.uuid4(),
        source_id=uuid.uuid4(),
    )


def _job(
    source: ClaimSource,
    *,
    job_id: uuid.UUID | None = None,
    status: str = "succeeded",
    target_id: uuid.UUID | None = None,
    property_id: uuid.UUID | None = None,
    task_type: str | None = None,
    target_type: str | None = None,
    offset: int = 0,
) -> JobRound:
    if source.source_type == "communication":
        default_task = "extract_commitments"
        default_target_type = "communication_version"
        default_target_id = source.current_version_id
    else:
        default_task = "organize_observation"
        default_target_type = "viewing_record"
        default_target_id = source.source_id
    created = _NOW + timedelta(minutes=offset)
    return JobRound(
        id=job_id or uuid.uuid4(),
        property_id=property_id or source.property_id,
        task_type=task_type or default_task,
        target_type=target_type or default_target_type,
        target_id=target_id or default_target_id,
        status=status,
        created_at=created,
        finished_at=created if status == "succeeded" else None,
    )


def test_communication_current_job_is_the_current_version_success() -> None:
    source = _source()
    old_version = _job(source, target_id=uuid.uuid4(), offset=0)
    current = _job(source, offset=1)
    assert ClaimRoundQuery.current_job(source, [old_version, current]) == current


def test_viewing_current_job_is_the_latest_success() -> None:
    source = _source("viewing_observation")
    older = _job(source, offset=0)
    newer = _job(source, offset=1)
    assert ClaimRoundQuery.current_job(source, [newer, older]) == newer


def test_no_success_returns_none() -> None:
    source = _source()
    assert ClaimRoundQuery.current_job(
        source,
        [_job(source, status="failed"), _job(source, status="running")],
    ) is None


def test_failed_and_queued_jobs_do_not_replace_a_success() -> None:
    source = _source()
    success = _job(source, offset=0)
    assert ClaimRoundQuery.current_job(
        source,
        [success, _job(source, status="failed", offset=1), _job(source, status="queued", offset=2)],
    ) == success


def test_new_success_replaces_the_old_success() -> None:
    source = _source()
    old = _job(source, offset=0)
    new = _job(source, offset=1)
    assert ClaimRoundQuery.current_job(source, [old, new]) == new


def test_other_property_or_source_is_not_mixed() -> None:
    source = _source()
    other_property = _job(source, property_id=uuid.uuid4(), offset=1)
    other_source = _job(source, target_id=uuid.uuid4(), offset=2)
    assert ClaimRoundQuery.current_job(source, [other_property, other_source]) is None


def test_communication_old_version_success_does_not_survive_a_new_version_without_success() -> None:
    source = _source()
    old = _job(source, target_id=uuid.uuid4(), offset=0)
    failed_current = _job(source, status="failed", offset=1)
    assert ClaimRoundQuery.current_job(source, [old, failed_current]) is None


def test_claim_source_validation() -> None:
    with pytest.raises(ValueError):
        ClaimSource(
            source_type="communication",
            property_id=uuid.uuid4(),
            source_id=uuid.uuid4(),
        )
    with pytest.raises(ValueError):
        ClaimSource(
            source_type="viewing_observation",
            property_id=uuid.uuid4(),
            source_id=uuid.uuid4(),
            current_version_id=uuid.uuid4(),
        )
