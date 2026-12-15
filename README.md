# logsift

Filter and summarise logs from the terminal: JSON lines, logfmt and plain
text, even mixed in one file. Think `grep`, but it understands fields, so you
can ask "which routes had a p95 latency over 2 seconds in the last 15 minutes?"
without writing a `jq` program.

No dependencies beyond the Python standard library (3.10+).

```console
$ logsift filter 'level=error and err~payments' examples/app.log --fields ts,route,status,err
ts=2026-03-01T10:01:40Z route=/api/orders status=502 err="upstream reset: payments"
ts=2026-03-01T10:02:05Z route=/api/orders status=504 err="timeout: payments"
ts=2026-03-01T10:02:48Z route=/api/orders status=502 err="upstream reset: payments"

$ logsift stats --by route -m count -m 'p95(latency)' -m 'distinct(user)' examples/app.log
route        count  p95(latency)  distinct(user)
-----------  -----  ------------  --------------
/api/orders      8          4.09               4
/api/users       5          0.05               3
/api/health      1         0.001               0

$ logsift timeline -w 'level in (warn, error)' examples/app.log --width 20
bucket                count  bar
--------------------  -----  --------------------
2026-03-01T10:01:00Z      3  ####################
2026-03-01T10:02:00Z      3  ####################
```

## Install

```console
$ pip install git+https://github.com/johnkhun-aligner/logsift
```

or from a checkout, `pip install -e ".[dev]"`.

## Commands

| Command | What it does |
|---|---|
| `logsift filter QUERY [FILE...]` | Print the lines that match. Exit code 0 if any matched, 1 if none, 2 on error, like `grep`. With `-f/--follow` it keeps watching one file for new lines, like `tail -f`, and survives truncation and log rotation. |
| `logsift stats [FILE...]` | Group by fields and compute `count`, `sum`, `min`, `max`, `avg`, `distinct` and percentiles (`p50`, `p95`, `p99.9`, ...). |
| `logsift timeline [FILE...]` | Count records per time bucket, with a bar chart and zero rows for quiet periods. |
| `logsift fields [FILE...]` | Show which fields exist, how often, their types and their most common values. Start here with an unfamiliar log. |

Every command reads files (gzip is detected from `.gz`) or stdin, and takes:

* `--since` / `--until`: a duration ago (`15m`, `2h`, `1d`) or a timestamp
  (`2026-03-01T10:00:00Z`, `2026-03-01`).
* `--format auto|json|logfmt|text`: `auto` (the default) decides per line. A
  strict format skips lines that don't fit and reports how many it skipped.
* `--time-field`: where the timestamp lives if it isn't `ts`, `time`,
  `timestamp`, `@timestamp`, `t`, `date` or `datetime`.

`stats`, `timeline` and `fields` take the query as `-w/--where`.

## Query language

```text
level=error
status>=500 and route~"^/api/"
service in (api, worker) latency>250ms        # side by side means "and"
not exists(user) or user.role=admin
(level=warn or level=error) and msg~"(?i)timeout"
```

| Operator | Meaning |
|---|---|
| `=` `!=` | equal, not equal |
| `>` `>=` `<` `<=` | ordered comparison |
| `~` `!~` | regular expression search (Python syntax) |
| `in (a, b, c)` | equal to any of the values |
| `exists(field)` | the field is present |
| `and` `or` `not` `( )` | combine; `and` binds tighter than `or` |

How values compare:

* **Numbers and durations.** An unquoted value like `500`, `0.25` or `250ms`
  compares numerically with fields that read as numbers, including strings
  such as `"503"`. Durations are compared in seconds, so `latency>250ms`
  matches `"latency":"1.2s"`. `stats` also reports durations in seconds.
* **Quoted values are text.** `code="007"` does not match `"code":7`.
* **Text ordering** works on ISO timestamps: `ts>="2026-03-01T10:00"`.
* **Missing fields** never match, except under `!=` and `!~`. So
  `level!=debug` keeps lines that have no level.
* **Nested fields** use dots: `http.status>=500` reads
  `{"http":{"status":502}}` or `{"http.status":502}`. `tags.0=prod` reads the
  first list item.

A mistake in a query points at the problem:

```console
$ logsift filter 'status>>500' app.log
logsift: query error: expected a value
  status>>500
         ^
```

## Input formats

* **JSON**: one object per line.
* **logfmt**: `level=info msg="hello world" took=12ms`. Quoted values may
  contain escaped quotes, and bare keys are flags.
* **Plain text**: lines like `2026-03-01 10:00:01,250 [ERROR] connection reset`
  become `time`, `level` and `msg`. Anything else becomes `msg` alone, so it
  can still be searched with `msg~...`.

## Development

```console
$ python -m venv .venv && . .venv/bin/activate
$ pip install -e ".[dev]"
$ pytest
```

The code is small and split by job:

* `parse.py`: lines to records
* `query.py`: the tokenizer, the recursive-descent parser and predicates
* `aggregate.py`: grouping, percentiles and field discovery
* `timeutil.py`: timestamps and `--since`
* `output.py`: tables, JSON, CSV and logfmt
* `cli.py`: the commands

## Roadmap

- Configurable named queries (`~/.config/logsift/queries.toml`)
- Faster JSON parsing path for very large files
- `stats --by` over a computed bucket of a numeric field (latency histograms)

## License

MIT
