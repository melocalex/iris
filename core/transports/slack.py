"""Slack Socket Mode transport adapter (lazy-imports slack_sdk)."""
from __future__ import annotations

from typing import Any, Callable

from .. import shield
from .base import IncomingEvent, OutboundCard


def format_slack_attachment(card: OutboundCard) -> dict[str, Any]:
    return {
        "color": card.color,
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*{shield.sanitize_output(card.title, 'slack')}*\n{shield.sanitize_output(card.text, 'slack')}",
                },
            },
            *([{"type": "context", "elements": [{"type": "mrkdwn", "text": card.footer}]}] if card.footer else []),
        ],
    }


def normalize_slack_event(ev: dict[str, Any], *, bot_user_id: str = "") -> IncomingEvent | None:
    """Normalize a Slack Events API message or app_mention payload into IncomingEvent."""
    if ev.get("bot_id") or ev.get("subtype"):
        return None
    user_id = str(ev.get("user") or "")
    if not user_id or (bot_user_id and user_id == bot_user_id):
        return None
    ev_type = str(ev.get("type") or "")
    if ev_type not in ("message", "app_mention"):
        return None
    channel_type = str(ev.get("channel_type") or "")
    return IncomingEvent(
        platform="slack",
        channel_id=str(ev.get("channel") or ""),
        sender_id=user_id,
        text=str(ev.get("text") or ""),
        thread_id=str(ev.get("thread_ts") or ""),
        message_id=str(ev.get("ts") or ""),
        is_dm=(channel_type == "im"),
        is_mention=(ev_type == "app_mention"),
    )


class SlackAdapter:
    platform = "slack"

    def __init__(self, bot_token: str, app_token: str = "") -> None:
        self.bot_token = bot_token
        self.app_token = app_token

    def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict[str, Any]:
        from slack_sdk import WebClient  # type: ignore[import-not-found]

        res = WebClient(token=self.bot_token).chat_postMessage(
            channel=channel_id,
            text=shield.sanitize_output(text, "slack"),
            thread_ts=thread_id or None,
        )
        return {"ok": bool(res.get("ok")), "ts": res.get("ts"), "channel": res.get("channel")}

    def send_card(self, channel_id: str, card: OutboundCard, *, thread_id: str = "") -> dict[str, Any]:
        from slack_sdk import WebClient  # type: ignore[import-not-found]

        res = WebClient(token=self.bot_token).chat_postMessage(
            channel=channel_id,
            text=shield.sanitize_output(card.title, "slack"),
            attachments=[format_slack_attachment(card)],
            thread_ts=thread_id or None,
        )
        return {"ok": bool(res.get("ok")), "ts": res.get("ts"), "channel": res.get("channel")}

    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> None:
        from slack_sdk import WebClient  # type: ignore[import-not-found]

        WebClient(token=self.bot_token).reactions_add(channel=channel_id, timestamp=message_id, name=emoji.strip(":"))

    def run_socket_mode(self, on_event: Callable[[IncomingEvent], Any]) -> None:
        """Start Socket Mode listener (requires `pip install 'iris-agent[slack]'`)."""
        from slack_sdk import WebClient  # type: ignore[import-not-found]
        from slack_sdk.socket_mode import SocketModeClient  # type: ignore[import-not-found]
        from slack_sdk.socket_mode.response import SocketModeResponse  # type: ignore[import-not-found]

        web = WebClient(token=self.bot_token)
        bot_uid = str((web.auth_test() or {}).get("user_id") or "")
        client = SocketModeClient(app_token=self.app_token, web_client=web)

        def _handler(smc: Any, req: Any) -> None:
            smc.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
            if req.type == "events_api":
                ev = normalize_slack_event((req.payload or {}).get("event") or {}, bot_user_id=bot_uid)
                if ev is not None:
                    on_event(ev)

        client.socket_mode_request_listeners.append(_handler)
        client.connect()
