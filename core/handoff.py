"""Single-hop, allowlisted, read-only agent-to-agent handoff."""
from __future__ import annotations

from dataclasses import dataclass

from .memory import Memory


@dataclass(frozen=True)
class HandoffPolicy:
    allowed_bots: frozenset[str] = frozenset()
    channel_id: str = ""
    max_per_day: int = 20
    max_hops: int = 1


def can_accept_handoff(
    mem: Memory,
    policy: HandoffPolicy,
    *,
    sender_bot_id: str,
    channel_id: str,
    hop_count: int = 0,
    request_key: str = "",
) -> tuple[bool, str]:
    """Allow an agent-to-agent query only from an allowlisted bot, inside the private channel, within hop/day caps."""
    if not policy.allowed_bots or not policy.channel_id:
        return False, "agent handoff disabled"
    if channel_id != policy.channel_id:
        return False, "channel not authorized for agent handoff"
    if sender_bot_id not in policy.allowed_bots:
        return False, "sender bot not in allowlist"
    if hop_count >= policy.max_hops:
        return False, f"max handoff hops ({policy.max_hops}) reached"
    if request_key and mem.has_dedup(f"handoff:{request_key}"):
        return False, "duplicate handoff request"
    today = mem.conn.execute(
        "SELECT COUNT(*) FROM events WHERE kind = 'handoff' AND ts >= date('now')"
    ).fetchone()[0]
    if today >= policy.max_per_day:
        return False, "daily agent handoff cap reached"
    return True, ""


def record_handoff(mem: Memory, *, sender_bot_id: str, target_agent: str, request_key: str) -> None:
    mem.event(
        "handoff",
        {"sender": sender_bot_id, "target": target_agent},
        actor=sender_bot_id,
        source_type="agent_handoff",
        dedup_key=f"handoff:{request_key}" if request_key else None,
    )
