"""Offline tests for the provider registry, fallback chain, layered review config, and layer execution."""
from __future__ import annotations

import io
import json
import tempfile
import urllib.error
from pathlib import Path

import pytest

from agents.iris.agent import IRIS
from agents.iris.review_engines import ReviewContext, build_engines
from agents.iris.watcher import execute_pr_review
from agents.iris.watcher.layers import LayerPlan, plan_layers, run_layers, stage0_findings
from core import config, db, engine, llm_adapters, llm_http, review, shield
from core.memory import Memory
from core.review_config import LayerOverride, ReviewLayersConfig
from core.tools import ToolRegistry, ToolSpec

SQL_BLOCKER_DIFF = (
    "diff --git a/migrations/001.sql b/migrations/001.sql\n@@ -0,0 +1 @@\n"
    "+ALTER TABLE u ADD COLUMN x text NOT NULL;\n"
)
DOCS_DIFF = "diff --git a/README.md b/README.md\n@@ -0,0 +1 @@\n+hello\n"


# ---------------------------------------------------------------- providers


def test_registry_lists_builtin_providers_and_wire_formats() -> None:
    names = llm_adapters.registered_providers()
    for name in ("anthropic", "openai", "openrouter", "gemini", "ollama", "fake"):
        assert name in names
    assert llm_adapters.wire_format("anthropic") == "anthropic"
    for name in ("openai", "openrouter", "gemini", "ollama"):
        assert llm_adapters.wire_format(name) == "openai"
    with pytest.raises(ValueError, match="Unknown LLM provider"):
        llm_adapters.provider_spec("nope")


