import gzip

import pytest

from logsift.parse import Reader, follow_lines, parse_line, parse_logfmt


def test_json_line():
    assert parse_line('{"level":"info","n":3}\n') == {"level": "info", "n": 3}


def test_json_array_is_not_a_record_in_auto_mode():
    assert parse_line("[1, 2]") == {"msg": "[1, 2]"}


def test_logfmt_with_quotes_escapes_and_flags():
    line = 'level=warn msg="disk \\"almost\\" full\\nretrying" pct=91 degraded'
    assert parse_logfmt(line) == {
        "level": "warn",
        "msg": 'disk "almost" full\nretrying',
        "pct": "91",
        "degraded": True,
    }


def test_logfmt_rejects_malformed_lines():
    assert parse_logfmt('msg="never closed') is None
    assert parse_logfmt("=value") is None


def test_auto_tells_logfmt_from_prose():
    assert parse_line("level=info msg=started port=8080") == {
        "level": "info",
        "msg": "started",
        "port": "8080",
    }
    prose = "retrying the request because timeout=30s was hit"
    assert parse_line(prose) == {"msg": prose}


def test_plain_text_with_timestamp_and_level():
    assert parse_line("2026-03-01 10:00:01,250 [ERROR] connection reset by peer") == {
        "time": "2026-03-01 10:00:01,250",
        "level": "error",
        "msg": "connection reset by peer",
    }


def test_strict_formats_return_none_for_other_lines():
    assert parse_line("level=info", "json") is None
    assert parse_line("just words", "logfmt") is None
    assert parse_line('{"a":1}', "text") == {"msg": '{"a":1}'}


def test_unknown_format():
    with pytest.raises(ValueError):
        parse_line("x", "yaml")


def test_follow_lines_waits_for_new_lines_partial_lines_and_truncation(tmp_path):
    path = tmp_path / "live.log"
    path.write_bytes(b"one\ntw")

    def append(data):
        with path.open("ab") as fh:
            fh.write(data)

    script = [
        lambda: append(b"o\nthr"),  # finish line 2, start line 3
        lambda: append("ee é\n".encode()),
        lambda: path.write_bytes(b"new\n"),  # rotated: shorter file
    ]
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if script:
            script.pop(0)()

    lines = list(follow_lines(str(path), poll=0.1, sleep=fake_sleep, should_stop=lambda: not script and len(sleeps) >= 4))
    assert lines == ["one\n", "two\n", "three é\n", "new\n"]
    assert set(sleeps) == {0.1}


def test_follow_lines_waits_for_a_missing_file(tmp_path):
    path = tmp_path / "later.log"
    calls = []

    def fake_sleep(_seconds):
        calls.append(1)
        if len(calls) == 2:
            path.write_bytes(b"hello\n")

    lines = list(follow_lines(str(path), sleep=fake_sleep, should_stop=lambda: len(calls) >= 3))
    assert lines == ["hello\n"]


@pytest.mark.parametrize("paths", [[], ["-"], ["a.log", "b.log"], ["a.log.gz"]])
def test_follow_rejects_unsupported_inputs(paths):
    with pytest.raises(ValueError):
        Reader(paths, follow=True).check_follow()


def test_reader_handles_gzip_blank_lines_and_counts_bad_lines(tmp_path):
    plain = tmp_path / "a.log"
    plain.write_text('{"n":1}\n\nnot json\n{"n":2}\n', encoding="utf-8")
    zipped = tmp_path / "b.log.gz"
    with gzip.open(zipped, "wt", encoding="utf-8") as fh:
        fh.write('{"n":3}\n')

    reader = Reader([str(plain), str(zipped)], "json")
    records = list(reader)
    assert [r.fields["n"] for r in records] == [1, 2, 3]
    assert [(r.source.endswith("a.log"), r.lineno) for r in records[:2]] == [(True, 1), (True, 4)]
    assert reader.unparsed == 1
    assert "skipped 1 of 4 lines" in reader.warning()
    assert reader.warning().endswith("a.log:3)")
