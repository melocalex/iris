"""Comment-, quote- and dialect-aware SQL migration analyzer (PostgreSQL, MySQL/MariaDB, SQLite, SQL Server, Oracle).

Generic expand-contract rules (NOT NULL without DEFAULT, DROP, RENAME) apply to every dialect. Lock and
rewrite rules are dialect-specific: a PostgreSQL-only rule such as `CREATE INDEX ... CONCURRENTLY` never
fires on MySQL, where secondary index builds are online by default.
"""
from __future__ import annotations

import re

from .sql_dialects import DEFAULT_DIALECT, DISPLAY, detect_dialect, normalize_dialect

_GO_LINE_RE = re.compile(r"(?im)^\s*GO(?:\s+\d+)?\s*$")
_SLASH_LINE_RE = re.compile(r"(?m)^\s*/\s*$")
_PLSQL_START_RE = re.compile(
    r"^\s*(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:EDITIONABLE\s+)?(?:PROCEDURE|FUNCTION|PACKAGE|TRIGGER|TYPE\s+BODY)|DECLARE|BEGIN)\b",
    re.I,
)
# Stored PL/SQL units only define code; anonymous DECLARE/BEGIN blocks run immediately and are checked
# (their `EXECUTE IMMEDIATE 'ALTER TABLE ...'` strings included).
_PLSQL_UNIT_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?"
    r"(?:PROCEDURE|FUNCTION|PACKAGE|TRIGGER|TYPE\s+BODY)\b",
    re.I,
)
_DELIMITER_RE = re.compile(r"(?im)^\s*DELIMITER\s+(\S+)\s*$")


def _norm(text: str) -> str:
    return " ".join(text.split())


def _scan(sql: str, dialect: str) -> list[str]:
    """Split on `;` outside quotes, identifiers, comments, and (PostgreSQL) dollar-quoted bodies."""
    statements: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    closer: str | None = None  # closing char of the quote/identifier we are inside
    dollar_tag: str | None = None
    hash_comments = dialect == "mysql"
    backticks = dialect in ("mysql", "sqlite")
    brackets = dialect in ("sqlserver", "sqlite")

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

        if closer is not None:
            buf.append(ch)
            if ch == closer and nxt == closer and closer in "'`]":  # doubled quote escapes itself
                buf.append(nxt)
                i += 2
                continue
            if ch == "\\" and closer == "'" and dialect == "mysql" and nxt:
                buf.append(nxt)
                i += 2
                continue
            if ch == closer:
                closer = None
            i += 1
            continue

        if (ch == "-" and nxt == "-") or (hash_comments and ch == "#"):
            while i < n and sql[i] != "\n":
                i += 1
            buf.append(" ")
            continue

        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            buf.append(" ")
            continue

        if ch == "$" and dialect == "postgres":
            m = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if m:
                dollar_tag = m.group(0)
                buf.append(dollar_tag)
                i += len(dollar_tag)
                continue

        if ch in "'\"" or (backticks and ch == "`") or (brackets and ch == "["):
            closer = "]" if ch == "[" else ch
            buf.append(ch)
            i += 1
            continue

        if ch == ";":
            stmt = _norm("".join(buf))
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = _norm("".join(buf))
    if tail:
        statements.append(tail)
    return statements


def split_sql_statements(sql: str, dialect: str | None = None) -> list[str]:
    """Split SQL into normalized statements, honouring the dialect's quoting and batch separators.

    SQL Server `GO` lines and Oracle `/` lines end a batch; Oracle PL/SQL blocks and MySQL bodies written
    under a custom `DELIMITER` stay whole instead of being cut at their inner semicolons.
    """
    d = normalize_dialect(dialect) or DEFAULT_DIALECT
    if d == "sqlserver":
        sql = _GO_LINE_RE.sub(";", sql)
    if d == "oracle" and _SLASH_LINE_RE.search(sql):
        out: list[str] = []
        for chunk in _SLASH_LINE_RE.split(sql):
            body = _scan(chunk, d)
            if body and _PLSQL_START_RE.match(body[0]):
                out.append(_norm(" ".join(body)))
            else:
                out.extend(body)
        return out
    if d == "mysql" and _DELIMITER_RE.search(sql):
        out = []
        parts = _DELIMITER_RE.split(sql)  # [text, delim, text, delim, text, ...]
        delimiter = ";"
        for idx, part in enumerate(parts):
            if idx % 2 == 1:
                delimiter = part
                continue
            if delimiter == ";":
                out.extend(_scan(part, d))
            else:
                out.extend(_norm(s) for s in part.split(delimiter) if _norm(s))
        return out
    return _scan(sql, d)


