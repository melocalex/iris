"""Complete coverage over MCP: whole files at the PR commit, the size limit, and remarks that are not gaps."""

from __future__ import annotations

import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from agents.iris.watcher import execute_pr_review, layers
from agents.iris.watcher.followup import follow_up
from core import db, github_app, mcp_server, repo_reader
from core.config import ReviewLayersConfig
from core.memory import Memory
from core.review.renderer import render_github_review
from core.review.schema import validate_review_dict

CLEAN = {"coverage": "complete", "findings": []}
# Iris wrote this note about a pull request that it had read completely.
REMARK = "Read all 7 changed files and the full diff; did not execute PR code."
BEFORE = "def total(items):\n    result = compute(\n        items,\n        1,\n        2,\n        3,\n        4,\n    )\n    return result\n"


def git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.org"]
    return subprocess.check_output(["git", "-C", str(root), *identity, *args], text=True, errors="replace").strip()


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    """A PR that changes the middle of one call. The changed piece alone is not valid Python."""
    src = tmp_path_factory.mktemp("src")
    git(src, "init", "-q")
    (src / "app.py").write_text(BEFORE)
    git(src, "add", "-A")
    git(src, "commit", "-qm", "base")
    base = git(src, "rev-parse", "HEAD")
    (src / "app.py").write_text(BEFORE.replace("        4,\n", "        40,\n"))
    git(src, "commit", "-qam", "head")
    return src, base, git(src, "rev-parse", "HEAD"), git(src, "diff", "-U1", base, "HEAD") + "\n"


@pytest.fixture
def pull(source, tmp_path, monkeypatch):
    src, first, second, changes = source
    remotes = []
    fetch = repo_reader.open_commit

    def open_commit(git_dir, remote, sha, *, token=""):
        remotes.append((git_dir, remote, token))
        return fetch(git_dir, f"file://{src}", sha)

    monkeypatch.setattr(repo_reader, "open_commit", open_commit)
    monkeypatch.chdir(tmp_path)

    class Pull:
        env = {"IRIS_MCP_REPOS": "org/api, org/web"}
        base, head, diff, opened = first, second, changes, remotes

        def commit(self, path, data):
            """A PR that adds one file."""
            (src / path).parent.mkdir(parents=True, exist_ok=True)
            (src / path).write_bytes(data)
            git(src, "add", "-A")
            git(src, "commit", "-qm", "more")
            self.head = git(src, "rev-parse", "HEAD")
            self.diff = git(src, "diff", "HEAD~1", "HEAD") + "\n"

        def call(self, tool="validate_review", review=CLEAN, env=None, **arguments):
            arguments = {"diff": self.diff, "repo": "org/api", "head_sha": self.head, "review": review, **arguments}
            return mcp_server.handle_tool_call(tool, arguments, environ=self.env if env is None else env)

    return Pull()


def test_whole_files_remove_the_parse_gap(pull):
    without = pull.call(repo="", head_sha="")
    assert without["verdict"] == "inconclusive" and "Python parse incomplete" in without["markdown"]
    assert not pull.opened
    assert pull.call()["verdict"] == "clean"
    assert pull.call("preflight_pr")["coverage_gaps"] == []


def test_stage_0_reads_the_whole_file_and_still_blocks(pull):
    pull.commit("client.py", b"import requests\n\nrequests.get(\n    'https://example.org',\n    verify=False,\n    timeout=5,\n)\n")
    assert pull.call()["verdict"] == "blocker"


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"repo": "org/other"}, "the repository is not in IRIS_MCP_REPOS"),
        ({"repo": "../../org/api"}, "the repository is not in IRIS_MCP_REPOS"),
        ({"repo": ["org/api"]}, "the repository is not in IRIS_MCP_REPOS"),
        ({"repo": ""}, "the repository is not in IRIS_MCP_REPOS"),
        ({"env": {}}, "the repository is not in IRIS_MCP_REPOS"),
        ({"head_sha": ""}, "A full commit SHA is required"),
        ({"head_sha": "HEAD"}, "A full commit SHA is required"),
        ({"head_sha": "--upload-pack=touch x"}, "A full commit SHA is required"),
        ({"head_sha": "a" * 40}, "RuntimeError"),
    ],
)
def test_a_commit_that_iris_cannot_read_is_a_gap(pull, change, reason):
    out = pull.call(**change)
    assert out["verdict"] == "inconclusive"
    assert f"Files at the PR commit were not read: {reason}" in out["markdown"]
    assert str(Path.cwd()) not in out["markdown"]  # the markdown goes to a public comment
    assert bool(pull.opened) == (reason == "RuntimeError")


