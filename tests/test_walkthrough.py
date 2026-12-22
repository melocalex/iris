"""The walkthrough is prose of a model: bounded, cleaned, about files of the PR, and never part of the verdict."""

from __future__ import annotations

from contextlib import closing
from unittest.mock import Mock

import pytest

from agents.iris import runtime
from agents.iris.review_engines import FnEngine
from agents.iris.watcher import execute_pr_review, layers
from core import db
from core.config import AgentConfig
from core.health import MetricsRegistry
from core.memory import Memory
from core.review import render_github_review, validate_review_dict
from core.review_config import ReviewLayersConfig

DIFF = "".join(f"diff --git a/{n} b/{n}\n@@ -0,0 +1 @@\n+x\n" for n in ("a.sh", "b.sh"))


def entry(files=("a.sh",), change="Adds a key"):
    return {"files": list(files) if isinstance(files, tuple) else files, "change": change}


def render(*entries, files=("a.sh", "b.sh")):
    raw = {"coverage": "complete", "findings": [], "walkthrough": list(entries)}
    result = validate_review_dict(raw, touched_files=set(files), walkthrough=True)
    assert result.verdict == "clean"
    return render_github_review(result)


def test_entries_about_files_of_the_pr_are_shown():
    text = render(entry(("a.sh", "b.sh", "/etc/passwd")), entry(("other.sh",), "Invented"))
    assert "<details><summary>Walkthrough</summary>\n\n- `a.sh`, `b.sh`: Adds a key\n\n</details>" in text
    assert "Invented" not in text and "passwd" not in text


@pytest.mark.parametrize(
    "bad", [None, "text", 5, {}, entry("a.sh"), entry(None), entry(({"x": 1},)), entry(change=" \n "), entry(change=None)]
)
def test_malformed_entries_are_dropped(bad):
    assert "Walkthrough" not in render(bad)
    raw = {"coverage": "complete", "findings": [], "walkthrough": bad}
    assert validate_review_dict(raw, touched_files={"a.sh"}, walkthrough=True).walkthrough == []


def test_the_validator_is_the_gate():
    """The MCP harness renders what an outside model sends. It never asks for a walkthrough."""
    raw = {"coverage": "complete", "findings": [], "walkthrough": [entry()]}
    assert validate_review_dict(raw, touched_files={"a.sh"}).walkthrough == []
    assert validate_review_dict(raw, walkthrough=True).walkthrough == []  # no list of files to check against


def test_text_cannot_leave_the_section():
    text = render(entry(change="done</details>\n\n**Clean** <!channel> @everyone mail me@example.org <img src=x>"))
    assert text.count("</details>") == 1 and "\n\n**Clean** &" not in text
    assert "<!channel>" not in text and "@everyone" not in text and "<img" not in text and "me@example.org" not in text
    name = "a`</details>\n.sh"
    text = render(entry((name,)), files=(name,))
    assert "- `a</details> .sh`: Adds a key" in text  # inside code, so GitHub shows it as text


def test_size_is_bounded():
    files = [f"{n}.sh" for n in range(9)]
    text = render(*(entry(tuple(files), "x" * 5000) for _ in range(500)), files=files)
    assert text.count("\n- ") == 30 and "`2.sh` and 6 more: " in text and len(text) < 10_000


def test_long_paths_cannot_stop_the_review():
    """The PR author chooses the paths. GitHub refuses a review with a body that is too long."""
    files = ["d/" * 1500 + f"{n}.sh" for n in range(3)]
    text = render(*[entry(tuple(files * 2), "&" * 200)] * 30, files=files)
    assert len(text) < 50_000 and "/0.sh`" in text and " more" not in text
    finding = {"id": "A1", "severity": "fix", "category": "pattern", "claim": "c" * 49_900, "path": "a.sh", "line": 1}
    raw = {"coverage": "complete", "findings": [finding], "walkthrough": [entry()]}
    text = render_github_review(validate_review_dict(raw, touched_files={"a.sh"}, walkthrough=True))
    assert "c" * 49_900 in text and "Walkthrough" not in text and "coverage complete" in text


def review(conn, answers, *, walkthrough, **options):
    prompts = []

    def model(prompt, _stage0):
        prompts.append(prompt)
        return {"coverage": "complete", "findings": [], "walkthrough": answers[len(prompts) - 1]}

    out = execute_pr_review(
        mem=Memory(conn), repo="org/api", pr={"number": 1, "head": {"sha": "a" * 40}}, diff=DIFF, checks=[],
        reviewer_prompt="", engines={"llm": FnEngine(model, name="llm")}, layers_config=ReviewLayersConfig(),
        walkthrough=walkthrough, **options,
    )
    return out, prompts


def test_only_a_configured_walkthrough_is_asked_for_and_shown():
    with closing(db.connect(":memory:")) as conn:
        out, prompts = review(conn, [[entry()]], walkthrough=False)
        assert "Walkthrough" not in out["markdown"] and "walkthrough" not in prompts[0]
    with closing(db.connect(":memory:")) as conn:
        out, prompts = review(conn, [[entry()]], walkthrough=True)
        assert "`a.sh`: Adds a key" in out["markdown"] and "walkthrough" in prompts[0] and out["verdict"] == "clean"


def test_batches_are_joined():
    with closing(db.connect(":memory:")) as conn:
        out, prompts = review(
            conn, [[entry()], [entry(("b.sh",), "Removes a key")]], walkthrough=True, max_batches=2, diff_limit=60
        )
    assert len(prompts) == 2
    assert "- `a.sh`: Adds a key\n- `b.sh`: Removes a key" in out["markdown"]


@pytest.mark.parametrize("bad", [7, True, "text", {"a.sh": "x"}])
def test_a_malformed_answer_in_one_batch_does_not_stop_the_review(bad):
    with closing(db.connect(":memory:")) as conn:
        out, _ = review(conn, [bad, [entry(("b.sh",))]], walkthrough=True, max_batches=2, diff_limit=60)
    assert "- `b.sh`: Adds a key" in out["markdown"] and out["verdict"] == "clean"


def test_a_bare_before_merge_text_still_counts():
    """A value that is not a list must not disappear: it keeps the verdict from `clean`."""
    merged = layers._merge([{"coverage": "complete", "before_merge": "Run the job"}, {"coverage": "complete"}])
    assert merged["before_merge"] == ["Run the job"]


def test_configuration(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(runtime, "run_watch_sweep", lambda *a, **k: seen.update(k) or [])
    cfg = AgentConfig.from_sources(environ={"IRIS_WALKTHROUGH": "true", "IRIS_WATCHED_REPOS": "org/api"})
    runtime.watch_once(cfg, tmp_path / "db", Mock(), {}, MetricsRegistry(), None)
    assert seen["walkthrough"] is True and AgentConfig().walkthrough is False
