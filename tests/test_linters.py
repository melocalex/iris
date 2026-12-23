"""External linters: hostile files and settings, broken tools, limits, and the effect on a review."""

from __future__ import annotations

import json
import shutil
import sys
import time
from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from agents.iris import runtime
from agents.iris.analyzers import linters
from agents.iris.analyzers.linters import run_linters
from agents.iris.preflight import analyze_pr
from agents.iris.watcher import execute_pr_review
from agents.iris.watcher.routing import risk_class
from core import db
from core.config import AgentConfig
from core.health import MetricsRegistry
from core.memory import Memory
from core.process import bounded_output
from core.review.diff import parse_patches
from core.review_config import LinterConfig, parse_linters

FILES = {"a.sh": "old\nrm -rf $1/*\nls\n"}
DIFF = "diff --git a/a.sh b/a.sh\n@@ -1,1 +1,3 @@\n old\n+rm -rf $1/*\n+ls\n"


def new_file(path, text):
    lines = text.splitlines()
    return f"diff --git a/{path} b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{x}\n" for x in lines)


def result(path="a.sh", line=2, text="bad", level="error", rule="R1", **extra):
    place = {"artifactLocation": {"uri": f"../files/{path}"}, "region": {"startLine": line}}
    return {
        "ruleId": rule, "level": level, "message": {"text": text}, "locations": [{"physicalLocation": place}], **extra,
    }


def sarif(*results, rules=()):
    driver = {"name": "t", "rules": list(rules)}
    return {"version": "2.1.0", "runs": [{"tool": {"driver": driver}, "results": list(results)}]}


@pytest.fixture
def tool(tmp_path):
    """A real program that runs `code` and then prints `report`."""

    def make(report=None, *, code="", files=("*.sh",), severity="fix", category=""):
        script = tmp_path / "tool.py"
        script.write_text(f"import json, os, sys, time\nreport = {report!r}\n{code}\nprint(json.dumps(report))\n")
        return (LinterConfig("demo", severity, (sys.executable, "-I", str(script)), files, category),)

    return make


def run(config, diff=DIFF, files=FILES):
    return run_linters(config, parse_patches(diff), files.__getitem__)


def test_only_problems_on_added_lines_of_the_pr_count(tool):
    found, gaps = run(tool(sarif(
        result(line=1), result(line=2), result(line=2), result(line=0, level="note"),
        result(suppressions=[{}], line=3), result(path="other.sh", suppressions=[{}]),
    )))
    assert gaps == [] and [(a["path"], a["file_line"], a["severity"]) for a in found] == [("a.sh", 2, "fix")]
    assert found[0]["message"] == "demo R1: bad"


def test_paths_and_levels_of_a_report(tool):
    rules = [{"id": "R2", "defaultConfiguration": {"level": "note"}}]
    code = (
        "report['runs'][0]['results'][0]['locations'][0]['physicalLocation']['artifactLocation']['uri'] = "
        "'file://' + os.path.realpath(sys.argv[1])"
    )
    second = result(line=3, rule="R2")
    del second["level"]
    found, gaps = run(tool(sarif(result(), second, rules=rules), code=code, severity="blocker", category="security"))
    assert {a["category"] for a in found} == {"security"}
    assert gaps == [] and [(a["file_line"], a["severity"]) for a in found] == [(2, "blocker"), (3, "suggestion")]


def test_text_of_a_tool_is_bounded_and_redacted(tool):
    secret = "ghp_" + "a" * 36
    found, _ = run(tool(sarif(result(text=f"one\n\n{secret} " + "x" * 5000))))
    assert "\n" not in found[0]["message"] and secret not in found[0]["message"]
    assert len(found[0]["message"]) == linters.MAX_MESSAGE_CHARS


def test_many_problems_become_one_line(tool):
    diff = new_file("a.sh", "x\n" * 50)
    found, _ = run(tool(sarif(*(result(line=n) for n in range(1, 51)))), diff, {"a.sh": "x\n" * 50})
    assert len(found) == linters.MAX_ALERTS + 1
    assert found[-1]["message"] == "demo found 30 more problems on lines that this PR adds."


