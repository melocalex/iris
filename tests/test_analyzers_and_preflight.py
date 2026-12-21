"""Tests for structural SQL, Python AST, JS/TS analyzers and Stage 0 preflight."""
from __future__ import annotations

from agents.iris.analyzers import (
    analyze_js_ts_source,
    analyze_python_source,
    analyze_sql_migration,
    split_sql_statements,
)
from agents.iris.preflight import analyze_pr, prioritize_diff


def test_sql_analyzer_handles_multiline_and_comments() -> None:
    sql = """
    -- CREATE INDEX fake_commented ON t (a);
    CREATE
      INDEX
        idx_orders_user
      ON orders (user_id);

    ALTER TABLE users
      ADD COLUMN phone text
      NOT NULL;

    /* safe comment with ; semicolon */
    DO $$
    BEGIN
      PERFORM 1;
    END $$;
    """
    stmts = split_sql_statements(sql)
    assert len(stmts) == 3

    findings = analyze_sql_migration("migrations/001.sql", sql)
    messages = [f["message"] for f in findings]
    assert any("CONCURRENTLY" in m for m in messages)
    assert any("NOT NULL without DEFAULT" in m for m in messages)


def test_python_ast_analyzer() -> None:
    src = """
import requests
def bad(password):
    requests.get("https://example.com", verify=False)
    print(password)
    while True:
        pass
"""
    findings = analyze_python_source("app/auth.py", src)
    msgs = [str(f["message"]) for f in findings]
    assert any("verify=False" in m for m in msgs)
    assert any("timeout" in m for m in msgs)
    assert any("secret/PII" in m for m in msgs)
    assert any("Unbounded `while True:`" in m for m in msgs)


def test_js_ts_analyzer_strips_comments_and_catches_toctou() -> None:
    src = """
    // rejectUnauthorized: false (just a comment, must not trigger)
    await db.order.update({
      where: { id },
      data: { status: "PAID" },
    });
    const charge = input.amount ?? 0;
    """
    findings = analyze_js_ts_source("src/orders.ts", src)
    msgs = [str(f["message"]) for f in findings]
    assert not any("rejectUnauthorized" in m for m in msgs)
    assert any("TOCTOU" in m for m in msgs)
    assert any("monetary field" in m for m in msgs)


def test_preflight_prioritizes_critical_over_generated() -> None:
    diff = (
        "diff --git a/package-lock.json b/package-lock.json\n"
        + "+line\n" * 40
        + "diff --git a/src/auth/login.py b/src/auth/login.py\n"
        + "+def login():\n+    requests.get('https://a', verify=False)\n"
    )
    ordered = prioritize_diff(diff, limit=180)
    assert ordered.startswith("diff --git a/src/auth/login.py")

    res = analyze_pr(diff, body="hotfix pushed with --no-verify", checks=[{"name": "ci", "conclusion": "failure"}])
    assert res["has_blockers"] is True
    assert res["alert_count"] >= 3
