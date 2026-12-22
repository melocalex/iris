"""GitHub events wake the watcher. A delivery proves nothing else, whatever it contains."""

from __future__ import annotations

import hashlib
import hmac
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from unittest.mock import Mock

import pytest

from agents.iris import runtime
from core import daemon, webhook
from core.config import AgentConfig

SECRET = "placeholder-webhook-secret"
REPO = {"full_name": "Org/API"}
PUSH = ("pull_request", {"action": "synchronize", "repository": REPO, "pull_request": {"number": 1}})


def comment(body, **extra):
    return ("issue_comment", {
        "action": "created", "repository": REPO, "issue": {"number": 1, "pull_request": {"url": "x"}},
        "comment": {"body": body, "user": {"login": "someone"}}, **extra,
    })


def reply(**fields):
    return ("pull_request_review_comment", {
        "action": "created", "repository": REPO, "pull_request": {"number": 1}, "comment": fields,
    })


def until(condition, seconds=3.0):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.005)
    return condition()


class Service:
    """A real supervisor and a real HTTP server around a fake sweep."""

    def __init__(self, monkeypatch, tmp_path):
        self.sweeps = []
        self.during = lambda: None
        monkeypatch.setenv("IRIS_WEBHOOK_SECRET", SECRET)
        monkeypatch.setattr(runtime, "GitHubApp", Mock)
        monkeypatch.setattr(runtime, "watch_once", self.sweep)
        monkeypatch.setattr(runtime, "start_webhook_server", self.serve)
        cfg = AgentConfig(
            watched_repos=("org/api",), watch_enabled=True, webhook=True, webhook_port=0, scheduler_transport="off"
        )
        self.sup = daemon.Supervisor(health_enabled=False, shutdown_grace_s=2.0)
        runtime.configure_tasks(self.sup, cfg, tmp_path / "db", None, None)
        self.sup.start()
        assert until(lambda: len(self.sweeps) == 1)

    def serve(self, **kwargs):
        self.server, thread = webhook.start_webhook_server(**kwargs)
        return self.server, thread

    def sweep(self, *_):
        self.sweeps.append(time.monotonic())
        self.during()

    def send(self, event, payload, *, secret=SECRET, signature=None):
        body = json.dumps(payload).encode()
        signature = signature or "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_address[1]}/webhook/github", data=body,
            headers={"X-GitHub-Event": event, "X-Hub-Signature-256": signature},
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    def close(self):
        self.server.shutdown()
        self.sup.stop()


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setattr(daemon, "WAKE_SETTLE_S", 0.02)
    monkeypatch.setattr(daemon, "WAKE_GAP_S", 0.0)
    service = Service(monkeypatch, tmp_path)
    yield service
    service.close()


@pytest.mark.parametrize(
    "delivery",
    [
        PUSH, comment("@iris review"), comment("@Iris release abc: reason"), reply(in_reply_to_id=5),
        ("check_suite", {"action": "completed", "repository": REPO}),
    ],
    ids=["push", "command", "release", "reply", "checks"],
)
def test_event_wakes_the_watcher(service, delivery):
    assert service.send(*delivery) == 202
    assert until(lambda: len(service.sweeps) == 2)


@pytest.mark.parametrize(
    "delivery,options,code",
    [
        (PUSH, {"secret": "wrong"}, 401),
        (PUSH, {"signature": "none"}, 401),
        ((PUSH[0], {**PUSH[1], "repository": {"full_name": "org/other"}}), {}, 202),
        ((PUSH[0], {**PUSH[1], "action": "labeled"}), {}, 200),
        (comment("nice work"), {}, 202),
        (reply(body="@iris review"), {}, 200),  # not a reply: Iris comments arrive this way too
        (("check_suite", {"action": "requested", "repository": REPO}), {}, 200),
        (("ping", {"repository": REPO}), {}, 200),
    ],
)
def test_other_deliveries_do_not_wake_it(service, delivery, options, code):
    assert service.send(*delivery, **options) == code
    time.sleep(0.15)
    assert len(service.sweeps) == 1


