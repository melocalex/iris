"""Batch coverage and GitHub delivery checkpoint regressions."""

from contextlib import closing
from unittest.mock import Mock

import pytest

from agents.iris.watcher import execute_pr_review, run_watch_sweep
from agents.iris.watcher.batches import plan_batches
from core import db
from core.memory import Memory
from core.review_config import ReviewLayersConfig


def file(name):
    return f"diff --git a/{name} b/{name}\n@@ -0,0 +1 @@\n+value = 23\n"


A, B = file("a.py"), file("b.py")
OK = {"coverage": "complete", "findings": []}
BLOCK = {
    "coverage": "complete",
    "findings": [
        {"severity": "blocker", "claim": "check value", "path": "a.py", "line": 1, "evidence": "value = 23"}
    ],
}
PR = {"number": 12, "head": {"sha": "abc1234"}}


def test_hunks_round_trip():
    header = "diff --git a/f b/f\n--- a/f\n+++ b/f\n"
    first = "@@ -1 +1 @@\n-old\n+new\n"
    second = "@@ -8 +8 @@\n-old\n+new\n"
    diff = header + first + second
    limit = len(header + first)
    assert plan_batches(diff, limit, 2) == [header + first, header + second]
    assert not plan_batches(diff, limit - 1, 4)
    assert not plan_batches(A + B + A, len(A), 2)
    assert not plan_batches(A + B, len(A), 1)


@pytest.mark.parametrize(
    "responses,expected",
    [
        ([OK, OK], "clean"),
        ([OK, {"coverage": "partial", "findings": []}], "inconclusive"),
        ([OK, {"coverage": "complete"}], "inconclusive"),
        ([OK, RuntimeError("budget exhausted")], "inconclusive"),
        ([BLOCK, RuntimeError("model unavailable")], "blocker"),
        ([OK, {"coverage": "complete", "coverage_notes": ["skipped"], "findings": []}], "inconclusive"),
    ],
)
def test_all_batches_required(responses, expected):
    fn = Mock(side_effect=responses)
    with closing(db.connect(":memory:")) as conn:
        res = execute_pr_review(
            mem=Memory(conn),
            repo="o/r",
            pr=PR,
            diff=A + B,
            checks=[],
            reviewer_prompt="",
            review_fn=fn,
            diff_limit=len(A),
            max_batches=2,
            layers_config=ReviewLayersConfig(),
        )
    assert res["verdict"] == expected
    assert [call.args[1]["prioritized_diff"] for call in fn.call_args_list] == [A, B]
    assert res["native_batches"] == 2
    assert bool(res["approval_prompt"]) == (expected == "clean")


def test_overflow_stays_partial():
    fn = Mock(return_value=OK)
    with closing(db.connect(":memory:")) as conn:
        res = execute_pr_review(
            mem=Memory(conn),
            repo="o/r",
            pr=PR,
            diff=A + B + file("c.py"),
            checks=[],
            reviewer_prompt="",
            review_fn=fn,
            diff_limit=len(A),
            max_batches=2,
        )
    assert res["coverage"] == "partial" and res["verdict"] == "inconclusive"
    assert fn.call_count == 1


def test_status_failure_after_review(tmp_path):
    publish = Mock()
    model = Mock(return_value=OK)
    write = Mock(side_effect=[None, RuntimeError("status failure"), None])
    checks = Mock(return_value=[])

    def poll():
        return run_watch_sweep(
            db_path=tmp_path / "state.db",
            repos=["o/r"],
            list_open_prs=lambda r: [PR],
            get_checks=checks,
            get_diff=lambda r, n: A,
            verify_head=lambda *a: 1,
            reviewer_prompt="",
            review_fn=model,
            post_reviews=True,
            post_status=True,
            post_review_fn=publish,
            set_status_fn=write,
        )

    with pytest.raises(RuntimeError, match="status failure"):
        poll()
    checks.return_value = [{"conclusion": "failure"}]
    # CI turning red is a PR-level block, not a sweep failure: the green status is withheld.
    assert poll()[0]["status_withheld"] == "ci_changed"
    checks.return_value = [{"conclusion": "success"}]
    assert poll()[0]["status_recovered"]
    assert not poll()
    assert publish.call_count == model.call_count == 1
    assert [call.args[3] for call in write.call_args_list] == ["pending", "success", "success"]


def test_merge_before_status_recovery(tmp_path):
    publish = Mock()
    model = Mock(return_value=OK)
    write = Mock(side_effect=[None, RuntimeError("status failure")])
    opts = dict(
        db_path=tmp_path / "state.db",
        repos=["o/r"],
        get_checks=lambda *a: [],
        get_diff=lambda *a: A,
        verify_head=lambda *a: 1,
        reviewer_prompt="",
        review_fn=model,
        post_reviews=True,
        post_status=True,
        post_review_fn=publish,
        set_status_fn=write,
    )
    with pytest.raises(RuntimeError, match="status failure"):
        run_watch_sweep(**opts, list_open_prs=lambda r: [PR])
    result = run_watch_sweep(
        **opts,
        list_open_prs=lambda r: [],
        list_merged_prs=lambda r: [{**PR, "merged_at": "2026-12-21T00:00:00Z"}],
    )
    assert result[0]["post_merge"]
    assert publish.call_count == model.call_count == 1
    assert write.call_count == 2
