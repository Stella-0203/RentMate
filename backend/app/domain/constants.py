"""Formal information item catalog constants.

The catalog is an application constant, not a database table. The three codes
below are the frozen formal entries for M10 Alpha. Custom item codes remain
allowed and are appended to the catalog at context-build time.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class FormalItemDefinition:
    item_code: str
    name: str
    category: str
    nature: str
    value_type: str


FORMAL_ITEM_CATALOG: tuple[FormalItemDefinition, ...] = (
    FormalItemDefinition(
        item_code="rent_monthly",
        name="月租金",
        category="cost",
        nature="fact",
        value_type="number",
    ),
    FormalItemDefinition(
        item_code="deposit_amount",
        name="押金",
        category="cost",
        nature="fact",
        value_type="number",
    ),
    FormalItemDefinition(
        item_code="payment_terms",
        name="付款方式",
        category="cost",
        nature="fact",
        value_type="text",
    ),
)

__all__ = ["FormalItemDefinition", "FORMAL_ITEM_CATALOG"]
