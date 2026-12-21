"""Comment- and quote-aware SQL migration statement analyzer (handles multi-line SQL properly)."""
from __future__ import annotations

import re


def split_sql_statements(sql: str) -> list[str]:
    """Split SQL text into normalized statements, ignoring comments and semicolons inside quotes/dollar-quotes."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    dollar_tag: str | None = None

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if dollar_tag is not None:
            if sql.startswith(dollar_tag, i):
                buf.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
                continue
            buf.append(ch)
            i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "'" and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue

        # Strip -- line comments
        if ch == "-" and nxt == "-":
            while i < n and sql[i] != "\n":
                i += 1
            buf.append(" ")
            continue

        # Strip /* ... */ block comments
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            buf.append(" ")
            continue

        # Enter dollar-quoted block (e.g. $tag$ ... $tag$)
        if ch == "$":
            m = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if m:
                dollar_tag = m.group(0)
                buf.append(dollar_tag)
                i += len(dollar_tag)
                continue

        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue

        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue

        if ch == ";":
            stmt = " ".join("".join(buf).split())
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = " ".join("".join(buf).split())
    if tail:
        statements.append(tail)
    return statements


def analyze_sql_migration(path: str, sql: str) -> list[dict[str, str]]:
    """Inspect complete SQL statements for rolling-deploy & lock hazards regardless of line wrapping."""
    findings: list[dict[str, str]] = []
    for stmt in split_sql_statements(sql):
        upper = stmt.upper()

        if "ALTER TABLE" in upper and "ADD COLUMN" in upper and "NOT NULL" in upper and "DEFAULT" not in upper:
            findings.append({
                "severity": "blocker",
                "category": "integrity",
                "path": path,
                "message": "ADD COLUMN ... NOT NULL without DEFAULT breaks rolling deploys and older app replicas.",
            })
        elif "ALTER TABLE" in upper and "ALTER COLUMN" in upper and "SET NOT NULL" in upper:
            findings.append({
                "severity": "blocker",
                "category": "integrity",
                "path": path,
                "message": "ALTER COLUMN ... SET NOT NULL takes a heavy lock and can fail older replicas during rollout.",
            })

        if re.search(r"\bDROP\s+(?:COLUMN|TABLE|TYPE)\b", upper):
            findings.append({
                "severity": "blocker",
                "category": "integrity",
                "path": path,
                "message": "DROP COLUMN/TABLE/TYPE in a single migration breaks older running replicas; use expand-contract.",
            })

        if re.search(r"\bRENAME\s+(?:COLUMN|TO)\b", upper) or ("ALTER TYPE" in upper and "RENAME VALUE" in upper):
            findings.append({
                "severity": "blocker",
                "category": "integrity",
                "path": path,
                "message": "Renaming a column, table, or enum value breaks older replicas during rolling deploy.",
            })

        if "ALTER COLUMN" in upper and re.search(r"\b(?:SET\s+DATA\s+)?TYPE\b", upper):
            findings.append({
                "severity": "fix",
                "category": "integrity",
                "path": path,
                "message": "ALTER COLUMN TYPE can rewrite the table under ACCESS EXCLUSIVE lock on hot tables.",
            })

        if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", upper) and "CONCURRENTLY" not in upper:
            findings.append({
                "severity": "fix",
                "category": "integrity",
                "path": path,
                "message": "CREATE INDEX without CONCURRENTLY blocks writes on hot tables (PostgreSQL).",
            })

        if (
            "ADD CONSTRAINT" in upper
            and re.search(r"\b(?:FOREIGN\s+KEY|CHECK)\b", upper)
            and "NOT VALID" not in upper
        ):
            findings.append({
                "severity": "fix",
                "category": "integrity",
                "path": path,
                "message": "ADD CONSTRAINT FOREIGN KEY/CHECK without NOT VALID scans and locks writes; validate in a second step.",
            })

    return findings