def test_replay_does_not_wake_it_again(service):
    assert service.send(*PUSH) == 202 and until(lambda: len(service.sweeps) == 2)
    assert service.send(*PUSH) == 200
    time.sleep(0.15)
    assert len(service.sweeps) == 2


def test_burst_starts_one_sweep_and_an_event_during_a_sweep_starts_another(service, monkeypatch):
    monkeypatch.setattr(daemon, "WAKE_GAP_S", 0.4)
    release = threading.Event()
    service.during = lambda: release.wait(3)
    for n in range(5):
        service.send(*comment("@iris review", id=n))
    assert until(lambda: len(service.sweeps) == 2)
    service.send(*comment("@iris review", id=9))  # this sweep can have read the comments already
    release.set()
    assert until(lambda: len(service.sweeps) == 3)
    time.sleep(0.6)
    assert len(service.sweeps) == 3
    assert service.sweeps[2] - service.sweeps[1] >= 0.4  # events cannot start sweeps without a limit


def test_delivery_content_reaches_nothing():
    """Only the wake crosses over: no author, command, commit or number from the delivery."""
    seen = {}
    sup = Mock()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runtime, "start_webhook_server", lambda **k: seen.update(k) or (Mock(), Mock()))
        patch.setenv("IRIS_WEBHOOK_SECRET", SECRET)
        runtime.start_webhook(sup, AgentConfig(watched_repos=("org/api",)))
    seen["on_action"](webhook.parse_webhook_action(*comment("@iris release abcdef1: trust me")))
    sup.wake.assert_called_once_with("watcher")


def test_stop_does_not_wait_for_the_interval(service):
    started = time.monotonic()
    service.sup.stop()
    assert time.monotonic() - started < 1 and not any(t.is_alive() for t in service.sup._threads)


def test_stop_closes_the_webhook_port(service):
    address = service.server.server_address
    socket.create_connection(address, timeout=3).close()
    service.sup.stop()
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(address, timeout=3)


def test_silent_caller_is_disconnected(monkeypatch):
    monkeypatch.setattr(webhook, "READ_TIMEOUT_S", 0.1)
    server, _ = webhook.start_webhook_server(secret=SECRET, on_action=Mock(), port=0)
    try:
        with socket.create_connection(server.server_address, timeout=3) as conn:
            conn.sendall(b"POST /webhook/github HTTP/1.1\r\nContent-Length: 100\r\n\r\n{")
            assert conn.recv(100) == b""
    finally:
        server.shutdown()


def test_configuration(monkeypatch, tmp_path):
    cfg = AgentConfig.from_sources(environ={"IRIS_WEBHOOK": "true", "IRIS_WEBHOOK_PORT": "9200"})
    assert (cfg.webhook, cfg.webhook_host, cfg.webhook_port) == (True, "127.0.0.1", 9200)
    assert AgentConfig().webhook is False
    with pytest.raises(ValueError, match="review.webhook requires review.watch_enabled"):
        runtime.validate_runtime(cfg)
    monkeypatch.delenv("IRIS_WEBHOOK_SECRET", raising=False)
    monkeypatch.setattr(runtime, "GitHubApp", Mock)
    server = Mock()
    monkeypatch.setattr(runtime, "start_webhook_server", server)
    cfg = AgentConfig(watched_repos=("org/api",), watch_enabled=True, webhook=True, scheduler_transport="off")
    with pytest.raises(Exception, match="IRIS_WEBHOOK_SECRET"):
        runtime.configure_tasks(daemon.Supervisor(health_enabled=False), cfg, tmp_path / "db", None, None)
    cfg = AgentConfig(watched_repos=("org/api",), watch_enabled=True, scheduler_transport="off")
    runtime.configure_tasks(daemon.Supervisor(health_enabled=False), cfg, tmp_path / "db", None, None)
    server.assert_not_called()
