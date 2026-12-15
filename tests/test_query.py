import pytest

from logsift.query import QuerySyntaxError, compile_query, tokenize


def matches(query, record):
    return compile_query(query)(record)


@pytest.mark.parametrize(
    "query, record, expected",
    [
        ("level=error", {"level": "error"}, True),
        ("level=error", {"level": "info"}, False),
        ("level!=debug", {"level": "info"}, True),
        ("level!=debug", {}, True),
        ("level=debug", {}, False),
        ("status>=500", {"status": 503}, True),
        ("status>=500", {"status": "503"}, True),
        ("status>=500", {"status": 404}, False),
        ("status<500", {"status": "n/a"}, False),
        ("status=200", {"status": 200.0}, True),
        ('code="007"', {"code": "007"}, True),
        ('code="007"', {"code": 7}, False),
        ("code=007", {"code": 7}, True),
        ("latency>250ms", {"latency": "1.2s"}, True),
        ("latency>250ms", {"latency": "90ms"}, False),
        ("latency>0.25", {"latency": 0.3}, True),
        ("ok=true", {"ok": True}, True),
        ("user=null", {"user": None}, True),
        ('ts>="2026-03-01T10:00"', {"ts": "2026-03-01T10:05:00Z"}, True),
        ('ts>="2026-03-01T10:00"', {"ts": "2026-03-01T09:59:59Z"}, False),
    ],
)
def test_comparisons(query, record, expected):
    assert matches(query, record) is expected


def test_regex_and_negated_regex():
    assert matches('path~"^/api/v\\d+/"', {"path": "/api/v2/users"})
    assert not matches('path~"^/api/"', {"path": "/health"})
    assert matches('path!~"^/api/"', {"path": "/health"})
    assert matches('path!~"^/api/"', {})
    assert not matches('path~"."', {})


def test_regex_flags_inline():
    assert matches('msg~"(?i)timeout"', {"msg": "Upstream TIMEOUT after 30s"})


def test_boolean_logic_and_precedence():
    q = "level=error or level=warn and service=api"
    assert matches(q, {"level": "error", "service": "web"})
    assert matches(q, {"level": "warn", "service": "api"})
    assert not matches(q, {"level": "warn", "service": "web"})
    q = "(level=error or level=warn) and service=api"
    assert not matches(q, {"level": "error", "service": "web"})


def test_implicit_and():
    q = "level=error service=api"
    assert matches(q, {"level": "error", "service": "api"})
    assert not matches(q, {"level": "error", "service": "web"})


def test_not_and_exists():
    assert matches("not exists(user_id)", {"msg": "x"})
    assert not matches("not exists(user_id)", {"user_id": 0})
    assert matches("exists(user.id)", {"user": {"id": 1}})
    assert matches("not not level=info", {"level": "info"})


def test_keywords_are_case_insensitive():
    assert matches("level=error OR level=warn", {"level": "warn"})
    assert matches("NOT level=debug AND exists(level)", {"level": "info"})


def test_in_list():
    q = "service in (api, worker, 'batch job')"
    assert matches(q, {"service": "worker"})
    assert matches(q, {"service": "batch job"})
    assert not matches(q, {"service": "web"})
    assert matches("status in (500, 502)", {"status": 502})


def test_nested_and_dotted_fields():
    assert matches("http.status>=500", {"http": {"status": 500}})
    assert matches("http.status>=500", {"http.status": "500"})
    assert matches("tags.0=prod", {"tags": ["prod", "eu"]})


def test_empty_query_matches_everything():
    assert matches("", {})
    assert matches("   ", {"a": 1})


def test_escaped_quotes_in_strings():
    assert matches(r'msg="say \"hi\""', {"msg": 'say "hi"'})


@pytest.mark.parametrize(
    "query, position",
    [
        ("level=", 6),
        ("level", 5),
        ("(level=error", 12),
        ("level=error)", 11),
        ('msg="open', 4),
        ("status>>5", 7),
        ("a=1 or", 6),
        ('path~"("', 5),
        ("level = error &", 14),
    ],
)
def test_syntax_errors_point_at_the_problem(query, position):
    with pytest.raises(QuerySyntaxError) as info:
        compile_query(query)
    assert info.value.pos == position
    assert "^" in str(info.value)


def test_tokenizer_splits_operators_from_words():
    kinds = [(t.kind, t.value) for t in tokenize("status>=500 path~/api")]
    assert kinds == [
        ("WORD", "status"),
        ("OP", ">="),
        ("WORD", "500"),
        ("WORD", "path"),
        ("OP", "~"),
        ("WORD", "/api"),
        ("END", ""),
    ]
