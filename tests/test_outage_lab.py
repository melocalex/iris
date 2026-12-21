"""Exercise Iris against loopback HTTP services, with isolated SQLite state and no credentials."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

from agents.iris import runtime
from core import db, github_app
from core.config import AgentConfig
from core.daemon import Supervisor
from core.llm_http import OpenAICompatibleAdapter
from core.memory import Memory


@pytest.fixture
def lab(tmp_path, monkeypatch):
    state = {
        "github_down": True,
        "model_down": True,
        "status_down": True,
        "models": [],
        "reviews": 0,
        "statuses": [],
    }
    pr = {"number": 7, "head": {"sha": "deadbeef"}, "changed_files": 1, "state": "open"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, value, status=200):
            body = value.encode() if isinstance(value, str) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if state["github_down"]:
                return self.send({}, 503)
            path = self.path.split("?")[0]
            if path.endswith("/pulls"):
                return self.send([pr])
            if path.endswith("/check-runs"):
                return self.send({"total_count": 0, "check_runs": []})
            if path.endswith("/pulls/7"):
                if "diff" in self.headers["Accept"]:
                    return self.send("diff --git a/readme.md b/readme.md\n@@ -0,0 +1 @@\n+hello\n")
                return self.send(pr)
            self.send({}, 404)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/chat/completions"):
                state["models"].append(data["model"])
                if state["model_down"]:
                    return self.send({}, 503)
                return self.send(
                    {
                        "choices": [{"message": {"content": '{"coverage":"complete","findings":[]}'}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 10},
                    }
                )
            if self.path.endswith("/reviews"):
                state["reviews"] += 1
                return self.send({"id": 1})
            if self.path.endswith("/statuses/deadbeef"):
                state["statuses"].append(data["state"])
                if data["state"] == "success" and state["status_down"]:
                    return self.send({}, 503)
                return self.send({"id": 2})
            self.send({}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(github_app, "GITHUB_API", url)
    monkeypatch.setattr(runtime, "GitHubApp", lambda: github_app.GitHubApp("1", "1", "unused"))
    monkeypatch.setattr(github_app.GitHubApp, "token", lambda self: "local-test")
    monkeypatch.setenv("IRIS_OPENAI_API_KEY", "local-test")
    path = tmp_path / "iris.db"

    def boot():
        cfg = AgentConfig.from_sources(
            environ={
                "IRIS_WATCH_ENABLED": "true",
                "IRIS_WATCHED_REPOS": "org/api",
                "IRIS_LLM_PROVIDER": "openai",
                "IRIS_POST_REVIEWS": "true",
                "IRIS_POST_STATUS": "true",
                "IRIS_REVIEW_POST_MERGE": "false",
                "IRIS_COST_ROUTING": "true",
            }
        )
        sup = Supervisor(health_enabled=False)
        adapter = OpenAICompatibleAdapter(provider="openai", model="lab", api_key="", base_url=url)
        runtime.configure_tasks(sup, cfg, path, adapter, None)
        return sup._tasks[0][2], sup.metrics

    try:
        yield state, boot, path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_github_model_outage_and_restart(lab):
    state, boot, path = lab
    tick, _ = boot()
    with pytest.raises(RuntimeError, match="Watcher failed"):
        tick()
    assert state["models"] == [] and not state["statuses"]
    state["github_down"] = False
    tick()
    assert state["statuses"] == ["pending"] and not state["reviews"]
    state["model_down"] = False
    with pytest.raises(RuntimeError, match="Watcher failed"):
        tick()
    assert state["reviews"] == 1
    state["status_down"] = False
    after_restart, metrics = boot()
    after_restart()
    after_restart()
    assert state["reviews"] == 1 and state["models"] == ["lab", "lab"]
    assert state["statuses"] == ["pending", "pending", "success", "success"]
    assert metrics.snapshot()["iris_status_recovered_total"] == 1
    with closing(db.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM events WHERE kind='pr_reviewed'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM llm_usage").fetchone()[0] == 1


def test_duplicate_receipt_releases_writer(tmp_path):
    path = tmp_path / "db"
    with closing(db.connect(path)) as conn, closing(db.connect(path)) as other:
        other.execute("PRAGMA busy_timeout=10")
        assert Memory(conn).event("review_ready", dedup_key="once")
        assert Memory(conn).event("review_ready", dedup_key="once") is None
        assert not conn.in_transaction
        Memory(other).record_usage(origin="watcher", provider="stub", model="offline")


def test_readiness_returns_after_failed_cycle():
    sup = Supervisor(health_enabled=False)
    outcomes = []

    def cycle():
        outcomes.append(sup.readiness()[0])
        if len(outcomes) == 1:
            raise RuntimeError("isolated failure")
        if len(outcomes) == 3:
            sup.stop_event.set()

    sup.add_periodic("probe", 0.01, cycle)
    sup.start()
    try:
        assert sup.stop_event.wait(3)
    finally:
        sup.stop()
    assert outcomes == [False, False, True]
    assert sup.metrics.snapshot()["iris_task_probe_error_total"] == 1
