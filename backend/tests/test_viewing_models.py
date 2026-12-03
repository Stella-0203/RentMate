"""Viewing ORM metadata and request schemas. No migration and no table creation."""

import uuid
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import CheckConstraint, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.base import Base
from app.db.models import import_all_models
from app.modules.archive.item_models import SourceAssertion
from app.modules.viewing.models import CHECKLIST_ARRAY_CHECK, ViewingObservation, ViewingRecord
from app.modules.viewing.schemas import (
    ObservationCreate,
    ObservationDTO,
    ViewingCreate,
    ViewingDTO,
    ViewingList,
    ViewingUpdate,
)

import_all_models()

_SOURCE_TYPES = ("requirement", "confirmed_item", "pending_item", "difference_item")


def test_viewing_tables_join_the_existing_registry() -> None:
    assert {"viewing_records", "viewing_observations"} <= set(Base.metadata.tables)
    assert ViewingRecord.__table__.name in Base.metadata.tables
    assert ViewingObservation.__table__.name in Base.metadata.tables


def test_viewing_record_matches_the_phase4_table() -> None:
    table = ViewingRecord.__table__
    assert [column.name for column in table.columns] == [
        "id",
        "property_id",
        "viewed_at",
        "remark",
        "checklist",
        "checklist_generated_at",
        "created_at",
        "updated_at",
    ]
    assert isinstance(table.c.id.type, UUID) and table.c.id.primary_key
    assert _default(table.c.id) == "gen_random_uuid()"
    assert not table.c.property_id.nullable
    assert _fk(table, "property_id") == ("properties", "RESTRICT")
    assert table.c.viewed_at.type.timezone is True and not table.c.viewed_at.nullable
    assert isinstance(table.c.remark.type, Text) and table.c.remark.nullable
    assert isinstance(table.c.checklist.type, JSONB) and not table.c.checklist.nullable
    assert _default(table.c.checklist) == "'[]'::jsonb"
    assert table.c.checklist_generated_at.nullable
    assert table.c.checklist_generated_at.type.timezone is True
    assert _default(table.c.created_at) == "now()"
    assert _default(table.c.updated_at) == "now()"
    assert CHECKLIST_ARRAY_CHECK in _check_text(table)
    created = next(index for index in table.indexes if index.name == "ix_viewing_records_property_id_viewed_at")
    assert [column.name for column in created.columns] == ["property_id"]
    assert "viewed_at DESC" in " ".join(str(expression) for expression in created.expressions)
    assert not any(index.unique for index in table.indexes)


def test_viewing_observation_is_append_only_metadata() -> None:
    table = ViewingObservation.__table__
    assert [column.name for column in table.columns] == [
        "id",
        "viewing_record_id",
        "content",
        "observed_at",
        "created_at",
    ]
    assert isinstance(table.c.id.type, UUID) and table.c.id.primary_key
    assert not table.c.viewing_record_id.nullable
    assert _fk(table, "viewing_record_id") == ("viewing_records", "CASCADE")
    assert isinstance(table.c.content.type, Text) and not table.c.content.nullable
    assert table.c.observed_at.type.timezone is True and not table.c.observed_at.nullable
    assert table.c.created_at.type.timezone is True
    assert _default(table.c.created_at) == "now()"
    assert "updated_at" not in table.c
    assert list(table.constraints)  # primary key is present
    assert not any(isinstance(constraint, CheckConstraint) for constraint in table.constraints)
    index = next(
        index
        for index in table.indexes
        if index.name == "ix_viewing_observations_viewing_record_id_observed_at"
    )
    assert [column.name for column in index.columns] == ["viewing_record_id", "observed_at"]
    assert "update" not in ViewingObservation.__dict__
    assert "delete" not in ViewingObservation.__dict__
    assert ViewingObservation.viewing_record.property.mapper.class_ is ViewingRecord
    assert ViewingRecord.observations.property.mapper.class_ is ViewingObservation
    assert ViewingRecord.observations.property.passive_deletes is True


