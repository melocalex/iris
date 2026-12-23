"""Telegram Bot API transport adapter (long polling, replies, and inline approval callbacks)."""
from __future__ import annotations

import json
import threading
import urllib.request
from typing import Any, Callable

from .. import shield
from .base import IncomingEvent, OutboundCard

MAX_TEXT = 4000


def build_inline_keyboard(card: OutboundCard) -> dict[str, Any] | None:
    if not card.actions:
        return None
    buttons = [[{"text": act["label"], "callback_data": act["id"][:64]} for act in card.actions]]
    return {"inline_keyboard": buttons}


def normalize_telegram_update(update: dict[str, Any]) -> IncomingEvent | None:
    """Convert a Telegram Update payload (message or inline callback_query) into IncomingEvent."""
    if cb := update.get("callback_query"):
        msg = cb.get("message") or {}
        chat = msg.get("chat") or {}
        sender = cb.get("from") or {}
        return IncomingEvent(
            platform="telegram",
            channel_id=str(chat.get("id") or ""),
            sender_id=str(sender.get("id") or ""),
            text=str(cb.get("data") or ""),
            message_id=str(msg.get("message_id") or ""),
            is_dm=(chat.get("type") == "private"),
            is_mention=True,
            metadata={"callback_id": str(cb.get("id") or ""), "kind": "callback"},
        )
    msg = update.get("message")
    if not isinstance(msg, dict) or not msg.get("text"):
        return None
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    text = str(msg["text"])
    entities = msg.get("entities") or []
    is_mention = any(e.get("type") in ("mention", "bot_command") for e in entities)
    return IncomingEvent(
        platform="telegram",
        channel_id=str(chat.get("id") or ""),
        sender_id=str(sender.get("id") or ""),
        text=text,
        thread_id=str(msg.get("message_id") or "") if msg.get("reply_to_message") else "",
        message_id=str(msg.get("message_id") or ""),
        is_dm=(chat.get("type") == "private"),
        is_mention=is_mention,
    )


class TelegramAdapter:
    """Minimal stdlib Telegram Bot API client with long polling (no public webhook URL needed)."""

    platform = "telegram"

    def __init__(self, bot_token: str, *, allowed_chat_ids: tuple[str, ...] = ()) -> None:
        self.bot_token = bot_token
        self.allowed_chat_ids = frozenset(str(c) for c in allowed_chat_ids)
        self._api = f"https://api.telegram.org/bot{bot_token}"

    def _call(self, method: str, payload: dict[str, Any], *, timeout: int = 35) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self._api}/{method}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def is_allowed(self, chat_id: str | int) -> bool:
        return not self.allowed_chat_ids or str(chat_id) in self.allowed_chat_ids

    def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict[str, Any]:
        if not self.is_allowed(channel_id):
            raise PermissionError(f"Telegram chat {channel_id} is not in allowed_chat_ids")
        rest = shield.sanitize_output(text, "telegram")
        while True:  # a long text becomes several messages, cut at the end of a line
            cut = len(rest) if len(rest) <= MAX_TEXT else rest.rfind("\n", 1, MAX_TEXT + 1)
            if cut < 0:
                cut = MAX_TEXT
            payload: dict[str, Any] = {"chat_id": channel_id, "text": rest[:cut], "disable_web_page_preview": True}
            if thread_id:
                payload["reply_to_message_id"] = int(thread_id)
            result = self._call("sendMessage", payload)
            rest = rest[cut:].removeprefix("\n")
            if not rest:
                return result

    def send_card(self, channel_id: str, card: OutboundCard, *, thread_id: str = "") -> dict[str, Any]:
        if not self.is_allowed(channel_id):
            raise PermissionError(f"Telegram chat {channel_id} is not in allowed_chat_ids")
        lines = [f"*{shield.sanitize_output(card.title, 'telegram')}*", "", shield.sanitize_output(card.text, "telegram")]
        if card.footer:
            lines.extend(["", f"_{card.footer}_"])
        payload: dict[str, Any] = {
            "chat_id": channel_id,
            "text": "\n".join(lines)[:MAX_TEXT],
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

    def poll_once(self, offset: int, on_event: Callable[[IncomingEvent], Any], *, poll_timeout_s: int = 20) -> int:
        """Fetch one batch of updates via long polling and return the next offset."""
        res = self._call("getUpdates", {"offset": offset, "timeout": poll_timeout_s}, timeout=poll_timeout_s + 15)
        next_offset = offset
        for upd in res.get("result") or []:
            next_offset = max(next_offset, int(upd.get("update_id") or 0) + 1)
            ev = normalize_telegram_update(upd)
            if ev and self.is_allowed(ev.channel_id):
                on_event(ev)
        return next_offset

    def run_polling(self, on_event: Callable[[IncomingEvent], Any], stop_event: threading.Event) -> None:
        offset = 0
        while not stop_event.is_set():
            offset = self.poll_once(offset, on_event)
