"""Visibility-scoped memory API backed by SQLite."""
from __future__ import annotations

import datetime
import json
import sqlite3
import uuid
from typing import Any


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _today_prefix() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


class Memory:
    """Deterministic memory store: append-only events, notes, commitments, PR feedback, and spend."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def event(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        actor: str | None = None,
        source_type: str | None = None,
        dedup_key: str | None = None,
        sensitivity: str = "normal",
    ) -> str | None:
        eid = uuid.uuid4().hex
        raw = json.dumps(payload or {}, ensure_ascii=False)
        with self.conn:
            inserted = self.conn.execute(
                "INSERT INTO events (id, ts, kind, actor, source_type, dedup_key, sensitivity, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(dedup_key) DO NOTHING",
                (eid, _utc_now(), kind, actor, source_type, dedup_key, sensitivity, raw),
            ).rowcount
        return eid if inserted else None

    def latest_event(self, kind: str) -> tuple[str | None, dict[str, Any]]:
        row = self.conn.execute(
            "SELECT ts, payload FROM events WHERE kind = ? ORDER BY rowid DESC LIMIT 1", (kind,)
        ).fetchone()
        return (row[0], json.loads(row[1] or "{}")) if row else (None, {})

    def has_dedup(self, dedup_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM events WHERE dedup_key = ? LIMIT 1", (dedup_key,)
        ).fetchone()
        return row is not None

    def remember(
        self,
        owner: str,
        body: str,
        *,
        scope: str = "team",
        kind: str = "note",
        subject: str = "",
        sensitivity: str = "normal",
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO notes (ts, owner, scope, kind, subject, body, sensitivity) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_utc_now(), owner, scope, kind, subject, body, sensitivity),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def recall(
        self,
        requester: str,
        *,
        query: str = "",
        is_operator: bool = False,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Visibility-scoped note recall: private notes are visible only to their owner (or operator)."""
        params: list[Any] = []
        clauses = ["sensitivity = 'normal'"]
        if not is_operator:
            clauses.append("(scope = 'team' OR owner = ?)")
            params.append(requester)
        if query:
            clauses.append("(body LIKE ? OR subject LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like])
        params.append(max(1, min(limit, 100)))
        sql = f"SELECT id, ts, owner, scope, kind, subject, body FROM notes WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?"
        rows = self.conn.execute(sql, params).fetchall()
        return [
            {"id": r[0], "ts": r[1], "owner": r[2], "scope": r[3], "kind": r[4], "subject": r[5], "body": r[6]}
            for r in rows
        ]

    def record_interaction(
        self,
        *,
        channel: str,
        summary: str,
        person_id: str | None = None,
        message_ref: str | None = None,
        repo: str | None = None,
        pr_number: int | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO interactions (ts, channel, message_ref, person_id, repo, pr_number, summary) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_utc_now(), channel, message_ref, person_id, repo, pr_number, summary[:4000]),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def record_feedback(self, interaction_id: int, person_id: str, verdict: str, note: str = "") -> None:
        if verdict not in ("useful", "noise"):
            raise ValueError(f"Invalid verdict: {verdict!r}")
        self.conn.execute(
            "INSERT INTO responses (ts, interaction_id, person_id, verdict, note) VALUES (?, ?, ?, ?, ?)",
            (_utc_now(), interaction_id, person_id, verdict, note[:500]),
        )
        self.conn.commit()

    def record_usage(
        self,
        *,
        origin: str,
        provider: str,
        model: str,
        input_tokens: int = 0,
        cache_write_tokens: int = 0,
        cache_read_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float = 0.0,
        person_id: str | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO llm_usage (ts, person_id, origin, provider, model, input_tokens, "
            "cache_write_tokens, cache_read_tokens, output_tokens, cost_usd) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _utc_now(),
                person_id,
                origin,
                provider,
                model,
                input_tokens,
                cache_write_tokens,
                cache_read_tokens,
                output_tokens,
                float(cost_usd),
            ),
        )
        self.conn.commit()

    def spend_today_usd(self, *, person_id: str | None = None, exclude_origins: tuple[str, ...] = ("audit",)) -> float:
        cutoff = _today_prefix()
        params: list[Any] = [cutoff]
        clauses = ["ts >= ?"]
        if person_id is not None:
            clauses.append("person_id = ?")
            params.append(person_id)
        if exclude_origins:
            placeholders = ",".join("?" for _ in exclude_origins)
            clauses.append(f"origin NOT IN ({placeholders})")
            params.extend(exclude_origins)
        row = self.conn.execute(
            f"SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_usage WHERE {' AND '.join(clauses)}", params
        ).fetchone()
        return float(row[0]) if row else 0.0

    def set_state(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO runtime_state (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, _utc_now()),
        )
        self.conn.commit()

    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM runtime_state WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def record_findings(
        self,
        repo: str,
        pr_number: int,
        head_sha: str,
        findings: list[dict[str, Any]],
        *,
        closed: dict[int, str] | None = None,
    ) -> None:
        """Store new findings and close earlier ones (row id -> status) in one transaction."""
        now = _utc_now()
        with self.conn:
            for i, f in enumerate(findings):
                cur = self.conn.execute(
                    "INSERT INTO review_findings (ts, repo, pr_number, head_sha, finding_key, severity, category, path, line, claim, status, evidence, hidden) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                    (now, repo, pr_number, head_sha, f.get("id", f"F{i + 1}"), f.get("severity", "fix"),
                     f.get("category", "pattern"), f.get("path"), f.get("line"), str(f.get("claim", ""))[:500],
                     f.get("evidence"), bool(f.get("hidden"))),
                )
                if f.get("digest"):
                    self.conn.execute("INSERT INTO finding_feedback(finding_id,digest) VALUES (?,?)",
                                      (cur.lastrowid,f["digest"]))
            self.conn.executemany(
                "UPDATE review_findings SET status = ? WHERE id = ? AND status = 'open'",
                [(status, row_id) for row_id, status in (closed or {}).items()],
            )

    def open_findings(self, repo: str, pr_number: int, *, limit: int = 50) -> list[dict[str, Any]]:
        """Open model findings of one PR, blockers first. Stage 0 finds its own again on every commit."""
        rows = self.conn.execute(
            "SELECT id, finding_key, severity, category, path, line, claim, evidence FROM review_findings "
            "WHERE repo = ? AND pr_number = ? AND status = 'open' AND evidence <> '' "
            "ORDER BY severity = 'blocker' DESC, id DESC LIMIT ?",
            (repo, pr_number, limit),
        ).fetchall()
        keys = ("row_id", "id", "severity", "category", "path", "line", "claim", "evidence")
        return [dict(zip(keys, row)) for row in rows]

    def pr_reviews(self, repo: str, pr_number: int) -> dict[str, Any]:
        """The last reviews of one PR, new to old, and the findings that are still open, blockers first."""
        rows = self.conn.execute(
            "SELECT ts, payload FROM events WHERE kind = 'pr_reviewed' AND json_extract(payload, '$.repo') = ? "
            "AND json_extract(payload, '$.pr_number') = ? ORDER BY rowid DESC LIMIT 5", (repo, pr_number),
        ).fetchall()
        reviews = [
            {"time": ts, "commit": data.get("head_sha"), "verdict": data.get("verdict"), "coverage": data.get("coverage")}
            for ts, data in ((ts, json.loads(raw)) for ts, raw in rows)
        ]
        # A finding without a quoted line is not followed, so it counts only for the last reviewed commit.
        found = self.conn.execute(
            "SELECT severity, category, path, line, claim FROM review_findings WHERE repo = ? AND pr_number = ? "
            "AND status = 'open' AND hidden = 0 AND (evidence <> '' OR head_sha = ?) GROUP BY path, line, claim "
            "ORDER BY severity = 'blocker' DESC, MAX(id) DESC LIMIT 50",
            (repo, pr_number, reviews[0]["commit"] if reviews else ""),
        ).fetchall()
        keys = ("severity", "category", "path", "line", "claim")
        return {"reviews": reviews, "open_findings": [dict(zip(keys, row)) for row in found]}

    def last_reported(self, repo: str, pr_number: int, *, limit: int = 1000) -> dict[tuple[str, str], int]:
        """How often the last review of a PR found each (path, claim) that is not followed up."""
        key = f"review:{repo}#{pr_number}"  # `review_key` in the watcher. `;` is the character after `:`.
        rows = self.conn.execute(
            "SELECT path, claim, COUNT(DISTINCT line) FROM review_findings WHERE repo = ? AND pr_number = ? "
            "AND evidence IS NULL AND path IS NOT NULL AND head_sha = (SELECT json_extract(payload, '$.head_sha') "
            "FROM events WHERE dedup_key >= ? AND dedup_key < ? ORDER BY ts DESC, rowid DESC LIMIT 1) "
            "GROUP BY path, claim LIMIT ?",
            (repo, pr_number, f"{key}:", f"{key};", limit),
        ).fetchall()
        return {(path, claim): count for path, claim, count in rows}

    def release_blockers(self, repo: str, pr_number: int) -> None:
        """A person overrode these blockers. The next commit gets a fresh review instead of an old hold."""
        with self.conn:
            self.conn.execute(
                "UPDATE review_findings SET status = 'withdrawn' WHERE repo = ? AND pr_number = ? "
                "AND status = 'open' AND severity = 'blocker' AND evidence IS NOT NULL",
                (repo, pr_number),
            )

    def finding_ids(self, repo: str, pr_number: int, *, limit: int = 1000) -> set[str]:
        rows = self.conn.execute(
            "SELECT finding_key FROM review_findings WHERE repo = ? AND pr_number = ? ORDER BY id DESC LIMIT ?",
            (repo, pr_number, limit),
        )
        return {row[0] for row in rows}
