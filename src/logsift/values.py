"""Helpers for reading values out of parsed log records.

Log fields arrive as whatever the producer wrote: JSON numbers, strings that
look like numbers, durations such as ``"250ms"``, nested objects. These helpers
give the rest of logsift one consistent way to look fields up, turn them into
text and turn them into numbers.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any


class _Missing:
    """Sentinel for a field that is not present in a record."""

    _instance: "_Missing | None" = None

    def __new__(cls) -> "_Missing":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING: Any = _Missing()


def lookup(record: dict, path: str) -> Any:
    """Return the value at ``path`` in ``record``, or ``MISSING``.

    A key that literally contains dots wins over a nested path, so a record
    ``{"http.status": 200}`` and a record ``{"http": {"status": 200}}`` both
    answer ``lookup(r, "http.status")``. Numeric path parts index into lists.
    """
    if path in record:
        return record[path]
    current: Any = record
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return MISSING
    return current


def to_text(value: Any) -> str:
    """Render a field value the way a user would type it in a query."""
    if isinstance(value, str):
        return value
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return str(value)


_DURATION_UNITS = {
    "ns": 1e-9,
    "us": 1e-6,
    "µs": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h|d)")
_DURATION_FULL = re.compile(r"-?(?:\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h|d))+")


def parse_duration(text: str) -> float | None:
    """Parse a Go-style duration (``250ms``, ``1.5s``, ``1h30m``) into seconds."""
    text = text.strip()
    if not _DURATION_FULL.fullmatch(text):
        return None
    sign = -1.0 if text.startswith("-") else 1.0
    total = sum(float(n) * _DURATION_UNITS[u] for n, u in _DURATION_PART.findall(text))
    return sign * total


def as_number(value: Any) -> float | None:
    """Interpret a value as a number if it reasonably is one.

    Durations become seconds. Booleans are not numbers, and neither are NaN or
    infinities, because they make comparisons meaningless.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return parse_duration(text)
    else:
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def flatten(record: dict, prefix: str = "") -> dict[str, Any]:
    """Flatten nested objects into dotted keys; lists are kept as leaves."""
    out: dict[str, Any] = {}
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            out.update(flatten(value, name + "."))
        else:
            out[name] = value
    return out
