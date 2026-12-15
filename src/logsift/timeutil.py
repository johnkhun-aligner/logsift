"""Finding and parsing timestamps in log records."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from .values import MISSING, as_number, lookup, parse_duration

TIME_KEYS = ("ts", "time", "timestamp", "@timestamp", "t", "date", "datetime")

_ISO = re.compile(
    r"(?P<date>\d{4}-\d\d-\d\d)[T ](?P<clock>\d\d:\d\d(?::\d\d)?)"
    r"(?:[.,](?P<frac>\d+))?\s*(?P<tz>Z|z|[+-]\d\d:?\d\d)?"
)


def _from_epoch(number: float) -> datetime | None:
    # Guess the unit from the magnitude: seconds, ms, us or ns since 1970.
    magnitude = abs(number)
    if magnitude >= 1e17:
        number /= 1e9
    elif magnitude >= 1e14:
        number /= 1e6
    elif magnitude >= 1e11:
        number /= 1e3
    try:
        return datetime.fromtimestamp(number, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def parse_timestamp(value: Any) -> datetime | None:
    """Parse an ISO 8601 string or a Unix epoch into an aware UTC datetime.

    Timestamps without a zone are taken as UTC.
    """
    if value is MISSING or value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _from_epoch(float(value))
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        return _from_epoch(float(text))
    except ValueError:
        pass
    match = _ISO.fullmatch(text)
    if not match:
        return None
    clock = match["clock"] if match["clock"].count(":") == 2 else match["clock"] + ":00"
    frac = (match["frac"] or "")[:6].ljust(6, "0")
    tz = match["tz"] or "+00:00"
    if tz in ("Z", "z"):
        tz = "+00:00"
    elif ":" not in tz:
        tz = tz[:3] + ":" + tz[3:]
    try:
        parsed = datetime.fromisoformat(f"{match['date']}T{clock}.{frac}{tz}")
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


def record_time(fields: dict, key: str | None = None) -> datetime | None:
    """The record's timestamp, from ``key`` or the first common time field."""
    if key:
        return parse_timestamp(lookup(fields, key))
    for candidate in TIME_KEYS:
        if candidate in fields:
            parsed = parse_timestamp(fields[candidate])
            if parsed is not None:
                return parsed
    return None


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """Parse a ``--since``/``--until`` argument.

    Accepts ``now``, a duration meaning "that long ago" (``15m``, ``2h``,
    ``1d12h``) or an absolute timestamp.
    """
    now = now or datetime.now(timezone.utc)
    text = text.strip()
    if text.lower() == "now":
        return now
    ago = parse_duration(text)
    if ago is not None:
        return now - timedelta(seconds=ago)
    if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
        text += "T00:00:00"
    parsed = parse_timestamp(text) if as_number(text) is None else None
    if parsed is None:
        raise ValueError(
            f"cannot read time {text!r}; use a duration like 15m or a timestamp "
            "like 2026-03-01T10:00:00Z"
        )
    return parsed


def floor_time(moment: datetime, seconds: float) -> datetime:
    """Round ``moment`` down to a multiple of ``seconds`` since the epoch."""
    if seconds <= 0:
        raise ValueError("bucket size must be positive")
    epoch = moment.timestamp()
    return datetime.fromtimestamp(epoch - (epoch % seconds), tz=timezone.utc)