def _split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    depth, start, quote = 0, 0, ""
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "'\"`":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
    parts.append(text[start:].strip())
    return [p for p in parts if p]


# One identifier part: [bracketed], "double quoted", `backticked` (spaces allowed), or a bare word.
_IDENT = r"(?:\[[^\]]+\]|\"[^\"]+\"|`[^`]+`|[^\s.(\[\"`]+)"
_TABLE_NAME = rf"{_IDENT}(?:\s*\.\s*{_IDENT})*"
_ALTER_TABLE_RE = re.compile(
    rf"^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_TABLE_NAME}\s+(?:WITH\s+(?:NO)?CHECK\s+)?(.*)$",
    re.I | re.S,
)


def alter_table_actions(stmt: str) -> list[str]:
    """Return the comma-separated actions of every ALTER TABLE in `stmt`.

    ALTER TABLE is found anywhere, not only at the start, so DDL inside a PostgreSQL `DO $$ ... $$` block,
    a function body, or a T-SQL `BEGIN TRAN ... COMMIT` batch is still checked. Oracle
    `ADD (a ..., b ...)` is expanded into one action per column.
    """
    actions: list[str] = []
    for start in re.finditer(r"\bALTER\s+TABLE\b", stmt, re.I):
        segment = stmt[start.start():].split(";", 1)[0].strip()
        segment = re.split(r"\s+END\b", segment, maxsplit=1, flags=re.I)[0]
        m = _ALTER_TABLE_RE.match(segment)
        if not m:
            continue
        for action in _split_top_level(m.group(1)):
            inner = re.match(r"^(ADD|MODIFY)\s*\((.*)\)$", action, re.I | re.S)
            if inner:
                actions.extend(f"{inner.group(1)} {part}" for part in _split_top_level(inner.group(2)))
            else:
                actions.append(action)
    return actions


_ADD_COLUMN_RE = re.compile(
    r"^ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?!(?:CONSTRAINT|INDEX|KEY|PRIMARY|UNIQUE|FOREIGN|CHECK|FULLTEXT|SPATIAL|PARTITION|PERIOD)\b)\S",
    re.I,
)
_DROP_COLUMN_RE = re.compile(
    r"^DROP\s+(?!(?:INDEX|KEY|PRIMARY|FOREIGN|CONSTRAINT|CHECK|DEFAULT|PARTITION|PERIOD|SYSTEM)\b)\S", re.I
)
_AUTO_FILLED_RE = re.compile(r"\b(?:DEFAULT|IDENTITY|AUTO_INCREMENT|AUTOINCREMENT|GENERATED|SERIAL|BIGSERIAL)\b", re.I)


def _finding(path: str, severity: str, message: str, dialect: str) -> dict[str, str]:
    return {"severity": severity, "category": "integrity", "path": path, "message": message, "dialect": dialect}