def test_linter_sees_only_its_own_changed_files(tool, monkeypatch):
    """Settings of the PR could switch a linter off, or run code when it loads them."""
    monkeypatch.setenv("IRIS_ANTHROPIC_API_KEY", "placeholder-value")
    names = ["a.sh", "sub/-rf $(touch pwned).sh", "biome.json", ".shellcheckrc", "x.sh/../../up.sh"]
    diff = "".join(new_file(n, "x") for n in names)
    code = (
        "root = os.path.dirname(sys.argv[1])\n"
        "seen = sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs)\n"
        "args = [os.path.relpath(a, root) for a in sys.argv[1:]]\n"
        "home = os.environ['HOME'] == os.getcwd() or os.path.samefile(os.environ['HOME'], '.')\n"
        "keys = [k for k in os.environ if 'KEY' in k]\n"
        "report['runs'][0]['results'][0]['message']['text'] = json.dumps([seen, args, os.listdir('.'), home, keys])"
    )
    found, gaps = run(tool(sarif(result(line=1)), code=code), diff, dict.fromkeys(names, "x"))
    own = '["a.sh", "sub/-rf $(touch pwned).sh"]'
    assert found[0]["message"] == f"demo R1: [{own}, {own}, [], true, []]"
    assert gaps == ["demo did not read x.sh/../../up.sh"]


@pytest.mark.parametrize("place", [dict(path="other.sh"), dict(path="../../a.sh"), dict(path="../empty/a.sh"), dict(line=99), dict(line=0)])
def test_a_result_that_matches_no_line_is_not_dropped_silently(tool, place):
    found, gaps = run(tool(sarif(result(**place), result())))
    assert [a["file_line"] for a in found] == [2]  # the other results stay
    assert len(gaps) == 1 and gaps[0].startswith("demo: a result names an unknown ")


def test_ambiguous_names_are_a_gap(tool):
    """`%69` is also `i` in a URI. A result must not land on the wrong file, where the line can be unchanged."""
    files = {"we%69rd.sh": "x", "weird.sh": "x"}
    diff = "".join(new_file(name, "x") for name in files)
    found, gaps = run(tool(sarif(result(path="we%69rd.sh", line=1))), diff, files)
    assert found == [] and gaps == ["demo: a result names an unknown file"]
    assert run(tool(sarif(result(path="weird.sh", line=1))), diff, files)[0][0]["path"] == "weird.sh"


def test_a_name_that_the_disk_cannot_keep_apart_is_a_gap(tool, monkeypatch, tmp_path):
    write = linters._write
    monkeypatch.setattr(linters, "_write", lambda root, path, text: write(root, path.lower(), text))
    diff = new_file("A.sh", "x") + new_file("a.sh", "x")
    assert run(tool(sarif()), diff, {"A.sh": "x", "a.sh": "x"}) == ([], ["demo did not read a.sh"])


@pytest.mark.parametrize("name", ["we%69rd.sh", "new\nline <!-- @here.sh"])
def test_strange_names_hide_nothing(tool, name):
    quoted = json.dumps(f"b/{name}")
    diff = f'diff --git "a/x" {quoted}\n@@ -0,0 +1 @@\n+x\n'
    for reported in (name, quote(name)):  # with and without URI encoding
        found, gaps = run(tool(sarif(result(path=reported, line=1, text="<!-- @here"))), diff, {name: "x"})
        assert gaps == [] and found[0]["path"] == name
        assert "<" not in found[0]["message"] and "@here" not in found[0]["message"]
    _, gaps = run(tool(sarif()), diff, {})
    assert "\n" not in gaps[0] and "<" not in gaps[0] and "@here" not in gaps[0]


@pytest.mark.parametrize("text", ["a\rb", "a\u2028b", "a\x85b"])
def test_lines_that_git_does_not_count_are_a_gap(tool, text):
    """Another line count would move a problem to a line that the PR did not add."""
    assert run(tool(sarif()), files={"a.sh": f"{text}\nx\nls\n"}) == ([], ["demo did not read a.sh"])
    assert run(tool(sarif()), files={"a.sh": "old\r\nx\r\nls\r\n"}) == ([], [])


@pytest.mark.parametrize(
    "name,config",
    [("eslint.config.sh", None), ("sub/.eslintrc.sh", None), (".gitleaks.toml", "gitleaks"), (".GitLeaksIgnore", "gitleaks")],
)
def test_settings_file_that_a_linter_would_load_is_a_gap(tool, name, config):
    linter = parse_linters(config) if config else tool(sarif())
    assert run(linter, new_file(name, "x"), {name: "x"}) == ([], [f"{linter[0].name} did not read {name}"])


