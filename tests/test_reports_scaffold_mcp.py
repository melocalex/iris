"""Tests for reports, scaffolding, MCP server, handoff, voice packs, health server, and SSRF protection."""
from __future__ import annotations

import json
import tempfile
import urllib.request
from pathlib import Path

import pytest

from core import db, handoff, health, mcp_server, reports, scaffold, voice, web
from core.memory import Memory


def test_generic_report_builder_is_deterministic_and_masked() -> None:
    rep = reports.ReportDefinition(
        name="pr_health",
        title="Weekly PR Health",
        fetch=lambda: {
            "reviews": [
                {"verdict": "blocker", "findings": [{"category": "security"}]},
                {"verdict": "clean", "findings": []},
            ]
        },
        aggregate=reports.pr_health_aggregator,
        commentary_enabled=True,
    )
    out = reports.run_report(rep, commentary_fn=lambda t, s, lang: "Contact alice@example.com for follow-up.")
    assert out["stats"]["Total reviews"] == 2
    assert out["stats"]["Blocker rate (%)"] == 50.0
    assert "alice@example.com" not in out["markdown"]
    assert out["commentary_used"] is True


def test_scaffold_creates_isolated_agent() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        created = scaffold.scaffold_agent("triage-bot", base_dir=Path(tmp))
        assert (created / "agent.py").exists()
        assert (created / "persona.md").exists()
        assert (created / "contract.md").exists()
        assert (created / "config.example.yml").exists()
        assert (created / "openbot" / "AGENTS.md").exists()
        code = (created / "agent.py").read_text(encoding="utf-8")
        assert "tools=frozenset()" in code


def test_mcp_server_tools() -> None:
    fenced = mcp_server.handle_tool_call("fence_untrusted", {"text": "hello", "source_type": "pr"})
    assert fenced["nonce"] in fenced["fenced"]

    masked = mcp_server.handle_tool_call("mask_pii", {"text": "email a@b.com"})
    assert "a@b.com" not in masked["masked"]

    verdict = mcp_server.handle_tool_call("validate_review", {"review": {"coverage": "complete", "findings": []}})
    assert verdict["verdict"] == "clean"


def test_handoff_single_hop_and_allowlist() -> None:
    mem = Memory(db.connect(":memory:"))
    policy = handoff.HandoffPolicy(allowed_bots=frozenset({"bot-a"}), channel_id="C-OPS", max_per_day=2, max_hops=1)
    assert handoff.can_accept_handoff(mem, policy, sender_bot_id="bot-x", channel_id="C-OPS")[0] is False
    assert handoff.can_accept_handoff(mem, policy, sender_bot_id="bot-a", channel_id="C-OPS", hop_count=1)[0] is False
    assert handoff.can_accept_handoff(mem, policy, sender_bot_id="bot-a", channel_id="C-OPS", request_key="r1")[0] is True


def test_voice_locale_packs_multilingual() -> None:
    locales_dir = Path(__file__).resolve().parent.parent / "locales"
    en = voice.load_locale_pack(locales_dir, "en")
    pt = voice.load_locale_pack(locales_dir, "pt-BR")
    assert voice.find_tics("Great question! Here is why.", "help", en) == ["corporate_opener"]
    assert voice.find_unbacked_claims("I approved it.", en, {"approved_pr": lambda: False}) == ["approved_pr"]
    assert voice.find_unbacked_claims("Aprovei o PR.", pt, {"approved_pr": lambda: False}) == ["approved_pr"]


def test_health_server_endpoints() -> None:
    reg = health.MetricsRegistry()
    reg.inc("iris_reviews_total", 3)
    server, _ = health.start_health_server(host="127.0.0.1", port=0, metrics=reg)
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as r:
            assert json.loads(r.read())["status"] == "ok"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3) as r:
            body = r.read().decode("utf-8")
            assert "iris_reviews_total 3.0" in body
    finally:
        server.shutdown()


def test_ssrf_blocks_internal_addresses() -> None:
    for url in ("http://127.0.0.1:8080/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"):
        with pytest.raises(web.WebError):
            web.validate_url(url)
