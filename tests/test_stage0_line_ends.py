"""Stage 0 must read the code after a line end that the diff does not show as a new line."""
from __future__ import annotations

import time

import pytest

from agents.iris.preflight import analyze_pr

_SCHEMA = "prisma/schema.prisma"


def _diff(path: str, *lines: str, eol: str = "\n") -> str:
    header = f"diff --git a/{path} b/{path}\n@@ -1,{len(lines)} +1,{len(lines)} @@\n"
    return header + eol.join(lines) + eol


def _messages(result: dict) -> list[str]:
    return [a["message"] for a in result["alerts"] if a["path"]]


@pytest.mark.parametrize(
    ("path", "lines", "expected"),
    [
        ("db/migrations/1.sql", ["+-- note\rDROP TABLE users;"], "DROP COLUMN/TABLE"),
        ("app/a.ts", ["+// note\rconsole.log(password);"], "PII field written to logs"),
        ("app/a.ts", ["+// note\u2028console.log(password);"], "PII field written to logs"),
        ("app/a.ts", ["+// note\u2029console.log(password);"], "PII field written to logs"),
        ("app/a.tsx", [" // note\r<svg", "+ onKeyDown={f}>"], "`onKeyDown` attached"),
        ("app/A.java", ["+// note\rlog.info(cvv);"], "masked before logging"),
        ("app/A.kt", ["+// note\rlog.info(cvv)"], "masked before logging"),
        (_SCHEMA, [" model User {", "+\r  name String"], "Required field `name`"),
        (_SCHEMA, [" model User {", "+// note\r  name String"], "Required field `name`"),
    ],
    ids=["sql", "js-cr", "js-ls", "js-ps", "tsx-context", "java", "kotlin", "prisma", "prisma-comment"],
)
def test_line_end_in_a_diff_line_does_not_hide_code(path: str, lines: list[str], expected: str) -> None:
    assert any(expected in message for message in _messages(analyze_pr(_diff(path, *lines))))


def test_lone_cr_in_a_diff_without_hunks_does_not_hide_code() -> None:
    diff = "diff --git a/db/1.sql b/db/1.sql\n+-- note\rDROP TABLE users;\n"
    assert any("DROP COLUMN/TABLE" in message for message in _messages(analyze_pr(diff)))


@pytest.mark.parametrize("dialect", ["postgres", "mysql", "sqlite", "sqlserver", "oracle"])
@pytest.mark.parametrize(
    "lines",
    [["-- note\rDROP TABLE users;"], ["-- note\r/*", "DROP TABLE users;", "-- */"]],
    ids=["cr-ends-comment", "cr-stays-in-comment"],
)
def test_sql_is_read_both_ways_at_a_lone_cr(dialect: str, lines: list[str]) -> None:
    # PostgreSQL runs the first DROP. SQLite runs the second one. The dialect can be a guess.
    messages = _messages(analyze_pr(_diff(f"db/{dialect}/1.sql", *(f"+{line}" for line in lines))))
    assert len(messages) == 1 and "DROP COLUMN/TABLE" in messages[0]


def test_sql_string_in_a_python_migration_is_read_both_ways() -> None:
    diff = _diff("alembic/versions/1.py", '+op.execute("-- note\\rDROP TABLE users")')
    assert any("DROP COLUMN/TABLE" in message for message in _messages(analyze_pr(diff)))


@pytest.mark.parametrize(
    ("pattern", "line"),
    [("(?m)^danger", "+a\rdanger"), ("curl.*evil", "+curl -s\r evil")],
    ids=["cr-ends-line", "cr-inside-line"],
)
def test_custom_rule_reads_a_lone_cr_both_ways(tmp_path, pattern: str, line: str) -> None:
    rules = tmp_path / "preflight.yml"
    rules.write_text(f"rules:\n  - {{id: r, pattern: '{pattern}', message: custom}}\n")
    assert _messages(analyze_pr(_diff("run.txt", line), custom_rules_path=rules)) == ["custom"]


@pytest.mark.parametrize(
    ("path", "lines"),
    [
        ("db/migrations/1.sql", ["+-- note \x0c DROP TABLE users;"]),
        ("app/a.ts", ["+// note \x0c console.log(password);"]),
        ("app/A.java", ["+// note \u2028 log.info(cvv);"]),
        (_SCHEMA, [" model User {", "+// note \x0c name String"]),
        (_SCHEMA, ["+// note\rmodel User {", "+  name String", "+}"]),  # Every field of a new model is safe.
    ],
    ids=["sql", "js", "java", "prisma", "prisma-new-model"],
)
def test_text_that_stays_in_the_comment_is_clean(path: str, lines: list[str]) -> None:
    assert _messages(analyze_pr(_diff(path, *lines))) == []


@pytest.mark.parametrize(
    ("path", "lines"),
    [
        ("db/migrations/1.sql", ["+-- note", "+DROP TABLE users;"]),
        ("app/a.ts", ["+// note", "+console.log(password);"]),
        (_SCHEMA, [" model User {", "+  name String"]),
    ],
    ids=["sql", "js", "prisma"],
)
def test_crlf_diff_gives_the_same_alerts_as_lf(path: str, lines: list[str]) -> None:
    lf = _diff(path, *lines)
    expected = analyze_pr(lf)["alerts"]
    assert expected
    assert analyze_pr(_diff(path, *lines, eol="\r\n"))["alerts"] == expected  # Git writes the headers with LF.
    assert analyze_pr(lf.replace("\n", "\r\n"))["alerts"] == expected


