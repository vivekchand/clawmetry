"""Convert a stored timestamp to OTLP ``timeUnixNano``, exactly.

Stored event and session times are ISO-8601 strings; older rows and some
callers carry a numeric epoch. Both pull-export mappers in
``routes/otel_export.py`` go through :func:`to_unix_nano` so they agree.

Pure integer arithmetic: multiplying a float by 1e9 rounds (a ``.342000``
second came out as ``...342000128``), and ``datetime.timestamp()`` reads a
timezone-less value as local time although the daemon writes naive UTC.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

_NS = 1_000_000_000
_MAX_NS = 2 ** 63 - 1
_EPOCH = datetime(1970, 1, 1)

_ISO = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2}(?::\d{2})?)"
    r"(?:[.,](\d{1,9}))?\s*([Zz]|[+-]\d{2}(?::?\d{2})?)?$"
)
_NUMBER = re.compile(r"^\d{1,25}(?:\.\d{1,18})?$")

# The unit of a numeric epoch, by magnitude: below 1e11 is seconds, then
# milliseconds, microseconds and nanoseconds. Results past int64
# nanoseconds (the year 2262) are rejected below.
_UNIT_NS = ((10 ** 11, _NS), (10 ** 14, 1_000_000), (10 ** 17, 1_000), (10 ** 20, 1))


def _from_number(number: Decimal) -> Optional[int]:
    if not number.is_finite() or number <= 0:
        return None
    for ceiling, factor in _UNIT_NS:
        if number < ceiling:
            nanos = int(number * factor)
            return nanos if 0 < nanos <= _MAX_NS else None
    return None


def _from_iso(text: str) -> Optional[int]:
    match = _ISO.match(text)
    if not match:
        return None
    date, clock, fraction, zone = match.groups()
    try:
        moment = datetime.fromisoformat(date + "T" + clock)
    except ValueError:
        return None
    delta = moment - _EPOCH
    seconds = delta.days * 86400 + delta.seconds
    if zone and zone not in ("Z", "z"):
        hours, minutes = int(zone[1:3]), int(zone[-2:]) if len(zone) > 3 else 0
        if hours > 23 or minutes > 59:
            return None
        offset = hours * 3600 + minutes * 60
        seconds -= offset if zone[0] == "+" else -offset
    nanos = seconds * _NS + (int(fraction.ljust(9, "0")) if fraction else 0)
    return nanos if 0 < nanos <= _MAX_NS else None


def to_unix_nano(value) -> Optional[int]:
    """Nanoseconds since the Unix epoch, or ``None`` when the time is unknown.

    Accepts ISO-8601 with ``Z`` or an offset (a value with neither is UTC)
    and a numeric epoch in seconds, milliseconds, microseconds or
    nanoseconds, told apart by magnitude. Never raises.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, int):
            return _from_number(Decimal(value))
        if isinstance(value, float):
            return _from_number(Decimal(repr(value)))
        if isinstance(value, str):
            text = value.strip()
            if _NUMBER.match(text):
                return _from_number(Decimal(text))
            return _from_iso(text)
    except (InvalidOperation, ValueError, OverflowError, ArithmeticError):
        return None
    return None
