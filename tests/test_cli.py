import json

import pytest

from logsift.cli import main

LOG = """\
{"ts":"2026-03-01T10:00:05Z","level":"info","route":"/api/users","status":200,"latency":"120ms"}
{"ts":"2026-03-01T10:00:40Z","level":"error","route":"/api/orders","status":502,"latency":"2.5s","err":"upstream reset"}
ts=2026-03-01T10:01:10Z level=warn route=/api/orders status=429 latency=40ms
ts=2026-03-01T10:03:30Z level=error route=/api/orders status=500 latency=900ms
2026-03-01T10:04:00Z INFO cache warmed in 3s

not valid json {
"""


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "app.log"
    path.write_text(LOG, encoding="utf-8")
    return str(path)


def run(capsys, *argv):
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_filter_prints_original_lines(capsys, log):
    code, out, _ = run(capsys, "filter", "level=error", log)
    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith('{"ts":"2026-03-01T10:00:40Z"')
    assert lines[1].startswith("ts=2026-03-01T10:03:30Z")


def test_filter_json_output_with_selected_fields(capsys, log):
    code, out, _ = run(capsys, "filter", "status>=500", log, "-o", "json", "--fields", "route,status")
    assert code == 0
    assert [json.loads(line) for line in out.splitlines()] == [
        {"route": "/api/orders", "status": 502},
        {"route": "/api/orders", "status": "500"},
    ]


def test_filter_fields_default_to_logfmt(capsys, log):
    _, out, _ = run(capsys, "filter", "err~reset", log, "--fields", "route", "--fields", "err")
    assert out == 'route=/api/orders err="upstream reset"\n'


def test_filter_count_invert_limit_and_location(capsys, log):
    # "cache warmed in 3s" is plain text: the 3s is in msg, not a latency field.
    assert run(capsys, "filter", "latency>1s", log, "-c")[1] == "1\n"
    assert run(capsys, "filter", "latency>=900ms", log, "-c")[1] == "2\n"
    assert run(capsys, "filter", "exists(status)", log, "-v", "-c")[1] == "2\n"
    _, out, _ = run(capsys, "filter", "", log, "-n", "1", "-l")
    assert out.count("\n") == 1 and out.split(": ", 1)[0].endswith("app.log:1")


def test_filter_no_match_exits_1(capsys, log):
    assert run(capsys, "filter", "level=fatal", log)[0] == 1


def test_filter_time_window(capsys, log):
    _, out, _ = run(capsys, "filter", "", log, "--since", "2026-03-01T10:01:00Z", "--until", "2026-03-01T10:04:00Z", "-c")
    assert out == "2\n"


def test_strict_format_warns_about_skipped_lines(capsys, log):
    code, out, err = run(capsys, "filter", "", log, "--format", "json", "-c")
    assert out == "2\n"
    assert "skipped 4 of 6 lines that were not valid json" in err


def test_query_error_exit_code_and_caret(capsys, log):
    code, _, err = run(capsys, "filter", "status>>500", log)
    assert code == 2
    assert "query error" in err and "^" in err


def test_missing_file(capsys, tmp_path):
    code, _, err = run(capsys, "filter", "", str(tmp_path / "nope.log"))
    assert code == 2 and "nope.log" in err


def test_stats_table(capsys, log):
    code, out, _ = run(capsys, "stats", log, "--by", "route", "-m", "count", "-m", "max(latency)")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].split() == ["route", "count", "max(latency)"]
    assert lines[2].split() == ["/api/orders", "3", "2.5"]
    assert lines[3].split() == ["/api/users", "1", "0.12"]
    assert len(lines) == 4  # the plain-text line has no route and is dropped


def test_stats_json_where_and_keep_missing(capsys, log):
    _, out, _ = run(capsys, "stats", log, "-w", "level!=info", "--by", "route", "--keep-missing", "-o", "json")
    rows = json.loads(out)
    assert {r["route"]: r["count"] for r in rows} == {"/api/orders": 3, "(missing)": 1}


def test_stats_bucket_csv(capsys, log):
    _, out, _ = run(capsys, "stats", log, "--bucket", "1m", "-o", "csv")
    assert out.splitlines() == [
        "bucket,count",
        "2026-03-01T10:00:00Z,2",
        "2026-03-01T10:01:00Z,1",
        "2026-03-01T10:03:00Z,1",
        "2026-03-01T10:04:00Z,1",
    ]


def test_stats_bad_sort_column(capsys, log):
    code, _, err = run(capsys, "stats", log, "--sort", "nope")
    assert code == 2 and "cannot sort by 'nope'" in err


def test_timeline_fills_gaps(capsys, log):
    code, out, err = run(capsys, "timeline", log, "--bucket", "1m", "--width", "10")
    assert code == 0
    lines = out.splitlines()[2:]
    assert [line.split()[:2] for line in lines] == [
        ["2026-03-01T10:00:00Z", "2"],
        ["2026-03-01T10:01:00Z", "1"],
        ["2026-03-01T10:02:00Z", "0"],
        ["2026-03-01T10:03:00Z", "1"],
        ["2026-03-01T10:04:00Z", "1"],
    ]
    assert lines[0].endswith("#" * 10)
    assert "1 matching records had no readable timestamp" in err


def test_fields_table_and_json(capsys, log):
    _, out, _ = run(capsys, "fields", log)
    assert out.startswith("6 records\n")
    assert "level" in out and "/api/orders (3)" in out
    _, out, _ = run(capsys, "fields", log, "-o", "json", "--top", "1")
    payload = json.loads(out)
    status = next(f for f in payload["fields"] if f["field"] == "status")
    assert status["present"] == 4
    assert status["types"] == {"number": 2, "numeric-string": 2}


def test_follow_argument_errors(capsys, log, tmp_path):
    code, _, err = run(capsys, "filter", "", log, log, "--follow")
    assert code == 2 and "exactly one file" in err
    code, _, err = run(capsys, "filter", "", log, "--follow", "-c")
    assert code == 2 and "--count" in err
    code, _, err = run(capsys, "filter", "", str(tmp_path / "gone.log"), "--follow")
    assert code == 2 and "gone.log" in err


def test_follow_prints_existing_matches_and_stops_on_ctrl_c(capsys, log, monkeypatch):
    import logsift.parse as parse_module

    def interrupt(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(parse_module.time, "sleep", interrupt)
    code, out, _ = run(capsys, "filter", "level=error", log, "--follow")
    assert code == 0
    assert len(out.splitlines()) == 2


def test_version(capsys):
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.startswith("logsift ")
