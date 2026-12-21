"""Operator-only PR approval and REQUEST_CHANGES dismissal gate (bound to exact head SHA)."""
from __future__ import annotations

import datetime
import re
from typing import Any

from core.memory import Memory

APPROVAL_TTL_HOURS = 24
_CMD_RE = re.compile(r"^(approve|dismiss)\s+([A-Za-z0-9_.\-/]+)#(\d+)$", re.I)


def request_operator_approval(
    mem: Memory,
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
    title: str,
    action: str,  # approve | dismiss
    operator_channel: str,
    message_ref: str = "",
) -> str:
    """Record a single approval request per (repo, pr, head_sha, action)."""
    if action not in ("approve", "dismiss"):
        raise ValueError(f"Invalid approval action: {action!r}")
    key = f"approval:{repo}#{pr_number}:{head_sha}:{action}"
    mem.event(
        "approval_request",
        {
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "title": title[:200],
            "action": action,
            "channel": operator_channel,
            "message_ref": message_ref,
        },
        actor="watcher",
        source_type="approval",
        dedup_key=key,
    )
    verb = "Approve" if action == "approve" else "Dismiss REQUEST_CHANGES on"
    return f"{verb} {repo}#{pr_number} ({title}) at `{head_sha[:7]}`? React 👍 or reply `{action} {repo}#{pr_number}`."


def parse_explicit_command(text: str) -> tuple[str, str, int] | None:
    """Match only explicit `approve owner/repo#123` or `dismiss owner/repo#123` (never bare 'yes')."""
    m = _CMD_RE.match((text or "").strip())
    if not m:
        return None
    return m.group(1).lower(), m.group(2), int(m.group(3))


def verify_and_consume_approval(
    mem: Memory,
    *,
    actor_id: str,
    operators: frozenset[str],
    action: str,
    repo: str,
    pr_number: int,
    current_head_sha: str,
    pr_is_open: bool,
    now: datetime.datetime | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Ensure only an authorized operator approves an open PR at the exact reviewed head SHA within 24h."""
    if actor_id not in operators:
        return False, "Only an authorized operator can approve or dismiss reviews.", None
    if not pr_is_open:
        return False, f"{repo}#{pr_number} is no longer open.", None

    now = now or datetime.datetime.now(datetime.timezone.utc)
    rows = mem.conn.execute(
        "SELECT id, ts, payload FROM events WHERE kind = 'approval_request' ORDER BY rowid DESC LIMIT 50"
    ).fetchall()
    import json

    match: tuple[str, str, dict[str, Any]] | None = None
    for eid, ts, raw in rows:
        data = json.loads(raw or "{}")
        if data.get("repo") == repo and data.get("pr_number") == pr_number and data.get("action") == action:
            match = (eid, ts, data)
            break
    if not match:
        return False, f"No pending {action} request found for {repo}#{pr_number}.", None

    eid, ts, data = match
    age = now - datetime.datetime.fromisoformat(ts)
    if age > datetime.timedelta(hours=APPROVAL_TTL_HOURS):
        return False, f"Approval request for {repo}#{pr_number} expired (> {APPROVAL_TTL_HOURS}h).", None
    if data.get("head_sha") != current_head_sha:
        return False, f"Head SHA changed since review ({str(data.get('head_sha'))[:7]} -> {current_head_sha[:7]}).", None

    consume_key = f"approval_used:{eid}"
    if mem.has_dedup(consume_key):
        return False, "This approval request was already used.", None

    mem.event(
        "approval_used",
        {"request_id": eid, "repo": repo, "pr_number": pr_number, "head_sha": current_head_sha, "action": action},
        actor=actor_id,
        source_type="approval",
        dedup_key=consume_key,
    )
    return True, "ok", data
