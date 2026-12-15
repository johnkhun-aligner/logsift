from datetime import datetime, timezone

import pytest

from logsift.timeutil import floor_time, parse_timestamp, parse_when, record_time
from logsift.values import parse_duration

UTC = timezone.utc


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-03-01T10:00:00Z", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        ("2026-03-01T12:00:00+02:00", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        ("2026-03-01T12:00:00+0200", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        ("2026-03-01 10:00:00.123456789", datetime(2026, 3, 1, 10, 0, 0, 123456, tzinfo=UTC)),
        ("2026-03-01 10:00:00,5", datetime(2026, 3, 1, 10, 0, 0, 500000, tzinfo=UTC)),
        ("2026-03-01T10:00", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        (1772359200, datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        (1772359200500, datetime(2026, 3, 1, 10, 0, 0, 500000, tzinfo=UTC)),
        ("1772359200", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        (1772359200 * 10**9, datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
    ],
)
def test_parse_timestamp(value, expected):
    assert parse_timestamp(value) == expected


@pytest.mark.parametrize("value", ["yesterday", "", None, True, "2026-13-45T99:00:00Z"])
def test_parse_timestamp_rejects(value):
    assert parse_timestamp(value) is None


def test_record_time_prefers_known_keys_and_explicit_field():
    fields = {"time": "not a time", "ts": "2026-03-01T10:00:00Z", "meta": {"at": 1772359200}}
    assert record_time(fields) == datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    assert record_time(fields, "meta.at") == datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    assert record_time({"msg": "x"}) is None


def test_parse_when():
    now = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
    assert parse_when("now", now) == now
    assert parse_when("90m", now) == datetime(2026, 3, 1, 10, 30, tzinfo=UTC)
    assert parse_when("1d", now) == datetime(2026, 2, 28, 12, 0, tzinfo=UTC)
    assert parse_when("2026-03-01", now) == datetime(2026, 3, 1, tzinfo=UTC)
    with pytest.raises(ValueError):
        parse_when("300", now)
    with pytest.raises(ValueError):
        parse_when("last tuesday", now)


@pytest.mark.parametrize(
    "text, seconds",
    [("250ms", 0.25), ("1.5s", 1.5), ("1h30m", 5400), ("2d", 172800), ("-5s", -5), ("100us", 1e-4)],
)
def test_parse_duration(text, seconds):
    assert parse_duration(text) == pytest.approx(seconds)


@pytest.mark.parametrize("text", ["", "5", "ms", "5 minutes", "1.2.3s"])
def test_parse_duration_rejects(text):
    assert parse_duration(text) is None


def test_floor_time():
    moment = datetime(2026, 3, 1, 10, 7, 31, tzinfo=UTC)
    assert floor_time(moment, 300) == datetime(2026, 3, 1, 10, 5, tzinfo=UTC)
    with pytest.raises(ValueError):
        floor_time(moment, 0)
