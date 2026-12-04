"""Claim read shape plus M07-C dispose request/response schemas.

ClaimDTO remains the internal read model. ClaimDisposeIn implements the public
action-specific request union; ClaimDisposeOut matches the existing Claim
response contract without exposing resulting_assertion_id.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ArchiveValueIn(BaseModel):
    """Explicit final value for one archive; content is never a fallback."""

    model_config = ConfigDict(extra="forbid")

    value_text: str | None = Field(default=None, max_length=20000)
    value_number: Decimal | None = Field(
        default=None, max_digits=14, decimal_places=4
    )
    value_bool: bool | None = None
    value_unit: str | None = Field(default=None, max_length=16)

    @field_validator("value_number", mode="before")
    @classmethod
    def _number_not_string(cls, value: object) -> object:
        if isinstance(value, str):
            raise ValueError("value_number must be a JSON number")
        return value

    @model_validator(mode="after")
    def _one_value(self) -> "ArchiveValueIn":
        if sum(
            item is not None
            for item in (self.value_text, self.value_number, self.value_bool)
        ) != 1:
            raise ValueError("exactly one value field is required")
        return self


class ArchiveNewItemIn(BaseModel):
    """Metadata explicitly selected by the user for a new Item."""

    model_config = ConfigDict(extra="forbid")

    item_code: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=32)
    nature: str = Field(min_length=1, max_length=32)
    value_type: Literal["text", "number", "boolean", "enum"]
    unit: str | None = Field(default=None, max_length=16)
    condition_label: str | None = Field(default=None, max_length=200)
    group_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _group_requires_condition(self) -> "ArchiveNewItemIn":
        if self.group_id is not None and not self.condition_label:
            raise ValueError("condition_label is required when group_id is set")
        return self


class ArchiveDisposeIn(BaseModel):
    """Archive branch of POST /claims/{clid}/dispose."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["archive"]
    content: str | None = Field(default=None, max_length=20000)
    target_item_id: uuid.UUID | None = None
    new_item: ArchiveNewItemIn | None = None
    value: ArchiveValueIn
    expected_item_version: int | None = Field(default=None, ge=1)
    confirm_replace: bool = False

    @model_validator(mode="after")
    def _archive_rules(self) -> "ArchiveDisposeIn":
        if (self.target_item_id is None) == (self.new_item is None):
            raise ValueError("exactly one of target_item_id or new_item is required")
        if self.new_item is not None:
            if self.confirm_replace:
                raise ValueError("confirm_replace is invalid for a new item")
            if self.expected_item_version is not None:
                raise ValueError("expected_item_version is invalid for a new item")
            self._check_new_value_type()
        elif self.confirm_replace and self.expected_item_version is None:
            raise ValueError("expected_item_version is required when confirm_replace is true")
        return self

    def _check_new_value_type(self) -> None:
        assert self.new_item is not None
        kind = self.new_item.value_type
        if kind in {"text", "enum"} and self.value.value_text is None:
            raise ValueError("value_text is required for this value_type")
        if kind == "number" and self.value.value_number is None:
            raise ValueError("value_number is required for this value_type")
        if kind == "boolean" and self.value.value_bool is None:
            raise ValueError("value_bool is required for this value_type")
        if (
            self.new_item.unit is not None
            and self.value.value_unit is not None
            and self.new_item.unit != self.value.value_unit
        ):
            raise ValueError("new_item.unit and value.value_unit must match")


