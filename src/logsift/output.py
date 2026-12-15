"""Rendering records and result rows."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from typing import Any

from .parse import Record
from .values import MISSING, lookup, to_text

RECORD_OUTPUTS = ("raw", "json", "logfmt")
TABLE_OUTPUTS = ("table", "json", "csv")


def _needs_quotes(text: str) -> bool:
    return text == "" or any(c.isspace() or c in '"=\\' for c in text)


def to_logfmt(fields: dict) -> str:
    parts = []
    for key, value in fields.items():
        if value is True:
            parts.append(key)
            continue
        text = to_text(value)
        if _needs_quotes(text):
            escaped = (
                text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
            )
            text = f'"{escaped}"'
        parts.append(f"{key}={text}")
    return " ".join(parts)


def select(fields: dict, names: list[str] | None) -> dict:
    """Keep only ``names`` (dotted paths allowed), in that order."""
    if not names:
        return fields
    picked = {}
    for name in names:
        value = lookup(fields, name)
        if value is not MISSING:
            picked[name] = value
    return picked


def format_record(record: Record, mode: str, names: list[str] | None = None) -> str:
    if mode == "raw" and not names:
        return record.raw
    fields = select(record.fields, names)
    if mode == "json":
        return json.dumps(fields, ensure_ascii=False, default=str)
    return to_logfmt(fields)


def format_cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, bool):
        return to_text(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def render_table(rows: list[dict], columns: list[str]) -> str:
    """Render rows as an aligned text table; numeric columns are right-aligned."""
    cells = [[format_cell(row.get(c)) for c in columns] for row in rows]
    widths = [len(c) for c in columns]
    for line in cells:
        widths = [max(w, len(v)) for w, v in zip(widths, line)]
    numeric = [
        all(isinstance(row.get(c), (int, float)) or row.get(c) is None for row in rows) and bool(rows)
        for c in columns
    ]

    def fmt(values: list[str]) -> str:
        out = [v.rjust(w) if num else v.ljust(w) for v, w, num in zip(values, widths, numeric)]
        return "  ".join(out).rstrip()

    lines = [fmt(columns), "  ".join("-" * w for w in widths)]
    lines.extend(fmt(line) for line in cells)
    return "\n".join(lines)


def render_rows(rows: list[dict], columns: list[str], mode: str) -> str:
    if mode == "json":
        payload = [{c: _json_value(row.get(c)) for c in columns} for row in rows]
        return json.dumps(payload, ensure_ascii=False, indent=2)
    if mode == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if row.get(c) is None else format_cell(row.get(c)) for c in columns])
        return buffer.getvalue().rstrip("\n")
    return render_table(rows, columns)


def _json_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return format_cell(value)
    return value


def bar(value: float, peak: float, width: int = 30) -> str:
    if peak <= 0 or value <= 0:
        return ""
    return "#" * max(1, round(width * value / peak))
