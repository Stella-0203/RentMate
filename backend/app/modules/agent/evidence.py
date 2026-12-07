"""Pure excerpt check for structured agent output.

A kept excerpt must contain every non-whitespace character of the source quote,
in the same order. Only formatting whitespace is ignored: line breaks, tabs and
runs of spaces do not have to match. Case, digits, words, punctuation and
character order are never normalized, and near matches are rejected. This
module does not touch the database.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.modules.agent.schemas import (
    Claims,
    ContractItem,
    ContractItems,
    MaterialCandidates,
)

ValidatedOutput = MaterialCandidates | Claims | ContractItems

_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class EvidenceResult:
    """Filtered output and how many excerpts were rejected."""

    output: ValidatedOutput
    dropped: int
    drop_reasons: Mapping[str, int] = field(default_factory=dict)


def _without_whitespace(text: str) -> str:
    """Remove whitespace only; every non-whitespace character is preserved."""

    return _WHITESPACE.sub("", text)


def excerpt_located(source: str, excerpt: str) -> bool:
    """Return whether the excerpt matches the source except for whitespace.

    The matched text must keep all non-whitespace characters in their original
    order. No case folding, punctuation folding, full-width conversion or fuzzy
    matching is applied.
    """

    needle = excerpt.strip()
    if not needle:
        return False
    return _without_whitespace(needle) in _without_whitespace(source)


def filter_evidence(output: ValidatedOutput, source: str) -> EvidenceResult:
    """Drop excerpts that are not in the source. An empty remainder stays valid.

    Contract results stay ten items. A found item whose excerpt is missing
    becomes found=false with the excerpt cleared, and counts as dropped.
    """

    if isinstance(output, MaterialCandidates):
        kept = [item for item in output.candidates if excerpt_located(source, item.excerpt)]
        dropped = len(output.candidates) - len(kept)
        return EvidenceResult(
            MaterialCandidates(candidates=kept),
            dropped,
            {"excerpt_not_located": dropped} if dropped else {},
        )
    if isinstance(output, Claims):
        kept = [item for item in output.claims if excerpt_located(source, item.excerpt)]
        dropped = len(output.claims) - len(kept)
        return EvidenceResult(
            Claims(claims=kept),
            dropped,
            {"excerpt_not_located": dropped} if dropped else {},
        )
    return _filter_contract(output, source)


def _filter_contract(output: ContractItems, source: str) -> EvidenceResult:
    kept: list[ContractItem] = []
    dropped = 0
    for item in output.items:
        if not item.found:
            kept.append(item)
            continue
        if item.excerpt is not None and excerpt_located(source, item.excerpt):
            kept.append(item)
            continue
        dropped += 1
        kept.append(
            item.model_copy(update={"found": False, "excerpt": None, "locator": None, "value_hint": None})
        )
    return EvidenceResult(
        ContractItems(items=kept),
        dropped,
        {"excerpt_not_located": dropped} if dropped else {},
    )
