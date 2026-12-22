"""Repository reads for the native reviewer: exact commit, hostile content, limits, and the forced answer."""

from __future__ import annotations

import json
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from agents.iris import runtime
from agents.iris.repo_context import MAX_CONTEXT_CHARS, REVIEW_TOOLS, RepoTools
from agents.iris.review_engines import LLMEngine
from agents.iris.watcher import execute_pr_review
from core import db, engine, llm_http, repo_reader
from core.config import AgentConfig, LLMConfig, ProviderSettings
from core.health import MetricsRegistry
from core.llm_adapters import FakeAdapter, FallbackAdapter, build_adapter
from core.llm_types import ModelResponse
from core.memory import Memory

DIFF = "diff --git a/pay.py b/pay.py\n@@ -1 +1 @@\n-def charge(order):\n+def charge(order, key):\n"
OK = '{"coverage":"complete","findings":[]}'


def git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.org"]
    return subprocess.check_output(["git", "-C", str(root), *identity, *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    src = tmp_path / "src"
    (src / "app").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(src))
    (src / "pay.py").write_text("def charge(order, key):\n    return order\n")
    (src / "app" / "caller.py").write_text("from pay import charge\n\ncharge(order)\n")
    (src / "app" / "blob.bin").write_bytes(b"charge(\0")
    (src / ".env").write_text("NAME=charge(secret)\n")
    (src / "link.py").symlink_to("/etc/passwd")
    # The author controls these attributes. They must not hide the caller from the reviewer.
    (src / ".gitattributes").write_text("app/caller.py binary export-ignore\n")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "head of the pull request")
    head = git(src, "rev-parse", "HEAD")
    (src / "app" / "caller.py").write_text("later commit\n")
    git(src, "commit", "-qam", "not reviewed")
    return src, head


@pytest.fixture
def reader(repo, tmp_path):
    src, head = repo
    return repo_reader.open_commit(tmp_path / "cache.git", f"file://{src}", head)


def test_reads_exactly_the_reviewed_commit(reader):
    assert reader.search("charge(") == "app/caller.py:3: charge(order)\npay.py:1: def charge(order, key):"
    assert reader.search("charge(", "app") == "app/caller.py:3: charge(order)"
    assert reader.search("later commit") == "[no match in this commit]"
    assert reader.read("pay.py", 2) == "[lines 2-2 of 2]\n2:     return order"
    assert reader.list_dir().split("\n") == [".gitattributes", "app/", "pay.py"]


@pytest.mark.parametrize(
    "path", [".env", "link.py", "../src/pay.py", "/etc/passwd", "app/../.env", "--output=x", "app", "missing.py"]
)
def test_refuses_paths_outside_the_readable_list(reader, path):
    with pytest.raises(FileNotFoundError):
        reader.read(path)


def test_limits(reader, monkeypatch):
    with pytest.raises(ValueError, match="binary"):
        reader.read("app/blob.bin")
    for text in ("", " ", "a\nb", "x" * 201):
        with pytest.raises(ValueError):
            reader.search(text)
    with pytest.raises(FileNotFoundError):
        reader.search("charge", ":(exclude)app")
    assert reader.search("--help") == "[no match in this commit]"
    monkeypatch.setattr(repo_reader, "MAX_MATCHES", 1)
    assert reader.search("charge(").endswith("[more matches exist: use a longer text or a path]")
    monkeypatch.setattr(repo_reader, "_MAX_GREP_BYTES", 10)
    assert "more matches exist" in reader.search("charge(")
    monkeypatch.setattr(repo_reader, "MAX_FILE_BYTES", 5)
    with pytest.raises(ValueError, match="too large"):
        reader.read("pay.py")
    with pytest.raises(ValueError, match="full commit SHA"):
        repo_reader.open_commit(reader.git_dir, "unused", "HEAD")


def test_token_and_git_configuration_stay_out_of_the_command(tmp_path, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs["env"]))
        return subprocess.CompletedProcess(command, 1 if "cat-file" in command else 0, b"", b"")

    monkeypatch.setenv("IRIS_OPENAI_API_KEY", "placeholder-value")
    monkeypatch.setattr(repo_reader.subprocess, "run", run)
    repo_reader.open_commit(tmp_path / "c.git", "https://github.com/org/api.git", "a" * 40, token="token-value")
    fetch, env = next(c for c in calls if "fetch" in c[0])
    assert fetch[-1] == "a" * 40 and not any("token-value" in part for part in fetch)
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null" and "IRIS_OPENAI_API_KEY" not in env
    assert all("GIT_CONFIG_VALUE_0" not in e for c, e in calls if "fetch" not in c)


