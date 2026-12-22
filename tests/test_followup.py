"""Findings across commits of one PR. The model proposes a state, and Python decides it."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from agents.iris.review_engines import FnEngine
from agents.iris.watcher import execute_pr_review
from agents.iris.watcher.followup import MAX_PRIORS, batch_answers
from core import db
from core.config import AgentConfig
from core.memory import Memory
from core.review import validate_review_dict

BAD = "db.execute(update_status)"
BLOCKER = dict(
    id="A1", severity="blocker", category="concurrency", path="pay.sh", line=1, evidence=BAD, claim="Double charge"
)
NIT = dict(id="A2", severity="fix", category="pattern", path="pay.sh", line=2, evidence="retry=99", claim="Name it")


def patch(*lines, path="pay.sh"):
    return f"diff --git a/{path} b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{x}\n" for x in lines)


FIRST = patch(BAD, "retry=99")
MOVED = patch("# comment", BAD, "retry=99")
FIXED = patch("db.execute(update_status_if_pending)", "retry=99")


class PR:
    """Review one PR several times against one database."""

    def __init__(self, conn):
        self.conn, self.prompts, self.head = conn, [], 0

    def review(self, diff, findings=(), prior=(), **kwargs):
        self.head += 1
        self.comments = []

        def model(prompt, _stage0):
            self.prompts.append(prompt)
            return {"coverage": "complete", "findings": list(findings), "prior_findings": list(prior)}

        return execute_pr_review(
            mem=Memory(self.conn), repo="org/api", pr={"number": 5, "head": {"sha": f"{self.head:040x}"}}, diff=diff,
            checks=[], reviewer_prompt="", review_fn=model, post_reviews=True,
            post_review_fn=lambda *a: self.comments.extend(a[5]), **kwargs,
        )

    def rows(self):
        return self.conn.execute("SELECT finding_key, status FROM review_findings ORDER BY id").fetchall()


@pytest.fixture
def pr():
    with closing(db.connect(":memory:")) as conn:
        yield PR(conn)


def says(status, finding_id="A1"):
    return [{"id": finding_id, "status": status, "reason": "because"}]


@pytest.mark.parametrize(
    "diff,prior,verdict,shown,stored",
    [
        (MOVED, [], "blocker", "kept", "open"),  # silence keeps it
        (MOVED, says("kept"), "blocker", "kept", "open"),
        (MOVED, says("nonsense"), "blocker", "kept", "open"),
        (MOVED, says("resolved", "Z9"), "blocker", "kept", "open"),  # unknown id
        (MOVED, says("resolved") + says("kept"), "blocker", "kept", "open"),  # two answers
        (MOVED, says("resolved"), "inconclusive", "unconfirmed", "open"),
        (MOVED, says("withdrawn"), "inconclusive", "unconfirmed", "open"),
        (FIXED, says("resolved"), "clean", "resolved", "resolved"),
        (FIXED, says("withdrawn"), "clean", "withdrawn", "withdrawn"),
        (FIXED, says("kept"), "inconclusive", "unconfirmed", "open"),
        (FIXED, [], "inconclusive", "unconfirmed", "open"),
        (patch("x", path="other.sh"), says("resolved"), "clean", "resolved", "resolved"),  # the PR dropped the file
        (patch("x", path="other.sh"), [], "inconclusive", "unconfirmed", "open"),
        # The author renamed the file and also edited the line. The model still sees the defect.
        (patch(BAD + " # v2", path="renamed.sh"), says("kept"), "inconclusive", "unconfirmed", "open"),
        (patch(BAD, path="renamed.sh"), says("resolved"), "inconclusive", "unconfirmed", "open"),
    ],
)
def test_blocker_state(pr, diff, prior, verdict, shown, stored):
    assert pr.review(FIRST, [BLOCKER])["verdict"] == "blocker"
    out = pr.review(diff, prior=prior)
    assert (out["verdict"], out["prior_states"], pr.rows()) == (verdict, [shown], [("A1", stored)])
    assert f"- **A1** {shown}" in out["markdown"] and not pr.comments
    assert bool(out["approval_prompt"]) == (verdict == "clean")


def test_open_findings_reach_the_model_as_data(pr):
    assert "prior_findings" not in (pr.review(FIRST, [BLOCKER]) and pr.prompts[0])
    pr.review(MOVED)
    assert "source=review:prior trust=external" in pr.prompts[1]
    assert '"quoted_line_now": "pay.sh:2"' in pr.prompts[1]


def test_advisory_follows_the_model_and_is_posted_once(pr):
    pr.review(FIRST, [NIT])
    assert len(pr.comments) == 1
    for _ in range(2):
        out = pr.review(MOVED, [{**NIT, "id": "A1", "line": 3}])
        assert out["verdict"] == "nonblocking" and out["prior_states"] == ["kept"] and not pr.comments
    assert pr.rows() == [("A2", "open")]
    assert pr.review(MOVED, prior=says("resolved", "A2"))["verdict"] == "clean"
    assert pr.review(MOVED)["prior_states"] == []


def test_reused_id_does_not_replace_a_live_blocker(pr):
    pr.review(FIRST, [BLOCKER])
    other = {**BLOCKER, "line": 3, "evidence": "retry=99", "claim": "Endless retry"}
    out = pr.review(MOVED, [other])
    assert out["verdict"] == "blocker" and out["prior_states"] == ["kept"]
    assert pr.rows() == [("A1", "open"), ("A2", "open")] and pr.comments[0]["body"].startswith("**A2 ")


def test_new_report_replaces_only_when_it_is_as_severe(pr):
    pr.review(FIRST, [BLOCKER])
    rewritten = {**BLOCKER, "evidence": "db.execute(update_status_if_pending)"}
    out = pr.review(FIXED, [{**rewritten, "severity": "suggestion"}])
    assert out["verdict"] == "inconclusive" and out["prior_states"] == ["unconfirmed"]
    out = pr.review(FIXED, [rewritten])
    assert out["verdict"] == "blocker" and "replaced: " in out["markdown"]
    assert pr.rows()[0] == ("A1", "withdrawn") and pr.rows()[-1][1] == "open"


def test_a_downgraded_repeat_keeps_the_blocker(pr):
    pr.review(FIRST, [BLOCKER])
    assert pr.review(FIRST, [{**BLOCKER, "severity": "suggestion"}])["verdict"] == "blocker"


def test_same_commit_cannot_resolve(pr):
    pr.review(FIRST, [BLOCKER, NIT])
    out = pr.review(FIRST, prior=says("resolved") + says("resolved", "A2"), review_round=1)
    assert out["verdict"] == "blocker" and out["prior_states"] == ["kept", "kept"]


def test_no_new_commit_no_closed_blocker(pr):
    """A reply can persuade the model. After the quoted line changed, that alone must not close the blocker."""
    pr.review(FIRST, [BLOCKER])
    assert pr.review(FIXED)["prior_states"] == ["unconfirmed"]
    for word in ("withdrawn", "resolved"):
        out = pr.review(FIXED, prior=says(word), review_round=1)
        assert (out["verdict"], out["prior_states"], pr.rows()) == ("inconclusive", ["unconfirmed"], [("A1", "open")])


LONG = patch(*(f"step_{n}(account, order)" for n in range(120)), path="aaa.sh")


@pytest.mark.parametrize("second", [MOVED, FIXED])
def test_a_truncated_review_closes_no_blocker(pr, second):
    pr.review(FIRST, [BLOCKER])
    out = pr.review(LONG + second, prior=says("resolved"), diff_limit=1500)
    assert out["coverage"] == "partial" and out["prior_states"] == ["unconfirmed"] and pr.rows() == [("A1", "open")]
    # A later full read can close it.
    assert pr.review(FIXED, prior=says("resolved"))["verdict"] == "clean"


def test_a_batch_answers_only_for_the_findings_it_received(pr):
    pr.review(FIRST, [BLOCKER])
    seen = []

    def model(prompt, _stage0):
        mine = "review:prior" in prompt
        seen.append(mine)
        return {"coverage": "complete", "findings": [], "prior_findings": [] if mine else says("resolved")}

    head = {"number": 5, "head": {"sha": "e" * 40}}
    out = execute_pr_review(
        mem=Memory(pr.conn), repo="org/api", pr=head, diff=LONG + patch(*(f"wait_{n}(account, order)" for n in range(100))), checks=[], reviewer_prompt="", adapter=None,
        engines={"llm": FnEngine(model, name="llm")}, layers_config=AgentConfig().review_layers,
        diff_limit=3500, max_batches=4,
    )
    assert sorted(seen) == [False] * (len(seen) - 1) + [True] and len(seen) > 1 and out["coverage"] == "partial"
    assert out["prior_states"] == ["unconfirmed"] and pr.rows() == [("A1", "open")]


@pytest.mark.parametrize(
    "other,state,stored",
    [([], "unconfirmed", "open"), (says("nonsense"), "unconfirmed", "open"), (says("resolved"), "resolved", "resolved")],
)
def test_each_batch_that_received_a_finding_must_answer(pr, other, state, stored):
    """GitHub can show one file in several hunks, and each batch can hold only some of them."""
    pr.review(FIRST, [BLOCKER])
    hunks = "".join(
        f"@@ -{start},0 +{start},60 @@\n" + "".join(f"+wait_{n}(account, order)\n" for n in range(start, start + 60))
        for start in (1, 201)
    )
    answers = [says("resolved"), other]
    asked = []

    def model(prompt, _stage0):
        if "review:prior" not in prompt:
            return {"coverage": "complete", "findings": []}
        asked.append(prompt)
        return {"coverage": "complete", "findings": [], "prior_findings": answers[min(len(asked), 2) - 1]}

    out = execute_pr_review(
        mem=Memory(pr.conn), repo="org/api", pr={"number": 5, "head": {"sha": "e" * 40}},
        diff="diff --git a/pay.sh b/pay.sh\n" + hunks, checks=[], reviewer_prompt="", adapter=None,
        engines={"llm": FnEngine(model, name="llm")}, layers_config=AgentConfig().review_layers,
        diff_limit=1800, max_batches=4,
    )
    assert len(asked) == 2 and out["prior_states"] == [state] and pr.rows() == [("A1", stored)]


def test_a_batch_cannot_answer_for_a_finding_that_no_batch_received():
    raw = [*says("resolved", "A9"), "text", {"status": "resolved"}]
    assert batch_answers(raw, frozenset({"A1"})) == [{"id": "A1", "status": "kept"}]
    assert batch_answers(None, frozenset()) == []


def test_a_tool_citation_is_not_followed(pr):
    """Some engines cite `path:line` instead of code. Python cannot tell when such a line changes."""
    pr.review(FIRST, [{**NIT, "evidence": "pay.sh:2"}])
    assert pr.review(MOVED)["verdict"] == "clean"


def test_a_finding_without_a_quote_is_not_followed(pr):
    """Nothing can show when it changes. A row from an older version, with an empty quote, is not read either."""
    pr.review(FIRST, [{**NIT, "evidence": ""}])
    assert pr.conn.execute("SELECT evidence FROM review_findings").fetchall() == [(None,)]
    pr.conn.execute("UPDATE review_findings SET evidence = ''")
    assert Memory(pr.conn).open_findings("org/api", 5) == []


def test_stage0_and_hidden_findings_are_not_followed(pr):
    pr.review(patch("requests.get(url, verify=False)", path="a.py"), [])
    assert pr.rows() and not Memory(pr.conn).open_findings("org/api", 5)


def test_too_many_open_findings_are_a_coverage_gap(pr):
    many = [{**NIT, "id": f"A{n}", "evidence": f"e{n}", "line": n} for n in range(1, MAX_PRIORS + 2)]
    pr.review(FIRST, many)
    assert pr.review(MOVED)["verdict"] == "inconclusive"


def test_upgrade_from_version_2(tmp_path):
    path = tmp_path / "iris.db"
    with closing(db.connect(path)) as conn:
        Memory(conn).record_findings("org/api", 5, "abc", [{"claim": "old", "severity": "blocker"}])
        conn.executescript(
            "ALTER TABLE review_findings DROP COLUMN evidence; UPDATE schema_meta SET value='2' WHERE key='version';"
        )
    with closing(sqlite3.connect(path)) as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("SELECT evidence FROM review_findings")
    for _ in range(2):
        with closing(db.connect(path)) as conn:
            assert conn.execute("SELECT claim, evidence FROM review_findings").fetchall() == [("old", None)]
            assert not Memory(conn).open_findings("org/api", 5)
            assert conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()[0] == str(db.SCHEMA_VERSION)
    assert len(list(tmp_path.glob("iris.db.bak-pre-migrate-*"))) == 1


PY = "diff --git a/a.py b/a.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return total\n"


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"code_suggestion": "return total or 0"}, "    return total or 0"),
        ({"code_suggestion": "if total:\n    return total"}, "    if total:\n        return total"),
        ({"code_suggestion": "    return 0\n"}, "    return 0"),
        ({"code_suggestion": "return total"}, ""),  # no change
        ({"code_suggestion": "x\n```\n@everyone"}, ""),  # leaves the suggestion block
        ({"code_suggestion": "x" * 2001}, ""),
        ({"code_suggestion": "pass", "line": 1, "evidence": "def f():"}, ""),  # not an added line
        ({"code_suggestion": "pass", "evidence": "return 1"}, ""),  # quotes another line
        ({"code_suggestion": "pass", "path": "b.py"}, ""),
    ],
)
def test_suggestion_replaces_exactly_the_quoted_line(change, expected):
    finding = {"severity": "fix", "claim": "c", "path": "a.py", "line": 2, "evidence": "return total", **change}
    (result,) = validate_review_dict({"coverage": "complete", "findings": [finding]}, diff=PY).findings
    assert result.code_suggestion == expected
