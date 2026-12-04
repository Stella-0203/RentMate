"""M08 API request/response models.

Evidence has only participating roles: archive and communication_claim.
Unlinked eligible claims are task-level, never copied into ten item rows.
The service layer owns business rules; these models only validate the HTTP
boundary and shape responses.
"""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class EvidenceView(BaseModel):
    role: Literal["archive", "communication_claim"]
    claim_id: uuid.UUID | None = None
    excerpt: str | None = None
    label: str | None = None


class UnlinkedClaimView(BaseModel):
    claim_id: uuid.UUID
    claim_type: str
    content: str
    excerpt: str
    target_item_code: str | None = None
    target_item_name: str | None = None
    condition_label: str | None = None
    source_kind: str
    source_id: uuid.UUID
    participation: str
    label: str
    reason: str


class VerificationItemView(BaseModel):
    id: uuid.UUID
    item_code: str
    found: bool
    excerpt: str | None = None
    locator: dict[str, Any] | None = None
    archive_link_status: Literal["linked", "unlinked"]
    archive_value: str | None = None
    archive_item_id: uuid.UUID | None = None
    evidence: list[EvidenceView]
    text_match: Literal["match", "mismatch", "undetermined"] | None = None
    disposition: str
    disposition_note: str | None = None
    manual_excerpt: str | None = None
    display_hint: str | None = None


class VerificationTaskView(BaseModel):
    id: uuid.UUID
    property_id: uuid.UUID
    material_id: uuid.UUID
    status: Literal["processing", "completed", "closed"]
    closed_reason: str | None
    supersedes_task_id: uuid.UUID | None
    items: list[VerificationItemView]
    unlinked_claims: list[UnlinkedClaimView]


class VerificationTaskSummaryView(BaseModel):
    id: uuid.UUID
    material_id: uuid.UUID
    status: Literal["processing", "completed", "closed"]
    closed_reason: str | None
    supersedes_task_id: uuid.UUID | None


class VerificationTaskList(BaseModel):
    items: list[VerificationTaskSummaryView]


class VerificationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    material_id: uuid.UUID


class VerificationCreateResponse(BaseModel):
    verification_id: uuid.UUID
    job_id: uuid.UUID
    replayed: bool


class DispositionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["accept", "modify", "ignore", "manual"]
    excerpt: str | None = None
    note: str | None = None


class ArchiveLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archive_item_id: uuid.UUID


class VerificationFinding(BaseModel):
    """One Agent result after M11 L1/L2 and M08 callback mapping."""

    model_config = ConfigDict(extra="forbid")

    item_code: str
    found: bool
    excerpt: str | None = None
    locator: dict[str, Any] | None = None
