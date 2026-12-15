"""A small filter language for structured log records.

Examples::

    level=error
    status>=500 and path~"^/api/"
    service in (api, worker) latency>250ms
    not exists(user_id) or user.role=admin

Grammar (``and`` binds tighter than ``or``; two terms side by side mean
``and``)::

    query   := or?
    or      := and ("or" and)*
    and     := not (["and"] not)*
    not     := "not" not | primary
    primary := "(" or ")"
             | "exists" "(" FIELD ")"
             | FIELD "in" "(" value ("," value)* ")"
             | FIELD OP value
    OP      := "=" | "!=" | ">" | ">=" | "<" | "<=" | "~" | "!~"

Comparison rules:

* A bare value that reads as a number or a duration (``500``, ``1.5``,
  ``250ms``) compares numerically against fields that read as numbers.
  Durations are compared in seconds, so ``latency>250ms`` matches
  ``latency="1.2s"``.
* A quoted value is always compared as text: ``code="007"``.
* Otherwise values are compared as text. Ordered text comparison is useful
  for ISO timestamps: ``ts>="2026-03-01T10:00"``.
* ``~`` and ``!~`` search with a Python regular expression.
* A missing field never matches, except under ``!=`` and ``!~``, where it
  does: ``level!=debug`` keeps lines that have no level at all.
"""

from __future__ import annotations

import operator
import re
from dataclasses import dataclass
from typing import Callable

from .values import MISSING, as_number, lookup, to_text

Predicate = Callable[[dict], bool]

_OPS = ("!=", ">=", "<=", "!~", "=", ">", "<", "~")
_WORD = re.compile(r"[^\s()\",'=!<>~&|;]+")
_HINTS = {"&": " (use 'and')", "|": " (use 'or')"}
_COMPARE = {
    "=": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
}


class QuerySyntaxError(ValueError):
    """A query that cannot be parsed, with the position of the problem."""

    def __init__(self, message: str, text: str, pos: int) -> None:
        super().__init__(message)
        self.message = message
        self.text = text
        self.pos = pos

    def __str__(self) -> str:
        return f"{self.message}\n  {self.text}\n  {' ' * self.pos}^"


@dataclass(frozen=True)
class Token:
    kind: str  # WORD, STRING, OP, LPAREN, RPAREN, COMMA, END
    value: str
    pos: int


def tokenize(text: str) -> list[Token]:
    tokens: list[Token] = []
    i, n = 0, len(text)
    while i < n:
        char = text[i]
        if char.isspace():
            i += 1
        elif char in "\"'":
            j, buf = i + 1, []
            while j < n and text[j] != char:
                # Only the quote and the backslash itself need escaping, so
                # regexes like "\d+" can be written without doubling.
                if text[j] == "\\" and j + 1 < n and text[j + 1] in (char, "\\"):
                    buf.append(text[j + 1])
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            if j >= n:
                raise QuerySyntaxError("unterminated string", text, i)
            tokens.append(Token("STRING", "".join(buf), i))
            i = j + 1
        elif char in "(),":
            kind = {"(": "LPAREN", ")": "RPAREN", ",": "COMMA"}[char]
            tokens.append(Token(kind, char, i))
            i += 1
        else:
            op = next((o for o in _OPS if text.startswith(o, i)), None)
            if op:
                tokens.append(Token("OP", op, i))
                i += len(op)
                continue
            match = _WORD.match(text, i)
            if not match:
                raise QuerySyntaxError(f"unexpected character {char!r}{_HINTS.get(char, '')}", text, i)
            tokens.append(Token("WORD", match.group(), i))
            i = match.end()
    tokens.append(Token("END", "", n))
    return tokens


