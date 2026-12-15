from datetime import datetime, timezone

import pytest

from logsift.aggregate import aggregate, discover, parse_metric, percentile, sort_rows

UTC = timezone.utc

RECORDS = [
    {"route": "/a", "status": 200, "latency": "100ms", "user": "u1"},
    {"route": "/a", "status": 500, "latency": "300ms", "user": "u2"},
    {"route": "/a", "status": 200, "latency": 0.2, "user": "u1"},
    {"route": "/b", "status": 200, "latency": "not measured"},
    {"status": 404},
]


def by_route(rows):
    return {row.get("route"): row for row in rows}


def test_parse_metric():
    assert parse_metric("count").label == "count"
    assert parse_metric("P95( latency )").label == "p95(latency)"
    assert parse_metric("p99.9(latency)").quantile == pytest.approx(0.999)
    for bad in ("median(x)", "avg", "p101(x)", "count(a b)"):
        with pytest.raises(ValueError):
            parse_metric(bad)


def test_percentile_interpolates():
    values = [1.0, 2.0, 3.0, 4.0]
    assert percentile(values, 0.5) == 2.5
    assert percentile(values, 0.0) == 1.0
    assert percentile(values, 1.0) == 4.0
    assert percentile([7.0], 0.95) == 7.0


def test_grouped_metrics():
    metrics = [parse_metric(m) for m in ("count", "avg(latency)", "max(latency)", "p50(latency)", "distinct(user)", "count(user)")]
    rows = by_route(aggregate(RECORDS, ["route"], metrics))
    a = rows["/a"]
    assert a["count"] == 3
    assert a["avg(latency)"] == pytest.approx(0.2)
    assert a["max(latency)"] == pytest.approx(0.3)
    assert a["p50(latency)"] == pytest.approx(0.2)
    assert a["distinct(user)"] == 2
    assert a["count(user)"] == 3
    b = rows["/b"]
    assert b["avg(latency)"] is None
    assert b["count(user)"] == 0
    assert rows["(missing)"]["count"] == 1


def test_group_by_two_fields_and_no_fields():
    rows = aggregate(RECORDS, ["route", "status"], [parse_metric("count")])
    assert {(r["route"], r["status"]): r["count"] for r in rows}[("/a", "200")] == 2
    total = aggregate(RECORDS, [], [parse_metric("sum(status)")])
    assert total == [{"sum(status)": 1504}]


def test_time_buckets_skip_untimed_records():
    times = [
        datetime(2026, 3, 1, 10, 0, 10, tzinfo=UTC),
        datetime(2026, 3, 1, 10, 0, 50, tzinfo=UTC),
        datetime(2026, 3, 1, 10, 1, 5, tzinfo=UTC),
        None,
        datetime(2026, 3, 1, 10, 1, 59, tzinfo=UTC),
    ]
    rows = aggregate(RECORDS, [], [parse_metric("count")], bucket=60, times=times)
    rows = sort_rows(rows, "bucket", descending=False)
    assert [(r["bucket"].minute, r["count"]) for r in rows] == [(0, 2), (1, 2)]


def test_sort_rows_puts_empty_values_last():
    rows = [{"v": None}, {"v": 2}, {"v": 5}]
    assert [r["v"] for r in sort_rows(rows, "v")] == [5, 2, None]
    assert [r["v"] for r in sort_rows(rows, "v", descending=False)] == [2, 5, None]


def test_discover_fields():
    records = [{"a": 1, "b": {"c": "x"}}, {"a": "2"}, {"a": None, "d": [1, 2]}]
    total, summaries = discover(records)
    assert total == 3
    by_name = {s.name: s for s in summaries}
    assert summaries[0].name == "a"
    assert by_name["a"].present == 3
    assert set(by_name["a"].types) == {"number", "numeric-string", "null"}
    assert by_name["b.c"].values.most_common(1) == [("x", 1)]
    assert by_name["d"].types["list"] == 1


def test_discover_caps_distinct_values():
    total, summaries = discover(({"id": str(i)} for i in range(50)), max_distinct=10)
    assert total == 50
    assert len(summaries[0].values) == 10
    assert summaries[0].overflow
