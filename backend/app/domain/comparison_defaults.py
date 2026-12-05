"""Frozen default comparison dimensions for M10 Alpha.

P-1 keeps two default dimensions per comparison plan. ``payment_terms`` remains
an optional catalog code but is never added to a new plan automatically.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class DefaultComparisonDimension:
    name: str
    item_code: str


DEFAULT_COMPARISON_DIMENSIONS: tuple[DefaultComparisonDimension, ...] = (
    DefaultComparisonDimension(name="租金", item_code="rent_monthly"),
    DefaultComparisonDimension(name="押金", item_code="deposit_amount"),
)

__all__ = ["DefaultComparisonDimension", "DEFAULT_COMPARISON_DIMENSIONS"]
