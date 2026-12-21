"""SQL dialect names, aliases, and best-effort detection from file path and syntax.

Resolution order used by Stage 0: explicit config (`preflight.yml` `sql:`) > path hints > syntax hints >
PostgreSQL (the historical default). Detection only needs to be good enough to pick which
dialect-specific lock/rollout rules apply; generic rules run for every dialect.
"""
from __future__ import annotations

import re

DIALECTS = ("postgres", "mysql", "sqlite", "sqlserver", "oracle")
DEFAULT_DIALECT = "postgres"

_ALIASES = {
    "postgres": "postgres",
    "postgresql": "postgres",
    "pg": "postgres",
    "psql": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "sqlite": "sqlite",
    "sqlite3": "sqlite",
    "sqlserver": "sqlserver",
    "mssql": "sqlserver",
    "tsql": "sqlserver",
    "t-sql": "sqlserver",
    "azuresql": "sqlserver",
    "oracle": "oracle",
    "plsql": "oracle",
}

DISPLAY = {
    "postgres": "PostgreSQL",
    "mysql": "MySQL/MariaDB",
    "sqlite": "SQLite",
    "sqlserver": "SQL Server",
    "oracle": "Oracle",
}


def normalize_dialect(name: str | None) -> str | None:
    if not name:
        return None
    norm = _ALIASES.get(name.strip().lower())
    if norm is None:
        raise ValueError(f"Unknown SQL dialect {name!r} (expected one of: {', '.join(sorted(_ALIASES))})")
    return norm


_PATH_HINT_RE = re.compile(
    r"(?:^|[/_.\-])(postgres(?:ql)?|pg|mysql|mariadb|sqlite3?|mssql|sqlserver|tsql|oracle|plsql)(?=$|[/_.\-])",
    re.I,
)

_SYNTAX_HINTS: dict[str, tuple[re.Pattern[str], ...]] = {
    "postgres": tuple(re.compile(p, re.I | re.M) for p in (
        r"\bCONCURRENTLY\b", r"\$[A-Za-z_]*\$", r"\bJSONB\b", r"\b(?:BIG|SMALL)?SERIAL\b",
        r"::[A-Za-z_]+", r"\bNOT\s+VALID\b", r"\bTIMESTAMPTZ\b",
    )),
    "mysql": tuple(re.compile(p, re.I | re.M) for p in (
        r"`[^`\n]+`", r"\bENGINE\s*=", r"\bAUTO_INCREMENT\b", r"\bALGORITHM\s*=", r"\bUNSIGNED\b",
        r"\b(?:MODIFY|CHANGE)\s+COLUMN\b", r"^\s*DELIMITER\b", r"\bDEFAULT\s+CHARSET\b",
    )),
    "sqlite": tuple(re.compile(p, re.I | re.M) for p in (
        r"\bAUTOINCREMENT\b", r"\bPRAGMA\b", r"\bWITHOUT\s+ROWID\b",
    )),
    "sqlserver": tuple(re.compile(p, re.I | re.M) for p in (
        r"^\s*GO\s*$", r"\bNVARCHAR\s*\(\s*(?:MAX|\d+)", r"\[dbo\]|\bdbo\.", r"\bIDENTITY\s*\(",
        r"\bsp_rename\b", r"\bNONCLUSTERED\b", r"\bONLINE\s*=\s*ON\b", r"\bWITH\s+NOCHECK\b",
    )),
    "oracle": tuple(re.compile(p, re.I | re.M) for p in (
        r"\bN?VARCHAR2\b", r"\bNUMBER\s*\(", r"^\s*/\s*$", r"\bNOVALIDATE\b", r"\bNOLOGGING\b", r"\bSYSDATE\b",
    )),
}


_COMMENTS_AND_STRINGS_RE = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'", re.S)


def detect_dialect(path: str, sql: str) -> str | None:
    """Guess the dialect from directory names, then from syntax. Returns None when there is no clear winner.

    Only directories count (never the file name), and comments and string literals are ignored, so a
    PR author cannot change which rules run by naming a file `..._oracle.sql` or writing a comment.
    Expand-contract blockers (NOT NULL without DEFAULT, DROP, RENAME, SET NOT NULL) apply to every dialect,
    so a wrong guess can only change dialect-specific lock rules.
    """
    directory = (path or "").rsplit("/", 1)[0] if "/" in (path or "") else ""
    m = _PATH_HINT_RE.search(directory)
    if m:
        return normalize_dialect(m.group(1))
    code = _COMMENTS_AND_STRINGS_RE.sub(" ", sql or "")
    scores = {d: sum(1 for p in pats if p.search(code)) for d, pats in _SYNTAX_HINTS.items()}
    best = max(scores.values())
    if best == 0:
        return None
    winners = [d for d, s in scores.items() if s == best]
    return winners[0] if len(winners) == 1 else None
