"""Discord transport adapter (embeds, threads, reactions, and lazy-imported bot listener)."""
from __future__ import annotations

from typing import Any, Callable

from .. import shield
from .base import IncomingEvent, OutboundCard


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


def normalize_discord_message(
    *,
    author_id: str,
    author_is_bot: bool,
    channel_id: str,
    guild_id: str,
    content: str,
    message_id: str,
    is_dm: bool,
    is_mention: bool,
    allowed_guild_ids: frozenset[str] = frozenset(),
) -> IncomingEvent | None:
    """Normalize a Discord message payload and enforce guild allowlists & bot-loop protection."""
    if author_is_bot:
        return None
    if not is_dm and allowed_guild_ids and guild_id not in allowed_guild_ids:
        return None
    return IncomingEvent(
        platform="discord",
        channel_id=channel_id,
        sender_id=author_id,
        text=content,
        message_id=message_id,
        is_dm=is_dm,
        is_mention=is_mention,
        metadata={"guild_id": guild_id},
    )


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

    def run_listener(self, on_event: Callable[[IncomingEvent], Any]) -> None:
        """Start a live discord.py client (requires `pip install 'iris-agent[discord]'`)."""
        import discord  # type: ignore[import-not-found]

        intents = discord.Intents.default()
        intents.message_content = True
        client = discord.Client(intents=intents)

        @client.event
        async def on_message(message: Any) -> None:
            ev = normalize_discord_message(
                author_id=str(message.author.id),
                author_is_bot=bool(message.author.bot),
                channel_id=str(message.channel.id),
                guild_id=str(message.guild.id) if message.guild else "",
                content=str(message.content or ""),
                message_id=str(message.id),
                is_dm=(message.guild is None),
                is_mention=(client.user in (message.mentions or [])),
                allowed_guild_ids=self.allowed_guild_ids,
            )
            if ev is not None:
                on_event(ev)

        client.run(self.token)
