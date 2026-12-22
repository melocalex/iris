"""SQLite runtime store with WAL mode, versioned migrations, 0600 backups, and retention pruning."""
from __future__ import annotations

import datetime
import os
import sqlite3
from pathlib import Path
from typing import Protocol

SCHEMA_VERSION = 4

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    actor TEXT,
    source_type TEXT,
    dedup_key TEXT UNIQUE,
    sensitivity TEXT NOT NULL DEFAULT 'normal',
    payload TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_events_kind_ts ON events(kind, ts);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    owner TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'team',
    kind TEXT NOT NULL DEFAULT 'note',
    subject TEXT,
    body TEXT NOT NULL,
    sensitivity TEXT NOT NULL DEFAULT 'normal'
);
CREATE INDEX IF NOT EXISTS ix_notes_scope_ts ON notes(scope, ts);

CREATE TABLE IF NOT EXISTS commitments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    owner TEXT NOT NULL,
    description TEXT NOT NULL,
    due_at TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled'))
);

CREATE TABLE IF NOT EXISTS interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    channel TEXT NOT NULL,
    message_ref TEXT,
    person_id TEXT,
    repo TEXT,
    pr_number INTEGER,
    summary TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'sent'
);
CREATE INDEX IF NOT EXISTS ix_interactions_pr ON interactions(repo, pr_number);

CREATE TABLE IF NOT EXISTS responses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    interaction_id INTEGER NOT NULL REFERENCES interactions(id) ON DELETE CASCADE,
    person_id TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('useful', 'noise')),
    note TEXT
);

CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    person_id TEXT,
    origin TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS ix_llm_usage_ts ON llm_usage(ts);

CREATE TABLE IF NOT EXISTS review_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    repo TEXT NOT NULL,
    pr_number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    finding_key TEXT NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    path TEXT,
    line INTEGER,
    claim TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'withdrawn', 'false_positive')),
    evidence TEXT,  -- NULL for Stage 0 findings and rows older than version 3: these are never followed up
    hidden INTEGER NOT NULL DEFAULT 0  -- 1 when feedback or a preference hid it: it has no comment on the PR
);
CREATE INDEX IF NOT EXISTS ix_review_findings_pr ON review_findings(repo, pr_number, head_sha);

CREATE TABLE IF NOT EXISTS finding_feedback (
    finding_id INTEGER PRIMARY KEY REFERENCES review_findings(id) ON DELETE CASCADE,
    digest TEXT NOT NULL,
    expires_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_feedback_digest ON finding_feedback(digest);

CREATE TABLE IF NOT EXISTS review_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    repo TEXT NOT NULL COLLATE NOCASE,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    removed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_review_preferences_repo ON review_preferences(repo, removed_at);

CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class StorageBackend(Protocol):
    """Protocol allowing future non-SQLite backends without rewriting agent logic."""

    def connect(self) -> sqlite3.Connection: ...


def backup_db(db_path: Path, reason: str = "manual", *, keep: int = 10) -> Path | None:
    """Create a 0600 SQLite backup using the online backup API and prune older backups."""
    if not db_path.exists():
        return None
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = db_path.with_name(f"{db_path.name}.bak-{reason}-{ts}")
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.close(fd)
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    backups = sorted(db_path.parent.glob(f"{db_path.name}.bak-{reason}-*"), reverse=True)
    for old in backups[keep:]:
        old.unlink(missing_ok=True)
    return dest


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite in WAL mode with foreign keys, busy timeout, and automatic forward migration."""
    path = Path(db_path)
    if str(db_path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    if str(db_path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    migrate(conn, path if str(db_path) != ":memory:" else None)
    return conn


def migrate(conn: sqlite3.Connection, db_path: Path | None = None) -> None:
    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
    ).fetchone()
    current_version = 0
    if has_meta:
        row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
        current_version = int(row[0]) if row else 0
    if current_version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version {current_version} is newer than supported version {SCHEMA_VERSION}. "
            "Upgrade Iris or restore a pre-migration backup."
        )
    if current_version < SCHEMA_VERSION:
        if db_path is not None and current_version > 0:
            backup_db(db_path, reason="pre-migrate")
        conn.executescript(_SCHEMA_SQL)
        # CREATE TABLE IF NOT EXISTS does not change an existing table. The write lock makes the check and
        # the change one step when two processes start together.
        conn.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(review_findings)")}
        for name, kind in (("evidence", "TEXT"), ("hidden", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:
                conn.execute(f"ALTER TABLE review_findings ADD COLUMN {name} {kind}")
        conn.execute(
            "INSERT INTO schema_meta (key, value) VALUES ('version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()


def prune_older_than(conn: sqlite3.Connection, days: int) -> dict[str, int]:
    """Delete ephemeral conversation/log rows older than `days` (preserves decisions)."""
    if days <= 0:
        return {}
    cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).isoformat()
    counts: dict[str, int] = {}
    for table in ("events", "interactions", "llm_usage"):
        cur = conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))
        counts[table] = cur.rowcount
    cur = conn.execute("DELETE FROM notes WHERE ts < ? AND kind != 'decision'", (cutoff,))
    counts["notes"] = cur.rowcount
    conn.commit()
    return counts
