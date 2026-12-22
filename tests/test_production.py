"""Offline production regressions. All transports are local fakes."""

from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from agents.iris import runtime
from agents.iris.preflight import analyze_pr
from agents.iris.status import status_for_verdict
from agents.iris.watcher.usage import MeteredAdapter
from core import db, scheduler
from core.config import AgentConfig
from core.daemon import Supervisor
from core.health import MetricsRegistry
from core.llm_adapters import FakeAdapter
from core.llm_types import ModelResponse
from core.mcp_server import handle_tool_call
from core.review import validate_review_dict
from evals.history import summarize


def patch(path, lines):
    return f"diff --git a/{path} b/{path}\n@@ -1,2 +1,2 @@\n{lines}\n"


DIFF = patch(
    "client.py", " def fetch(url):\n-    return requests.get(url, timeout=10)\n+    return requests.get(url)"
)
SOURCE = "def fetch(url):\n    return requests.get(url)\n"


@pytest.mark.parametrize(
    "extra", [{"question": "Why?"}, {"before_merge": ["Check logs"]}, {"findings": [{"severity": "fix"}]}]
)
def test_partial_never_green(extra):
    res = validate_review_dict({"coverage": "complete", **extra}, diff_truncated=True)
    assert status_for_verdict(res.verdict)[0] == "pending"
    blocked = validate_review_dict(extra, stage0_alerts=[{"severity": "blocker"}])
    assert status_for_verdict(blocked.verdict)[0] == "failure"


@pytest.mark.parametrize(
    "line,evidence,expected",
    [
        (1, "def fetch(url):", "nonblocking"),
        (2, "made up", "nonblocking"),
        (2, "return requests.get(url)", "blocker"),
        (10, "return requests.get(url)", "nonblocking"),
    ],
)
def test_evidence_on_added_line(line, evidence, expected):
    finding = dict(path="client.py", line=line, evidence=evidence, severity="blocker", claim="review")
    out = handle_tool_call(
        "validate_review", {"review": {"coverage": "complete", "findings": [finding]}, "diff": DIFF}
    )
    assert out["verdict"] == expected


def test_python_incremental():
    for loader in [None, lambda p: SOURCE + "requests.get(other)\n"]:
        res = analyze_pr(DIFF, load_source=loader)
        assert not res["coverage_gaps"]
        assert [a["file_line"] for a in res["alerts"]] == [2]
    assert analyze_pr(DIFF, load_source=lambda _: "other")["coverage_gaps"]
    assert analyze_pr(DIFF, load_source=lambda _: SOURCE + "if")["coverage_gaps"]
    assert analyze_pr(DIFF, diff_limit=10)["diff_truncated"]


def test_multiline_deletion():
    diff = patch("client.py", " result = requests.get(\n-    timeout=1,\n     url=url)")
    assert "timeout" in analyze_pr(diff)["alerts"][0]["message"]


@pytest.mark.parametrize(
    "before,found",
    [
        ("requests = load(conn)", False),
        ("for requests in batches:\n        pass", False),
        ("import requests", True),
        ("import requests\n    requests = requests or None", True),
        ("url = 1", True),  # a diff often does not show the import
    ],
)
def test_timeout_rule_needs_the_http_library(before, found):
    code = f"def f(conn, batches):\n    {before}\n    return requests.get(1, [])\n"
    lines = code.splitlines()
    diff = f"diff --git a/q.py b/q.py\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{x}\n" for x in lines)
    messages = [a["message"] for a in analyze_pr(diff)["alerts"]]
    assert any("without an explicit timeout" in m for m in messages) is found


@pytest.mark.parametrize(
    "code,lines",
    [
        # Another function, class or comprehension has a local `requests`. `fetch` still calls the library.
        ("def helper(requests):\n    return requests.get(1)\ndef fetch(url):\n    return requests.get(url)\n", [4]),
        ("class A:\n    requests = 1\n    def fetch(self, url):\n        return requests.get(url)\n", [4]),
        ("def fetch(url, rows):\n    ids = [requests for requests in rows]\n    return requests.get(url)\n", [3]),
        ("def f(requests):\n    def g(url):\n        import requests\n        return requests.get(url)\n", [4]),
        # The local name wins over the import of the file, also in a nested function.
        ("import requests\ndef helper(requests):\n    return requests.get(1)\n", []),
        ("def f(requests):\n    return lambda key: requests.get(key)\n", []),
        ("requests = load()\ndef f(key):\n    return requests.get(key)\n", []),
        ("x = " + "lambda: " * 400 + "requests.get(1)\n", [1]),
    ],
)
def test_timeout_rule_follows_the_scope_of_a_name(code, lines):
    count = len(code.splitlines())
    diff = f"diff --git a/q.py b/q.py\n@@ -0,0 +1,{count} @@\n" + "".join(f"+{x}\n" for x in code.splitlines())
    for source in (None, lambda _: code):
        alerts = analyze_pr(diff, load_source=source)["alerts"]
        assert [a["file_line"] for a in alerts if "without an explicit timeout" in a["message"]] == lines


def test_svg_listener_only_attribute_added():
    diff = patch("Icon.tsx", " <svg\n+  onKeyDown={keyHandler}\n />")
    assert any("onKeyDown" in a["message"] for a in analyze_pr(diff)["alerts"])
    assert not analyze_pr(diff.replace("svg", "button"))["alerts"]


