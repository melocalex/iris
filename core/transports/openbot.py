"""OpenBot bridge adapter: exchanges structured events with a local OpenBot server."""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from .. import shield
from .base import OutboundCard


class OpenBotAdapter:
    """Connects the Iris harness to a local-first OpenBot instance (`http://127.0.0.1:4132` by default)."""

    platform = "openbot"

    def __init__(self, base_url: str = "http://127.0.0.1:4132", *, token: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")

    def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict[str, Any]:
        return self._post(
            f"/api/channels/{channel_id}/messages",
            {"text": shield.sanitize_output(text, "openbot"), "threadId": thread_id or None},
        )

    def send_card(self, channel_id: str, card: OutboundCard, *, thread_id: str = "") -> dict[str, Any]:
        return self._post(
            f"/api/channels/{channel_id}/messages",
            {
                "text": shield.sanitize_output(f"**{card.title}**\n\n{card.text}", "openbot"),
                "footer": card.footer,
                "url": card.url,
                "actions": list(card.actions),
                "threadId": thread_id or None,
            },
        )

    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> None:
        self._post(f"/api/channels/{channel_id}/messages/{message_id}/reactions", {"emoji": emoji})
