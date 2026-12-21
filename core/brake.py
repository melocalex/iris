"""Action Brake: enforces rate limits, human-approval plans (L<n>), and outbound drafts (C<n>).

When a turn reads untrusted external text, outbound messages to third parties and external writes
turn into pending drafts (C<n>) awaiting explicit confirmation from the requester/operator.
Destructive actions always become plans (L<n>) awaiting explicit operator approval.
"""
from __future__ import annotations

import datetime
import json
import sqlite3
from dataclasses import dataclass
from typing import Callable

PLAN_TTL_MIN = 30

_DDL = (
    """CREATE TABLE IF NOT EXISTS brake_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        requester TEXT NOT NULL,
        channel TEXT NOT NULL,
        message_ref TEXT,
        kind TEXT NOT NULL CHECK (kind IN ('plan', 'draft')),
        actions_json TEXT NOT NULL,
        summary TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending', 'applying', 'applied', 'partial', 'cancelled', 'expired')),
        approver TEXT,
        finished_at TEXT,
        result TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS brake_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        actor TEXT,
        action TEXT NOT NULL,
        target TEXT,
        plan_id INTEGER,
        destructive INTEGER NOT NULL DEFAULT 0,
        ok INTEGER NOT NULL,
        detail TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS ix_brake_log_ts ON brake_log(ts)",
)


@dataclass(frozen=True)
class BrakeCaps:
    writes_per_turn: int = 3
    writes_per_hour: int = 60
    destructive_per_hour: int = 10
    max_plan_items: int = 25


def ensure_tables(conn: sqlite3.Connection) -> None:
    _migrate_plan_status_check(conn)
    for ddl in _DDL:
        conn.execute(ddl)
    conn.commit()


def _migrate_plan_status_check(conn: sqlite3.Connection) -> None:
    """Rebuild a `brake_plans` table created before the 'partial' status existed.

    `CREATE TABLE IF NOT EXISTS` never updates a CHECK constraint, so an old table would reject the first
    'partial' write with an IntegrityError. SQLite cannot alter a CHECK in place: copy into a new table.
    """
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'brake_plans'").fetchone()
    if not row or "'partial'" in (row[0] or ""):
        return
    conn.execute("ALTER TABLE brake_plans RENAME TO brake_plans_old")
    conn.execute(_DDL[0])
    conn.execute(
        "INSERT INTO brake_plans (id, created_at, requester, channel, message_ref, kind, actions_json, summary, "
        "status, approver, finished_at, result) SELECT id, created_at, requester, channel, message_ref, kind, "
        "actions_json, summary, status, approver, finished_at, result FROM brake_plans_old"
    )
    conn.execute("DROP TABLE brake_plans_old")
    conn.commit()


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _expires_at(created_at: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(created_at) + datetime.timedelta(minutes=PLAN_TTL_MIN)


def log_action(
    conn: sqlite3.Connection,
    *,
    actor: str | None,
    action: str,
    target: str = "",
    plan_id: int | None = None,
    destructive: bool = False,
    ok: bool = True,
    detail: str = "",
) -> None:
    ensure_tables(conn)
    conn.execute(
        "INSERT INTO brake_log (ts, actor, action, target, plan_id, destructive, ok, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (_utc_now().isoformat(), actor, action, target, plan_id, int(destructive), int(ok), detail[:500]),
    )
    conn.commit()


def recent_count(conn: sqlite3.Connection, *, destructive_only: bool = False, window_minutes: int = 60) -> int:
    ensure_tables(conn)
    cutoff = (_utc_now() - datetime.timedelta(minutes=window_minutes)).isoformat()
    if destructive_only:
        row = conn.execute(
            "SELECT COUNT(*) FROM brake_log WHERE ts >= ? AND destructive = 1 AND ok = 1", (cutoff,)
        ).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) FROM brake_log WHERE ts >= ? AND ok = 1", (cutoff,)).fetchone()
    return int(row[0]) if row else 0


def create_pending(
    conn: sqlite3.Connection,
    *,
    requester: str,
    channel: str,
    kind: str,
    actions: list[dict],
    summary: str,
    approver: str | None = None,
    message_ref: str | None = None,
    caps: BrakeCaps = BrakeCaps(),
) -> tuple[str, int]:
    """Create a pending plan (L<n>) or draft (C<n>). Returns (label, id)."""
    if kind not in ("plan", "draft"):
        raise ValueError(f"Invalid kind: {kind!r}")
    if not actions or len(actions) > caps.max_plan_items:
        raise ValueError(f"A {kind} must contain between 1 and {caps.max_plan_items} actions")
    ensure_tables(conn)
    cur = conn.execute(
        "INSERT INTO brake_plans (created_at, requester, channel, message_ref, kind, actions_json, summary, status, approver) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
        (
            _utc_now().isoformat(),
            requester,
            channel,
            message_ref,
            kind,
            json.dumps(actions, ensure_ascii=False),
            summary,
            approver,
        ),
    )
    conn.commit()
    plan_id = int(cur.lastrowid)
    prefix = "L" if kind == "plan" else "C"
    return f"{prefix}{plan_id}", plan_id


def approve_and_apply(
    conn: sqlite3.Connection,
    *,
    plan_id: int,
    actor: str,
    operators: frozenset[str],
    executor: Callable[[dict, dict], str],
    now: datetime.datetime | None = None,
    caps: BrakeCaps = BrakeCaps(),
    expected_kind: str | None = None,
) -> tuple[bool, str]:
    """Atomically claim and apply a pending plan/draft only if the actor is authorized and unexpired.

    Pass `expected_kind` ('plan' or 'draft') from the approval command: plans and drafts share one id
    sequence, so `confirm C1` must never apply a destructive plan L1.
    """
    ensure_tables(conn)
    now = now or _utc_now()
    row = conn.execute(
        "SELECT id, created_at, requester, kind, actions_json, status, approver FROM brake_plans WHERE id = ?",
        (plan_id,),
    ).fetchone()
    if not row:
        return False, "Plan/draft not found."
    pid, created_at, requester, kind, actions_json, status, approver = row
    label = f"{'L' if kind == 'plan' else 'C'}{pid}"

    if expected_kind is not None and kind != expected_kind:
        return False, f"#{pid} is {label}, not a {expected_kind}; nothing applied."
    if status != "pending":
        return False, f"{label} is already {status}."
    if now > _expires_at(created_at):
        conn.execute("UPDATE brake_plans SET status = 'expired', finished_at = ? WHERE id = ? AND status = 'pending'",
                     (now.isoformat(), pid))
        conn.commit()
        return False, f"{label} expired."

    if kind == "plan":
        if actor not in operators:
            return False, f"Only an authorized operator can approve {label}."
    else:
        allowed = {approver} if approver else {requester}
        if actor not in allowed and actor not in operators:
            return False, f"Only the requester or an operator can confirm {label}."

    planned = json.loads(actions_json)
    if kind == "plan" and recent_count(conn, destructive_only=True) + len(planned) > caps.destructive_per_hour:
        # Counted per destructive action (not per plan), including actions run by plans that later failed.
        return False, f"Destructive rate cap ({caps.destructive_per_hour} actions/h) would be exceeded; {label} stays pending."

    # Conditional state transition prevents double-application races
    claimed = conn.execute(
        "UPDATE brake_plans SET status = 'applying' WHERE id = ? AND status = 'pending'",
        (pid,),
    ).rowcount
    conn.commit()
    if claimed != 1:
        return False, f"{label} was already claimed by another request."

    results: list[str] = []
    ok = True
    for act in planned:
        tool = str(act.get("tool") or act.get("op") or "action") if isinstance(act, dict) else "action"
        try:
            results.append(executor(act, {"id": pid, "requester": requester, "actor": actor, "kind": kind}))
        except Exception as exc:
            ok = False
            results.append(f"error: {exc}")
            log_action(conn, actor=actor, action=f"{kind}:{tool}", target=label, plan_id=pid,
                       destructive=(kind == "plan"), ok=False, detail=str(exc))
            break
        # One log row per action that actually ran, so hourly caps count real side effects.
        log_action(conn, actor=actor, action=f"{kind}:{tool}", target=label, plan_id=pid,
                   destructive=(kind == "plan"), ok=True)

    # Some actions may already have run before the failure: record that honestly instead of "cancelled".
    applied_count = len(results) - (0 if ok else 1)
    final_status = "applied" if ok else ("partial" if applied_count > 0 else "cancelled")
    summary = "\n".join(results)
    conn.execute(
        "UPDATE brake_plans SET status = ?, finished_at = ?, result = ? WHERE id = ?",
        (final_status, _utc_now().isoformat(), summary[:2000], pid),
    )
    conn.commit()
    return ok, summary