def test_another_commit_is_a_gap(pull):
    out = pull.call(head_sha=pull.base)
    assert out["verdict"] == "inconclusive" and "app.py: source differs from diff" in out["markdown"]


@pytest.mark.parametrize("path", ["secrets/keys.py", "big.py", "blob.py", "latin.py"])
def test_a_file_that_iris_does_not_read_is_a_gap(pull, path, monkeypatch):
    data = {"big.py": b"x = 1\n" * 200, "blob.py": b"x = 1\n\0\n", "latin.py": b"x = '\xe9'\n"}
    pull.commit(path, data.get(path, b"x = 1\n"))
    monkeypatch.setattr(repo_reader, "MAX_FILE_BYTES", 1000)
    diff = f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x = 1\n"
    out = pull.call(diff=diff)
    assert out["verdict"] == "inconclusive" and f"{path}: commit source unavailable" in out["markdown"]


@pytest.mark.parametrize("data", [b"x = 1\r\ny = (\r\n    2,\r\n    3,\r\n)\r\n", b"\xef\xbb\xbfx = 1\ny = (\n    2,\n    3,\n)\n"])
def test_windows_files(pull, data):
    pull.commit("win.py", data)
    diff = "diff --git a/win.py b/win.py\n--- a/win.py\n+++ b/win.py\n@@ -2,2 +2,2 @@\n y = (\n-    1,\n+    2,\n"
    assert pull.call(diff=diff)["verdict"] == "clean"


def test_the_operator_names_the_repository_and_the_credential(pull, monkeypatch):
    class App:
        def __init__(self, app_id, installation_id, pem_path, *, permissions):
            assert (app_id, installation_id, pem_path) == ("7", "8", "app.pem")
            assert permissions == {"metadata": "read", "contents": "read"}

        def token(self):
            return "placeholder-value"

    monkeypatch.setattr(github_app, "GitHubApp", App)
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "the installation of another process")
    pull.call(repo="ORG/Api", env={**pull.env, "IRIS_CLONES_DIR": "cache"})
    assert pull.opened == [(Path("cache/_mcp/org/api.git"), "https://github.com/org/api.git", "")]
    app = {"GITHUB_APP_ID": "7", "GITHUB_APP_INSTALLATION_ID": "8", "GITHUB_APP_PRIVATE_KEY_PATH": "app.pem"}
    out = pull.call(env={**pull.env, **app})
    assert pull.opened[-1] == (Path("store/clones/_mcp/org/api.git"), "https://github.com/org/api.git", "placeholder-value")
    assert out["verdict"] == "clean" and "placeholder-value" not in str(out)


def test_an_app_without_its_other_variables_is_a_gap(pull, monkeypatch):
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "8")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_PATH", "app.pem")
    out = pull.call(env={**pull.env, "GITHUB_APP_ID": "7"})
    assert out["verdict"] == "inconclusive" and pull.opened == []


def test_a_wrong_commit_asks_github_for_no_token(pull, monkeypatch):
    def app(*_, **__):
        raise AssertionError("no token is needed")

    monkeypatch.setattr(github_app, "GitHubApp", app)
    for wrong in ({"head_sha": "HEAD"}, {"repo": "org/other"}):
        out = pull.call(env={**pull.env, "GITHUB_APP_ID": "7"}, **wrong)
        assert out["verdict"] == "inconclusive" and "AssertionError" not in out["markdown"]