class OtherDisposeIn(BaseModel):
    """Non-archive actions keep the existing value/issue_id semantics."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["create_issue", "link_issue", "keep", "ignore"]
    content: str | None = None
    value: Any | None = None
    issue_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _action_rules(self) -> "OtherDisposeIn":
        if self.action == "link_issue":
            if self.issue_id is None:
                raise ValueError("issue_id is required for link_issue")
        elif self.issue_id is not None:
            raise ValueError("issue_id is only valid for link_issue")
        return self


ClaimDisposeIn = Annotated[
    Union[ArchiveDisposeIn, OtherDisposeIn],
    Field(discriminator="action"),
]


class ClaimDisposeOut(BaseModel):
    """Existing public Claim response, materialized for the dispose route."""

    id: uuid.UUID
    property_id: uuid.UUID
    claim_type: str
    content: str
    excerpt: str | None
    content_modified: bool
    disposition: str
    source_kind: str
    source_id: uuid.UUID
    resulting_item_id: uuid.UUID | None
    resulting_issue_id: uuid.UUID | None
    available_for_verification: bool
    target_item_code: str | None = None
    target_item_name: str | None = None
    condition_label: str | None = None
    agent_job_id: uuid.UUID | None = None
    created_at: datetime
    current_round: bool = True


class ClaimView(BaseModel):
    """One claim list item with round identity and D-100 eligibility."""

    id: uuid.UUID
    property_id: uuid.UUID
    claim_type: str
    content: str
    excerpt: str | None
    content_modified: bool
    disposition: str
    source_kind: str
    source_id: uuid.UUID
    resulting_item_id: uuid.UUID | None
    resulting_issue_id: uuid.UUID | None
    available_for_verification: bool
    target_item_code: str | None = None
    target_item_name: str | None = None
    condition_label: str | None = None
    agent_job_id: uuid.UUID | None = None
    created_at: datetime
    current_round: bool


class ClaimPage(BaseModel):
    items: list[ClaimView]
    total: int
    current_job_id: uuid.UUID | None = None


class ClaimEligibilityView(BaseModel):
    """D-100 information status; independent of any alignment match result."""

    claim_id: uuid.UUID
    participation: Literal["archive", "communication_claim", "none"]
    available_for_verification: bool
    excluded_hint: bool = False
    reason: str
    display_hint: str | None = None


class AvailableClaimView(BaseModel):
    """Current-round Claim plus its D-100 eligibility for downstream assembly.

    This reuses ClaimView and ClaimEligibilityView; it introduces no new
    eligibility or evidence-role enum.
    """

    claim: ClaimView
    eligibility: ClaimEligibilityView


class AlignmentCandidate(BaseModel):
    """One read-only Item suggestion; never an association decision."""

    item_id: uuid.UUID
    item_code: str | None = None
    name: str
    category: str
    nature: str
    value_type: str
    condition_label: str | None = None
    confirm_status: str
    has_open_difference: bool
    match_reasons: list[str]
    content_match: bool | None = None
    eligible_for_archive: bool


class ClaimAlignmentView(BaseModel):
    """ClaimAligner output. ``status`` is a match status, not eligibility."""

    claim_id: uuid.UUID
    source_kind: Literal["communication", "viewing_observation"]
    source_id: uuid.UUID
    eligibility: ClaimEligibilityView
    status: Literal["matched", "candidates", "ambiguous", "no_match", "not_eligible"]
    candidates: list[AlignmentCandidate]
    suggested_item_id: uuid.UUID | None = None
    reason: str | None = None


class ClaimDTO(BaseModel):
    """One ExtractedClaim as exposed to M07/M08 consumers."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    property_id: uuid.UUID
    source_type: str
    source_id: uuid.UUID
    claim_type: str
    content: str
    original_content: str | None = None
    excerpt: str
    locator: dict[str, Any] | None = None
    confidence: float | None = None
    uncertainty_note: str | None = None
    target_item_code: str | None = None
    target_item_name: str | None = None
    condition_label: str | None = None
    disposition: str
    resulting_item_id: uuid.UUID | None = None
    resulting_assertion_id: uuid.UUID | None = None
    resulting_issue_id: uuid.UUID | None = None
    agent_job_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_claim(cls, claim: object) -> "ClaimDTO":
        """Build from the ORM row, deriving the single source id."""
        source_id = claim.communication_version_id or claim.viewing_observation_id
        if source_id is None:
            raise ValueError("claim has no source carrier")
        return cls(
            id=claim.id,
            property_id=claim.property_id,
            source_type=claim.source_type,
            source_id=source_id,
            claim_type=claim.claim_type,
            content=claim.content,
            original_content=claim.original_content,
            excerpt=claim.excerpt,
            locator=claim.locator,
            confidence=float(claim.confidence) if claim.confidence is not None else None,
            uncertainty_note=claim.uncertainty_note,
            target_item_code=claim.target_item_code,
            target_item_name=claim.target_item_name,
            condition_label=claim.condition_label,
            disposition=claim.disposition,
            resulting_item_id=claim.resulting_item_id,
            resulting_assertion_id=claim.resulting_assertion_id,
            resulting_issue_id=claim.resulting_issue_id,
            agent_job_id=claim.agent_job_id,
            created_at=claim.created_at,
            updated_at=claim.updated_at,
        )
