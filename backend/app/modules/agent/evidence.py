"""Pure excerpt check and deterministic source location for structured agent output.

A kept excerpt must contain every non-whitespace character of the source quote,
in the same order. Only formatting whitespace is ignored: line breaks, tabs and
runs of spaces do not have to match. Case, digits, words, punctuation and
character order are never normalized, and near matches are rejected. This
module does not touch the database.

Locator contract
----------------
``char_start`` and ``char_end`` are zero-based Unicode code point offsets into
the exact evidence source string, with an exclusive end:
``source[char_start:char_end]`` is the excerpt (or its whitespace-equivalent
span).  Model-provided character offsets are never trusted as-is: they are
replaced from the source when the excerpt has one reliable location, and
cleared when the source cannot be determined.  ``page`` is preserved unchanged.

Python strings index code points while JavaScript strings index UTF-16 code
units.  Frontend code that slices non-BMP source text must convert these
code point offsets to UTF-16 boundaries before slicing.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.modules.agent.schemas import (
    CandidateLocator,
    Claims,
    ContractItem,
    ContractItems,
    MaterialCandidates,
)

ValidatedOutput = MaterialCandidates | Claims | ContractItems

_WHITESPACE = re.compile(r"\s+")
_WHITESPACE_CHAR = re.compile(r"\s")


@dataclass(frozen=True)
class EvidenceResult:
    """Filtered output and how many excerpts were rejected."""

    output: ValidatedOutput
    dropped: int
    drop_reasons: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class _Span:
    """Half-open source span in Unicode code point offsets."""

    start: int
    end: int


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


def _hint_span(locator: CandidateLocator | None, source: str) -> _Span | None:
    if locator is None:
        return None
    start = locator.char_start
    end = locator.char_end
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
    ):
        return None
    if start < 0 or end <= start or end > len(source):
        return None
    return _Span(start, end)


def _is_exact_hint(source: str, hint: _Span | None, needle: str) -> bool:
    return hint is not None and source[hint.start : hint.end] == needle


def _is_normalized_hint(source: str, hint: _Span | None, normalized: str) -> bool:
    if hint is None:
        return False
    segment = source[hint.start : hint.end]
    if not segment:
        return False
    if _WHITESPACE_CHAR.match(segment[0]) or _WHITESPACE_CHAR.match(segment[-1]):
        return False
    return _without_whitespace(segment) == normalized


def _exact_span(source: str, needle: str, hint: _Span | None) -> tuple[bool, _Span | None]:
    """Return (found, span). A duplicated needle keeps the span only when the
    model hint exactly delimits one occurrence in the source."""

    first = source.find(needle)
    if first < 0:
        return False, None
    second = source.find(needle, first + 1)
    if second < 0:
        return True, _Span(first, first + len(needle))
    if _is_exact_hint(source, hint, needle):
        return True, hint
    return True, None


def _normalized_span(source: str, needle: str, hint: _Span | None) -> _Span | None:
    """Map a whitespace-normalized match back to original source offsets.

    Only a unique match is chosen. For repeated matches the model hint is used
    only when it tightly delimits one valid normalized occurrence; otherwise no
    location is returned instead of picking the first occurrence.
    """

    chars: list[str] = []
    origins: list[int] = []
    for index, char in enumerate(source):
        if _WHITESPACE_CHAR.match(char) is None:
            chars.append(char)
            origins.append(index)
    normalized_source = "".join(chars)
    normalized_needle = _without_whitespace(needle)
    if not normalized_needle:
        return None
    first = normalized_source.find(normalized_needle)
    if first < 0:
        return None
    second = normalized_source.find(normalized_needle, first + 1)
    if second < 0:
        start = origins[first]
        end = origins[first + len(normalized_needle) - 1] + 1
        return _Span(start, end)
    if _is_normalized_hint(source, hint, normalized_needle):
        return hint
    return None


def locate_span(
    source: str,
    excerpt: str,
    locator: CandidateLocator | None = None,
) -> _Span | None:
    """Return the verified half-open span for an excerpt, or None.

    Exact matches win. If the exact excerpt doesn't occur, the existing
    whitespace-insensitive rule is used and mapped back to real source offsets.
    Model offsets are only used to disambiguate duplicate matches after the
    source slice itself is verified.
    """

    needle = excerpt.strip()
    if not needle:
        return None
    hint = _hint_span(locator, source)
    found, span = _exact_span(source, needle, hint)
    if found:
        return span
    return _normalized_span(source, needle, hint)


def resolve_locator(
    locator: CandidateLocator,
    source: str,
    excerpt: str,
) -> CandidateLocator:
    """Return a locator whose character offsets are verified against the source.

    The ``page`` value is preserved. Character offsets are cleared (not left
    with model estimates) when no unique, mappable location exists.
    """

    span = locate_span(source, excerpt, locator)
    return CandidateLocator(
        page=locator.page,
        char_start=None if span is None else span.start,
        char_end=None if span is None else span.end,
    )


def resolve_optional_locator(
    locator: CandidateLocator | None,
    source: str,
    excerpt: str,
) -> CandidateLocator | None:
    """Verify an optional contract locator while keeping its optional shape."""

    if locator is None:
        span = locate_span(source, excerpt, None)
        if span is None:
            return None
        return CandidateLocator(char_start=span.start, char_end=span.end)
    return resolve_locator(locator, source, excerpt)


def filter_evidence(
    output: ValidatedOutput,
    source: str,
    *,
    preserve_locators: bool = False,
) -> EvidenceResult:
    """Drop excerpts that are not in the source. An empty remainder stays valid.

    Located candidate/claim/contract locators are replaced with source-verified
    values unless ``preserve_locators`` is True (used when a handler already
    resolved locators against a narrower source such as one viewing observation).
    Contract results stay ten items. A found item whose excerpt is missing
    becomes found=false with the excerpt cleared, and counts as dropped.
    """

    if isinstance(output, MaterialCandidates):
        kept = []
        for item in output.candidates:
            if not excerpt_located(source, item.excerpt):
                continue
            if not preserve_locators:
                item = item.model_copy(
                    update={"locator": resolve_locator(item.locator, source, item.excerpt)}
                )
            kept.append(item)
        dropped = len(output.candidates) - len(kept)
        return EvidenceResult(
            MaterialCandidates(candidates=kept),
            dropped,
            {"excerpt_not_located": dropped} if dropped else {},
        )
    if isinstance(output, Claims):
        kept = []
        for item in output.claims:
            if not excerpt_located(source, item.excerpt):
                continue
            if not preserve_locators:
                item = item.model_copy(
                    update={"locator": resolve_locator(item.locator, source, item.excerpt)}
                )
            kept.append(item)
        dropped = len(output.claims) - len(kept)
        return EvidenceResult(
            Claims(claims=kept),
            dropped,
            {"excerpt_not_located": dropped} if dropped else {},
        )
    return _filter_contract(output, source, preserve_locators=preserve_locators)


def _filter_contract(
    output: ContractItems,
    source: str,
    *,
    preserve_locators: bool = False,
) -> EvidenceResult:
    kept: list[ContractItem] = []
    dropped = 0
    for item in output.items:
        if not item.found:
            kept.append(item)
            continue
        if item.excerpt is not None and excerpt_located(source, item.excerpt):
            if not preserve_locators:
                locator = resolve_optional_locator(item.locator, source, item.excerpt)
                item = item.model_copy(update={"locator": locator})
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
