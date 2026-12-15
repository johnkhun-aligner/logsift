"""Grouped statistics and field discovery over records."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

from .values import MISSING, as_number, flatten, lookup, to_text

MISSING_LABEL = "(missing)"
_METRIC = re.compile(r"^\s*(\w+(?:\.\d+)?)\s*(?:\(\s*([^()\s]+)\s*\))?\s*$")
_PERCENTILE = re.compile(r"^p(\d{1,2}(?:\.\d+)?|100)$")
_SIMPLE = ("count", "sum", "min", "max", "avg", "distinct")


@dataclass(frozen=True)
class Metric:
    """An aggregate such as ``count``, ``avg(latency)`` or ``p95(latency)``."""

    name: str
    field: str | None = None

    @property
    def label(self) -> str:
        return self.name if self.field is None else f"{self.name}({self.field})"

    @property
    def quantile(self) -> float | None:
        match = _PERCENTILE.match(self.name)
        return float(match.group(1)) / 100 if match else None


def parse_metric(spec: str) -> Metric:
    """Parse ``count``, ``count(field)``, ``avg(field)``, ``p99(field)`` and so on."""
    match = _METRIC.match(spec)
    if not match:
        raise ValueError(f"cannot read metric {spec!r}; expected e.g. count or p95(latency)")
    name, fieldname = match.group(1).lower(), match.group(2)
    if name not in _SIMPLE and not _PERCENTILE.match(name):
        known = ", ".join(_SIMPLE) + ", p50, p90, p95, p99"
        raise ValueError(f"unknown metric {name!r}; expected one of {known}")
    if name != "count" and fieldname is None:
        raise ValueError(f"metric {name!r} needs a field, e.g. {name}(latency)")
    return Metric(name, fieldname)


def percentile(sorted_values: list[float], q: float) -> float:
    """Linear-interpolated percentile of already-sorted values (like numpy)."""
    if not sorted_values:
        raise ValueError("percentile of no values")
    position = (len(sorted_values) - 1) * q
    lower, upper = math.floor(position), math.ceil(position)
    if lower == upper:
        return sorted_values[int(position)]
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


@dataclass
class _Group:
    count: int = 0
    numbers: dict[str, list[float]] = field(default_factory=dict)
    present: dict[str, int] = field(default_factory=dict)
    distinct: dict[str, set[str]] = field(default_factory=dict)


def _group_label(value: Any) -> str:
    return MISSING_LABEL if value is MISSING else to_text(value)


def aggregate(
    records: Iterable[dict],
    by: list[str],
    metrics: list[Metric],
    bucket: float | None = None,
    times: Iterable[datetime | None] | None = None,
) -> list[dict[str, Any]]:
    """Group ``records`` by the ``by`` fields and compute ``metrics`` per group.

    With ``bucket`` (seconds), ``times`` must yield each record's timestamp in
    step with ``records``; groups then also split by time bucket, and records
    without a timestamp are left out. Rows come back unsorted.
    """
    from .timeutil import floor_time

    numeric_fields = {m.field for m in metrics if m.field and m.name not in ("count", "distinct")}
    counted_fields = {m.field for m in metrics if m.field and m.name == "count"}
    distinct_fields = {m.field for m in metrics if m.name == "distinct"}

    groups: dict[tuple, _Group] = {}
    time_iter = iter(times) if times is not None else None
    for record in records:
        key: tuple = tuple(_group_label(lookup(record, f)) for f in by)
        if bucket is not None:
            moment = next(time_iter) if time_iter is not None else None
            if moment is None:
                continue
            key = (floor_time(moment, bucket),) + key
        group = groups.get(key)
        if group is None:
            group = groups[key] = _Group()
        group.count += 1
        for name in numeric_fields:
            number = as_number(lookup(record, name))
            if number is not None:
                group.numbers.setdefault(name, []).append(number)
        for name in counted_fields:
            if lookup(record, name) is not MISSING:
                group.present[name] = group.present.get(name, 0) + 1
        for name in distinct_fields:
            value = lookup(record, name)
            if value is not MISSING:
                group.distinct.setdefault(name, set()).add(to_text(value))

    rows = []
    for key, group in groups.items():
        row: dict[str, Any] = {}
        values = list(key)
        if bucket is not None:
            row["bucket"] = values.pop(0)
        row.update(zip(by, values))
        for numbers in group.numbers.values():
            numbers.sort()
        for metric in metrics:
            row[metric.label] = _compute(metric, group)
        rows.append(row)
    return rows


def _compute(metric: Metric, group: _Group) -> float | int | None:
    if metric.name == "count":
        return group.count if metric.field is None else group.present.get(metric.field, 0)
    if metric.name == "distinct":
        return len(group.distinct.get(metric.field or "", ()))
    numbers = group.numbers.get(metric.field or "", [])
    if not numbers:
        return None
    if metric.name == "sum":
        return math.fsum(numbers)
    if metric.name == "min":
        return numbers[0]
    if metric.name == "max":
        return numbers[-1]
    if metric.name == "avg":
        return math.fsum(numbers) / len(numbers)
    quantile = metric.quantile
    assert quantile is not None
    return percentile(numbers, quantile)


def sort_rows(rows: list[dict], key: str | None, descending: bool = True) -> list[dict]:
    """Sort rows by a column; empty values always go last."""
    if key is None:
        return rows
    filled = [row for row in rows if row.get(key) is not None]
    empty = [row for row in rows if row.get(key) is None]
    filled.sort(key=lambda row: row[key], reverse=descending)
    return filled + empty


@dataclass
class FieldSummary:
    name: str
    present: int = 0
    types: Counter = field(default_factory=Counter)
    values: Counter = field(default_factory=Counter)
    overflow: bool = False


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return "list"
    if isinstance(value, str) and as_number(value) is not None:
        return "numeric-string"
    return "string"


def discover(records: Iterable[dict], max_distinct: int = 1000) -> tuple[int, list[FieldSummary]]:
    """Summarise which fields appear, their types and their common values.

    Distinct values stop being tracked after ``max_distinct`` per field, so
    memory stays bounded on high-cardinality fields like request ids.
    """
    total = 0
    summaries: dict[str, FieldSummary] = {}
    for record in records:
        total += 1
        for name, value in flatten(record).items():
            summary = summaries.get(name)
            if summary is None:
                summary = summaries[name] = FieldSummary(name)
            summary.present += 1
            summary.types[_type_name(value)] += 1
            text = to_text(value)
            if len(text) > 60:
                text = text[:57] + "..."
            if text in summary.values or len(summary.values) < max_distinct:
                summary.values[text] += 1
            else:
                summary.overflow = True
    ordered = sorted(summaries.values(), key=lambda s: (-s.present, s.name))
    return total, ordered