def _generic_rules(stmt: str, actions: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    upper = stmt.upper()
    for action in actions:
        if _ADD_COLUMN_RE.match(action) and re.search(r"\bNOT\s+NULL\b", action, re.I) and not _AUTO_FILLED_RE.search(action):
            out.append(("blocker", "ADD COLUMN ... NOT NULL without DEFAULT breaks rolling deploys and older app replicas."))
    if re.search(r"\bDROP\s+(?:COLUMN|TABLE)\b", upper) or any(_DROP_COLUMN_RE.match(a) for a in actions):
        out.append(("blocker", "DROP COLUMN/TABLE in a single migration breaks older running replicas; use expand-contract."))
    renames = re.search(r"\bRENAME\s+(?:COLUMN|TO|TABLE|AS)\b", upper) or re.search(r"\bSP_RENAME\b", upper)
    for action in actions:
        change = re.match(r"^CHANGE\s+(?:COLUMN\s+)?(\S+)\s+(\S+)\s", action, re.I)
        if change and change.group(1).strip("`\"").lower() != change.group(2).strip("`\"").lower():
            renames = True
    if renames:
        out.append(("blocker", "Renaming a column, table, or enum value breaks older replicas during rolling deploy."))
    # PostgreSQL-syntax blockers run for every dialect: the syntax cannot occur elsewhere (no false
    # positives), and a guessed dialect must never switch a blocker off.
    if "ALTER COLUMN" in upper and "SET NOT NULL" in upper:
        out.append(("blocker", "ALTER COLUMN ... SET NOT NULL takes a heavy lock and can fail older replicas during rollout."))
    if "ALTER TYPE" in upper and "RENAME VALUE" in upper:
        out.append(("blocker", "Renaming a column, table, or enum value breaks older replicas during rolling deploy."))
    if re.search(r"\bDROP\s+TYPE\b", upper):
        out.append(("blocker", "DROP TYPE in a single migration breaks older running replicas; use expand-contract."))
    return out


def _postgres_rules(stmt: str, actions: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    upper = stmt.upper()
    if "ALTER COLUMN" in upper and re.search(r"\b(?:SET\s+DATA\s+)?TYPE\b", upper):
        out.append(("fix", "ALTER COLUMN TYPE can rewrite the table under ACCESS EXCLUSIVE lock on hot tables."))
    if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", upper) and "CONCURRENTLY" not in upper:
        out.append(("fix", "CREATE INDEX without CONCURRENTLY blocks writes on hot tables (PostgreSQL)."))
    if "ADD CONSTRAINT" in upper and re.search(r"\b(?:FOREIGN\s+KEY|CHECK)\b", upper) and "NOT VALID" not in upper:
        out.append(("fix", "ADD CONSTRAINT FOREIGN KEY/CHECK without NOT VALID scans and locks writes; validate in a second step."))
    return out


def _mysql_rules(stmt: str, actions: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    upper = stmt.upper()
    instant = re.search(r"\bALGORITHM\s*=\s*INSTANT\b", upper)
    inplace_no_lock = re.search(r"\bALGORITHM\s*=\s*INPLACE\b", upper) and re.search(r"\bLOCK\s*=\s*NONE\b", upper)
    if instant or inplace_no_lock:
        return out  # MySQL refuses the statement instead of silently falling back to a blocking copy
    if any(re.match(r"^(?:MODIFY|CHANGE)\b", a, re.I) for a in actions):
        out.append(("fix", "MODIFY/CHANGE COLUMN usually needs ALGORITHM=COPY (table rebuild, writes blocked). "
                           "Pin `ALGORITHM=INPLACE, LOCK=NONE` to fail fast, or use gh-ost / pt-online-schema-change."))
    if re.search(r"\bFOREIGN\s+KEY\b", upper) and upper.startswith("ALTER TABLE"):
        out.append(("fix", "Adding a FOREIGN KEY runs INPLACE only with foreign_key_checks=OFF; otherwise MySQL copies "
                           "the table. Pin `ALGORITHM=INPLACE, LOCK=NONE` or use an online schema change tool."))
    return out


def _sqlite_rules(stmt: str, actions: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for action in actions:
        if _ADD_COLUMN_RE.match(action):
            if re.search(r"\b(?:PRIMARY\s+KEY|UNIQUE)\b", action, re.I):
                out.append(("blocker", "SQLite cannot ADD COLUMN with PRIMARY KEY or UNIQUE; the migration fails. Rebuild the table."))
            if re.search(r"\bDEFAULT\s+(?:CURRENT_(?:TIME|DATE|TIMESTAMP)\b|\()", action, re.I):
                out.append(("blocker", "SQLite cannot ADD COLUMN with a CURRENT_* or expression default; the migration fails."))
            if re.search(r"\bGENERATED\b.*\bSTORED\b", action, re.I):
                out.append(("blocker", "SQLite cannot ADD a STORED generated column (only VIRTUAL); the migration fails."))
        elif re.match(r"^(?:ALTER\s+COLUMN|MODIFY|ADD\s+CONSTRAINT|DROP\s+CONSTRAINT)\b", action, re.I):
            out.append(("blocker", "SQLite ALTER TABLE does not support ALTER COLUMN/MODIFY/ADD or DROP CONSTRAINT; "
                                   "use the 12-step table rebuild."))
    return out


def _sqlserver_rules(stmt: str, actions: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    upper = stmt.upper()
    if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?(?:(?:NON)?CLUSTERED\s+)?INDEX\b", upper) and not re.search(r"\bONLINE\s*=\s*ON\b", upper):
        out.append(("fix", "CREATE INDEX without WITH (ONLINE = ON) blocks writes while it builds "
                           "(online index builds need Enterprise edition or Azure SQL)."))
    if "ADD CONSTRAINT" in upper and re.search(r"\b(?:FOREIGN\s+KEY|CHECK)\b", upper) and "NOCHECK" not in upper:
        out.append(("fix", "ADD CONSTRAINT FOREIGN KEY/CHECK validates every row; add it WITH NOCHECK and validate later."))
    if any(re.match(r"^ALTER\s+COLUMN\b", a, re.I) for a in actions):
        out.append(("fix", "ALTER COLUMN can be a size-of-data operation under a schema-modification lock on large tables."))
    return out


def _oracle_rules(stmt: str, actions: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    upper = stmt.upper()
    if re.search(r"\bCREATE\s+(?:UNIQUE\s+|BITMAP\s+)?INDEX\b", upper) and not re.search(r"\bONLINE\b", upper):
        out.append(("fix", "CREATE INDEX without ONLINE blocks DML while it builds (ONLINE needs Enterprise Edition)."))
    if "ADD CONSTRAINT" in upper and re.search(r"\b(?:FOREIGN\s+KEY|CHECK)\b", upper) and "NOVALIDATE" not in upper:
        out.append(("fix", "ADD CONSTRAINT without ENABLE NOVALIDATE scans the table; add NOVALIDATE, then VALIDATE separately."))
    if any(re.match(r"^MODIFY\b", a, re.I) for a in actions):
        out.append(("fix", "MODIFY on a populated column (type or NOT NULL) can scan and lock the table."))
    return out


_DIALECT_RULES = {
    "postgres": _postgres_rules,
    "mysql": _mysql_rules,
    "sqlite": _sqlite_rules,
    "sqlserver": _sqlserver_rules,
    "oracle": _oracle_rules,
}


def analyze_sql_migration(path: str, sql: str, dialect: str | None = None) -> list[dict[str, str]]:
    """Inspect complete SQL statements for rolling-deploy and lock hazards in the resolved dialect.

    PostgreSQL ends a `--` comment at a lone CR. SQLite does not. The dialect can be a guess, so SQL with
    a lone CR is read both ways and the findings are joined.
    """
    sql = sql.replace("\r\n", "\n")
    if "\r" in sql:
        ends_line, inside_line = (analyze_sql_migration(path, sql.replace("\r", c), dialect) for c in "\n ")
        return ends_line + [f for f in inside_line if f not in ends_line]
    d = normalize_dialect(dialect) or detect_dialect(path, sql) or DEFAULT_DIALECT
    label = DISPLAY[d]
    findings: list[dict[str, str]] = []
    for stmt in split_sql_statements(sql, d):
        if d == "oracle" and _PLSQL_UNIT_RE.match(stmt):
            continue  # stored PL/SQL units (procedures, packages, triggers) are not schema changes
        for part in _with_dynamic_sql(stmt):
            actions = alter_table_actions(part)
            for severity, message in _generic_rules(part, actions) + _DIALECT_RULES[d](part, actions):
                if d != DEFAULT_DIALECT and "(PostgreSQL)" not in message:
                    message = f"[{label}] {message}"
                findings.append(_finding(path, severity, message, d))
    return findings


_EXECUTE_IMMEDIATE_RE = re.compile(r"\bEXECUTE\s+IMMEDIATE\s+'((?:[^']|'')*)'", re.I)


def _with_dynamic_sql(stmt: str) -> list[str]:
    """Split out `EXECUTE IMMEDIATE '...'` literals (Oracle PL/SQL) as statements of their own.

    The literal is unescaped (`''` -> `'`) and removed from the enclosing block, so its DDL is checked
    exactly once and as complete SQL, not as a fragment that still carries the closing quote.
    """
    dynamic: list[str] = []

    def pull(match: re.Match[str]) -> str:
        dynamic.append(match.group(1).replace("''", "'").strip().rstrip(";"))
        return "EXECUTE IMMEDIATE NULL"

    return [_EXECUTE_IMMEDIATE_RE.sub(pull, stmt), *dynamic]
