"""The service (`iris --run`) reviews a pull request whose diff GitHub refuses to make."""

from __future__ import annotations

import json
import re
import subprocess
from contextlib import closing

import pytest

from agents.iris import runtime
from agents.iris.review_engines import LLMEngine
from agents.iris.watcher.batches import plan_batches
from core import db, repo_reader
from core.config import AgentConfig, BudgetConfig
from core.health import MetricsRegistry
from core.llm_adapters import FakeAdapter
from core.llm_types import ModelResponse
from core.memory import Memory
from core.review_config import LayerOverride, ReviewLayersConfig

REFUSED = "GitHub API HTTP 406: Sorry, the diff exceeded the maximum number of files (300)."
OK = ModelResponse(text='{"coverage":"complete","findings":[]}')


def git(root, *args):
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.org"]
    return subprocess.check_output(["git", "-C", str(root), *identity, *args], text=True).strip()


@pytest.fixture
def service(tmp_path, monkeypatch):
    """A repository on disk, a GitHub that refuses the diff, and one sweep of the watcher."""
    src = tmp_path / "src"
    (src / "app").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(src))
    (src / "readme.txt").write_text("base\n")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "base")
    base = git(src, "rev-parse", "HEAD")
    for number in range(320):
        (src / "app" / f"mod_{number}.txt").write_text(f"value {number}\n" * 4)
    (src / "app" / "table.txt").write_text("".join(f"row {number}\n" for number in range(3000)))
    git(src, "add", "-A")
    git(src, "commit", "-qm", "many files")
    large = git(src, "rev-parse", "HEAD")
    (src / "readme.txt").write_text("nothing to see\n")
    git(src, "commit", "-qam", "another commit")
    fetch = repo_reader.open_commit

    class Service:
        head, other = large, git(src, "rev-parse", "HEAD")
        refusal = RuntimeError(REFUSED)
        opened: list = []
        posted: list = []
        adapter = FakeAdapter([OK] * 40)
        read_head = None  # the commit that GitHub names when Iris reads the diff

        def pull(self, sha=None):
            return {
                "number": 7, "head": {"sha": sha or self.head}, "base": {"sha": base}, "changed_files": 999,
                "user": {"login": "author", "type": "User"},
            }

        def list_open_prs(self, repo):
            return [self.pull()]

        def get_pr(self, repo, number):
            sha, self.read_head = self.read_head, None
            return self.pull(sha)

        def get_checks(self, repo, sha):
            return []

        def get_pr_diff(self, repo, number):
            raise self.refusal

        def merge_base(self, repo, one, other):
            assert (one, repo) == (base, "org/api")
            return base

        def get_source(self, *_):
            raise AssertionError("no Python file in this pull request")

        def token(self):
            return "placeholder-value"

        def post_review(self, *args, **kwargs):
            self.posted.append(kwargs)

        def sweep(self, **config):
            settings = {"review_post_merge": False, "post_reviews": True, "diff_limit": 6000, "max_batches": 40, **config}
            cfg = AgentConfig(watched_repos=("org/api",), **settings)
            runtime.watch_once(cfg, tmp_path / "db", self, {"llm": LLMEngine(self.adapter)}, MetricsRegistry(), None)
            with closing(db.connect(tmp_path / "db")) as conn:
                row = conn.execute("SELECT payload FROM events WHERE kind = 'pr_reviewed'").fetchone()
            return row and json.loads(row[0])

    fake = Service()
    fake.opened, fake.posted = [], []

    def open_commit(cache, remote, sha, *, token=""):
        fake.opened.append((cache, remote, sha, token))
        return fetch(cache, f"file://{src}", sha)

    monkeypatch.setattr(runtime.repo_reader, "open_commit", open_commit)
    return fake


def test_every_line_reaches_the_model(service):
    review = service.sweep()
    assert (review["verdict"], review["coverage"]) == ("clean", "complete") and review["native_batches"] > 1
    sent = "\n".join(message["content"] for messages in service.adapter.recorded_messages for message in messages)
    for number in range(320):
        assert f"b/app/mod_{number}.txt" in sent
    assert set(re.findall(r"(?m)^\+row (\d+)$", sent)) == {str(number) for number in range(3000)}


def test_a_pull_request_above_the_limit_of_batches_is_never_clean(service):
    assert service.sweep(max_batches=2)["verdict"] == "inconclusive"


