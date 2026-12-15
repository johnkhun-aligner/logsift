"""Command-line interface: ``logsift filter | stats | timeline | fields``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from typing import Iterator, Sequence

from . import __version__
from .aggregate import MISSING_LABEL, aggregate, discover, parse_metric, sort_rows
from .output import RECORD_OUTPUTS, TABLE_OUTPUTS, bar, format_record, render_rows, render_table
from .parse import FORMATS, Reader, Record
from .query import QuerySyntaxError, compile_query
from .timeutil import parse_when, record_time
from .values import parse_duration

EXAMPLES = """\
examples:
  logsift filter 'level=error' app.log
  logsift filter 'status>=500 and path~"^/api/"' access.log.gz -o json
  logsift stats -w 'service=api' --by route -m count -m 'p95(latency)' app.log
  logsift timeline --bucket 5m -w 'level=error' app.log
  logsift fields app.log
"""


def _split_list(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return out


def _add_input_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("files", nargs="*", metavar="FILE", help="log files (.gz is fine); '-' or none reads stdin")
    parser.add_argument("--format", "-F", choices=FORMATS, default="auto", help="input format (default: auto per line)")
    parser.add_argument("--since", help="keep records at or after this time (15m, 2h, 2026-03-01T10:00Z)")
    parser.add_argument("--until", help="keep records before this time")
    parser.add_argument("--time-field", metavar="FIELD", help="field holding the timestamp (default: ts, time, timestamp, ...)")


class _Pipeline:
    """Reads files, applies the query and the time window."""

    def __init__(self, args: argparse.Namespace, query: str | None) -> None:
        follow = getattr(args, "follow", False)
        self.reader = Reader(list(args.files), args.format, follow=follow, poll=getattr(args, "poll", 0.5))
        self.reader.check_follow()
        self.predicate = compile_query(query)
        self.invert = getattr(args, "invert", False)
        self.time_field = args.time_field
        self.since = parse_when(args.since) if args.since else None
        self.until = parse_when(args.until) if args.until else None
        if self.since and self.until and self.since >= self.until:
            raise ValueError("--since must be earlier than --until")

    def time_of(self, record: Record) -> datetime | None:
        return record_time(record.fields, self.time_field)

    def __iter__(self) -> Iterator[Record]:
        windowed = self.since is not None or self.until is not None
        for record in self.reader:
            if self.predicate(record.fields) == self.invert:
                continue
            if windowed:
                moment = self.time_of(record)
                if moment is None:
                    continue
                if self.since is not None and moment < self.since:
                    continue
                if self.until is not None and moment >= self.until:
                    continue
            yield record

    def finish(self) -> None:
        warning = self.reader.warning()
        if warning:
            print(f"logsift: {warning}", file=sys.stderr)


def cmd_filter(args: argparse.Namespace) -> int:
    if args.follow and args.count:
        raise ValueError("--count cannot be combined with --follow")
    pipeline = _Pipeline(args, args.query)
    fields = _split_list(args.fields)
    mode = args.output
    if fields and mode == "raw":
        mode = "logfmt"
    matched = 0
    out = sys.stdout
    try:
        for record in pipeline:
            matched += 1
            if not args.count:
                prefix = f"{record.source}:{record.lineno}: " if args.with_location else ""
                out.write(prefix + format_record(record, mode, fields) + "\n")
                if args.follow:
                    out.flush()
            if args.limit and matched >= args.limit:
                break
    except KeyboardInterrupt:
        if not args.follow:
            raise
        # Ctrl-C is how a follow ends; it is not an error.
        pipeline.finish()
        return 0 if matched else 1
    if args.count:
        out.write(f"{matched}\n")
    pipeline.finish()
    return 0 if matched else 1


def cmd_stats(args: argparse.Namespace) -> int:
    pipeline = _Pipeline(args, args.where)
    by = _split_list(args.by)
    metrics = [parse_metric(spec) for spec in (args.metric or ["count"])]
    bucket = _bucket_seconds(args.bucket) if args.bucket else None

    records = list(pipeline)
    times = [pipeline.time_of(r) for r in records] if bucket else None
    rows = aggregate((r.fields for r in records), by, metrics, bucket=bucket, times=times)
    pipeline.finish()

    columns = (["bucket"] if bucket else []) + by + [m.label for m in metrics]
    if bucket and not args.sort:
        rows = sort_rows(rows, "bucket", descending=False)
    else:
        sort_key = args.sort or metrics[0].label
        if sort_key not in columns:
            raise ValueError(f"cannot sort by {sort_key!r}; columns are {', '.join(columns)}")
        rows = sort_rows(rows, sort_key, descending=not args.ascending)
    if not args.keep_missing and by:
        rows = [row for row in rows if not all(row.get(b) == MISSING_LABEL for b in by)]
    if args.top:
        rows = rows[: args.top]
    print(render_rows(rows, columns, args.output))
    return 0 if rows else 1


def cmd_timeline(args: argparse.Namespace) -> int:
    pipeline = _Pipeline(args, args.where)
    bucket = _bucket_seconds(args.bucket)
    records = list(pipeline)
    times = [pipeline.time_of(r) for r in records]
    rows = aggregate((r.fields for r in records), [], [parse_metric("count")], bucket=bucket, times=times)
    rows = _fill_gaps(sort_rows(rows, "bucket", descending=False), bucket)
    pipeline.finish()
    if args.output != "table":
        print(render_rows(rows, ["bucket", "count"], args.output))
    else:
        peak = max((row["count"] for row in rows), default=0)
        for row in rows:
            row["bar"] = bar(row["count"], peak, args.width)
        print(render_table(rows, ["bucket", "count", "bar"]))
    untimed = len(records) - sum(1 for t in times if t is not None)
    if untimed:
        print(f"logsift: {untimed} matching records had no readable timestamp", file=sys.stderr)
    return 0 if rows else 1


def _fill_gaps(rows: list[dict], bucket: float) -> list[dict]:
    """Insert zero-count rows so a timeline shows quiet periods."""
    from datetime import timedelta

    if len(rows) < 2:
        return rows
    step = timedelta(seconds=bucket)
    span = (rows[-1]["bucket"] - rows[0]["bucket"]) / step
    if span > 10_000:
        return rows
    by_time = {row["bucket"]: row for row in rows}
    filled, moment = [], rows[0]["bucket"]
    while moment <= rows[-1]["bucket"]:
        filled.append(by_time.get(moment, {"bucket": moment, "count": 0}))
        moment += step
    return filled


def cmd_fields(args: argparse.Namespace) -> int:
    pipeline = _Pipeline(args, args.where)
    total, summaries = discover(r.fields for r in pipeline)
    pipeline.finish()
    if args.output == "json":
        payload = [
            {
                "field": s.name,
                "present": s.present,
                "types": dict(s.types),
                "distinct": len(s.values),
                "distinct_capped": s.overflow,
                "top": s.values.most_common(args.top),
            }
            for s in summaries
        ]
        print(json.dumps({"records": total, "fields": payload}, ensure_ascii=False, indent=2))
        return 0 if total else 1
    rows = []
    for s in summaries:
        top = ", ".join(f"{value} ({count})" for value, count in s.values.most_common(args.top))
        rows.append(
            {
                "field": s.name,
                "present": f"{100 * s.present / total:.0f}%",
                "types": "/".join(t for t, _ in s.types.most_common()),
                "distinct": f">{len(s.values)}" if s.overflow else str(len(s.values)),
                "top values": top,
            }
        )
    print(f"{total} records")
    if rows:
        print(render_table(rows, ["field", "present", "types", "distinct", "top values"]))
    return 0 if total else 1


def _bucket_seconds(text: str) -> float:
    seconds = parse_duration(text)
    if seconds is None or seconds <= 0:
        raise ValueError(f"bucket must be a positive duration like 1m or 15m, not {text!r}")
    return seconds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="logsift",
        description="Filter and summarise JSON, logfmt and plain-text logs from the terminal.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"logsift {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("filter", help="print records that match a query", aliases=["f"])
    p.add_argument("query", help="filter expression; '' matches everything")
    _add_input_options(p)
    p.add_argument("-o", "--output", choices=RECORD_OUTPUTS, default="raw", help="output format (default: the original line)")
    p.add_argument("--fields", action="append", metavar="A,B", help="only print these fields")
    p.add_argument("-n", "--limit", type=int, default=0, help="stop after N matches")
    p.add_argument("-c", "--count", action="store_true", help="print only the number of matches")
    p.add_argument("-v", "--invert", action="store_true", help="print records that do NOT match")
    p.add_argument("-l", "--with-location", action="store_true", help="prefix each line with file:line")
    p.add_argument("-f", "--follow", action="store_true", help="keep watching the file for new lines (Ctrl-C to stop)")
    p.add_argument("--poll", type=float, default=0.5, metavar="SECONDS", help="how often --follow checks the file (default: 0.5)")
    p.set_defaults(func=cmd_filter)

    p = sub.add_parser("stats", help="group records and compute counts, averages and percentiles", aliases=["s"])
    _add_input_options(p)
    p.add_argument("-w", "--where", metavar="QUERY", help="only include records matching QUERY")
    p.add_argument("-b", "--by", action="append", metavar="A,B", help="group by these fields")
    p.add_argument(
        "-m", "--metric", action="append", metavar="METRIC",
        help="count, count(f), distinct(f), sum(f), min(f), max(f), avg(f), p50(f) ... p99(f); repeatable",
    )
    p.add_argument("--bucket", metavar="DURATION", help="also group by time bucket, e.g. 5m")
    p.add_argument("--sort", metavar="COLUMN", help="sort by this column (default: the first metric)")
    p.add_argument("--ascending", action="store_true", help="sort smallest first")
    p.add_argument("--top", type=int, default=0, help="only show the first N rows")
    p.add_argument("--keep-missing", action="store_true", help=f"keep the group of records that lack every --by field ({MISSING_LABEL})")
    p.add_argument("-o", "--output", choices=TABLE_OUTPUTS, default="table")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("timeline", help="count matching records per time bucket", aliases=["t"])
    _add_input_options(p)
    p.add_argument("-w", "--where", metavar="QUERY", help="only include records matching QUERY")
    p.add_argument("--bucket", default="1m", metavar="DURATION", help="bucket size (default: 1m)")
    p.add_argument("--width", type=int, default=40, help="width of the bar column")
    p.add_argument("-o", "--output", choices=TABLE_OUTPUTS, default="table")
    p.set_defaults(func=cmd_timeline)

    p = sub.add_parser("fields", help="list the fields in the logs, their types and common values")
    _add_input_options(p)
    p.add_argument("-w", "--where", metavar="QUERY", help="only include records matching QUERY")
    p.add_argument("--top", type=int, default=3, help="common values to show per field")
    p.add_argument("-o", "--output", choices=("table", "json"), default="table")
    p.set_defaults(func=cmd_fields)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except QuerySyntaxError as exc:
        print(f"logsift: query error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        # The reader went away (e.g. `| head`); exit quietly like grep does.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0
    except (OSError, ValueError) as exc:
        print(f"logsift: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
