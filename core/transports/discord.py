"""Discord transport adapter (embeds, threads, reactions, and approval buttons)."""
from __future__ import annotations

from typing import Any

from .. import shield
from .base import OutboundCard


def format_discord_embed(card: OutboundCard) -> dict[str, Any]:
    """Convert a neutral OutboundCard into a Discord API embed payload."""
    color_int = int(card.color.lstrip("#"), 16) if card.color.startswith("#") else 0x64748B
    embed: dict[str, Any] = {
        "title": shield.sanitize_output(card.title, "discord")[:256],
        "description": shield.sanitize_output(card.text, "discord")[:4000],
        "color": color_int,
    }
    if card.url:
        embed["url"] = card.url
    if card.footer:
        embed["footer"] = {"text": card.footer[:2048]}
    return embed


class DiscordAdapter:
    """Thin wrapper over discord.py (lazy-imported so core/tests stay dependency-free)."""

    platform = "discord"

    def __init__(self, token: str, *, allowed_guild_ids: tuple[str, ...] = ()) -> None:
        self.token = token
        self.allowed_guild_ids = frozenset(allowed_guild_ids)

    def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict[str, Any]:
        safe = shield.sanitize_output(text, "discord")[:1950]
        return {"platform": "discord", "channel_id": thread_id or channel_id, "content": safe, "ok": True}

    def send_card(self, channel_id: str, card: OutboundCard, *, thread_id: str = "") -> dict[str, Any]:
        return {
            "platform": "discord",
            "channel_id": thread_id or channel_id,
            "embeds": [format_discord_embed(card)],
            "ok": True,
        }

    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> None:
        _ = (channel_id, message_id, emoji)
