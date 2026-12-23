"""The watcher without `watched_repos`: installing the GitHub App on a repository is enough."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from agents.iris import runtime
from core import github_app
from core.config import AgentConfig
from core.health import MetricsRegistry

OLD = "2020-01-01T00:00:00Z"


def ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(name, count=1, pushed=OLD, **other):
    return {"full_name": name, "archived": False, "disabled": False, "open_issues_count": count, "pushed_at": pushed, **other}


@pytest.fixture
def swept(monkeypatch, tmp_path):
    """Run one sweep and return the repositories that it looked at."""
    seen = []
    monkeypatch.setattr(runtime, "run_watch_sweep", lambda **kwargs: seen.extend(kwargs["repos"]) or [])

    def sweep(rows, **config):
        github = Mock()
        github.list_installed_repos.return_value = rows
        runtime.watch_once(AgentConfig(**config), tmp_path / "db", github, {}, MetricsRegistry(), None)
        return seen, github

    return sweep


def test_an_installed_repository_is_watched(swept):
    seen, _ = swept([row("org/api"), row("org/web", private=True)])
    assert seen == ["org/api", "org/web"]


def test_a_list_still_wins(swept):
    seen, github = swept([row("org/api"), row("org/web")], watched_repos=("org/web",))
    assert seen == ["org/web"]
    github.list_installed_repos.assert_not_called()


def test_a_quiet_repository_costs_no_request(swept):
    """The count of GitHub has the open issues and the open pull requests. An App has a limited number of requests."""
    seen, _ = swept([row("org/quiet", 0), row("org/api"), row("org/old", archived=True), row("org/off", disabled=True)])
    assert seen == ["org/api"]


@pytest.mark.parametrize("hours,post_merge,expected", [(1, True, ["org/api"]), (1, False, []), (30, True, [])])
def test_a_recent_merge_is_watched_only_with_post_merge(swept, hours, post_merge, expected):
    assert swept([row("org/api", 0, ago(hours)), row("org/empty", 0, None)], review_post_merge=post_merge)[0] == expected


def test_a_repository_on_two_pages_is_swept_once(swept):
    assert swept([row("org/api"), row("org/web"), row("org/api")])[0] == ["org/api", "org/web"]


@pytest.mark.parametrize("name", ["org/..", "org/api/../../x", "https://example.com/x", ""])
def test_a_wrong_name_from_github_reaches_no_path(swept, name):
    with pytest.raises(ValueError, match="wrong repository name"):
        swept([row(name)])


def test_no_installed_repository_is_not_an_error(swept):
    assert swept([])[0] == []


def test_a_broken_list_is_a_failed_sweep(monkeypatch, tmp_path):
    github = Mock()
    github.list_installed_repos.side_effect = RuntimeError("GitHub API HTTP 503")
    metrics = MetricsRegistry()
    with pytest.raises(RuntimeError, match="503"):
        runtime.watch_once(AgentConfig(), tmp_path / "db", github, {}, metrics, None)
    assert "iris_watch_last_success_timestamp_seconds" not in str(metrics.snapshot())


def client(monkeypatch, pages):
    asked = []
    app = github_app.GitHubApp("1", "2", "app.pem")
    monkeypatch.setattr(app, "request", lambda method, path: asked.append((method, path)) or pages[len(asked) - 1])
    return app, asked


def test_all_pages_are_read(monkeypatch):
    first = {"total_count": 130, "repositories": [row(f"org/r{n}") for n in range(100)]}
    app, asked = client(monkeypatch, [first, {"total_count": 130, "repositories": [row(f"org/s{n}") for n in range(30)]}])
    assert len(app.list_installed_repos()) == 130
    assert asked[1] == ("GET", "/installation/repositories?per_page=100&page=2")


def test_a_list_that_is_cut_is_not_used(monkeypatch):
    app, _ = client(monkeypatch, [{"total_count": 9, "repositories": [row("org/api")]}, {"total_count": 9, "repositories": []}])
    with pytest.raises(RuntimeError, match="Incomplete"):
        app.list_installed_repos()


def test_the_configuration_needs_no_list():
    runtime.validate_runtime(AgentConfig(watch_enabled=True, scheduler_transport="off"))
    for wrong in ("api", "org/..", "https://github.com/org/api", "org/*"):
        with pytest.raises(ValueError, match="watched_repos"):
            runtime.validate_runtime(AgentConfig(watch_enabled=True, scheduler_transport="off", watched_repos=(wrong,)))


@pytest.mark.parametrize("watched,wakes", [((), 1), (("org/api",), 1), (("org/web",), 0)])
def test_a_delivery_wakes_the_watcher(monkeypatch, watched, wakes):
    seen, sup = {}, Mock()
    monkeypatch.setattr(runtime, "start_webhook_server", lambda **k: seen.update(k) or (Mock(), Mock()))
    monkeypatch.setenv("IRIS_WEBHOOK_SECRET", "s" * 32)
    runtime.start_webhook(sup, AgentConfig(watched_repos=watched))
    seen["on_action"]({"kind": "pr_opened", "repo": "org/api"})
    assert sup.wake.call_count == wakes
