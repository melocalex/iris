"""Stage 0 must put a Python finding on the diff line that holds the code."""
from __future__ import annotations

import json
import time

import pytest

from agents.iris import __main__ as cli
from agents.iris.analyzers.python_analyzer import analyze_python_source
from agents.iris.preflight import analyze_pr

_CALL = "requests.get(u, timeout=5, verify=False)"
_CR_CONTEXT = " a = 1\rb = 2\rc = 3\rd = 4"


def _diff(*lines: str) -> str:
    header = "diff --git a/app/client.py b/app/client.py\n"
    return header + f"@@ -10,{len(lines)} +10,{len(lines)} @@\n" + "\n".join(lines) + "\n"


def _tls_lines(result: dict) -> list[int]:
    return [a["file_line"] for a in result["alerts"] if "verify=False" in a["message"]]


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([_CR_CONTEXT, f"+{_CALL}", " e = 5"], 11),
        ([f"+# note\r{_CALL}", " e = 5"], 10),  # Python runs the code after the CR.
        (["     )", _CR_CONTEXT, f"+{_CALL}", " e = 5"], 12),
        (["     )", f"+# note\r{_CALL}", " e = 5"], 11),
    ],
    ids=["ast-context", "ast-comment", "fallback-context", "fallback-comment"],
)
def test_lone_cr_does_not_move_or_hide_a_blocker(lines: list[str], expected: int) -> None:
    assert _tls_lines(analyze_pr(_diff(*lines))) == [expected]


def test_lone_cr_in_full_source_does_not_move_a_blocker() -> None:
    lines = [_CR_CONTEXT, f"+{_CALL}", " e = 5"]
    source = "x = 1\n" * 9 + "\n".join(line[1:] for line in lines) + "\n"
    result = analyze_pr(_diff(*lines), load_source=lambda _path: source)
    assert _tls_lines(result) == [11]
    assert result["coverage_gaps"] == []


@pytest.mark.parametrize("separator", list("\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"), ids=ascii)
def test_other_separators_do_not_move_a_fallback_blocker(separator: str) -> None:
    after = [" b = 2", " c = 3"]
    unparseable = ["     )", f" a = 1  # {separator}", f"+{_CALL}", *after]
    assert _tls_lines(analyze_pr(_diff(*unparseable))) == [12]
    # This hunk parses only after the analyzer normalizes its indentation.
    mixed_indent = [f"         a = 1  # {separator}", "     b = 2", f"+   {_CALL}", *after]
    assert _tls_lines(analyze_pr(_diff(*mixed_indent))) == [12]


def test_unchanged_blocker_beside_separators_stays_clean() -> None:
    for context in (_CR_CONTEXT, " a = 1  # \x0c"):
        for first in ([], ["     )"]):
            assert analyze_pr(_diff(*first, context, f" {_CALL}", "+y = 1"))["alerts"] == []


def test_crlf_diff_gives_the_same_findings_as_lf() -> None:
    lines = [" a = 1", f"+{_CALL}", " b = 2"]
    assert analyze_pr(_diff(*(f"{line}\r" for line in lines)))["alerts"] == analyze_pr(_diff(*lines))["alerts"]


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_cli_preflight_keeps_a_lone_cr(tmp_path, capsys, newline: str) -> None:
    diff = tmp_path / "pr.diff"
    diff.write_bytes(_diff(" a = 1", f"+# note\r{_CALL}").replace("\n", newline).encode())
    assert cli.main(["--preflight", str(diff)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["touched_files"] == ["app/client.py"]
    assert _tls_lines(result) == [11]


@pytest.mark.parametrize(
    ("code", "logged"),
    [
        ("print(password)", True),
        ("logger . info (user, token)", True),
        ("log.debug(x); y = cvv", True),
        ("password = read(); print(x)", False),
        ("blueprint(password)", False),
        ("log.debug(tokens)", False),
    ],
)
def test_fallback_log_rule_matches_an_identifier_after_the_call(code: str, logged: bool) -> None:
    findings = analyze_python_source("app/client.py", f"    )\n{code}\n")
    assert any("identifier logged" in f["message"] for f in findings) is logged


def test_fallback_log_rule_is_fast_on_one_long_line() -> None:
    started = time.perf_counter()
    analyze_pr(_diff("     )", "+" + "log(" * 10_000))
    assert time.perf_counter() - started < 2  # The old pattern took about 9 seconds.
