"""SQLite-backed scheduler and redelivery queue.

Database invariant: network calls NEVER run inside an open write transaction.
`claim_due()` marks rows 'sending' and commits; the caller delivers outside the DB lock;
then `mark_done()` commits the final state in a separate transaction.
"""
from __future__ import annotations

import datetime
import sqlite3
from typing import Any, Callable

_DDL = (
    """CREATE TABLE IF NOT EXISTS schedules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        run_at TEXT NOT NULL,
        owner TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'reminder',
        message TEXT NOT NULL,
        interval_seconds INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'cancelled')),
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS ix_schedules_due ON schedules(status, run_at)",
)


def ensure_tables(conn: sqlite3.Connection) -> None:
    for ddl in _DDL:
        conn.execute(ddl)
    conn.commit()


def _utc_now(now: datetime.datetime | None = None) -> datetime.datetime:
    return now or datetime.datetime.now(datetime.timezone.utc)


def add_schedule(
    conn: sqlite3.Connection,
    *,
    owner: str,
    channel_id: str,
    run_at: datetime.datetime,
    message: str,
    kind: str = "reminder",
    interval_seconds: int = 0,
) -> int:
    ensure_tables(conn)
    cur = conn.execute(
        "INSERT INTO schedules (created_at, run_at, owner, channel_id, kind, message, interval_seconds) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            _utc_now().isoformat(),
            run_at.astimezone(datetime.timezone.utc).isoformat(),
            owner,
            channel_id,
            kind,
            message[:2000],
            max(0, int(interval_seconds)),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def claim_due(
    conn: sqlite3.Connection,
    *,
    now: datetime.datetime | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Atomically claim due schedules and release the write lock before any network send."""
    ensure_tables(conn)
    cutoff = _utc_now(now).isoformat()
    rows = conn.execute(
        "SELECT id, owner, channel_id, kind, message, interval_seconds, attempts "
        "FROM schedules WHERE status = 'pending' AND run_at <= ? ORDER BY run_at ASC LIMIT ?",
        (cutoff, limit),
    ).fetchall()
    claimed: list[dict[str, Any]] = []
    for row in rows:
        sid = int(row[0])
        changed = conn.execute(
            "UPDATE schedules SET status = 'sending', attempts = attempts + 1 WHERE id = ? AND status = 'pending'",
            (sid,),
        ).rowcount
        if changed == 1:
            claimed.append({
                "id": sid,
                "owner": row[1],
                "channel_id": row[2],
                "kind": row[3],
                "message": row[4],
                "interval_seconds": int(row[5]),
                "attempts": int(row[6]) + 1,
            })
    conn.commit()
    return claimed


def mark_result(
    conn: sqlite3.Connection,
    schedule_id: int,
    *,
    ok: bool,
    interval_seconds: int = 0,
    error: str = "",
    max_attempts: int = 3,
    now: datetime.datetime | None = None,
) -> None:
    ensure_tables(conn)
    ref = _utc_now(now)
    if ok and interval_seconds > 0:
        next_run = (ref + datetime.timedelta(seconds=interval_seconds)).isoformat()
        conn.execute(
            "UPDATE schedules SET status = 'pending', run_at = ?, attempts = 0, last_error = NULL WHERE id = ?",
            (next_run, schedule_id),
        )
    elif ok:
        conn.execute("UPDATE schedules SET status = 'sent', last_error = NULL WHERE id = ?", (schedule_id,))
    else:
        row = conn.execute("SELECT attempts FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        attempts = int(row[0]) if row else max_attempts
        new_status = "failed" if attempts >= max_attempts else "pending"
        conn.execute(
            "UPDATE schedules SET status = ?, last_error = ? WHERE id = ?",
            (new_status, error[:300], schedule_id),
        )
    conn.commit()


def dispatch_due(
    conn: sqlite3.Connection,
    send_fn: Callable[[dict[str, Any]], None],
    *,
    now: datetime.datetime | None = None,
) -> tuple[int, int]:
    """Claim due items, invoke `send_fn` outside any DB transaction, and record outcomes."""
    items = claim_due(conn, now=now)
    sent = failed = 0
    for item in items:
        try:
            send_fn(item)
            mark_result(conn, item["id"], ok=True, interval_seconds=item["interval_seconds"], now=now)
            sent += 1
        except Exception as exc:
            mark_result(conn, item["id"], ok=False, error=str(exc), now=now)
            failed += 1
    return sent, failed