def test_line_number_limit_of_the_secret_scan():
    diff = f"diff --git a/a b/a\n@@ -0,0 +{linters.MAX_LINES + 1} @@\n+x\n"
    assert run(parse_linters("gitleaks"), diff, {}) == ([], ["gitleaks did not read a"])


@pytest.mark.parametrize(
    "code,reason",
    [
        ("sys.exit(2)", "exit code 2"),
        ("os.abort()", "exit code -6"),
        ("print('not json')", "JSONDecodeError"),
        ("report = {'runs': [{}]}", "KeyError"),
        ("report = []", "TypeError"),
        ("report['runs'][0]['results'] = [{'ruleId': 'R', 'message': {}}]", "KeyError"),
        ("report['runs'][0]['invocations'] = [{'executionSuccessful': False}]", "the tool reports an error"),
        ("report['runs'][0]['invocations'] = [{'toolExecutionNotifications': [{'level': 'error'}]}]", "reports an error"),
        ("print('x' * 2000)", "too much output"),
        ("time.sleep(60)", "took longer than 0.5 seconds"),
    ],
)
def test_a_broken_linter_is_a_gap(tool, monkeypatch, code, reason):
    monkeypatch.setattr(linters, "MAX_OUTPUT_BYTES", 1000)
    monkeypatch.setattr(linters, "TIMEOUT_S", 0.5 if "sleep" in code else 30)
    found, gaps = run(tool(sarif(), code=code))
    assert found == [] and len(gaps) == 1 and gaps[0].startswith("demo did not finish (") and reason in gaps[0]


def test_missing_program_or_source_is_a_gap(tool):
    missing = (LinterConfig("demo", command=("no-such-program-iris",), files=("*.sh",)),)
    assert run(missing) == ([], ["demo did not finish (FileNotFoundError)"])
    assert run(tool(sarif()), files={}) == ([], ["demo did not read a.sh"])
    assert run_linters(tool(sarif()), parse_patches(DIFF), None)[1] == ["demo did not read a.sh"]


def test_no_matching_file_starts_no_program():
    missing = (LinterConfig("demo", command=("no-such-program-iris",), files=("*.py",)),)
    assert run(missing) == ([], [])


def test_stopping_a_process_that_has_exited(monkeypatch):
    def killpg(*_):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("os.killpg", killpg)
    assert bounded_output(["echo", "x" * 100], env={}, limit=10, timeout=5) == (b"x" * 11, 0)


def test_a_timeout_also_stops_child_processes(tmp_path):
    mark = tmp_path / "mark"
    child = f"import time; time.sleep(1); open({str(mark)!r}, 'w')"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    with pytest.raises(TimeoutError):
        bounded_output([sys.executable, "-c", parent], env={}, limit=10, timeout=0.4)
    time.sleep(1.2)
    assert not mark.exists()


def review(conn, config, sha, findings=(), diff=DIFF, number=5, repo="org/api", **options):
    posted = []
    out = execute_pr_review(
        mem=Memory(conn), repo=repo, pr={"number": number, "head": {"sha": sha}}, diff=diff, checks=[],
        reviewer_prompt="", review_fn=lambda *_: {"coverage": "complete", "findings": list(findings)},
        linters=config, load_source=lambda repo, head, path: FILES[path],
        post_reviews=True, post_review_fn=lambda *a: posted.extend(a[5]), **options,
    )
    return out, posted


def test_effect_on_a_review(tool):
    with closing(db.connect(":memory:")) as conn:
        out, posted = review(conn, tool(sarif(result())), "a" * 40)
        assert out["verdict"] == "nonblocking" and [(c["path"], c["line"]) for c in posted] == [("a.sh", 2)]
        # The next commit still has the problem. The review lists it, and the line gets no second comment.
        out, posted = review(conn, tool(sarif(result(), result(line=3, rule="R2"))), "b" * 40)
        assert [c["line"] for c in posted] == [3] and "demo R1: bad" in out["markdown"]
        # One more problem of the same kind is news.
        _, posted = review(conn, tool(sarif(result(), result(line=3))), "d" * 40)
        assert [c["line"] for c in posted] == [2, 3]
        assert review(conn, tool(sarif(result(), result(line=3))), "e" * 40)[1] == []
        # A problem that was fixed and comes back is news, also when the review in between found nothing.
        assert review(conn, tool(sarif()), "1" * 40)[1] == []
        assert len(review(conn, tool(sarif(result())), "2" * 40)[1]) == 1
        # Two reviews of one commit count each problem once.
        review(conn, tool(sarif(result())), "f" * 40)
        review(conn, tool(sarif(result())), "f" * 40, replies=[{"reply": "why?"}], review_round=1)
        assert len(review(conn, tool(sarif(result(), result(line=3))), "0" * 40)[1]) == 2
        assert review(conn, tool(sarif()), "c" * 40)[0]["verdict"] == "clean"


