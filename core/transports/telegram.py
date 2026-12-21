"""Telegram Bot API transport adapter (long polling, replies, and inline approval buttons)."""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from .. import shield
from .base import OutboundCard


def build_inline_keyboard(card: OutboundCard) -> dict[str, Any] | None:
    if not card.actions:
        return None
    buttons = [[{"text": act["label"], "callback_data": act["id"][:64]} for act in card.actions]]
    return {"inline_keyboard": buttons}


class TelegramAdapter:
    """Minimal stdlib Telegram Bot API client (no heavy bot framework required)."""

    platform = "telegram"

    def __init__(self, bot_token: str, *, allowed_chat_ids: tuple[str, ...] = ()) -> None:
        self.bot_token = bot_token
        self.allowed_chat_ids = frozenset(str(c) for c in allowed_chat_ids)
        self._api = f"https://api.telegram.org/bot{bot_token}"

    def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self._api}/{method}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def is_allowed(self, chat_id: str | int) -> bool:
        return not self.allowed_chat_ids or str(chat_id) in self.allowed_chat_ids

    def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict[str, Any]:
        if not self.is_allowed(channel_id):
            raise PermissionError(f"Telegram chat {channel_id} is not in allowed_chat_ids")
        payload: dict[str, Any] = {
            "chat_id": channel_id,
            "text": shield.sanitize_output(text, "telegram")[:4000],
            "disable_web_page_preview": True,
        }
        if thread_id:
            payload["reply_to_message_id"] = int(thread_id)
        return self._call("sendMessage", payload)

    def send_card(self, channel_id: str, card: OutboundCard, *, thread_id: str = "") -> dict[str, Any]:
        if not self.is_allowed(channel_id):
            raise PermissionError(f"Telegram chat {channel_id} is not in allowed_chat_ids")
        lines = [f"*{shield.sanitize_output(card.title, 'telegram')}*", "", shield.sanitize_output(card.text, "telegram")]
        if card.footer:
            lines.extend(["", f"_{card.footer}_"])
        payload: dict[str, Any] = {
            "chat_id": channel_id,
            "text": "\n".join(lines)[:4000],
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
        kb = build_inline_keyboard(card)
        if kb:
            payload["reply_markup"] = kb
        if thread_id:
            payload["reply_to_message_id"] = int(thread_id)
        return self._call("sendMessage", payload)

    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> None:
        self._call("setMessageReaction", {"chat_id": channel_id, "message_id": int(message_id), "reaction": [{"type": "emoji", "emoji": emoji}]})