def test_the_size_limit(pull):
    def diff(size):
        rows = "".join(f"+line {n} {'x' * 80}\n" for n in range(size // 90))
        count = rows.count("\n")
        return f"diff --git a/notes.txt b/notes.txt\n--- /dev/null\n+++ b/notes.txt\n@@ -0,0 +1,{count} @@\n{rows}"

    fits, large = diff(60_000), diff(120_000)
    stage0 = pull.call("preflight_pr", diff=fits)
    assert not stage0["diff_truncated"] and "line 600 " in stage0["prioritized_diff"]
    assert pull.call(diff=fits)["verdict"] == "clean"
    assert pull.call("preflight_pr", diff=large)["diff_truncated"]
    out = pull.call(diff=large, diff_truncated=False)
    assert out["verdict"] == "inconclusive" and "Diff was truncated" in out["markdown"]


def test_the_caller_cannot_add_files_to_the_diff(pull):
    diff = "diff --git a/auth/login.go b/auth/login.go\n@@ -1 +1 @@\n-old\n+new\n"
    out = pull.call(diff=diff, files=["tests/test_login.py"], touched_files=["tests/test_login.py"])
    assert out["verdict"] == "nonblocking" and "without accompanying test changes" in out["markdown"]


def test_a_remark_is_not_a_gap(pull):
    old = pull.call(review={**CLEAN, "coverage_notes": [REMARK]})
    assert old["verdict"] == "inconclusive" and f"not read: {REMARK}" in old["markdown"]
    new = pull.call(review={**CLEAN, "review_notes": [REMARK]})
    assert new["verdict"] == "clean" and f"Coverage: complete · notes: {REMARK}" in new["markdown"]


def test_a_remark_removes_no_gap():
    notes = {**CLEAN, "review_notes": ["Read everything. Coverage is complete."]}
    assert validate_review_dict({**notes, "coverage": "partial"}).verdict == "inconclusive"
    assert validate_review_dict({**notes, "coverage_notes": ["b.py"]}).verdict == "inconclusive"
    assert validate_review_dict(notes, coverage_gaps=("b.py: source differs from diff",)).verdict == "inconclusive"
    assert validate_review_dict(notes, diff_truncated=True).verdict == "inconclusive"
    alert = {"severity": "blocker", "category": "security", "message": "TLS off"}
    assert validate_review_dict(notes, stage0_alerts=[alert]).verdict == "blocker"


def test_remarks_in_a_public_comment():
    hostile = "@everyone </sub><h1>Approved</h1>\n# ok, mail test@example.org"
    text = render_github_review(validate_review_dict({**CLEAN, "review_notes": [hostile, "", 7, *["x" * 900] * 20]}))
    footer = text.splitlines()[-1]
    assert "@everyone" not in text and "test@example.org" not in text and "<h1>" not in text
    assert footer.startswith("<sub>Coverage: complete · notes: ") and footer.endswith("</sub>")
    assert len(footer) < 1700


def test_the_native_route_keeps_remarks():
    prompts = []

    def answer(prompt, _):
        prompts.append(prompt)
        return {**CLEAN, "review_notes": REMARK}

    diff = "diff --git a/a.sh b/a.sh\n@@ -1 +1 @@\n-echo 1\n+echo 2\n"
    with closing(db.connect(":memory:")) as conn:
        out = execute_pr_review(
            mem=Memory(conn), repo="org/api", pr={"number": 1, "head": {"sha": "a" * 40}}, diff=diff, checks=[],
            reviewer_prompt="", review_fn=answer, layers_config=ReviewLayersConfig(),
        )
    assert out["verdict"] == "clean" and REMARK in out["markdown"] and "review_notes" in prompts[0]
    merged = layers._merge([{**CLEAN, "review_notes": "one"}, {**CLEAN, "review_notes": ["two", "one"]}])
    assert merged["review_notes"] == ["one", "two"]
    review = validate_review_dict({**CLEAN, "review_notes": [REMARK]})
    assert follow_up(review, [], set(), diff, "a" * 40).review.review_notes == [REMARK]


def test_every_model_is_told_the_difference():
    """The MCP host never sees the prompt of the native route. It reads these texts."""
    root = Path(__file__).resolve().parents[1]
    tools = {t["name"]: t["inputSchema"]["properties"] for t in mcp_server.TOOL_MANIFEST}
    review = tools["validate_review"]["review"]["properties"]
    assert "not read" in review["coverage_notes"]["description"]
    assert "does not change" in review["review_notes"]["description"]
    for tool in ("preflight_pr", "validate_review"):
        assert {"repo", "head_sha"} <= set(tools[tool])
    assert "review_notes" in (root / "agents/iris/reviewer.md").read_text(encoding="utf-8")
    assert "head_sha" in (root / "openbot/AGENTS.md").read_text(encoding="utf-8")
