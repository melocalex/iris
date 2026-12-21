"""Slack Socket Mode transport adapter (lazy-imports slack_sdk)."""
from __future__ import annotations

from typing import Any

from .. import shield
from .base import OutboundCard


def format_slack_attachment(card: OutboundCard) -> dict[str, Any]:
    return {
        "color": card.color,
        "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{shield.sanitize_output(card.title, 'slack')}*\n{shield.sanitize_output(card.text, 'slack')}"}},
            *([{"type": "context", "elements": [{"type": "mrkdwn", "text": card.footer}]}] if card.footer else []),
        ],
    }


class SlackAdapter:
    platform = "slack"

    def __init__(self, bot_token: str, app_token: str = "") -> None:
        self.bot_token = bot_token
        self.app_token = app_token

    def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict[str, Any]:
        from slack_sdk import WebClient  # type: ignore[import-not-found]

        client = WebClient(token=self.bot_token)
        res = client.chat_postMessage(
            channel=channel_id,
            text=shield.sanitize_output(text, "slack"),
            thread_ts=thread_id or None,
        )
        return {"ok": bool(res.get("ok")), "ts": res.get("ts"), "channel": res.get("channel")}

    def send_card(self, channel_id: str, card: OutboundCard, *, thread_id: str = "") -> dict[str, Any]:
        from slack_sdk import WebClient  # type: ignore[import-not-found]

        client = WebClient(token=self.bot_token)
        res = client.chat_postMessage(
            channel=channel_id,
            text=shield.sanitize_output(card.title, "slack"),
            attachments=[format_slack_attachment(card)],
            thread_ts=thread_id or None,
        )
        return {"ok": bool(res.get("ok")), "ts": res.get("ts"), "channel": res.get("channel")}

    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> None:
        from slack_sdk import WebClient  # type: ignore[import-not-found]

        WebClient(token=self.bot_token).reactions_add(channel=channel_id, timestamp=message_id, name=emoji.strip(":"))