def test_openai_tool_messages_use_native_tool_role() -> None:
    reg = ToolRegistry()
    reg.register(ToolSpec(name="ping", description="ping", tool_class=shield.READ, fn=lambda: "pong"))
    adapter = engine.FakeAdapter(
        provider="openai",
        script=[
            engine.ModelResponse(text="", tool_calls=[{"id": "call_1", "name": "ping", "arguments": {}}]),
            engine.ModelResponse(text="done"),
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
    msgs = adapter.recorded_messages[1]
    assert msgs[1]["tool_calls"][0]["id"] == "call_1"
    assert msgs[2] == {"role": "tool", "tool_call_id": "call_1", "content": "pong"}


class _FakeHTTP:
    def __init__(self, status: int = 200, body: dict | None = None) -> None:
        self.status = status
        self.body = body or {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 3}}
        self.requests: list = []

    def __call__(self, req, timeout=0):
        self.requests.append(req)
        if self.status != 200:
            raise urllib.error.HTTPError(req.full_url, self.status, "err", {}, io.BytesIO(b'{"error":"x"}'))

        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _Resp(json.dumps(self.body).encode())


def _cfg(providers: list[config.ProviderSettings], **llm) -> config.AgentConfig:
    return config.AgentConfig(llm=config.LLMConfig(providers=tuple(providers), **llm))


def test_build_adapter_openai_payload_and_keys(monkeypatch) -> None:
    fake_http = _FakeHTTP()
    monkeypatch.setattr(llm_http.urllib.request, "urlopen", fake_http)
    cfg = _cfg([config.ProviderSettings("openai", "gpt-x")])
    adapter = llm_adapters.build_adapter(cfg, environ={"IRIS_OPENAI_API_KEY": "sk-test"})
    assert adapter.provider == "openai" and adapter.model == "gpt-x"
    resp = adapter.call("sys", [{"role": "user", "content": "hi"}], [], max_tokens=10)
    assert resp.text == "hi" and resp.input_tokens == 3
    req = fake_http.requests[0]
    assert req.full_url == "https://api.openai.com/v1/chat/completions"
    assert req.headers["Authorization"] == "Bearer sk-test"
    payload = json.loads(req.data)
    assert payload["max_completion_tokens"] == 10 and "max_tokens" not in payload

    with pytest.raises(Exception, match="IRIS_OPENAI_API_KEY"):
        llm_adapters.build_adapter(cfg, environ={})


def test_ollama_needs_no_key_and_gemini_uses_compat_endpoint(monkeypatch) -> None:
    fake_http = _FakeHTTP()
    monkeypatch.setattr(llm_http.urllib.request, "urlopen", fake_http)
    ollama = llm_adapters.build_adapter(_cfg([config.ProviderSettings("ollama")]), environ={})
    ollama.call("sys", [], [], max_tokens=5)
    assert fake_http.requests[0].full_url == "http://127.0.0.1:11434/v1/chat/completions"
    assert "Authorization" not in fake_http.requests[0].headers

    gemini = llm_adapters.build_adapter(
        _cfg([config.ProviderSettings("gemini", "gemini-x")]), environ={"IRIS_GEMINI_API_KEY": "g"}
    )
    gemini.call("sys", [], [], max_tokens=5)
    assert fake_http.requests[1].full_url == (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )


def test_http_errors_map_to_fallback_errors(monkeypatch) -> None:
    adapter = llm_http.OpenAICompatibleAdapter(provider="openai", model="m", api_key="k", base_url="http://x")
    monkeypatch.setattr(llm_http.urllib.request, "urlopen", _FakeHTTP(status=429))
    with pytest.raises(llm_adapters.ProviderUnavailableError):
        adapter.call("s", [], [], max_tokens=1)
    monkeypatch.setattr(llm_http.urllib.request, "urlopen", _FakeHTTP(status=402))
    with pytest.raises(llm_adapters.CreditExhaustedError):
        adapter.call("s", [], [], max_tokens=1)
    monkeypatch.setattr(llm_http.urllib.request, "urlopen", _FakeHTTP(status=400))
    with pytest.raises(RuntimeError) as exc:
        adapter.call("s", [], [], max_tokens=1)
    assert not isinstance(exc.value, llm_adapters.ProviderUnavailableError)


def test_fallback_chain_moves_on_and_reports_active_provider() -> None:
    first = engine.FakeAdapter(provider="anthropic", script=[llm_adapters.ProviderUnavailableError("503")])
    second = engine.FakeAdapter(provider="openai", model="gpt-x", script=[engine.ModelResponse(text="ok")])
    chain = llm_adapters.FallbackAdapter([first, second])
    assert chain.call("s", [{"role": "user", "content": "hi"}], [], max_tokens=1).text == "ok"
    assert (chain.provider, chain.model) == ("openai", "gpt-x")
    assert "anthropic" in chain.errors[0]

    broken = engine.FakeAdapter(provider="anthropic", script=[RuntimeError("bad request")])
    with pytest.raises(RuntimeError, match="bad request"):
        llm_adapters.FallbackAdapter([broken, second]).call("s", [], [], max_tokens=1)

    broke = engine.FakeAdapter(provider="anthropic", script=[llm_adapters.CreditExhaustedError("no credit")])
    with pytest.raises(llm_adapters.CreditExhaustedError):
        llm_adapters.FallbackAdapter([broke, broke]).call("s", [], [], max_tokens=1)


def test_fallback_never_switches_wire_format_mid_tool_loop() -> None:
    anthropic = engine.FakeAdapter(provider="anthropic", script=[llm_adapters.ProviderUnavailableError("down")])
    openai = engine.FakeAdapter(provider="openai", script=[engine.ModelResponse(text="ok")])
    chain = llm_adapters.FallbackAdapter([anthropic, openai])
    history = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "r"}]},
    ]
    with pytest.raises(llm_adapters.ProviderUnavailableError):
        chain.call("s", history, [], max_tokens=1)
    assert openai.calls == 0


def test_fallback_active_provider_is_per_thread() -> None:
    import threading

    first = engine.FakeAdapter(provider="anthropic", script=[llm_adapters.ProviderUnavailableError("down")])
    second = engine.FakeAdapter(provider="openai", script=[engine.ModelResponse(text="ok")])
    chain = llm_adapters.FallbackAdapter([first, second])
    seen: list[str] = []
    worker = threading.Thread(target=lambda: (chain.call("s", [], [], max_tokens=1), seen.append(chain.provider)))
    worker.start()
    worker.join()
    assert seen == ["openai"] and chain.provider == "anthropic"


def test_build_adapter_returns_chain_and_rejects_disabled_llm() -> None:
    cfg = _cfg([config.ProviderSettings("ollama"), config.ProviderSettings("fake")])
    chain = llm_adapters.build_adapter(cfg, environ={})
    assert isinstance(chain, llm_adapters.FallbackAdapter) and chain.provider == "ollama"
    off = config.AgentConfig(llm=config.LLMConfig(provider="anthropic", enabled=False))
    assert off.llm.provider == "none" and off.llm.active_providers == ()
    with pytest.raises(ValueError, match="No LLM provider"):
        llm_adapters.build_adapter(off, environ={})


# ---------------------------------------------------------------- config