def test_the_app_token_is_only_for_github(service, tmp_path):
    service.sweep()
    assert {(remote, token) for _, remote, _, token in service.opened} == {
        ("https://github.com/org/api.git", "placeholder-value")
    }
    assert "placeholder-value" not in json.dumps(service.adapter.recorded_messages)
    # Without `clones_dir`, the cache is next to the database: the service can write there.
    assert {cache for cache, *_ in service.opened} == {tmp_path / "clones" / "_context" / "org" / "api.git"}


def test_a_commit_that_moves_while_iris_reads_is_not_reviewed(service):
    """The author can push another commit and then push the first one again."""
    service.read_head = service.other
    with pytest.raises(RuntimeError, match="Watcher failed for org/api"):
        service.sweep()
    assert service.posted == [] and service.adapter.recorded_messages == []


@pytest.mark.parametrize("error", ["GitHub API HTTP 500: error", "GitHub API HTTP 404: Not Found"])
def test_another_error_is_still_an_error(service, error):
    service.refusal = RuntimeError(error)
    with pytest.raises(RuntimeError, match="Watcher failed for org/api"):
        service.sweep()
    assert service.opened == [] and service.posted == []


def test_a_day_without_budget_posts_nothing(service, tmp_path):
    """Before, each open pull request got an `inconclusive` review that nobody could use."""
    with closing(db.connect(tmp_path / "db")) as conn:
        Memory(conn).record_usage(origin="watcher", provider="p", model="m", cost_usd=5.0)
    for _ in range(4):
        assert service.sweep() is None
    assert service.posted == [] and service.opened == [] and service.adapter.recorded_messages == []
    assert service.sweep(budget=BudgetConfig(day_usd=50.0))["verdict"] == "clean" and len(service.posted) == 1


@pytest.mark.parametrize(
    ("layers", "overrides", "waits", "reads_files"),
    [
        (("llm",), [LayerOverride(repo="org/api", layers=())], False, True),  # this repository uses no model
        ((), [LayerOverride(repo="org/api", layers=("llm",))], True, False),  # only this repository uses one
        (("llm",), [LayerOverride(paths=("app/*",), layers=())], False, True),
        (("llm",), [LayerOverride(paths=("app/mod_*",), layers=())], True, True),  # one file is outside
        ((), [LayerOverride(paths=("app/*",), layers=("llm",))], True, True),
        (("llm",), [LayerOverride(repo="org/web", paths=("app/*",), layers=())], True, False),
        # The first override wins, so nothing reads the files for the second one.
        ((), [LayerOverride(repo="org/api", layers=("llm",)), LayerOverride(paths=("app/*",), layers=())], True, False),
    ],
)
def test_a_day_without_budget_follows_the_layers_of_the_pull_request(
    service, tmp_path, layers, overrides, waits, reads_files
):
    with closing(db.connect(tmp_path / "db")) as conn:
        Memory(conn).record_usage(origin="watcher", provider="p", model="m", cost_usd=5.0)
    service.sweep(review_layers=ReviewLayersConfig(layers=layers, overrides=tuple(overrides)))
    assert len(service.posted) == (0 if waits else 1) and bool(service.opened) == reads_files
    assert service.adapter.recorded_messages == []


def test_a_large_hunk_is_cut_between_lines():
    header = "diff --git a/data.txt b/data.txt\n--- /dev/null\n+++ b/data.txt\n"
    rows = [f"+row {number}" for number in range(1, 2001)]
    small = "diff --git a/z.txt b/z.txt\n--- a/z.txt\n+++ b/z.txt\n@@ -1 +1 @@\n-a\n+b\n"
    diff = header + "@@ -0,0 +1,2000 @@\n" + "\n".join(rows) + "\n" + small
    parts = plan_batches(diff, 4000, 20)
    assert len(parts) > 1 and all(len(part) <= 4000 for part in parts)
    assert all(part.startswith(header) for part in parts[:-1]) and small in parts[-1]
    seen = []
    for part in parts:
        for start, count, body in re.findall(r"(?m)^@@ -0,0 \+(\d+),(\d+) @@\n((?:\+row .*\n)+)", part):
            lines = body.splitlines()
            assert len(lines) == int(count) and lines[0] == f"+row {start}"
            seen += lines
    assert seen == rows
    assert plan_batches(diff, 4000, len(parts) - 1) == []