def test_source_assertion_observation_column_has_a_restricted_foreign_key() -> None:
    column = SourceAssertion.__table__.c.viewing_observation_id
    assert isinstance(column.type, UUID)
    assert column.nullable is True
    fk = next(iter(column.foreign_keys))
    assert fk.column.table.name == "viewing_observations"
    assert fk.ondelete == "RESTRICT"
    assert column.server_default is None


def test_viewing_imports_do_not_cycle() -> None:
    import app.modules.viewing.models as models
    import app.modules.viewing.schemas as schemas

    assert models.ViewingRecord.__tablename__ == "viewing_records"
    assert "checklist" not in schemas.ViewingCreate.model_fields


def test_create_request_rejects_a_client_checklist() -> None:
    payload = {"viewed_at": "2026-11-30T10:00:00+08:00", "remark": None}
    created = ViewingCreate.model_validate(payload)
    assert created.remark is None
    with pytest.raises(ValidationError):
        ViewingCreate.model_validate({**payload, "checklist": []})


def test_update_replaces_checklist_and_rejects_unknown_source_type() -> None:
    item = _item("requirement")
    updated = ViewingUpdate.model_validate({"remark": "门口有电梯", "checklist": [item]})
    assert updated.checklist is not None
    assert updated.checklist[0].source_type == "requirement"
    omitted = ViewingUpdate.model_validate({})
    assert omitted.checklist is None
    assert "checklist" not in omitted.model_fields_set
    with pytest.raises(ValidationError):
        ViewingUpdate.model_validate({"checklist": None})
    for source_type in _SOURCE_TYPES:
        ViewingUpdate.model_validate({"checklist": [_item(source_type)]})
    with pytest.raises(ValidationError):
        ViewingUpdate.model_validate({"checklist": [_item("recheck")]})


def test_observation_content_stops_at_2000_without_a_minimum() -> None:
    assert ObservationCreate.model_validate({"content": ""}).content == ""
    assert len(ObservationCreate.model_validate({"content": "看" * 2000}).content) == 2000
    with pytest.raises(ValidationError):
        ObservationCreate.model_validate({"content": "看" * 2001})
    with pytest.raises(ValidationError):
        ObservationCreate.model_validate({})


def test_observation_and_viewing_responses_keep_the_contract_fields() -> None:
    assert set(ObservationDTO.model_fields) == {"id", "content", "created_at"}
    assert set(ViewingDTO.model_fields) == {
        "id",
        "property_id",
        "viewed_at",
        "remark",
        "checklist",
        "observations",
    }
    assert set(ViewingList.model_fields) == {"items"}
    observed = ObservationDTO(
        id=uuid.uuid4(),
        content="窗边有潮渍",
        created_at=datetime(2026, 11, 30, 2, 0, tzinfo=timezone.utc),
    )
    viewing = ViewingDTO(
        id=uuid.uuid4(),
        property_id=uuid.uuid4(),
        viewed_at=datetime(2026, 11, 30, 1, 30),
        remark=None,
        checklist=[],
        observations=[observed],
    )
    dumped = viewing.model_dump()
    assert dumped["viewed_at"] == "2026-11-30T09:30:00+08:00"
    assert dumped["observations"][0]["created_at"] == "2026-11-30T10:00:00+08:00"
    assert set(dumped["observations"][0]) == {"id", "content", "created_at"}
    assert "observed_at" not in dumped["observations"][0]


def _item(source_type: str) -> dict[str, object]:
    return {
        "id": str(uuid.uuid4()),
        "text": "核对租金",
        "source_type": source_type,
        "source_ref": str(uuid.uuid4()),
        "checked": False,
        "note": None,
        "order": 1,
    }


def _default(column: object) -> str:
    arg = column.server_default.arg  # type: ignore[attr-defined]
    return getattr(arg, "text", str(arg))


def _fk(table: object, column_name: str) -> tuple[str, str]:
    foreign_key = next(iter(table.c[column_name].foreign_keys))  # type: ignore[attr-defined]
    return foreign_key.column.table.name, foreign_key.ondelete


def _check_text(table: object) -> str:
    parts = [
        str(constraint.sqltext)
        for constraint in table.constraints  # type: ignore[attr-defined]
        if isinstance(constraint, CheckConstraint)
    ]
    return "\n".join(parts)
