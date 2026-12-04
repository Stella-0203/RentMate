"""Fixed ten verification items and snapshot versions.

The item codes are the closed M08 namespace. They are not the open M04
``information_items.item_code`` namespace and must not be used to infer
semantic equivalence.
"""

from dataclasses import dataclass

SNAPSHOT_VERSION = 1
UNLINKED_CLAIM_SNAPSHOT_VERSION = 1


@dataclass(frozen=True)
class VerificationItemDefinition:
    item_code: str
    name: str


VERIFICATION_ITEMS: tuple[VerificationItemDefinition, ...] = (
    VerificationItemDefinition("rent", "租金"),
    VerificationItemDefinition("deposit", "押金"),
    VerificationItemDefinition("payment_cycle", "支付周期"),
    VerificationItemDefinition("other_fees", "其他费用"),
    VerificationItemDefinition("lease_term", "租期"),
    VerificationItemDefinition("handover", "交付条件"),
    VerificationItemDefinition("repair", "维修责任"),
    VerificationItemDefinition("usage_limit", "使用限制"),
    VerificationItemDefinition("early_exit", "退租条件"),
    VerificationItemDefinition("deposit_refund", "押金退还"),
)

VERIFICATION_ITEM_CODES: tuple[str, ...] = tuple(
    item.item_code for item in VERIFICATION_ITEMS
)

__all__ = [
    "SNAPSHOT_VERSION",
    "UNLINKED_CLAIM_SNAPSHOT_VERSION",
    "VERIFICATION_ITEMS",
    "VERIFICATION_ITEM_CODES",
    "VerificationItemDefinition",
]