def call(name, **arguments):
    return ModelResponse(text="", tool_calls=[{"id": "t1", "name": name, "arguments": arguments}])


def review(adapter, open_repo, *, max_steps=4, diff=DIFF):
    with closing(db.connect(":memory:")) as conn:
        return execute_pr_review(
            mem=Memory(conn), repo="org/api", pr={"number": 3, "head": {"sha": "f" * 40}}, diff=diff, checks=[],
            reviewer_prompt="rules", adapter=None, engines={"llm": LLMEngine(adapter, max_steps=max_steps)},
            layers_config=AgentConfig().review_layers, open_repo=open_repo,
            load_source=lambda *_: "def charge(order, key):\n    return order\n",
        )


def test_reviewer_finds_a_caller_outside_the_diff(reader):
    finding = {
        "id": "A1", "severity": "blocker", "category": "contract", "claim": "One caller sends no key",
        "path": "pay.py", "line": 1, "evidence": "def charge(order, key):", "mechanism": "app/caller.py:3",
    }
    adapter = FakeAdapter([
        call("search_code", text="charge("),
        ModelResponse(text=json.dumps({"coverage": "complete", "findings": [finding]})),
    ])
    opened = []
    out = review(adapter, lambda repo, sha: opened.append((repo, sha)) or reader)
    assert out["verdict"] == "blocker" and opened == [("org/api", "f" * 40)]
    tool_message = json.dumps(adapter.recorded_messages[1], ensure_ascii=False)
    assert "app/caller.py:3: charge(order)" in tool_message
    assert "source=tool:search_code trust=external" in tool_message


def test_daemon_opens_the_reviewed_commit_with_the_app_token(reader, tmp_path, monkeypatch):
    head, opened = "f" * 40, []
    pr = {"number": 3, "head": {"sha": head}, "user": {"login": "author", "type": "User"}, "changed_files": 1}

    class GitHub:
        list_open_prs = staticmethod(lambda repo: [pr])
        get_pr = staticmethod(lambda repo, number: pr)
        get_checks = staticmethod(lambda repo, sha: [])
        get_pr_diff = staticmethod(lambda repo, number: DIFF)
        get_source = staticmethod(lambda *_: "def charge(order, key):\n    return order\n")
        token = staticmethod(lambda: "token-value")

    def open_commit(git_dir, remote, sha, *, token=""):
        opened.append((git_dir, remote, sha, token))
        return reader

    monkeypatch.setattr(runtime.repo_reader, "open_commit", open_commit)
    adapter = FakeAdapter([call("search_code", text="charge("), ModelResponse(text=OK), ModelResponse(text=OK)])
    cfg = AgentConfig(
        watched_repos=("org/api",), review_post_merge=False, repo_context=True, clones_dir=str(tmp_path / "clones"),
    )
    path, metrics = tmp_path / "db", MetricsRegistry()
    runtime.watch_once(cfg, path, GitHub(), {"llm": LLMEngine(adapter)}, metrics, None)
    cache = tmp_path / "clones" / "_context" / "org" / "api.git"
    assert opened == [(cache, "https://github.com/org/api.git", head, "token-value")]
    assert "app/caller.py:3: charge(order)" in json.dumps(adapter.recorded_messages[1])
    assert "token-value" not in json.dumps(adapter.recorded_messages)
    with closing(db.connect(path)) as conn:
        (raw,) = conn.execute("SELECT payload FROM events WHERE kind = 'pr_reviewed'").fetchone()
    assert json.loads(raw)["verdict"] == "clean"


def test_model_cannot_choose_repository_or_other_tools(reader):
    adapter = FakeAdapter([
        call("search_code", text="charge(", repo="org/private"),
        call("comment_on_pr", repo="org/api", number=3, commit_id="x", body="hi"),
        ModelResponse(text=OK),
    ])
    assert review(adapter, lambda *_: reader)["verdict"] == "clean"
    sent = json.dumps(adapter.recorded_messages[-1])
    assert "unexpected keyword argument" in sent and "not in this agent's explicit allowlist" in sent
    assert "caller.py" not in sent