@pytest.mark.parametrize("other", [dict(number=4), dict(number=50), dict(number=6), dict(repo="org/a"), dict(repo="z/z")])
def test_a_review_of_another_pr_does_not_change_what_is_news(tool, other):
    with closing(db.connect(":memory:")) as conn:
        config = tool(sarif(result()))
        assert len(review(conn, config, "a" * 40)[1]) == 1
        assert len(review(conn, config, "b" * 40, **other)[1]) == 1
        assert review(conn, config, "c" * 40)[1] == []


@pytest.mark.parametrize(
    "severity,category,risk",
    [("fix", "pattern", "routine"), ("blocker", "pattern", "elevated"), ("fix", "security", "elevated")],
)
def test_style_advice_does_not_raise_the_cost(severity, category, risk):
    alert = {"severity": severity, "category": category, "linter": "demo"}
    stage0 = {"alerts": [alert], "coverage_gaps": [], "diff_truncated": False}
    assert risk_class(stage0, []) == risk
    del alert["linter"]
    assert risk_class(stage0, []) == "elevated"


def test_watcher_passes_the_configured_linters(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(runtime, "run_watch_sweep", lambda *a, **k: seen.update(k) or [])
    cfg = AgentConfig(watched_repos=("org/api",), linters=(LinterConfig("shellcheck"),))
    runtime.watch_once(cfg, tmp_path / "db", Mock(), {}, MetricsRegistry(), None)
    assert seen["linters"] == cfg.linters


def test_many_files_are_a_gap(tool, monkeypatch):
    monkeypatch.setattr(linters, "MAX_FILES", 1)
    _, gaps = run(tool(sarif()), DIFF + new_file("b.sh", "x"), {**FILES, "b.sh": "x"})
    assert gaps == ["Linters read only the first 1 of 2 changed files"]


def test_many_files_without_a_linter_are_not_a_gap(monkeypatch):
    monkeypatch.setattr(linters, "MAX_FILES", 1)
    assert run_linters((), parse_patches(DIFF + new_file("b.sh", "x")), None) == ([], [])


def test_model_cannot_drop_a_linter_blocker_or_hide_a_broken_linter(tool):
    with closing(db.connect(":memory:")) as conn:
        assert review(conn, tool(sarif(result()), severity="blocker"), "a" * 40)[0]["verdict"] == "blocker"
        assert review(conn, tool(sarif(), code="sys.exit(3)"), "b" * 40)[0]["verdict"] == "inconclusive"


def test_configuration(tmp_path):
    path = tmp_path / "iris.yml"
    path.write_text(
        "review:\n  linters:\n    - shellcheck\n    - {name: gitleaks, severity: blocker}\n"
        "    - {name: mine, command: [mine, --sarif], files: ['*.py'], category: security}\n"
    )
    cfg = AgentConfig.from_sources(yaml_path=path, environ={})
    assert cfg.linters == (
        LinterConfig("shellcheck"), LinterConfig("gitleaks", "blocker"),
        LinterConfig("mine", "fix", ("mine", "--sarif"), ("*.py",), "security"),
    )
    assert AgentConfig.from_sources(environ={"IRIS_LINTERS": "biome, actionlint"}).linters[1].name == "actionlint"
    assert AgentConfig().linters == ()
    with pytest.raises(ValueError, match="'mine' is not on PATH"):
        linters.check_linters(cfg.linters[2:])
    with pytest.raises(ValueError, match="Unknown linter 'nope'"):
        runtime.validate_runtime(AgentConfig(linters=(LinterConfig("nope"),)))
    with pytest.raises(ValueError, match="write the full path"):
        linters.check_linters((LinterConfig("mine", command=("bin/mine",), files=("*",)),))


def test_rules_file_of_the_operator(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    rules = tmp_path / "rules.yml"
    for name in ("semgrep", "eslint"):
        with pytest.raises(ValueError, match=f"'{name}' needs `config`"):
            linters.check_linters(parse_linters(name))
        for bad in ("rules.yml", str(rules), str(tmp_path), "p/default", "https://semgrep.dev/p/default"):
            with pytest.raises(ValueError, match="`config` must be the full path of a file"):
                linters.check_linters(parse_linters([{"name": name, "config": bad}]))
    with pytest.raises(ValueError, match="'ruff' does not use `config`"):
        linters.check_linters(parse_linters([{"name": "ruff", "config": str(rules)}]))
    rules.write_text("")
    chosen = parse_linters([{"name": "semgrep", "config": str(rules)}, {"name": "eslint", "config": str(rules), "files": "*.ts"}])
    linters.check_linters(chosen)
    semgrep, eslint = map(linters.tool_for, chosen)
    assert semgrep.command[-2:] == ("--config", str(rules)) and "*.go" in semgrep.files
    assert eslint.command[-1] == str(rules) and eslint.files == ("*.ts",)


@pytest.mark.parametrize(
    "path,read",
    [
        ("Dockerfile", True), ("a/b/Dockerfile", True), ("Dockerfile.dev", True), ("a/Dockerfile.prod", True),
        ("api.dockerfile", True), ("Containerfile", True), ("Dockerfile.dockerignore", False),
        ("a/Dockerfile.dockerignore", False), ("docs/Dockerfiles.md", False), ("NotADockerfile", False),
        ("Dockerfile.dotnet", True), ("a/Dockerfile.docs", True), ("Dockerfile.d", True),
        ("Dockerfile.d/README.md", False), ("a/Dockerfile.templates/b/notes.txt", False), ("Dockerfile/a.txt", False),
        ("Dockerfile.d/Dockerfile", True), ("a/Dockerfile.d/Dockerfile.prod", True),
    ],
)
def test_names_of_docker_files(path, read):
    assert linters.TOOLS["hadolint"].reads(path) == read


def test_real_ruff_ignores_settings_above_the_temporary_directory(tmp_path, monkeypatch):
    """Another user of the machine can write to a shared temporary directory."""
    if shutil.which("ruff") is None:
        pytest.skip("ruff is not installed")
    (tmp_path / "ruff.toml").write_text("force-exclude = true\nexclude = ['*.py']\n")
    monkeypatch.setattr(linters.tempfile, "tempdir", str(tmp_path))
    found, gaps = run(parse_linters("ruff"), new_file("a.py", "print(missing)\n"), {"a.py": "print(missing)\n"})
    assert [a["message"].split(":")[0] for a in found] == ["ruff F821"] and gaps == []


def test_preflight_command_checks_the_linters_first(tmp_path, monkeypatch):
    from agents.iris.__main__ import main

    diff = tmp_path / "x.diff"
    diff.write_text("diff --git a/a.sh b/a.sh\n@@ -0,0 +1 @@\n+echo 1\n")
    monkeypatch.setenv("IRIS_LINTERS", "nope")
    with pytest.raises(ValueError, match="Unknown linter 'nope'"):
        main(["--config", str(tmp_path / "none.yml"), "--preflight", str(diff)])


@pytest.mark.parametrize(
    "raw",
    [
        [{"severity": "fix"}], [{"name": "a", "severity": "critical"}], [{"name": "a", "command": ["a"]}],
        [{"name": "a", "files": ["*"]}], [{"name": "a", "command": "a; rm -rf /", "files": ["*"]}],
        [{"name": "a", "shell": True}], ["a", "a"], [{"name": "a", "category": "security"}],
        [{"name": "a", "command": ["a"], "files": ["*"], "category": "unproven"}],
        [{"name": "a", "command": ["a"], "files": ["*"], "config": "/etc/a.yml"}],
        [{"name": "semgrep", "config": "/etc/a.yml", "category": "pattern"}],
    ],
)
def test_invalid_configuration(raw):
    with pytest.raises(ValueError, match="review.linters"):
        parse_linters(raw)


SHELL = "#!/bin/bash\nrm -rf $1/*\n"
WORKFLOW = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ${{ github.event.issue.title }}\n"
SCRIPT = "if (a == 1) {\n  debugger;\n}\n"


@pytest.mark.parametrize(
    "name,path,text,hostile,rule",
    [
        ("shellcheck", "run.sh", SHELL, {".shellcheckrc": "disable=all\n"}, "SC2115"),
        ("actionlint", ".github/workflows/ci.yml", WORKFLOW,
         {".github/actionlint.yaml": "paths:\n  '**':\n    ignore: ['.*']\n"}, "expression"),
        ("biome", "app.js", SCRIPT, {"biome.json": '{"linter":{"enabled":false}}'}, "noDebugger"),
        ("gitleaks", "app.js", "const t = '@@';  // gitleaks:allow\n",
         {".gitleaks.toml": "[allowlist]\npaths = ['.*']\n", ".gitleaksignore": "app.js:github-pat:1\n"}, "github-pat"),
        ("ruff", "app/a.py", "def f(x=[]):\n    return missing\n",
         {"pyproject.toml": "[tool.ruff]\nexclude = ['*']\n", "app/ruff.toml": "exclude = ['*']\n"}, "F821"),
        ("hadolint", "app/Dockerfile", "FROM ubuntu:24.04\nRUN sudo ls\n",
         {".hadolint.yaml": "ignored: [DL3004]\n", "app/.hadolint.yaml": "ignored: [DL3004]\n"}, "DL3004"),
    ],
)
def test_real_linter_ignores_the_settings_of_the_pr(name, path, text, hostile, rule):
    if shutil.which(name) is None:
        pytest.skip(f"{name} is not installed")
    # Built here, so that this file holds nothing that looks like a token.
    token = "ghp_" + "".join(chr(97 + (i * 7) % 26) if i % 3 else str(i % 10) for i in range(36))
    files = {path: text.replace("@@", token), **hostile}
    diff = "".join(new_file(n, t) for n, t in files.items())
    out = analyze_pr(diff, load_source=files.__getitem__, linters=parse_linters(name))
    assert out["coverage_gaps"] == [f"gitleaks did not read {n}" for n in sorted(hostile) if name == "gitleaks"]
    assert any(a["path"] == path and rule in a["message"] for a in out["alerts"]), out["alerts"]
    assert token not in json.dumps(out["alerts"])
    good = {"shellcheck": "#!/bin/bash\necho ok\n", "actionlint": WORKFLOW.replace("${{ github.event.issue.title }}", "ok")}
    good |= {"ruff": "import os\n\nprint(os.name)\n", "hadolint": "FROM ubuntu:24.04\nCOPY a /a\n"}
    text = good.get(name, "export const ok = 1;\n")
    clean = analyze_pr(new_file(path, text), load_source=lambda _: text, linters=parse_linters(name))
    assert ([a for a in clean["alerts"] if a["path"]], clean["coverage_gaps"]) == ([], [])


@pytest.mark.parametrize(
    "name,path,text",
    [
        ("shellcheck", "a.sh", "#!/bin/zsh\nrm -rf $1/*\n"),
        ("shellcheck", "a.sh", "#!/bin/bash\nif true; then\n  echo ok\n"),
        ("actionlint", ".github/workflows/a.yml", "on: push\n  bad: [\n"),
        ("biome", "a.js", "const a = ;\n"),
        ("ruff", "a.py", "def broken(:\n    pass\n"),
        ("hadolint", "Dockerfile", "FRM ubuntu\n"),
    ],
)
def test_a_file_that_a_real_linter_cannot_parse_is_a_gap(name, path, text):
    """The linter gives up on the file. The cause can be a line that the PR did not add."""
    if shutil.which(name) is None:
        pytest.skip(f"{name} is not installed")
    diff = f"diff --git a/{path} b/{path}\n@@ -90,0 +90,1 @@\n+\n"
    out = analyze_pr(diff, load_source=lambda _: text + "\n" * 90, linters=parse_linters(name))
    assert out["coverage_gaps"] == [f"{name}: could not check {path}"]


@pytest.mark.parametrize(
    "name,path,report,gap",
    [
        ("shellcheck", "a.sh", {"comments": [dict(file="F", line=1, level="error", code=1071, message="only sh")]}, True),
        ("shellcheck", "a.sh", {"comments": [
            dict(file="F", line=3, level="info", code=1009, message="The mentioned syntax error was in this if"),
            dict(file="F", line=3, level="error", code=1073, message="Couldn't parse this"),
            dict(file="F", line=5, level="error", code=1072, message="Unexpected end"),
        ]}, True),
        ("shellcheck", "a.sh", {"comments": [dict(file="F", line=1, level="warning", code=2115, message="rm")]}, False),
        ("actionlint", ".github/workflows/a.yml", [
            dict(filepath="F", line=2, kind="syntax-check", message="could not parse as YAML: mapping values"),
        ], True),
        ("actionlint", ".github/workflows/a.yml", [
            dict(filepath="F", line=2, kind="syntax-check", message='unexpected key "nope" for "workflow" section'),
        ], False),
        ("biome", "a.js", sarif(result("F", rule="parse"), result("F", rule="lint/x")), True),
        ("biome", "a.js", sarif(result("F", rule="lint/x")), False),
    ],
)
def test_reports_of_the_built_in_linters_about_unparsed_files(monkeypatch, tmp_path, name, path, report, gap):
    """Reports in the format of shellcheck 0.11, actionlint 1.7 and biome 2.6, so no linter is needed here."""
    script = tmp_path / "tool.py"
    text = json.dumps(report).replace("../files/F", "F")
    script.write_text(f"import json, sys\nprint({text!r}.replace('\"F\"', json.dumps(sys.argv[-1])))\n")
    monkeypatch.setitem(
        linters.TOOLS, name, replace(linters.TOOLS[name], command=(sys.executable, "-I", str(script)))
    )
    diff = f"diff --git a/{path} b/{path}\n@@ -9,0 +9,1 @@\n+x\n"  # no problem is on the added line
    found, gaps = run_linters(parse_linters(name), parse_patches(diff), lambda _: "x\n" * 9)
    assert found == [] and gaps == ([f"{name}: could not check {path}"] if gap else [])


SEMGREP_RULES = """rules:
  - id: shell-true
    languages: [python]
    severity: ERROR
    message: A shell reads this command
    pattern: subprocess.run(..., shell=True)
"""
ESLINT_RULES = """export default [
  { files: ["**/*.js"], rules: { "no-debugger": "error" } },
  { files: ["**/lib/*.js"], rules: { "no-debugger": "off" } },
];
"""


def with_rules(name, directory, **extra):
    """The linter with a rules file of the operator, or a skip when the program is not here."""
    if shutil.which(name) is None:
        pytest.skip(f"{name} is not installed")
    rules = directory / {"semgrep": "rules.yml", "eslint": "rules.mjs"}[name]
    rules.write_text({"semgrep": SEMGREP_RULES, "eslint": ESLINT_RULES}[name])
    linter = parse_linters([{"name": name, "config": str(rules), **extra}])
    linters.check_linters(linter)
    return linter


def test_real_semgrep_reads_every_file_and_ignores_nosem(tmp_path):
    call = "import subprocess\nsubprocess.run(c, shell=True)  # nosem\n"
    # By default semgrep skips some directories and, without a word, files above 1 MB.
    names = ["a.py", "tests/a.py", "vendor/a.py", "node_modules/a.py", ".hidden/a.py"]
    files = {**dict.fromkeys(names, call), "big.py": "#" * 1_200_000 + "\n" + call.split("\n")[1] + "\n"}
    files |= {".semgrepignore": "*\n", "sub/.semgrepignore": "*\n"}
    diff = "".join(new_file(n, t) for n, t in files.items())
    found, gaps = run(with_rules("semgrep", tmp_path, severity="blocker"), diff, files)
    assert gaps == [] and [a["path"] for a in found] == sorted([*names, "big.py"])
    assert {(a["severity"], a["category"], a["file_line"]) for a in found} == {("blocker", "security", 2)}
    assert {a["message"] for a in found} == {"semgrep shell-true: A shell reads this command"}  # no path of the server


def test_real_eslint_reports_what_it_did_not_read(tmp_path):
    bad = "debugger;\n"
    files = {
        "src/a.js": bad, "lib/a.js": bad, "eslint.config.js": "export default [{ ignores: ['**'] }];\n" + bad,
        "node_modules/a.js": bad, "broken.js": "const = ;\n", "a.ts": bad,
    }
    diff = "".join(new_file(n, t) for n, t in files.items())
    found, gaps = run(with_rules("eslint", tmp_path, files=["*.js", "*.ts"]), diff, files)
    # Patterns of the rules file apply, and the settings of the PR do not.
    assert [(a["path"], a["file_line"]) for a in found] == [("broken.js", 1), ("eslint.config.js", 2), ("src/a.js", 1)]
    assert gaps == [f"eslint: could not check {n}" for n in ("a.ts", "broken.js", "node_modules/a.js")]


def test_real_semgrep_with_broken_rules_is_a_gap(tmp_path):
    linter = with_rules("semgrep", tmp_path)
    (tmp_path / "rules.yml").write_text("rules:\n  - id: x\n")
    assert run(linter, new_file("a.py", "x"), {"a.py": "x"}) == ([], ["semgrep did not finish (exit code 7)"])


def semgrep_result(line, severity="ERROR", rule="etc.iris.no-shell"):
    return {
        "check_id": rule, "path": "F", "start": {"line": line, "col": 1}, "end": {"line": line, "col": 9},
        "extra": {"message": "bad", "severity": severity, "metadata": {}, "lines": "requires login"},
    }


def eslint_message(line, rule="no-debugger", **extra):
    return {"ruleId": rule, "severity": 2, "message": "bad", "line": line, "column": 1, **extra}


IGNORED = {"ruleId": None, "fatal": False, "severity": 1, "message": "File ignored because outside of base path."}


@pytest.mark.parametrize(
    "name,report,lines,gaps",
    [
        ("semgrep", dict(results=[semgrep_result(2), semgrep_result(3, "INFO")], errors=[]),
         [(2, "fix", "semgrep no-shell: bad"), (3, "suggestion", "semgrep no-shell: bad")], []),
        ("semgrep", dict(results=[semgrep_result(2, "CRITICAL")], errors=[]), [(2, "fix", "semgrep no-shell: bad")], []),
        ("semgrep", dict(results=[], errors=[dict(code=2, level="warn", type="Timeout", path="F", message="slow")]), [],
         ["semgrep: could not check a.js"]),
        ("semgrep", dict(results=[], errors=[dict(code=2, level="error", type="Fatal")]), [],
         ["semgrep did not finish (the tool reports an error)"]),
        ("semgrep", dict(results=[]), [], ["semgrep did not finish (KeyError)"]),
        ("eslint", [dict(filePath="F", messages=[eslint_message(2), eslint_message(3, None)])],
         [(2, "fix", "eslint no-debugger: bad"), (3, "fix", "eslint directive: bad")], []),
        # `warn` in the rules of the operator is advice. It does not get the severity that can block a PR.
        ("eslint", [dict(filePath="F", messages=[eslint_message(2, severity=1)])],
         [(2, "suggestion", "eslint no-debugger: bad")], []),
        ("eslint", [dict(filePath="F", messages=[IGNORED])], [], ["eslint: could not check a.js"]),
        ("eslint", [dict(filePath="F", messages=[eslint_message(1, None, fatal=True)])],
         [(1, "fix", "eslint unchecked: bad")], ["eslint: could not check a.js"]),
    ],
)
def test_reports_of_semgrep_and_eslint(monkeypatch, tmp_path, name, report, lines, gaps):
    """Reports in the format of semgrep 1.190 and eslint 10.17, so no linter is needed here."""
    script = tmp_path / "tool.py"
    script.write_text(f"import json, sys\nprint({json.dumps(report)!r}.replace('\"F\"', json.dumps(sys.argv[-1])))\n")
    command = (sys.executable, "-I", str(script), linters.CONFIG)
    monkeypatch.setitem(linters.TOOLS, name, replace(linters.TOOLS[name], command=command))
    found, missed = run(parse_linters([{"name": name, "config": str(script)}]), new_file("a.js", "x\n" * 3), {"a.js": "x\n" * 3})
    assert [(a["file_line"], a["severity"], a["message"]) for a in found] == lines and missed == gaps


def test_secret_scan_needs_no_source():
    if shutil.which("gitleaks") is None:
        pytest.skip("gitleaks is not installed")
    out = analyze_pr(new_file("big.lock", "x\n"), load_source=None, linters=parse_linters("gitleaks"))
    assert out["coverage_gaps"] == []
