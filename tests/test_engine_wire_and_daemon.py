"""Tests for native Anthropic/OpenRouter tool-use wire formats, daemon, cron, webhook, clones, and inbound normalizers."""
from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from agents.iris.init_wizard import write_initial_config
from core import clones, cron, daemon, engine, rag, reports, shield, webhook
from core.tools import ToolRegistry, ToolSpec
from core.transports.discord import normalize_discord_message
from core.transports.slack import normalize_slack_event
from core.transports.telegram import normalize_telegram_update


def test_anthropic_native_tool_use_and_result_wire_format() -> None:
    reg = ToolRegistry()
    reg.register(ToolSpec(name="ping", description="ping", tool_class=shield.READ, fn=lambda x: {"echo": x}))
    adapter = engine.FakeAdapter(
        provider="anthropic",
        script=[
            engine.ModelResponse(
                text="calling ping",
                tool_calls=[{"id": "tu_123", "name": "ping", "arguments": {"x": "hi"}}],
            ),
            engine.ModelResponse(text="done"),
        ],
    )
    out = engine.run_turn(
        adapter,
        system_prompt="sys",
        user_message="go",
        turn=engine.TurnState(person_id="u1", channel_id="c1"),
        registry=reg,
        allowed_tools=frozenset({"ping"}),
        policy=shield.ShieldPolicy(),
    )
    assert out == "done"
    second_call_msgs = adapter.recorded_messages[1]
    assert second_call_msgs[1]["role"] == "assistant"
    assert second_call_msgs[1]["content"][1] == {
        "type": "tool_use",
        "id": "tu_123",
        "name": "ping",
        "input": {"x": "hi"},
    }
    assert second_call_msgs[2]["role"] == "user"
    assert second_call_msgs[2]["content"][0]["type"] == "tool_result"
    assert second_call_msgs[2]["content"][0]["tool_use_id"] == "tu_123"


def test_openrouter_native_tool_role_wire_format() -> None:
    reg = ToolRegistry()
    reg.register(ToolSpec(name="ping", description="ping", tool_class=shield.READ, fn=lambda: "pong"))
    adapter = engine.FakeAdapter(
        provider="openrouter",
        script=[
            engine.ModelResponse(text="", tool_calls=[{"id": "call_9", "name": "ping", "arguments": {}}]),
            engine.ModelResponse(text="finished"),
        ],
    )
    engine.run_turn(
        adapter,
        system_prompt="sys",
        user_message="go",
        turn=engine.TurnState(person_id="u1", channel_id="c1"),
        registry=reg,
        allowed_tools=frozenset({"ping"}),
        policy=shield.ShieldPolicy(),
    )
    second_call_msgs = adapter.recorded_messages[1]
    assert second_call_msgs[1]["tool_calls"][0]["id"] == "call_9"
    assert second_call_msgs[2]["role"] == "tool"
    assert second_call_msgs[2]["tool_call_id"] == "call_9"
    assert second_call_msgs[2]["content"] == "pong"


def test_inbound_transport_normalizers() -> None:
    tg_msg = normalize_telegram_update({
        "message": {"message_id": 10, "chat": {"id": 99, "type": "private"}, "from": {"id": 7}, "text": "hi"}
    })
    assert tg_msg is not None and tg_msg.is_dm is True and tg_msg.channel_id == "99"

    tg_cb = normalize_telegram_update({
        "callback_query": {
            "id": "cb1",
            "data": "approve:org/api#1",
            "from": {"id": 7},
            "message": {"message_id": 11, "chat": {"id": 99, "type": "private"}},
        }
    })
    assert tg_cb is not None and tg_cb.metadata["kind"] == "callback"

    assert normalize_discord_message(
        author_id="u", author_is_bot=True, channel_id="c", guild_id="g",
        content="loop", message_id="1", is_dm=False, is_mention=True,
    ) is None
    assert normalize_discord_message(
        author_id="u", author_is_bot=False, channel_id="c", guild_id="bad",
        content="hi", message_id="1", is_dm=False, is_mention=True,
        allowed_guild_ids=frozenset({"good"}),
    ) is None

    assert normalize_slack_event({"type": "message", "bot_id": "B1", "text": "x"}) is None
    sl = normalize_slack_event(
        {"type": "app_mention", "user": "U1", "channel": "C1", "text": "<@B> hi", "ts": "1.2"},
        bot_user_id="U_BOT",
    )
    assert sl is not None and sl.is_mention is True


