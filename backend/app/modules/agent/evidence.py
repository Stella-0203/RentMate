"""Pure excerpt check for structured agent output.

A kept excerpt is the stripped text as a literal substring of the source.
Blank excerpts are dropped. This module does not fold case, collapse internal
whitespace, or accept a near match. It does not touch the database.
"""

from dataclasses import dataclass

from app.modules.agent.schemas import (
    Claims,
    ContractItem,
    ContractItems,
    MaterialCandidates,
)

ValidatedOutput = MaterialCandidates | Claims | ContractItems


@dataclass(frozen=True)
class EvidenceResult:
    """Filtered output and how many excerpts were rejected."""

    output: ValidatedOutput
    dropped: int


def excerpt_located(source: str, excerpt: str) -> bool:
    """Return whether the stripped excerpt occurs literally in the source."""

    needle = excerpt.strip()
    if not needle:
        return False
    return needle in source


def filter_evidence(output: ValidatedOutput, source: str) -> EvidenceResult:
    """Drop excerpts that are not in the source. An empty remainder stays valid.

    Contract results stay ten items. A found item whose excerpt is missing
    becomes found=false with the excerpt cleared, and counts as dropped.
    """

    if isinstance(output, MaterialCandidates):
        kept = [item for item in output.candidates if excerpt_located(source, item.excerpt)]
        return EvidenceResult(
            MaterialCandidates(candidates=kept),
            len(output.candidates) - len(kept),
        )
    if isinstance(output, Claims):
        kept = [item for item in output.claims if excerpt_located(source, item.excerpt)]
        return EvidenceResult(Claims(claims=kept), len(output.claims) - len(kept))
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
    return EvidenceResult(ContractItems(items=kept), dropped)