@pytest.mark.parametrize(
    "file,line",
    [
        ("Shop.java", "BigDecimal x = new BigDecimal(price.doubleValue());"),
        ("Shop.kt", "val x = amount ?: 0"),
        ("Shop.kt", "charge(order).retry(3)"),
        ("Shop.java", 'Log.i("event", cardNumber);'),
    ],
)
def test_payment_reminders(file, line):
    assert analyze_pr(patch(file, "+" + line))["alerts"][0]["severity"] == "fix"
    assert not analyze_pr(patch(file, "+// " + line))["alerts"]


def test_quoted_path():
    diff = r'diff --git "a/caf\303\251.py" "b/caf\303\251.py"' + "\n@@ -0,0 +1 @@\n+x = 3"
    assert analyze_pr(diff)["touched_files"] == ["café.py"]


def test_scheduler_ack_and_disabled(tmp_path):
    path = tmp_path / "db"
    sup, transport = Supervisor(), Mock()
    runtime.configure_tasks(sup, AgentConfig(), path, None, None)
    assert not sup._tasks
    with closing(db.connect(path)) as conn:
        scheduler.add_schedule(
            conn, owner="me", channel_id="room", run_at=datetime.now(timezone.utc), message="hello"
        )
        transport.send_text.return_value = {"ok": False}
        with pytest.raises(RuntimeError):
            runtime.deliver_due(path, transport, sup.metrics)
        assert conn.execute("SELECT status FROM schedules").fetchone()[0] == "pending"
        transport.send_text.return_value = {"ok": True}
        runtime.deliver_due(path, transport, sup.metrics)
        assert conn.execute("SELECT status FROM schedules").fetchone()[0] == "sent"
        transport.send_text.assert_called_with("room", "hello")


def test_daemon_watcher(tmp_path, monkeypatch):
    path = tmp_path / "db"
    github = Mock()
    pr = {"number": 1, "head": {"sha": "abc"}}
    github.list_open_prs.return_value = [pr]
    github.get_pr.return_value = pr
    github.get_checks.return_value = [{"conclusion": None}]
    github.get_pr_diff.return_value = DIFF
    github.get_source.return_value = SOURCE
    cfg = AgentConfig.from_sources(
        environ={
            "IRIS_WATCH_ENABLED": "true",
            "IRIS_WATCHED_REPOS": "org/api",
            "IRIS_LLM_PROVIDER": "openai",
            "IRIS_POST_REVIEWS": "true",
            "IRIS_POST_STATUS": "true",
            "IRIS_REVIEW_POST_MERGE": "false",
        }
    )
    monkeypatch.setattr(runtime, "GitHubApp", lambda: github)
    sup = Supervisor()
    adapter = FakeAdapter([ModelResponse(text='{"coverage":"complete","findings":[]}')])
    runtime.configure_tasks(sup, cfg, path, adapter, None)
    tick = sup._tasks[0][2]
    assert not sup.readiness()[0]
    tick()
    assert not adapter.calls
    github.get_checks.return_value = []
    tick()
    tick()
    assert adapter.calls == 1
    github.get_source.assert_called_once_with("org/api", "abc", "client.py")
    assert github.post_review.call_count == 1
    assert github.post_review.call_args.kwargs["comments"][0]["line"] == 2
    assert [c.kwargs["state"] for c in github.set_commit_status.call_args_list] == ["pending", "success"]
    github.list_open_prs.return_value = [{**pr, "number": 2}]
    github.get_pr.return_value = {**pr, "changed_files": 2}
    with pytest.raises(RuntimeError):
        tick()
    assert adapter.calls == 1
    github.get_pr.return_value = {"head": {"sha": "other"}}
    with pytest.raises(RuntimeError):
        tick()
    assert adapter.calls == 1


def test_budget(tmp_path):
    adapter = FakeAdapter([ModelResponse(text="{}", output_tokens=1000000)])
    metered = MeteredAdapter(adapter, tmp_path / "db", MetricsRegistry(), 0.01)
    metered.call("", [], [], max_tokens=1)
    with pytest.raises(RuntimeError):
        metered.call("", [], [], max_tokens=1)
    assert adapter.calls == 1


def test_replay_labels():
    rows = [dict(blocked=True, expected=v, gap=False, truncated=False, ms=2) for v in [True, False, None]]
    result = summarize(rows)
    assert result["precision"] == 0.5 and result["recall"] == 1 and result["labeled"] == 2


def test_transient_retry_bounded(tmp_path):
    github = Mock()
    pr = {"number": 1, "head": {"sha": "abc"}}
    github.list_open_prs.return_value = [pr]
    github.get_pr.return_value = pr
    github.get_checks.return_value = []
    github.get_pr_diff.return_value = DIFF
    github.get_source.return_value = SOURCE
    cfg = AgentConfig(
        watched_repos=("org/api",), review_post_merge=False, post_reviews=True, post_status=True
    )
    metrics = MetricsRegistry()
    for _ in range(4):
        runtime.watch_once(cfg, tmp_path / "db", github, {}, metrics, None)
    assert metrics.snapshot()["iris_reviews_retry_total"] == 2
    assert github.post_review.call_count == 1
    assert github.set_commit_status.call_args.kwargs["state"] == "pending"
