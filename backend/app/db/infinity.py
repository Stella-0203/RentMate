"""PostgreSQL timestamptz infinity for Psycopg 3.

Psycopg 3.3 raises DataError when it loads the timestamp special value
``infinity``, because Python datetime has no equivalent. Sessions with no
absolute TTL store that special value. The loader below returns a sentinel
instead of datetime.max, and the dumper writes the sentinel back as infinity.
Finite timestamps still use Psycopg's own datetime loader and dumper.
"""

from datetime import datetime

from psycopg.adapt import Dumper, Loader
from psycopg.pq import Format
from psycopg.types.datetime import TimestamptzBinaryLoader, TimestamptzLoader

_TIMESTAMPTZ_OID = 1184
_POSITIVE_INFINITY_BINARY = (2**63 - 1).to_bytes(8, "big", signed=False)


class TimestamptzInfinity:
    """The PostgreSQL timestamptz value ``infinity``, not a civil datetime."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "infinity"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TimestamptzInfinity)

    def __hash__(self) -> int:
        return hash(TimestamptzInfinity)


POSITIVE_INFINITY = TimestamptzInfinity()


class _TextLoader(TimestamptzLoader):
    def load(self, data: bytes) -> datetime | TimestamptzInfinity:
        if bytes(data) == b"infinity":
            return POSITIVE_INFINITY
        return super().load(data)


class _BinaryLoader(TimestamptzBinaryLoader):
    format = Format.BINARY

    def load(self, data: bytes) -> datetime | TimestamptzInfinity:
        if bytes(data) == _POSITIVE_INFINITY_BINARY:
            return POSITIVE_INFINITY
        return super().load(data)


class _InfinityDumper(Dumper):
    oid = _TIMESTAMPTZ_OID

    def dump(self, obj: TimestamptzInfinity) -> bytes:
        return b"infinity"


def register_timestamptz_infinity(connection: object) -> None:
    """Register infinity adapters on one Psycopg connection."""

    adapters = getattr(connection, "adapters", None)
    if adapters is None:
        raise TypeError("PostgreSQL connection does not expose Psycopg adapters")
    adapters.register_loader("timestamptz", _TextLoader)
    adapters.register_loader("timestamptz", _BinaryLoader)
    adapters.register_dumper(TimestamptzInfinity, _InfinityDumper)
