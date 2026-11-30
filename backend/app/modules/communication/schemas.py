"""Communication module API schemas.

Shapes mirror API_OPENAPI_V1.yaml (the machine-readable contract): the
Communication schema (lines 358-386), POST /properties/{pid}/communications,
and POST /communications/{cid}/versions, cross-checked against
API_CONTRACT_V1 §2.7/§3.9 and mock/fixtures/communications_list.json.

Resolved 2026-11-29 (lead decision): the database converges to the frozen
API semantics — communication_records keeps a single nullable `counterparty`
string (the phase-4 counterpart_name/counterpart_role split had no confirmed
requirement behind it), and `channel` is optional/nullable in both API and
database. The API layer needed no change; the migration owner applies the
phase-4 column definition change.

MaterialDTO is imported from the M04 archive module, the single authoritative
definition; this module no longer redefines it (lead review 2026-11-29:
remove the duplicate MaterialDTO / MaterialOrigin / ParseStatus). The material
origin and parse-status value sets live in app.db.checks
(MATERIAL_ORIGINS / MATERIAL_PARSE_STATUSES), per ENUM_DICTIONARY_V1.
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.archive.schemas import MaterialDTO  # M04 authoritative definition


class Channel(StrEnum):
    """Contract §3.9. Nullable on the API; the phase-4 column is NOT NULL."""

    WECHAT = "wechat"
    PHONE = "phone"
    OFFLINE = "offline"
    OTHER = "other"


class CommunicationCreate(BaseModel):
    """POST /properties/{pid}/communications body (OpenAPI lines 1453-1467).

    occurred_at + content are required; content is 1-20000 chars (the 20000
    bound comes from OpenAPI, the non-empty bound from the M06 spec §8
    "正文空或超长 422"). version_no is server-managed: v1 is created
    automatically.
    """

    occurred_at: datetime
    counterparty: str | None = None
    channel: Channel | None = None
    content: str = Field(min_length=1, max_length=20000)
    attachment_material_ids: list[UUID] = Field(default_factory=list)


class VersionCreate(BaseModel):
    """POST /communications/{cid}/versions body (OpenAPI lines 1487-1495).

    Appending a version carries content only — no version_no, no metadata
    edits; the server assigns version_no = current + 1.
    """

    content: str = Field(min_length=1, max_length=20000)


class VersionDTO(BaseModel):
    """One immutable version (contract §3.9: versions are append-only)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version_no: int = Field(ge=1)
    content: str
    created_at: datetime


class CommunicationDTO(BaseModel):
    """GET /properties/{pid}/communications item and GET /communications/{cid}
    response. Contract §3.9 + communications_list.json fixture."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    property_id: UUID
    occurred_at: datetime
    counterparty: str | None = None
    channel: Channel | None = None
    current_version: VersionDTO
    versions: list[VersionDTO]
    attachments: list[MaterialDTO] = Field(default_factory=list)
