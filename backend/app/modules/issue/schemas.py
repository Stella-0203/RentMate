"""Issue module API schemas.

Shapes mirror API_CONTRACT_V1 §2.8/§3.10, ENUM_DICTIONARY_V1 §9, and the M09
module spec. The contract DTO exposes id/property_id/title/description/
status/links/logs only. The phase-4 `issues` table additionally has origin and
timestamps:
- `priority` is not part of the current phase-4 table or API contract; it is
  not carried by this module;
- `origin` is server-managed ('manual' for user-created issues; M07/M05/M08
  pass their own origin when they create issues);
- timestamps are omitted like PropertyDTO.

`label` on links is derived from the linked target at read time and is not
stored (phase-4 issue_links has no label column).
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class IssueStatus(StrEnum):
    """ENUM_DICTIONARY_V1 §9. Two terminals both entered from tracking;
    closed_unresolved != resolved (D-49: 关闭≠解决)."""

    TRACKING = "tracking"
    RESOLVED = "resolved"
    CLOSED_UNRESOLVED = "closed_unresolved"


class LinkTargetType(StrEnum):
    """ENUM_DICTIONARY_V1 §9: five link target kinds. The storage code is
    extracted_claim, NOT claim."""

    INFORMATION_ITEM = "information_item"
    MATERIAL = "material"
    VIEWING_RECORD = "viewing_record"
    EXTRACTED_CLAIM = "extracted_claim"
    VERIFICATION_ITEM = "verification_item"


class IssueCreate(BaseModel):
    """POST /properties/{pid}/issues body (ISSUE-02): title required,
    description optional."""

    title: str = Field(min_length=1, max_length=200)  # phase-4 column varchar(200)
    description: str | None = None


class IssueUpdate(BaseModel):
    """PATCH /issues/{iid} body (ISSUE-04): {status} only — the M09 spec
    defines no other updatable field."""

    status: IssueStatus


class LinkCreate(BaseModel):
    """POST /issues/{iid}/links body (ISSUE-06). Same-property validation and
    duplicate rejection live in the service/repo layers (tier 2)."""

    target_type: LinkTargetType
    target_id: UUID


class LogCreate(BaseModel):
    """POST /issues/{iid}/logs body (ISSUE-05). Append-only; OpenAPI sets a
    2000-character upper bound."""

    content: str = Field(min_length=1, max_length=2000)


class LinkDTO(BaseModel):
    """Contract §3.10: {target_type, target_id, label}."""

    model_config = ConfigDict(from_attributes=True)

    target_type: LinkTargetType
    target_id: UUID
    label: str


class IssueLogDTO(BaseModel):
    """Contract §3.10: {id, content, created_at}. id is bigserial per
    phase-4 §3.7.3, not a UUID."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    content: str
    created_at: datetime


class IssueDTO(BaseModel):
    """GET /properties/{pid}/issues item and GET /issues/{iid} response.
    Contract §3.10: no timestamps, no priority, no origin on the API."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    property_id: UUID
    title: str
    description: str | None = None
    status: IssueStatus
    links: list[LinkDTO] = Field(default_factory=list)
    logs: list[IssueLogDTO] = Field(default_factory=list)


# --- ORM -> API conversion -------------------------------------------------
# ``label`` is derived at read time (issue_links has no label column).


def _target_label(db: object, target_type: LinkTargetType, target_id: UUID) -> str:
    from sqlalchemy import select

    if target_type is LinkTargetType.INFORMATION_ITEM:
        from app.modules.archive.item_models import InformationItem

        row = db.scalar(select(InformationItem).where(InformationItem.id == target_id))
        if row is not None:
            return row.name or str(target_id)
    elif target_type is LinkTargetType.MATERIAL:
        from app.modules.archive.models import Material

        row = db.scalar(select(Material).where(Material.id == target_id))
        if row is not None:
            return row.title
    elif target_type is LinkTargetType.EXTRACTED_CLAIM:
        from app.modules.extraction.models import ExtractedClaim

        row = db.scalar(select(ExtractedClaim).where(ExtractedClaim.id == target_id))
        if row is not None:
            content = (row.content or row.excerpt or "").strip()
            if content:
                return content if len(content) <= 80 else content[:80] + "…"
    return str(target_id)


def link_dto(db: object, row: object) -> LinkDTO:
    return LinkDTO(
        target_type=LinkTargetType(row.target_type),
        target_id=row.target_id,
        label=_target_label(db, LinkTargetType(row.target_type), row.target_id),
    )


def issue_log_dto(row: object) -> IssueLogDTO:
    return IssueLogDTO(id=row.id, content=row.content, created_at=row.created_at)


def issue_dto(db: object, row: object, *, links: list, logs: list) -> IssueDTO:
    return IssueDTO(
        id=row.id,
        property_id=row.property_id,
        title=row.title,
        description=row.description,
        status=IssueStatus(row.status),
        links=[link_dto(db, item) for item in links],
        logs=[issue_log_dto(item) for item in logs],
    )