@pytest.mark.parametrize(
    ("path", "lines"),
    [
        ("app/A.java", ["class A { void f() {", "var a = card.cvv;", "// note\rlog.info(a);", "} }"]),
        ("app/A.kt", ["fun f() {", "val a = card.cvv", "// note\rlog.info(a)", "}"]),
    ],
    ids=["java", "kotlin"],
)
def test_semantic_analysis_of_a_lone_cr_is_a_coverage_gap(tmp_path, path: str, lines: list[str]) -> None:
    pytest.importorskip("tree_sitter_kotlin")
    rules = tmp_path / "preflight.yml"
    rules.write_text("semantic: true")

    def gaps(eol: str, rows: list[str]) -> list[str]:
        diff = _diff(path, *(f"+{row}" for row in rows), eol=eol)
        source = eol.join(rows) + eol
        return analyze_pr(diff, load_source=lambda _path: source, custom_rules_path=rules)["coverage_gaps"]

    assert gaps("\n", lines) == [f"{path}: semantic parse does not support a lone CR"]
    assert gaps("\r\n", [row.replace("\r", " ") for row in lines]) == []


@pytest.mark.parametrize(
    "header",
    [
        "diff --git a/api.json b/new.json\nsimilarity index 100%\nrename from api.json\nrename to new.json\n",
        "diff --git a/api.json b/api.json\ndeleted file mode 100644\n--- a/api.json\n+++ /dev/null\n@@ -1 +0,0 @@\n-{}\n",
    ],
    ids=["rename", "delete"],
)
def test_crlf_headers_keep_the_contract_checks(tmp_path, header: str) -> None:
    rules = tmp_path / "preflight.yml"
    rules.write_text(
        "contracts:\n  - {provider: o/api, path: api.json, consumer: o/app, consumer_path: c.ts, pointer: /id}\n"
    )
    expected = analyze_pr(header, repo="o/api", custom_rules_path=rules)
    assert "Contract /id is missing" in _messages(expected)[0]
    crlf = analyze_pr(header.replace("\n", "\r\n"), repo="o/api", custom_rules_path=rules)
    assert (crlf["alerts"], crlf["coverage_gaps"]) == (expected["alerts"], expected["coverage_gaps"])


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("app/A.java", "// note \\u000a log.info(cvv);"),
        ("app/A.java", "// note \\uuu000D log.info(cvv);"),
        ("app/A.java", "// note \\\\\\u000a log.info(cvv);"),
        ("app/A.java", "log.info(\\u0063vv);"),
        ("app/A.java", "s = \"\\u005c\\u0022\"; log.info(cvv); t = \"\";"),
        ("app/A.java", "q = '\\u0022'; log.info(cvv); s = \"\";"),
        ("app/A.java", "q = '\"'; log.info(cvv); s = \"\";"),
        ("app/A.kt", "q = '\\\"'; log.info(cvv); s = \"\""),
    ],
    ids=["lf", "cr", "odd-backslashes", "name", "string", "escaped-quote", "java-quote", "kotlin-quote"],
)
def test_jvm_escape_or_quote_does_not_hide_code(path: str, line: str) -> None:
    assert any("masked before logging" in message for message in _messages(analyze_pr(_diff(path, f"+{line}"))))


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("app/A.java", "// note \\\\u000a log.info(cvv);"),
        ("app/A.java", "// note \\u002a\\u002f log.info(cvv);"),
        ("app/A.java", "s = \"// \\u005c\\u005c log.info(cvv)\";"),
        ("app/A.kt", "// note \\u000a log.info(cvv)"),
    ],
    ids=["even-backslashes", "line-comment", "string", "kotlin"],
)
def test_jvm_text_that_the_compiler_does_not_run_is_clean(path: str, line: str) -> None:
    assert _messages(analyze_pr(_diff(path, f"+{line}"))) == []


def test_custom_rule_reads_a_java_escape_both_ways(tmp_path) -> None:
    rules = tmp_path / "preflight.yml"
    rules.write_text("rules:\n  - {id: a, pattern: evil, message: name}\n  - {id: b, pattern: u0065, message: escape}\n")
    assert _messages(analyze_pr(_diff("app/A.java", "+\\u0065vil();"), custom_rules_path=rules)) == ["name", "escape"]


@pytest.mark.parametrize(
    ("line", "alerts", "gaps"),
    [
        ("log.info(a);", 1, []),
        ("log.\\u0069nfo(a);", 1, []),
        ("// note \\u000a log.info(a);", 0, ["app/A.java: semantic parse does not support an escaped line end"]),
        ("// note \\u000d log.info(a);", 0, ["app/A.java: semantic parse does not support a lone CR"]),
        ("char c = '\\u0000'; String s = \"\\ud83d\\ude00\"; log.info(a);", 1, []),
    ],
    ids=["control", "name", "lf", "cr", "usual-literals"],
)
def test_semantic_analysis_reads_java_escapes(tmp_path, line: str, alerts: int, gaps: list[str]) -> None:
    pytest.importorskip("tree_sitter_kotlin")
    rules = tmp_path / "preflight.yml"
    rules.write_text("semantic: true")
    rows = ["class A { void f() {", "var a = card.cvv;", line, "} }"]
    diff = _diff("app/A.java", *(f"+{row}" for row in rows))
    result = analyze_pr(diff, load_source=lambda _path: "\n".join(rows) + "\n", custom_rules_path=rules)
    assert result["coverage_gaps"] == gaps
    assert [a["file_line"] for a in result["alerts"] if "Sensitive value" in a["message"]] == [3] * alerts


@pytest.mark.parametrize("part", ["\\", "u", "\\u00", "\\u0061"], ids=["backslash", "u", "open", "escape"])
def test_java_escapes_in_a_long_line_take_linear_time(part: str) -> None:
    line = "\\" + part * (400_000 // len(part))  # The time must not grow with the square of this length.
    start = time.perf_counter()
    analyze_pr(_diff("app/A.java", f"+{line}"))
    assert time.perf_counter() - start < 5