def test_provider_chain_from_env_and_prod_guard() -> None:
    cfg = config.AgentConfig.from_sources(
        environ={
            "IRIS_LLM_PROVIDERS": "anthropic,openai,fake",
            "IRIS_LLM_DISABLED": "openai",
            "IRIS_OPENAI_MODEL": "gpt-x",
            "IRIS_LLM_MODEL": "claude-custom",
        }
    )
    names = [(p.name, p.model, p.enabled) for p in cfg.llm.providers]
    assert names == [("anthropic", "claude-custom", True), ("openai", "gpt-x", False), ("fake", "fake-deterministic", True)]
    assert cfg.llm.provider == "anthropic" and cfg.llm.model == "claude-custom"
    assert cfg.llm.api_key_env("IRIS", "openai") == "IRIS_OPENAI_API_KEY"
    prod = config.AgentConfig(env="production", enable_claude_cli=False, llm=cfg.llm)
    assert any("'fake'" in e for e in shield.prod_boot_check(IRIS, prod))  # A3: covers the whole chain


def test_yaml_model_is_never_handed_to_another_provider() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "iris.yml"
        path.write_text("llm:\n  provider: anthropic\n  model: claude-sonnet-4-5\n", encoding="utf-8")
        cfg = config.AgentConfig.from_sources(yaml_path=path, environ={"IRIS_LLM_PROVIDERS": "openai,anthropic"})
    assert [(p.name, p.model) for p in cfg.llm.providers] == [("openai", "gpt-6.2-sol"), ("anthropic", "claude-sonnet-4-5")]


def test_provider_chain_from_yaml_and_layers() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "iris.yml"
        path.write_text(
            "llm:\n"
            "  providers:\n"
            "    - name: openai\n      model: gpt-x\n"
            "    - name: ollama\n      base_url: http://gpu-box:11434/v1\n      enabled: false\n"
            "review:\n"
            "  layers: [stage0, ocr, deep]\n"
            "  deep: {engines: [antigravity], when: always}\n"
            "  overrides:\n"
            "    - repo: org/api\n      paths: ['migrations/*']\n      layers: [llm, deep]\n      deep_when: risk\n",
            encoding="utf-8",
        )
        cfg = config.AgentConfig.from_sources(yaml_path=path, environ={})
    assert cfg.llm.provider == "openai" and cfg.llm.model == "gpt-x"
    assert cfg.llm.providers[1].base_url == "http://gpu-box:11434/v1" and not cfg.llm.providers[1].enabled
    rl = cfg.review_layers
    assert rl.layers == ("ocr", "deep") and rl.deep_engines == ("antigravity",) and rl.deep_when == "always"
    assert rl.overrides[0] == LayerOverride(repo="org/api", paths=("migrations/*",), layers=("llm", "deep"), deep_when="risk")


def test_layers_back_compat_and_validation() -> None:
    assert config.AgentConfig.from_sources(environ={}).review_layers.layers == ("llm",)
    assert config.AgentConfig.from_sources(environ={"IRIS_REVIEW_ENGINE": "ocr"}).review_layers.layers == ("ocr",)
    assert config.AgentConfig.from_sources(environ={"IRIS_REVIEW_LAYERS": "stage0"}).review_layers.layers == ()
    with pytest.raises(ValueError, match="Unknown review layer"):
        config.AgentConfig.from_sources(environ={"IRIS_REVIEW_LAYERS": "llm,magic"})
    with pytest.raises(ValueError, match="deep.when"):
        ReviewLayersConfig(deep_when="sometimes")


# ---------------------------------------------------------------- layer planning & execution


def test_plan_layers_overrides_and_risk_gate() -> None:
    cfg = ReviewLayersConfig(
        layers=("llm", "deep"),
        deep_when="risk",
        overrides=(LayerOverride(repo="org/docs", layers=("ocr",)), LayerOverride(paths=("infra/*",), deep_when="always")),
    )
    assert plan_layers(cfg, repo="org/api", touched_files=["src/a.py"], risk_reasons=[]).layers == ("llm",)
    risky = plan_layers(cfg, repo="org/api", touched_files=["src/auth/x.py"], risk_reasons=["risk_path:auth"])
    assert risky.layers == ("llm", "deep") and risky.deep_engines == ("claude_cli", "antigravity")
    assert plan_layers(cfg, repo="org/docs", touched_files=["a.md"], risk_reasons=["x"]).layers == ("ocr",)
    assert plan_layers(cfg, repo="org/api", touched_files=["infra/main.tf"], risk_reasons=[]).layers == ("llm", "deep")
    # A path override needs every touched file inside its paths: one decoy file cannot relabel a PR.
    light = ReviewLayersConfig(layers=("llm", "deep"), deep_when="always", overrides=(LayerOverride(paths=("docs/*",), layers=()),))
    assert plan_layers(light, repo="r", touched_files=["docs/a.md"], risk_reasons=[]).layers == ()
    assert plan_layers(light, repo="r", touched_files=["docs/a.md", "src/pay.py"], risk_reasons=[]).layers == ("llm", "deep")
    never = ReviewLayersConfig(layers=("deep",), deep_when="never")
    assert plan_layers(never, repo="r", touched_files=[], risk_reasons=["x"]).layers == ()


