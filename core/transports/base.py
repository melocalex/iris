"""Common interface shared by Slack, Discord, Telegram, and OpenBot adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class IncomingEvent:
    platform: str  # slack | discord | telegram | openbot
    channel_id: str
    sender_id: str
    text: str
    thread_id: str = ""
    message_id: str = ""
    is_dm: bool = False
    is_mention: bool = False
    is_external: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OutboundCard:
    title: str
    text: str
    footer: str = ""
    color: str = "#64748B"
    url: str = ""
    actions: tuple[dict[str, str], ...] = ()  # e.g. ({"id": "approve:123", "label": "Approve"})


class TransportAdapter(Protocol):
    platform: str

    def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict[str, Any]: ...
    def send_card(self, channel_id: str, card: OutboundCard, *, thread_id: str = "") -> dict[str, Any]: ...
    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> None: ...