def _always(_record: dict) -> bool:
    return True


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = tokenize(text)
        self.index = 0

    # -- token helpers -------------------------------------------------
    def peek(self) -> Token:
        return self.tokens[self.index]

    def take(self) -> Token:
        token = self.tokens[self.index]
        if token.kind != "END":
            self.index += 1
        return token

    @staticmethod
    def is_keyword(token: Token, word: str) -> bool:
        return token.kind == "WORD" and token.value.lower() == word

    def error(self, message: str, token: Token) -> QuerySyntaxError:
        if token.kind == "END":
            message += ", but the query ended"
        return QuerySyntaxError(message, self.text, token.pos)

    def expect(self, kind: str, what: str) -> Token:
        token = self.take()
        if token.kind != kind:
            raise self.error(f"expected {what}", token)
        return token

    # -- grammar -------------------------------------------------------
    def parse(self) -> Predicate:
        if self.peek().kind == "END":
            return _always
        node = self.parse_or()
        token = self.peek()
        if token.kind != "END":
            raise self.error(f"unexpected {token.value!r}", token)
        return node

    def parse_or(self) -> Predicate:
        parts = [self.parse_and()]
        while self.is_keyword(self.peek(), "or"):
            self.take()
            parts.append(self.parse_and())
        if len(parts) == 1:
            return parts[0]
        return lambda record: any(part(record) for part in parts)

    def parse_and(self) -> Predicate:
        parts = [self.parse_not()]
        while True:
            token = self.peek()
            if self.is_keyword(token, "and"):
                self.take()
            elif not (token.kind == "LPAREN" or (token.kind == "WORD" and not self.is_keyword(token, "or"))):
                break
            parts.append(self.parse_not())
        if len(parts) == 1:
            return parts[0]
        return lambda record: all(part(record) for part in parts)

    def parse_not(self) -> Predicate:
        if self.is_keyword(self.peek(), "not"):
            self.take()
            inner = self.parse_not()
            return lambda record: not inner(record)
        return self.parse_primary()

    def parse_primary(self) -> Predicate:
        token = self.take()
        if token.kind == "LPAREN":
            node = self.parse_or()
            self.expect("RPAREN", "')'")
            return node
        if token.kind != "WORD":
            raise self.error("expected a field name", token)

        if self.is_keyword(token, "exists") and self.peek().kind == "LPAREN":
            self.take()
            name = self.expect("WORD", "a field name").value
            self.expect("RPAREN", "')'")
            return lambda record: lookup(record, name) is not MISSING

        name = token.value
        following = self.peek()
        if self.is_keyword(following, "in"):
            self.take()
            self.expect("LPAREN", "'(' after 'in'")
            values = [self.parse_value()]
            while self.peek().kind == "COMMA":
                self.take()
                values.append(self.parse_value())
            self.expect("RPAREN", "')'")
            options = [_comparison(name, "=", value, self.text) for value in values]
            return lambda record: any(option(record) for option in options)

        if following.kind != "OP":
            raise self.error(
                f"expected an operator after {name!r} (=, !=, >, >=, <, <=, ~, !~ or in)",
                following,
            )
        op = self.take().value
        return _comparison(name, op, self.parse_value(), self.text)

    def parse_value(self) -> Token:
        token = self.take()
        if token.kind not in ("WORD", "STRING"):
            raise self.error("expected a value", token)
        return token


def _comparison(name: str, op: str, value: Token, text: str) -> Predicate:
    raw = value.value

    if op in ("~", "!~"):
        try:
            pattern = re.compile(raw)
        except re.error as exc:
            raise QuerySyntaxError(f"bad regular expression: {exc}", text, value.pos) from None
        negate = op == "!~"

        def regex(record: dict) -> bool:
            field = lookup(record, name)
            if field is MISSING:
                return negate
            return (pattern.search(to_text(field)) is not None) != negate

        return regex

    compare = _COMPARE[op]
    number = None if value.kind == "STRING" else as_number(raw)

    def predicate(record: dict) -> bool:
        field = lookup(record, name)
        if field is MISSING:
            return op == "!="
        if number is not None:
            field_number = as_number(field)
            if field_number is not None:
                return compare(field_number, number)
            if op not in ("=", "!="):
                return False
        return compare(to_text(field), raw)

    return predicate


def compile_query(text: str | None) -> Predicate:
    """Compile a query into a function that takes a record and returns a bool.

    An empty query matches everything. Raises :class:`QuerySyntaxError`.
    """
    if not text or not text.strip():
        return _always
    return _Parser(text).parse()