class _Engine:
    def __init__(self, name: str, result: dict | Exception) -> None:
        self.name = name
        self.result = result
        self.calls = 0

    def review(self, ctx):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _ctx(alerts: list[dict]) -> ReviewContext:
    return ReviewContext(
        repo="org/api", pr_number=1, head_sha="abc", title="t", body="", diff="", prompt="p",
        reviewer_prompt="r", nonce="n", stage0={"alerts": alerts},
    )


BLOCKER_ALERT = {"severity": "blocker", "category": "integrity", "path": "m.sql", "message": "NOT NULL without DEFAULT"}


def test_stage0_only_never_clean_but_keeps_blockers() -> None:
    empty = review.validate_review_dict(run_layers(LayerPlan(()), {}, _ctx([])))
    assert empty.verdict == "inconclusive" and empty.coverage == "partial"
    blocked = review.validate_review_dict(run_layers(LayerPlan(()), {}, _ctx([BLOCKER_ALERT])), touched_files={"m.sql"})
    assert blocked.verdict == "blocker"


def test_stage0_alerts_on_same_file_are_grouped_at_highest_severity() -> None:
    fix = {"severity": "fix", "category": "integrity", "path": "m.sql", "message": "CREATE INDEX lock"}
    findings = stage0_findings([fix, BLOCKER_ALERT])
    assert len(findings) == 1 and findings[0]["severity"] == "blocker"
    assert "CREATE INDEX" in findings[0]["claim"] and "NOT NULL" in findings[0]["claim"]


def test_stage0_floor_survives_every_layer() -> None:
    ocr = _Engine("ocr", {"coverage": "complete", "findings": []})
    out = run_layers(LayerPlan(("ocr",)), {"ocr": ocr}, _ctx([BLOCKER_ALERT]))
    assert out["findings"][0]["id"] == "S1" and out["layers_run"] == ["ocr:ocr"]
    # A model layer that "forgets" or downgrades the Stage 0 blocker cannot remove it.
    llm = _Engine("llm", {"coverage": "complete", "findings": [], "summary": "looks fine"})
    out = run_layers(LayerPlan(("llm",)), {"llm": llm}, _ctx([BLOCKER_ALERT]))
    assert review.validate_review_dict(out, touched_files={"m.sql"}).verdict == "blocker"


def test_failed_or_missing_layer_forces_partial_coverage() -> None:
    llm = _Engine("llm", {"coverage": "complete", "summary": "fine", "findings": []})
    out = run_layers(LayerPlan(("llm", "deep"), deep_engines=("claude_cli",)), {"llm": llm}, _ctx([]))
    validated = review.validate_review_dict(out)
    assert validated.coverage == "partial" and validated.verdict == "inconclusive"
    assert any("deep layer did not run" in n for n in validated.coverage_notes)


def test_deep_engines_fall_back_in_order_and_results_merge() -> None:
    llm = _Engine("llm", {"coverage": "complete", "summary": "llm", "findings": [{"id": "A1", "severity": "fix", "evidence": "a.py:1", "path": "a.py", "line": 1}]})
    cli = _Engine("claude_cli", RuntimeError("quota"))
    ag = _Engine("antigravity", {"coverage": "complete", "summary": "deep", "findings": [{"id": "A1", "severity": "suggestion", "evidence": "b.py:2", "path": "b.py", "line": 2}]})
    plan = LayerPlan(("llm", "deep"), deep_engines=("claude_cli", "antigravity"))
    out = run_layers(plan, {"llm": llm, "claude_cli": cli, "antigravity": ag}, _ctx([]))
    assert out["layers_run"] == ["llm:llm", "deep:antigravity"]
    assert [f["id"] for f in out["findings"]] == ["L1.A1", "L2.A1"]
    assert out["summary"] == "deep" and out["coverage"] == "complete"
    assert "quota" in out["layer_notes"][0]
    assert review.validate_review_dict(out).verdict == "nonblocking"


