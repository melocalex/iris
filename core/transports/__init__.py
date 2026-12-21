"""Channel-neutral chat transport adapters (Slack, Discord, Telegram, OpenBot)."""

from .base import IncomingEvent, OutboundCard, TransportAdapter

__all__ = ["IncomingEvent", "OutboundCard", "TransportAdapter"]
