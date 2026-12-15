"""Turning raw log lines into records.

Three input formats are understood:

* JSON objects, one per line (``{"level":"info","msg":"started"}``)
* logfmt (``level=info msg="started" port=8080``)
* plain text, optionally starting with a timestamp and a level
  (``2026-03-01T10:00:00Z ERROR connection reset``)

``auto`` picks per line, so files that mix formats (a JSON logger plus a
library that prints plain text) still work.
"""

from __future__ import annotations

import codecs
import gzip
import io
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import IO, Callable, Iterable, Iterator

FORMATS = ("auto", "json", "logfmt", "text")

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}

_LEVELS = r"TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|ERR|FATAL|CRITICAL|PANIC"
_PLAIN = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)"
    r"\s+\[?(?P<level>" + _LEVELS + r")\]?:?\s+(?P<msg>.*)$",
    re.IGNORECASE,
)


@dataclass
class Record:
    """One parsed log line."""

    fields: dict
    raw: str
    source: str
    lineno: int


def parse_logfmt(line: str) -> dict | None:
    """Parse a logfmt line. Returns ``None`` if the line is malformed.

    A bare key with no ``=`` is stored as ``True``, which is how logfmt
    encodes flags.
    """
    out: dict = {}
    i, n = 0, len(line)
    while i < n:
        while i < n and line[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not line[i].isspace() and line[i] != "=":
            i += 1
        key = line[start:i]
        if not key:
            return None
        if i < n and line[i] == "=":
            i += 1
            if i < n and line[i] == '"':
                i += 1
                buf = []
                while i < n and line[i] != '"':
                    if line[i] == "\\" and i + 1 < n:
                        buf.append(_ESCAPES.get(line[i + 1], line[i + 1]))
                        i += 2
                        continue
                    buf.append(line[i])
                    i += 1
                if i >= n:
                    return None
                i += 1
                value: object = "".join(buf)
            else:
                start = i
                while i < n and not line[i].isspace():
                    i += 1
                value = line[start:i]
        else:
            value = True
        out[key] = value
    return out


def _parse_text(line: str) -> dict:
    match = _PLAIN.match(line)
    if match:
        return {
            "time": match["time"],
            "level": match["level"].lower(),
            "msg": match["msg"],
        }
    return {"msg": line}


def parse_line(line: str, fmt: str = "auto") -> dict | None:
    """Parse one line. Returns ``None`` if it does not fit ``fmt``.

    In ``auto`` mode every non-empty line produces a record: anything that is
    neither JSON nor convincingly logfmt is treated as plain text.
    """
    text = line.rstrip("\r\n")
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}; expected one of {', '.join(FORMATS)}")

    if fmt in ("auto", "json"):
        stripped = text.lstrip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                return obj
        if fmt == "json":
            return None

    if fmt in ("auto", "logfmt"):
        pairs = parse_logfmt(text)
        with_values = sum(1 for v in (pairs or {}).values() if v is not True)
        if fmt == "logfmt":
            return pairs if with_values else None
        # Plain English has words and the odd "a=b"; logfmt is mostly pairs.
        if with_values and with_values * 2 >= len(pairs or {}):
            return pairs

    return _parse_text(text)


def follow_lines(
    path: str,
    poll: float = 0.5,
    sleep: Callable[[float], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> Iterator[str]:
    """Yield complete lines from ``path``, then keep waiting for new ones.

    Works like ``tail -f`` from the start of the file. If the file shrinks
    (truncated, or replaced by log rotation) reading restarts from the top; if
    it disappears for a while, we wait for it to come back. A trailing line
    without a newline is held back until it is finished. ``should_stop`` is
    checked whenever there is nothing new to read.
    """
    sleep = sleep or time.sleep
    position = 0
    pending = ""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        try:
            size: int | None = os.path.getsize(path)
        except FileNotFoundError:
            size = None
        if size is not None and size < position:
            position, pending = 0, ""
            decoder.reset()
        if size is not None and size > position:
            with open(path, "rb") as handle:
                handle.seek(position)
                chunk = handle.read()
                position = handle.tell()
            pending += decoder.decode(chunk)
            *complete, pending = pending.split("\n")
            for line in complete:
                yield line + "\n"
            continue
        if should_stop is not None and should_stop():
            if pending:
                yield pending
            return
        sleep(poll)


def _open(path: str) -> IO[str]:
    if path == "-":
        return io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    if path.endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


@dataclass
class Reader:
    """Streams records from files (or stdin) and counts lines it skipped."""

    paths: list[str]
    fmt: str = "auto"
    follow: bool = False
    poll: float = 0.5
    unparsed: int = 0
    lines: int = 0
    _first_bad: list[str] = field(default_factory=list)

    def check_follow(self) -> None:
        """Raise ``ValueError`` if ``follow`` can't work with these paths."""
        if not self.follow:
            return
        if len(self.paths) != 1 or self.paths[0] == "-":
            raise ValueError("--follow needs exactly one file (stdin already streams)")
        if self.paths[0].endswith(".gz"):
            raise ValueError("--follow cannot watch a .gz file")
        if not os.path.isfile(self.paths[0]):
            raise FileNotFoundError(f"no such file: {self.paths[0]}")

    def __iter__(self) -> Iterator[Record]:
        if self.follow:
            self.check_follow()
            yield from self._read(follow_lines(self.paths[0], self.poll), self.paths[0])
            return
        for path in self.paths or ["-"]:
            handle = _open(path)
            try:
                yield from self._read(handle, "<stdin>" if path == "-" else path)
            finally:
                if path != "-":
                    handle.close()

    def _read(self, lines: Iterable[str], source: str) -> Iterator[Record]:
        for lineno, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            self.lines += 1
            fields = parse_line(line, self.fmt)
            if fields is None:
                self.unparsed += 1
                if len(self._first_bad) < 3:
                    self._first_bad.append(f"{source}:{lineno}")
                continue
            yield Record(fields, line.rstrip("\r\n"), source, lineno)

    def warning(self) -> str | None:
        """A one-line summary of skipped lines, or ``None`` if there were none."""
        if not self.unparsed:
            return None
        where = ", ".join(self._first_bad)
        more = ", ..." if self.unparsed > len(self._first_bad) else ""
        return (
            f"skipped {self.unparsed} of {self.lines} lines that were not valid "
            f"{self.fmt} ({where}{more})"
        )