def test_execute_pr_review_layered_stage0_only_and_ocr_override() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        mem = Memory(db.connect(Path(tmp) / "iris.db"))
        stage0_only = ReviewLayersConfig(layers=())
        res = execute_pr_review(
            mem=mem, repo="org/api", pr={"number": 1, "head": {"sha": "a1"}}, diff=SQL_BLOCKER_DIFF,
            checks=[], reviewer_prompt="r", layers_config=stage0_only,
        )
        assert res["verdict"] == "blocker" and res["event"] == "REQUEST_CHANGES"

        res = execute_pr_review(
            mem=mem, repo="org/api", pr={"number": 2, "head": {"sha": "b2"}}, diff=DOCS_DIFF,
            checks=[], reviewer_prompt="r", layers_config=stage0_only,
        )
        assert res["verdict"] == "inconclusive" and res["approval_prompt"] == ""

        llm_calls: list[str] = []
        res = execute_pr_review(
            mem=mem, repo="org/api", pr={"number": 3, "head": {"sha": "c3"}}, diff=DOCS_DIFF,
            checks=[], reviewer_prompt="r",
            review_fn=lambda prompt, s0: llm_calls.append(prompt) or {"coverage": "complete", "findings": []},
            layers_config=ReviewLayersConfig(layers=("llm",), overrides=(LayerOverride(repo="org/api", layers=("ocr",)),)),
            engines={"ocr": _Engine("ocr", {"coverage": "complete", "findings": []})},
        )
        assert res["verdict"] == "clean" and llm_calls == []


# ---------------------------------------------------------------- PR #2 review regressions


def test_a1_later_layer_blocker_beats_earlier_fix_on_same_line() -> None:
    ocr = _Engine("ocr", {"coverage": "complete", "findings": [
        {"severity": "fix", "category": "security", "path": "src/auth.py", "line": 42, "evidence": "src/auth.py:42"}]})
    deep = _Engine("claude_cli", {"coverage": "complete", "findings": [
        {"severity": "blocker", "category": "security", "path": "src/auth.py", "line": 42, "evidence": "src/auth.py:42",
         "claim": "auth bypass"}]})
    out = run_layers(LayerPlan(("ocr", "deep"), deep_engines=("claude_cli",)), {"ocr": ocr, "claude_cli": deep}, _ctx([]))
    validated = review.validate_review_dict(out, touched_files={"src/auth.py"})
    assert validated.verdict == "blocker" and validated.findings[0].claim == "auth bypass"


def test_a2_ocr_gets_key_when_llm_layer_is_switched_off() -> None:
    cfg = config.AgentConfig(llm=config.LLMConfig(provider="anthropic", enabled=False))
    assert cfg.llm.active_providers == () and cfg.llm.providers[0].name == "anthropic"
    ocr = build_engines(cfg, environ={"IRIS_ANTHROPIC_API_KEY": "sk-ant-ocr-only-123456789"})["ocr"]
    assert ocr.provider_key_name == "ANTHROPIC_API_KEY" and ocr.provider_key_value == "sk-ant-ocr-only-123456789"


def test_a4_stage0_findings_never_carry_added_line_numbers() -> None:
    alerts = [dict(BLOCKER_ALERT, line=3), {"severity": "fix", "category": "integrity", "path": "m.sql", "message": "x", "line": 9}]
    assert [f["line"] for f in stage0_findings(alerts)] == [None]


def test_a8_malformed_tool_arguments_become_a_tool_error(monkeypatch) -> None:
    body = {"choices": [{"message": {"content": "", "tool_calls": [
        {"id": "c1", "function": {"name": "ping", "arguments": '{"x": "trunc'}}]}}]}
    monkeypatch.setattr(llm_http.urllib.request, "urlopen", _FakeHTTP(body=body))
    adapter = llm_http.OpenAICompatibleAdapter(provider="ollama", model="m", api_key="", base_url="http://x")
    resp = adapter.call("s", [], [], max_tokens=5)
    assert resp.tool_calls[0]["arguments"] == {llm_http.INVALID_ARGUMENTS_KEY: '{"x": "trunc'}

    reg = ToolRegistry()
    reg.register(ToolSpec(name="ping", description="ping", tool_class=shield.READ, fn=lambda x="": "pong"))
    fake = engine.FakeAdapter(provider="ollama", script=[resp, engine.ModelResponse(text="done")])
    out = engine.run_turn(
        fake, system_prompt="s", user_message="go", turn=engine.TurnState(person_id="u", channel_id="c"),
        registry=reg, allowed_tools=frozenset({"ping"}), policy=shield.ShieldPolicy(),
    )
    assert out == "done" and fake.recorded_messages[1][-1]["content"].startswith("ERROR")

