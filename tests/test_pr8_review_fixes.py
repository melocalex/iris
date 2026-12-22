"""Regression tests for the Iris reviews of PR #8 (findings F6 and F7) and PR #11 (finding A1)."""
from __future__ import annotations

import ast

import pytest

from agents.iris.analyzers import python_analyzer
from agents.iris.preflight import analyze_pr

_ADDED_BLOCKER = "+r = requests.get(u, verify=False)"
_ATTRIBUTE_CHAIN = "x = a" + ".b" * 200_000
_UNARY_CHAIN = "x = " + "-" * 200_000 + "1"


def _diff(*lines: str, path: str = "app/client.py") -> str:
    return f"diff --git a/{path} b/{path}\n@@ -10,{len(lines)} +10,{len(lines)} @@\n" + "\n".join(lines) + "\n"


def _tls_lines(result: dict) -> list[int]:
    return [a["file_line"] for a in result["alerts"] if "verify=False" in a["message"]]


@pytest.mark.parametrize(
    "lines",
    [
        ["+" + _ATTRIBUTE_CHAIN],  # RecursionError
        ["+" + _UNARY_CHAIN],  # MemoryError
        ["+x = '\ud800'"],  # UnicodeEncodeError, a ValueError
        ["     )", "+x = '\x00'"],  # SystemError from tokenize on Python 3.12 and 3.13
    ],
    ids=["attribute-chain", "unary-chain", "surrogate", "nul-after-unparseable-context"],
)
@pytest.mark.parametrize("path", ["app/client.py", "app/migrations/0002_client.py"])
def test_f6_hostile_line_is_a_coverage_gap_and_hides_no_blocker(lines: list[str], path: str) -> None:
    result = analyze_pr(_diff(*lines, _ADDED_BLOCKER, path=path))
    assert result["coverage_gaps"] == [f"{path}: Python parse incomplete near line 10"]
    assert _tls_lines(result) == [10 + len(lines)]


@pytest.mark.parametrize("source", [_ATTRIBUTE_CHAIN, _UNARY_CHAIN], ids=["attribute-chain", "unary-chain"])
def test_f6_parse_snippet_returns_none_on_hostile_source(source: str) -> None:
    assert python_analyzer._parse_python_snippet("app/client.py", source) is None


def test_f6_null_byte_value_error_is_a_coverage_gap(monkeypatch) -> None:
    # Python 3.11.0 to 3.11.3 raise ValueError for a NUL byte. Later versions raise SyntaxError.
    def parse(*_args, **_kwargs):
        raise ValueError("source code string cannot contain null bytes")

    monkeypatch.setattr(ast, "parse", parse)
    result = analyze_pr(_diff("+x = '\x00'", _ADDED_BLOCKER))
    assert result["coverage_gaps"] == ["app/client.py: Python parse incomplete near line 10"]
    assert _tls_lines(result) == [11]


@pytest.mark.parametrize("error", [ValueError, RecursionError, MemoryError])
def test_a1_only_a_syntax_error_starts_another_parse(monkeypatch, error: type[Exception]) -> None:
    calls = []

    def parse(*_args, **_kwargs):
        calls.append(1)
        raise error

    monkeypatch.setattr(ast, "parse", parse)
    assert python_analyzer._parse_python_snippet("app/client.py", "x = 1") is None
    assert len(calls) == 1


def test_f7_context_line_does_not_hide_added_blocker() -> None:
    context = ["     )", " old = requests.get(u, verify=False)"]
    assert _tls_lines(analyze_pr(_diff(*context, _ADDED_BLOCKER))) == [12]
    # Every added match is reported, and an unchanged match alone stays clean.
    assert _tls_lines(analyze_pr(_diff(*context, _ADDED_BLOCKER, " y = 1", _ADDED_BLOCKER))) == [12, 14]
    assert analyze_pr(_diff(*context, "+y = 1"))["alerts"] == []


@pytest.mark.parametrize(
    "code",
    ["run(c, shell=True)", "eval(c)", "while True:", "print(password)"],
)
def test_f7_every_fallback_rule_reports_the_added_line(code: str) -> None:
    alerts = analyze_pr(_diff("     )", f" {code}", f"+{code}"))["alerts"]
    assert [a["file_line"] for a in alerts] == [12]
