"""Structured output for the four current agent tasks.

Material candidates stay as defined for extract_material. Claims and contract
items are appended from stage 3. Evidence checks, persistence, and confirmation
are outside this schema.
"""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)


def _require_non_blank(value: str) -> str:
    """Reject whitespace-only text without altering valid source text."""

    if not value.strip():
        raise ValueError("must contain non-whitespace characters")
    return value

_REQUIRED_CODE = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
_REQUIRED_NAME = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
_REQUIRED_CATEGORY = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)
]
_REQUIRED_NATURE = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)
]
_REQUIRED_EXCERPT = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)
]
_OPTIONAL_TEXT = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=20_000)
]
_OPTIONAL_UNIT = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=16)
]
_OPTIONAL_CONDITION = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=200)
]

_NUMERIC_14_4_LIMIT = Decimal("10000000000")


class CandidateValue(BaseModel):
    """Text, number, and unit carried together as one value.

    The constraints mirror the persistence boundary in
    ``archive.items_service._prepare_candidate`` and the ``numeric(14,4)``
    database columns. A value that validates here must not fail later only
    because it violates one of those limits.
    """

    model_config = ConfigDict(extra="forbid")

    text: _OPTIONAL_TEXT | None = None
    number: float | None = Field(default=None, allow_inf_nan=False)
    unit: _OPTIONAL_UNIT | None = None

    @model_validator(mode="after")
    def _value_must_be_present_and_storable(self) -> "CandidateValue":
        if self.number is None and not (self.text and self.text.strip()):
            raise ValueError("value requires non-empty text or number")
        if self.number is not None:
            number = Decimal(str(self.number))
            if not number.is_finite():
                raise ValueError("number must be finite")
            exponent = number.as_tuple().exponent
            if isinstance(exponent, int) and exponent < -4:
                raise ValueError("number supports at most four decimal places")
            if abs(number) >= _NUMERIC_14_4_LIMIT:
                raise ValueError("number exceeds the numeric(14,4) range")
        return self


class CandidateLocator(BaseModel):
    """Location attached to a candidate. This schema does not check the source text."""

    model_config = ConfigDict(extra="forbid")

    page: int | None = None
    char_start: int | None = None
    char_end: int | None = None


class MaterialCandidate(BaseModel):
    """One candidate from stage-3 extract_material output.

    Every bounded field matches the persistence limit. Required strings are
    stripped and rejected when blank, so a value accepted here cannot fail the
    service layer's ``_required`` check.
    """

    model_config = ConfigDict(extra="forbid")

    target_item_code: _REQUIRED_CODE
    name: _REQUIRED_NAME
    category: _REQUIRED_CATEGORY
    nature: _REQUIRED_NATURE
    value: CandidateValue
    excerpt: _REQUIRED_EXCERPT
    locator: CandidateLocator
    relation_to_existing: Literal["supplement", "conflict", "new", "uncertain"]
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    uncertainty_note: str
    condition_label: _OPTIONAL_CONDITION | None = None


class MaterialCandidates(BaseModel):
    """L1 object for extract_material."""

    model_config = ConfigDict(extra="forbid")

    candidates: list[MaterialCandidate]


class Claim(BaseModel):
    """One claim shared by extract_commitments and organize_observation.

    source_observation_id is caller-supplied metadata, not a model decision.
    It is excluded from model serialization so the LLM cannot generate or
    override it; the organize handler injects the trusted observation id.
    Required semantic fields reject whitespace-only values while preserving
    the original text (source excerpts must keep their exact characters).
    """

    model_config = ConfigDict(extra="forbid")

    claim_type: Literal["condition", "commitment", "open_question"]
    content: Annotated[str, AfterValidator(_require_non_blank)] = Field(
        min_length=1
    )
    excerpt: Annotated[str, AfterValidator(_require_non_blank)] = Field(
        min_length=1
    )
    locator: CandidateLocator
    relation_to_existing: Annotated[
        str, AfterValidator(_require_non_blank)
    ] = Field(min_length=1)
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
