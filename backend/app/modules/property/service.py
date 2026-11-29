"""Property business rules as pure functions (no database access).

M03 is a simple module with no state machine: any status may move to any
other, but only through PROP-04 and never through an automatic process
(01 doc §4.3). The contract rules that are expressible without a database:

1. creation has no status input — every property starts at to_learn;
2. abandoned/signed are excluded from NEW comparisons by default (M10
   judges at read time; historical results are never rewritten);
3. business facts (rent, deposit, ...) never live on the property row —
   they are information items in M04.

Database access and the PROP-05 aggregation wiring land together with the
properties migration (batch 0002).
"""

from app.modules.property.schemas import PropertyStatus

DEFAULT_STATUS = PropertyStatus.TO_LEARN


def enters_new_comparison(status: PropertyStatus) -> bool:
    """Whether a property joins newly generated comparisons by default.

    Contract/01 doc §4.3: abandoned/signed are excluded from new generations;
    the comparison module may still include them explicitly, and historical
    results are unaffected.
    """
    return status not in (PropertyStatus.ABANDONED, PropertyStatus.SIGNED)
