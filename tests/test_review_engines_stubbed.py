"""Review engines end-to-end with stubbed `claude` and `ocr` binaries (no network, no real keys)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from agents.iris import antigravity_engine
from agents.iris.review_engines import (
    AntigravityEngine,
    ClaudeCLIEngine,
    LLMEngine,
    OCREngine,
    ReviewContext,
    build_engines,
)
from agents.iris.watcher.layers import LayerPlan, run_layers
from core import claude_cli, config, engine, secrets
from test_stubbed_cli_and_evals import _init_two_commit_repo, _make_stub

REVIEW_JSON = {"coverage": "complete", "summary": "deep audit", "findings": []}


def _ctx(clone: Path | None, base: str = "", head: str = "") -> ReviewContext:
    return ReviewContext(
        repo="org/api", pr_number=7, head_sha=head, base_sha=base, fetch_ref=head, title="t", body="b",
        diff="d", prompt="Review this PR", reviewer_prompt="rules", nonce="n0nce", clone=clone,
        stage0={"alerts": [], "prioritized_diff": "d"},
    )


def test_claude_cli_engine_runs_in_snapshot_and_parses_json(monkeypatch) -> None:
    flags_out = " ".join(claude_cli.ISOLATION_FLAGS)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        _make_stub(
            bin_dir,
            "claude",
            f"""
import json, os, sys
if "--help" in sys.argv:
    print({flags_out!r})
else:
    assert not [k for k in os.environ if k.endswith("_API_KEY")], "provider key leaked into CLI"
    assert not os.path.exists(".git")
    print(json.dumps({{"result": "```json\\n" + json.dumps({REVIEW_JSON!r}) + "\\n```"}}))
""",
        )
        repo = root / "repo"
        _, head = _init_two_commit_repo(repo)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        monkeypatch.setenv("IRIS_OPENAI_API_KEY", "sk-should-never-reach-the-cli-000")

        cli = ClaudeCLIEngine(snapshot_root=root / "snaps")
        assert cli.review(_ctx(repo, head=head)) == REVIEW_JSON

        # Without a clone the deep layer reports a gap instead of crashing the review.
        out = run_layers(LayerPlan(("deep",), deep_engines=("claude_cli",)), {"claude_cli": cli}, _ctx(None))
        assert out["coverage"] == "partial" and "needs a local clone" in out["coverage_notes"][-1]


def test_claude_cli_engine_refuses_when_isolation_flags_disappear(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        _make_stub(bin_dir, "claude", "print('--safe-mode only')")
        repo = root / "repo"
        _, head = _init_two_commit_repo(repo)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        out = run_layers(
            LayerPlan(("deep",), deep_engines=("claude_cli",)),
            {"claude_cli": ClaudeCLIEngine(snapshot_root=root / "snaps")},
            _ctx(repo, head=head),
        )
        assert out["coverage"] == "partial" and "isolation flags" in out["coverage_notes"][-1]


def test_ocr_engine_gets_provider_key_only_inside_its_env(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        _make_stub(
            bin_dir,
            "ocr",
            """
import json, os
assert os.environ.get("ANTHROPIC_API_KEY") == "sk-ant-test-key-1234567890", "OCR needs the model key"
assert "IRIS_ANTHROPIC_API_KEY" not in os.environ and "IRIS_OPENAI_API_KEY" not in os.environ
print(json.dumps({"status": "success", "findings": [
    {"severity": "medium", "category": "bug", "path": "src/main.py", "line": 2, "title": "Changed return"}]}))
""",
        )
        repo = root / "repo"
        base, head = _init_two_commit_repo(repo)
        monkeypatch.setenv("IRIS_OPENAI_API_KEY", "sk-other-provider-key-000000")
        cfg = config.AgentConfig(llm=config.LLMConfig(provider="anthropic"))
        engines = build_engines(cfg, environ={"IRIS_ANTHROPIC_API_KEY": "sk-ant-test-key-1234567890"})
        ocr = engines["ocr"]
        assert isinstance(ocr, OCREngine)
        ocr.explicit_bin = str(bin_dir / "ocr")
        result = ocr.review(_ctx(repo, base=base, head=head))
        assert result["findings"][0]["path"] == "src/main.py"


def test_build_engines_respects_claude_cli_gate_and_llm_presence() -> None:
    on = build_engines(config.AgentConfig(enable_claude_cli=True), adapter=engine.FakeAdapter())
    assert {"llm", "ocr", "claude_cli", "antigravity"} <= set(on)
    assert isinstance(on["llm"], LLMEngine) and isinstance(on["antigravity"], AntigravityEngine)
    off = build_engines(config.AgentConfig(enable_claude_cli=False))
    assert "claude_cli" not in off and "llm" not in off


def test_antigravity_engine_missing_sdk_is_a_coverage_gap(monkeypatch) -> None:
    monkeypatch.setattr(antigravity_engine, "is_antigravity_sdk_available", lambda: False)
    out = run_layers(
        LayerPlan(("deep",), deep_engines=("antigravity",)), {"antigravity": AntigravityEngine()}, _ctx(None)
    )
    assert out["coverage"] == "partial" and "google-antigravity" in out["coverage_notes"][-1]


def test_llm_engine_fences_prompt_and_parses_json() -> None:
    adapter = engine.FakeAdapter(script=[engine.ModelResponse(text=json.dumps(REVIEW_JSON))])
    assert LLMEngine(adapter).review(_ctx(None)) == REVIEW_JSON
    assert adapter.recorded_messages[0] == [{"role": "user", "content": "Review this PR"}]


def test_new_provider_keys_are_redacted_and_scrubbed() -> None:
    gemini_key = "AIza" + "A" * 35
    text = f"401 for key {gemini_key} and sk-proj-abcdefghijklmnop1234"
    redacted = secrets.redact(text)
    assert gemini_key not in redacted and "sk-proj" not in redacted
    env = secrets.scrubbed_env(base_env={"PATH": "/bin", "IRIS_GEMINI_API_KEY": gemini_key, "IRIS_OPENAI_API_KEY": "x"})
    assert env == {"PATH": "/bin"}


def test_antigravity_key_prefers_prefixed_name_and_is_passed_explicitly(monkeypatch) -> None:
    import sys
    import types

    assert antigravity_engine.resolve_gemini_key(environ={"IRIS_GEMINI_API_KEY": "a", "GEMINI_API_KEY": "b"}) == "a"
    assert antigravity_engine.resolve_gemini_key(environ={"GEMINI_API_KEY": "b"}) == "b"

    seen: dict = {}

    class _Cfg:
        def __init__(self, **kw):
            seen.update(kw)

    class _Agent:
        def __init__(self, cfg):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def chat(self, prompt):
            async def gen():
                yield json.dumps(REVIEW_JSON)
            return gen()

    fake_pkg = types.ModuleType("google.antigravity")
    fake_pkg.Agent, fake_pkg.LocalAgentConfig = _Agent, _Cfg
    monkeypatch.setitem(sys.modules, "google.antigravity", fake_pkg)
    monkeypatch.setattr(antigravity_engine, "is_antigravity_sdk_available", lambda: True)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("IRIS_GEMINI_API_KEY", "AIza-prefixed-test")
    assert AntigravityEngine().review(_ctx(None)) == REVIEW_JSON
    assert seen["api_key"] == "AIza-prefixed-test" and "GEMINI_API_KEY" not in os.environ

