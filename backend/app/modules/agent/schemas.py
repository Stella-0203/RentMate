"""Structured output for the four current agent tasks.

Material candidates stay as defined for extract_material. Claims and contract
items are appended from stage 3. Evidence checks, persistence, and confirmation
are outside this schema.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CandidateValue(BaseModel):
    """Text, number, and unit carried together as one value."""

    model_config = ConfigDict(extra="forbid")

    text: str | None = None
    number: float | None = None
    unit: str | None = None


class CandidateLocator(BaseModel):
    """Location attached to a candidate. This schema does not check the source text."""

    model_config = ConfigDict(extra="forbid")

    page: int | None = None
    char_start: int | None = None
    char_end: int | None = None


class MaterialCandidate(BaseModel):
    """One candidate from stage-3 extract_material output."""

    model_config = ConfigDict(extra="forbid")

    target_item_code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: str = Field(min_length=1)
    nature: str = Field(min_length=1)
    value: CandidateValue
    excerpt: str = Field(min_length=1)
    locator: CandidateLocator
    relation_to_existing: Literal["supplement", "conflict", "new", "uncertain"]
    confidence: float
    uncertainty_note: str
    condition_label: str | None = None


class MaterialCandidates(BaseModel):
    """L1 object for extract_material."""

    model_config = ConfigDict(extra="forbid")

    candidates: list[MaterialCandidate]


class Claim(BaseModel):
    """One claim shared by extract_commitments and organize_observation.

    source_observation_id is caller-supplied metadata, not a model decision.
    It is excluded from model serialization so the LLM cannot generate or
    override it; the organize handler injects the trusted observation id.
    """

    model_config = ConfigDict(extra="forbid")

    claim_type: Literal["condition", "commitment", "open_question"]
    content: str = Field(min_length=1)
    excerpt: str = Field(min_length=1)
    locator: CandidateLocator
    relation_to_existing: str = Field(min_length=1)
    confidence: float
    uncertainty_note: str
    # Optional alignment hints. They are suggestions for later M07 alignment,
    # never a confirmed association. Omit null values from result_json so old
    # stored claims keep their existing shape.
    target_item_code: str | None = Field(
        default=None,
        max_length=64,
        exclude_if=lambda value: value is None,
        description="Suggested catalog item code; null when not reliably known.",
    )
    target_item_name: str | None = Field(
        default=None,
        max_length=120,
        exclude_if=lambda value: value is None,
        description="Suggested item name when no reliable code is available.",
    )
    condition_label: str | None = Field(
        default=None,
        max_length=200,
        exclude_if=lambda value: value is None,
        description="Suggested applicable condition; null when not reliably known.",
    )
    source_observation_id: UUID | None = Field(
        default=None,
        exclude=True,
        description="Caller-supplied viewing observation id; never model-generated.",
    )


class Claims(BaseModel):
    """L1 object for commitment extraction and observation organizing."""

    model_config = ConfigDict(extra="forbid")

    claims: list[Claim]


class ContractItem(BaseModel):
    """One of the ten contract items. item_code stays an open string."""

    model_config = ConfigDict(extra="forbid")

    item_code: str = Field(min_length=1)
    found: bool
    excerpt: str | None = None
    locator: CandidateLocator | None = None
    value_hint: str | None = None

    @model_validator(mode="after")
    def excerpt_matches_found(self) -> "ContractItem":
        present = bool(self.excerpt and self.excerpt.strip())
        if self.found and not present:
            raise ValueError("found=true requires an excerpt")
        if not self.found and present:
            raise ValueError("found=false must not include an excerpt")
        return self


class ContractItems(BaseModel):
    """L1 object for extract_contract_items. Exactly ten items."""

    model_config = ConfigDict(extra="forbid")

    items: list[ContractItem] = Field(min_length=10, max_length=10)
