"""Regression tests for the Iris review of PR #5 (findings F1-F5)."""
from __future__ import annotations

from contextlib import closing

import pytest

from agents.iris import feedback
from agents.iris.analyzers.js_ts_analyzer import analyze_js_ts_source
from agents.iris.watcher import WatchSweepError, execute_pr_review, run_watch_sweep
from core import db, mcp_server, review
from core.memory import Memory
from core.review_config import ReviewLayersConfig

_DIFF = (
    "diff --git a/main.py b/main.py\n--- a/main.py\n+++ b/main.py\n@@ -0,0 +1,2 @@\n"
    "+value = 42\n"
    "+run(user_input)\n"
)


def test_f1_mcp_without_diff_keeps_model_blockers() -> None:
    blocker = {"severity": "blocker", "category": "security", "path": "src/a.py", "line": 3,
               "evidence": "eval(x)", "claim": "code injection"}
    out = mcp_server.handle_tool_call(
        "validate_review",
        {"review": {"coverage": "complete", "findings": [blocker]}, "touched_files": ["src/a.py"]},
    )
    assert out["verdict"] == "blocker"


def test_f2_deletion_only_blocker_is_verifiable() -> None:
    diff = (
        "diff --git a/api.py b/api.py\n--- a/api.py\n+++ b/api.py\n@@ -10,3 +10,2 @@\n"
        " def handler(request):\n"
        "-    require_admin(request.user)\n"
        "     return delete_all()\n"
    )

    def verdict(evidence: str, line: int) -> str:
        finding = {"severity": "blocker", "category": "security", "path": "api.py", "line": line,
                   "evidence": evidence, "claim": "authorization check removed"}
        return review.validate_review_dict(
            {"coverage": "complete", "findings": [finding]}, touched_files={"api.py"}, diff=diff
        ).verdict

    # The deletion sits between RIGHT-side lines 10 and 11; either anchor is accepted.
    assert verdict("require_admin(request.user)", 11) == "blocker"
    assert verdict("require_admin(request.user)", 10) == "blocker"
    # Evidence that is not a line the PR deleted (or added) there still cannot block.
    assert verdict("check_token(request)", 11) == "nonblocking"
    assert verdict("require_admin(request.user)", 2) == "nonblocking"


def test_f3_hidden_advisory_keeps_blocker_summary(tmp_path) -> None:
    advisory = {"path": "main.py", "line": 1, "claim": "Prefer named constant", "category": "pattern",
                "severity": "fix", "evidence": "value = 42"}
    blocker = {"path": "main.py", "line": 2, "claim": "Unvalidated input reaches run()", "category": "security",
               "severity": "blocker", "evidence": "run(user_input)"}
    statuses: list[tuple[str, str]] = []

    def run(head: str, findings: list[dict], summary: str) -> dict:
        return execute_pr_review(
            mem=Memory(conn),
            repo="org/test",
            pr={"number": 1, "head": {"sha": head}},
            diff=_DIFF,
            checks=[],
            reviewer_prompt="",
            layers_config=ReviewLayersConfig(),
            review_fn=lambda *_: {"coverage": "complete", "summary": summary, "findings": findings},
            post_status=True,
            set_status_fn=lambda _r, _s, _c, state, desc: statuses.append((state, desc)),
        )

    path = tmp_path / "db"
    with closing(db.connect(path)) as conn:
        run("1", [advisory], "Style only.")
        feedback.main([str(path), "--false-positive", "1"])
        statuses.clear()
        out = run("2", [advisory, blocker], "Unvalidated input reaches run().")

    assert out["verdict"] == "blocker" and out["hidden_advisories"] == 1
    assert "Unvalidated input reaches run()." in out["markdown"]
    assert "hidden by local operator feedback" in out["markdown"]
    final_state, final_desc = statuses[-1]
    assert final_state == "failure"
    assert "Unvalidated input" in final_desc and "hidden" not in final_desc


def test_f4_one_failing_pr_does_not_drop_sibling_results(tmp_path) -> None:
    prs = {"o/r": [{"number": 1, "head": {"sha": "a"}}, {"number": 2, "head": {"sha": "b"}}]}

    def get_diff(_repo: str, number: int) -> str:
        if number == 1:
            raise ConnectionError("GitHub unavailable")
        return _DIFF

    with pytest.raises(WatchSweepError) as info:
        run_watch_sweep(
            db_path=tmp_path / "state.db",
            repos=["o/r"],
            list_open_prs=lambda r: prs[r],
            get_diff=get_diff,
            get_checks=lambda *_: [],
            reviewer_prompt="",
            review_fn=lambda *_: {"coverage": "complete", "findings": []},
        )
    assert [r["pr_number"] for r in info.value.results] == [2]
    assert isinstance(info.value.errors[0], ConnectionError)


@pytest.mark.parametrize(
    "source",
    [
        "const total = Number(payload.amount) || 0",
        "const cents = fee?.cents ?? 0",
        "const p = (order.price as number) ?? 0",
        "const n = amount!.value ?? 0",
    ],
)
def test_f5_wrapped_money_fallbacks_still_block(source: str) -> None:
    assert [a["severity"] for a in analyze_js_ts_source("src/billing.ts", source)] == ["blocker"]


@pytest.mark.parametrize(
    "source",
    [
        "const page = query.page ?? 0",
        "const offset = (page - 1) * pageSize || 0",
        "const count = items.length || 0",
        "const label = amountLabel ?? 0",
    ],
)
def test_f5_pagination_and_lookalikes_stay_clean(source: str) -> None:
    assert analyze_js_ts_source("src/billing.ts", source) == []
