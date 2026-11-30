"""Layer-1 unit tests for communication rules and schemas (no database).

Expectations from API_OPENAPI_V1.yaml (Communication schema, the two POST
bodies), API_CONTRACT_V1 §2.7/§3.9, and the response fixture
mock/fixtures/communications_list.json. Enqueue/link behaviours are tier-2
and intentionally not covered here.
"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.modules.communication.schemas import (
    Channel,
    CommunicationCreate,
    CommunicationDTO,
    VersionCreate,
)
from app.modules.communication.service import FIRST_VERSION_NO, next_version_no

REPO_ROOT = Path(__file__).resolve().parents[2]


# --- version numbering (append-only, INV-06) --------------------------------


def test_first_version_is_one_and_appends_increment() -> None:
    assert FIRST_VERSION_NO == 1
    assert next_version_no(1) == 2
    assert next_version_no(2) == 3


def test_version_numbering_rejects_nonsense_input() -> None:
    with pytest.raises(ValueError):
        next_version_no(0)


# --- create body (POST /properties/{pid}/communications) ---------------------


def test_create_requires_occurred_at_and_content() -> None:
    with pytest.raises(ValidationError):
        CommunicationCreate(content="中介说租金 4500")  # missing occurred_at
    with pytest.raises(ValidationError):
        CommunicationCreate(occurred_at="2026-11-25T18:30:00+08:00")  # missing content


def test_create_rejects_empty_and_overlong_content() -> None:
    base = {"occurred_at": "2026-11-25T18:30:00+08:00"}
    with pytest.raises(ValidationError):
        CommunicationCreate(**base, content="")
    with pytest.raises(ValidationError):
        CommunicationCreate(**base, content="x" * 20001)


def test_create_allows_null_channel_and_counterparty() -> None:
    create = CommunicationCreate(occurred_at="2026-11-25T18:30:00+08:00", content="聊聊看房时间")
    assert create.channel is None
    assert create.counterparty is None
    assert create.attachment_material_ids == []


def test_create_rejects_unknown_channel() -> None:
    with pytest.raises(ValidationError):
        CommunicationCreate(
            occurred_at="2026-11-25T18:30:00+08:00",
            content="hi",
            channel="email",  # type: ignore[arg-type]
        )


def test_create_has_no_version_no_field() -> None:
    # v1 is created by the server; the client never sends a version number.
    assert "version_no" not in CommunicationCreate.model_fields


# --- version-append body (POST /communications/{cid}/versions) ---------------


def test_version_append_carries_content_only() -> None:
    assert set(VersionCreate.model_fields) == {"content"}
    with pytest.raises(ValidationError):
        VersionCreate(content="x" * 20001)


# --- response shape: parse the fixture end-to-end ----------------------------


def test_communication_dto_parses_the_fixture() -> None:
    fixture = json.loads((REPO_ROOT / "mock/fixtures/communications_list.json").read_text("utf-8"))
    record = CommunicationDTO.model_validate(fixture["items"][0])
    assert record.current_version.version_no == 2
    assert [v.version_no for v in record.versions] == [1, 2]
    # Old versions keep their own content: append-only, never rewritten.
    assert record.versions[0].content != record.versions[1].content
    assert record.attachments[0].origin.value == "communication"
    assert record.attachments[0].parse_status.value == "parsed"