def test_last_step_forbids_tools_and_asks_for_the_answer(reader):
    allowed = []

    class Curious(FakeAdapter):
        def call(self, system_prompt, messages, tools, *, max_tokens, allow_tools=True):
            assert sorted(t["name"] for t in tools) == sorted(REVIEW_TOOLS)
            allowed.append(allow_tools)
            super().call(system_prompt, messages, tools, max_tokens=max_tokens)
            return call("list_dir") if allow_tools else ModelResponse(text=OK)

    adapter = Curious()
    assert review(adapter, lambda *_: reader, max_steps=3)["verdict"] == "clean"
    assert allowed == [True, True, False]
    assert "Answer now" in adapter.recorded_messages[-1][-1]["content"]


def test_unavailable_repository_is_never_clean():
    def fail(*_):
        raise RuntimeError("fetch failed for https://github.com/org/api.git")

    adapter = FakeAdapter([call("list_dir"), call("list_dir"), ModelResponse(text=OK)])
    out = review(adapter, fail)
    assert out["verdict"] == "inconclusive" and "not available" in out["markdown"]
    assert "fetch failed" not in json.dumps(adapter.recorded_messages[-1])
    # A review that asks for nothing opens nothing.
    assert review(FakeAdapter([ModelResponse(text=OK)]), fail)["verdict"] == "clean"


def test_read_limit_and_redaction():
    class Big:
        def read(self, *_):
            return "ghp_" + "a" * 30 + " " * MAX_CONTEXT_CHARS

    get_file = RepoTools(Big).registry().get("get_file").fn
    assert get_file(path="a").startswith("[REDACTED]")
    with pytest.raises(RuntimeError, match="Read limit"):
        get_file(path="a")


def test_repository_text_is_external_for_every_agent():
    assert REVIEW_TOOLS <= engine.DEFAULT_EXTERNAL_TOOLS


def test_anthropic_tool_loop_uses_the_prompt_cache(monkeypatch):
    sent = []
    monkeypatch.setattr(llm_http, "_post_json", lambda url, payload, *a, **k: sent.append(payload) or {})
    adapter = llm_http.AnthropicAdapter("claude-test", "placeholder")
    messages = [{"role": "user", "content": "question"}]
    adapter.call("system", messages, [], max_tokens=1)
    adapter.call("system", messages, [{"name": "a", "description": "b"}], max_tokens=1)
    assert sent[0]["messages"] == messages == [{"role": "user", "content": "question"}]
    (block,) = sent[1]["messages"][0]["content"]
    assert block == {"type": "text", "text": "question", "cache_control": {"type": "ephemeral"}}


def test_request_of_the_last_step_for_each_provider(monkeypatch):
    """OpenRouter needs `tools` in every request. Ollama ignores `tool_choice`, and Gemini does not document `none`."""
    sent = []
    monkeypatch.setattr(llm_http, "_post_json", lambda url, payload, *a, **k: sent.append(payload) or {})
    choices = {}
    for name in ("anthropic", "openai", "openrouter", "gemini", "ollama"):
        cfg = AgentConfig(llm=LLMConfig(providers=(ProviderSettings(name, "m"),)))
        adapter = FallbackAdapter([build_adapter(cfg, environ={f"IRIS_{name.upper()}_API_KEY": "placeholder"})])
        for allow in (True, False):
            sent.clear()
            messages = [{"role": "user", "content": "question"}]
            adapter.call("system", messages, [{"name": "a", "description": "b"}], max_tokens=1, allow_tools=allow)
            choices[name, allow] = ("tools" in sent[0], sent[0].get("tool_choice"))
            assert "cache_control" not in json.dumps(sent[0]) or (name, allow) == ("anthropic", True)
    assert {k: v for k, v in choices.items() if k[1]} == {(n, True): (True, None) for n, _ in choices}
    assert choices["anthropic", False] == (True, {"type": "none"})
    assert choices["openai", False] == choices["openrouter", False] == (True, "none")
    assert choices["ollama", False] == choices["gemini", False] == (False, None)


def test_configuration():
    cfg = AgentConfig.from_sources(environ={"IRIS_REPO_CONTEXT": "true"})
    assert cfg.repo_context and not AgentConfig().repo_context
    with pytest.raises(ValueError, match="clones_dir"):
        runtime.validate_runtime(cfg)
    cfg.clones_dir = "clones"
    runtime.validate_runtime(cfg)
    cfg.llm.max_tool_steps = 1
    with pytest.raises(ValueError, match="max_tool_steps"):
        runtime.validate_runtime(cfg)