def test_webhook_hmac_verification_and_server() -> None:
    secret = "top-secret-key"
    payload = json.dumps({
        "action": "opened",
        "repository": {"full_name": "org/api"},
        "pull_request": {"number": 42, "draft": False, "head": {"sha": "abc1234"}},
    }).encode("utf-8")
    good_sig = "sha256=" + hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    assert webhook.verify_github_signature(payload, good_sig, secret) is True
    assert webhook.verify_github_signature(payload, "sha256=deadbeef", secret) is False

    received: list[dict] = []
    server, _ = webhook.start_webhook_server(secret=secret, on_action=received.append, port=0)
    port = server.server_address[1]
    try:
        def post(delivery_id: str) -> dict:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook/github",
                data=payload,
                method="POST",
                headers={
                    "X-GitHub-Event": "pull_request",
                    "X-GitHub-Delivery": delivery_id,
                    "X-Hub-Signature-256": good_sig,
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                return {"status": resp.status, **json.loads(resp.read())}

        first = post("d-1")
        assert first["status"] == 202
        for _ in range(100):  # the action runs right after the 202 is sent
            if received:
                break
            time.sleep(0.01)
        assert len(received) == 1 and received[0]["pr_number"] == 42

        # Replaying the same signed body is ignored, even under a fresh (unsigned) delivery id
        replay = post("d-2-forged")
        assert replay["accepted"] is False and replay["reason"] == "duplicate_delivery"
        assert len(received) == 1
    finally:
        server.shutdown()


def test_cron_and_declarative_reports() -> None:
    monday_9am = datetime.datetime(2026, 12, 21, 9, 0, tzinfo=datetime.timezone.utc)
    assert cron.matches_cron("0 9 * * 1", monday_9am) is True
    assert cron.matches_cron("0 10 * * 1", monday_9am) is False
    assert cron.matches_cron("*/15 * * * *", monday_9am) is True
    due = reports.due_reports([{"name": "weekly", "schedule": "0 9 * * 1"}], monday_9am)
    assert len(due) == 1 and due[0]["name"] == "weekly"


def test_object_only_clone_indexing_skips_secrets() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "sample"
        repo.mkdir()
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        (repo / "app.py").write_text("def charge_card():\n    return 'ok'\n", encoding="utf-8")
        (repo / ".env").write_text("SECRET=should_never_index\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True, env=env)
        store = rag.HybridRAG(":memory:")
        count = clones.index_clone_into_rag(repo, "org/sample", store)
        assert count == 1
        hits = store.search("charge_card")
        assert len(hits) == 1 and hits[0]["path"] == "app.py"
        assert store.search("should_never_index") == []
        store.close()


def test_supervisor_runs_and_stops_cleanly() -> None:
    ran: list[int] = []
    sup = daemon.Supervisor(health_enabled=False, shutdown_grace_s=2.0)
    sup.add_periodic("tick", 0.05, lambda: ran.append(1))
    sup.start()
    import time

    time.sleep(0.08)
    sup.stop()
    assert len(ran) >= 1


def test_init_wizard_writes_valid_config() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "iris.yml"
        write_initial_config(dest, org="acme", repo="acme/api", voice="spicy", language="auto")
        text = dest.read_text(encoding="utf-8")
        assert "org: acme" in text and "voice: spicy" in text and "data_collection: deny" in text
