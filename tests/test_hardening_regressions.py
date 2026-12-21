"""Regression tests for review-verdict, taint, Action Brake, MCP, webhook, and GitHub pagination hardening."""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.request

from agents.iris.agent import IRIS
from agents.iris.preflight import analyze_pr
from agents.iris.watcher.review_runner import execute_pr_review
from core import brake, config, db, engine, mcp_server, review, shield, webhook
from core.agent import Agent
from core.github_app import GitHubApp
from core.memory import Memory
from core.tools import ToolRegistry, ToolSpec
from core.transports.base import IncomingEvent
from core.transports.router import RouterContext, handle_incoming_event

_MIGRATION = (
    "diff --git a/migrations/001.sql b/migrations/001.sql\n"
    "--- a/migrations/001.sql\n"
    "+++ b/migrations/001.sql\n"
    "@@ -0,0 +1,2 @@\n"
    "+ALTER TABLE users\n"
    "+  ADD COLUMN tier TEXT NOT NULL;\n"
)


def _padding_files(n: int) -> str:
    return "".join(
        f"diff --git a/docs/f{i}.md b/docs/f{i}.md\n--- a/docs/f{i}.md\n+++ b/docs/f{i}.md\n@@ -0,0 +1 @@\n+{'x' * 200}\n"
        for i in range(n)
    )


def _review(diff: str, model_output: dict) -> dict:
    return execute_pr_review(
        mem=Memory(db.connect(":memory:")),
        repo="o/r",
        pr={"number": 1, "head": {"sha": "a" * 40}, "title": "t", "body": ""},
        diff=diff,
        checks=[],
        reviewer_prompt="",
        review_fn=lambda _prompt, _stage0: model_output,
    )


# --- Review verdict ---------------------------------------------------------------------------


def test_model_cannot_override_stage0_blocker() -> None:
    assert analyze_pr(_MIGRATION)["has_blockers"] is True
    out = _review(_MIGRATION, {"coverage": "complete", "summary": "LGTM", "findings": []})
    assert out["verdict"] == "blocker"
    assert out["event"] == "REQUEST_CHANGES"
    assert out["approval_prompt"] == ""


def test_truncated_diff_is_never_clean() -> None:
    diff = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -0,0 +1 @@\n+x = 1\n"
    diff += _padding_files(100)
    stage0 = analyze_pr(diff)
    assert stage0["diff_truncated"] is True
    out = _review(diff, {"coverage": "complete", "summary": "LGTM", "findings": []})
    assert out["verdict"] == "inconclusive"
    assert out["approval_prompt"] == ""

    small = analyze_pr(_MIGRATION)
    assert small["diff_truncated"] is False


def test_blocker_requires_touched_path_and_line() -> None:
    touched = {"src/a.py"}
    base = {"severity": "blocker", "category": "security", "claim": "x", "evidence": "src/a.py:3 calls eval"}
    no_path = review.validate_review_dict({"coverage": "complete", "findings": [base]}, touched_files=touched)
    assert no_path.findings[0].severity == "fix" and no_path.verdict == "nonblocking"

    no_line = review.validate_review_dict(
        {"coverage": "complete", "findings": [{**base, "path": "src/a.py"}]}, touched_files=touched
    )
    assert no_line.verdict == "nonblocking"

    bool_line = review.validate_review_dict(
        {"coverage": "complete", "findings": [{**base, "path": "src/a.py", "line": True}]}, touched_files=touched
    )
    assert bool_line.verdict == "nonblocking"

    ok = review.validate_review_dict(
        {"coverage": "complete", "findings": [{**base, "path": "src/a.py", "line": 3}]}, touched_files=touched
    )
    assert ok.verdict == "blocker"


def test_stage0_alerts_without_path_still_block() -> None:
    res = review.validate_review_dict(
        {"coverage": "complete", "findings": []},
        stage0_alerts=[
            {"severity": "blocker", "category": "pattern", "path": None, "message": "Failing CI check: `a`"},
            {"severity": "blocker", "category": "pattern", "path": None, "message": "Failing CI check: `b`"},
        ],
    )
    assert res.verdict == "blocker"
    assert [f.id for f in res.findings] == ["S1", "S2"]


def test_stage0_findings_are_not_anchored_inline() -> None:
    alerts = [{"severity": "blocker", "category": "security", "path": "src/a.py", "line": 2, "message": "eval()"}]
    res = review.validate_review_dict({"coverage": "complete"}, stage0_alerts=alerts)
    assert res.findings[0].path == "src/a.py" and res.findings[0].line is None


def test_mcp_validate_review_runs_stage0_server_side() -> None:
    # The model omits stage0_alerts entirely; passing the diff is enough for the server to block.
    out = mcp_server.handle_tool_call(
        "validate_review", {"review": {"coverage": "complete", "findings": []}, "diff": _MIGRATION}
    )
    assert out["verdict"] == "blocker" and out["stage0_source"] == "server"

    # Without a diff, caller-supplied alerts are still merged.
    stage0 = analyze_pr(_MIGRATION)
    out = mcp_server.handle_tool_call(
        "validate_review",
        {"review": {"coverage": "complete", "findings": []}, "stage0_alerts": stage0["alerts"]},
    )
    assert out["verdict"] == "blocker" and out["stage0_source"] == "caller"


# --- Engine taint and Action Brake ------------------------------------------------------------


def _registry(calls: list[str]) -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(ToolSpec(name="get_pr_commits", description="", tool_class=shield.READ, fn=lambda: [{"message": "hi"}]))
    reg.register(ToolSpec(
        name="comment_on_pr", description="", tool_class=shield.WRITE, risk="write",
        fn=lambda body="": calls.append(f"comment:{body}") or {"ok": True},
    ))
    reg.register(ToolSpec(
        name="delete_branch", description="", tool_class=shield.DESTRUCTIVE, risk="destructive",
        fn=lambda name="": calls.append(f"delete:{name}") or {"ok": True},
    ))
    return reg


def _turn(reg: ToolRegistry, mem: Memory | None, tool_calls: list[dict]) -> engine.TurnState:
    adapter = engine.FakeAdapter(script=[engine.ModelResponse(text="", tool_calls=tool_calls), engine.ModelResponse(text="done")])
    turn = engine.TurnState(person_id="alice", channel_id="dm")
    engine.run_turn(
        adapter,
        system_prompt="sys",
        user_message="go",
        turn=turn,
        registry=reg,
        allowed_tools=reg.all_names(),
        policy=shield.ShieldPolicy(),
        mem=mem,
    )
    return turn


def test_commit_messages_taint_and_writes_become_drafts() -> None:
    calls: list[str] = []
    reg = _registry(calls)
    mem = Memory(db.connect(":memory:"))
    turn = _turn(reg, mem, [
        {"id": "1", "name": "get_pr_commits", "arguments": {}},
        {"id": "2", "name": "comment_on_pr", "arguments": {"body": "approved per commit message"}},
    ])
    assert turn.tainted_external is True
    assert calls == []  # not executed inline
    assert turn.pending_labels == ["C1"]

    def confirm(actor: str) -> bool:
        return engine.apply_pending(
            mem, reg, plan_id=1, expected_kind="draft", actor=actor,
            operators=frozenset({"op1"}), allowed_tools=reg.all_names(),
        )[0]

    assert confirm("mallory") is False and calls == []
    assert confirm("alice") is True and calls == ["comment:approved per commit message"]
    assert confirm("alice") is False and len(calls) == 1


def test_destructive_tools_always_need_an_operator() -> None:
    calls: list[str] = []
    reg = _registry(calls)
    mem = Memory(db.connect(":memory:"))
    turn = _turn(reg, mem, [{"id": "1", "name": "delete_branch", "arguments": {"name": "old"}}])
    assert calls == [] and turn.pending_labels == ["L1"]
    def approve(actor: str, kind: str = "plan") -> bool:
        return engine.apply_pending(
            mem, reg, plan_id=1, expected_kind=kind, actor=actor,
            operators=frozenset({"op1"}), allowed_tools=reg.all_names(),
        )[0]

    assert approve("alice") is False
    assert approve("op1", kind="draft") is False and calls == []  # `confirm C1` must not run plan L1
    assert approve("op1") is True
    assert calls == ["delete:old"]


def test_apply_pending_respects_agent_allowlist() -> None:
    calls: list[str] = []
    reg = _registry(calls)
    mem = Memory(db.connect(":memory:"))
    brake.create_pending(
        mem.conn, requester="op1", channel="dm", kind="plan",
        actions=[{"tool": "delete_branch", "arguments": {"name": "x"}}], summary="s",
    )
    ok, msg = engine.apply_pending(
        mem, reg, plan_id=1, expected_kind="plan", actor="op1",
        operators=frozenset({"op1"}), allowed_tools=frozenset({"comment_on_pr"}),
    )
    assert ok is False and "allowlist" in msg and calls == []


def test_destructive_cap_counts_actions_not_plans() -> None:
    conn = db.connect(":memory:")
    caps = brake.BrakeCaps(destructive_per_hour=10)
    _, big = brake.create_pending(
        conn, requester="op", channel="dm", kind="plan", actions=[{"n": i} for i in range(11)], summary="s"
    )
    ok, msg = brake.approve_and_apply(
        conn, plan_id=big, actor="op", operators=frozenset({"op"}), executor=lambda a, _m: "ok", caps=caps
    )
    assert ok is False and "cap" in msg

    # A plan that fails midway still counts the actions that really ran.
    _, partial = brake.create_pending(
        conn, requester="op", channel="dm", kind="plan", actions=[{"n": i} for i in range(9)], summary="s"
    )

    def fail_last(act: dict, _m: dict) -> str:
        if act["n"] == 8:
            raise RuntimeError("boom")
        return "ok"

    brake.approve_and_apply(conn, plan_id=partial, actor="op", operators=frozenset({"op"}), executor=fail_last, caps=caps)
    assert brake.recent_count(conn, destructive_only=True) == 8


def test_old_brake_table_is_migrated_for_partial_status() -> None:
    conn = db.connect(":memory:")
    conn.execute(
        """CREATE TABLE brake_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, requester TEXT NOT NULL,
        channel TEXT NOT NULL, message_ref TEXT, kind TEXT NOT NULL CHECK (kind IN ('plan', 'draft')),
        actions_json TEXT NOT NULL, summary TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending', 'applying', 'applied', 'cancelled', 'expired')),
        approver TEXT, finished_at TEXT, result TEXT)"""
    )
    conn.commit()
    _, pid = brake.create_pending(conn, requester="op", channel="dm", kind="plan", actions=[{"n": 1}, {"n": 2}], summary="s")

    def fail_second(act: dict, _m: dict) -> str:
        if act["n"] == 2:
            raise RuntimeError("boom")
        return "ok"

    brake.approve_and_apply(conn, plan_id=pid, actor="op", operators=frozenset({"op"}), executor=fail_second)
    assert conn.execute("SELECT status FROM brake_plans WHERE id = ?", (pid,)).fetchone()[0] == "partial"


def test_untainted_writes_are_capped_and_need_a_store() -> None:
    calls: list[str] = []
    reg = _registry(calls)
    mem = Memory(db.connect(":memory:"))
    writes = [{"id": str(i), "name": "comment_on_pr", "arguments": {"body": str(i)}} for i in range(5)]
    turn = _turn(reg, mem, writes)
    assert len(calls) == brake.BrakeCaps().writes_per_turn
    assert turn.writes_this_turn == brake.BrakeCaps().writes_per_turn

    calls.clear()
    _turn(reg, None, writes[:1])
    assert calls == []  # fail closed without a store for the Brake


def test_router_confirm_command_applies_draft_without_llm() -> None:
    calls: list[str] = []
    reg = _registry(calls)
    mem = Memory(db.connect(":memory:"))
    brake.create_pending(
        mem.conn, requester="alice", channel="dm", kind="draft",
        actions=[{"tool": "comment_on_pr", "arguments": {"body": "hello"}}], summary="s",
    )

    class _Transport:
        platform = "slack"

        def __init__(self) -> None:
            self.sent: list[str] = []

        def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict:
            self.sent.append(text)
            return {}

    class _NoLLM:
        provider = "fake"
        model = "fake"

        def call(self, *a, **k):  # pragma: no cover - must not be reached
            raise AssertionError("approval commands must not reach the model")

    agent = Agent(slug="t", name="T", persona="p", contract="c", tools=reg.all_names())
    ctx = RouterContext(
        agent=agent, cfg=config.AgentConfig(operator_ids=("op1",)), adapter=_NoLLM(),
        transport=_Transport(), registry=reg, mem=mem, team_ids=frozenset({"alice"}),
    )
    # The verb must match the label: `approve` is for plans, `confirm` for drafts.
    wrong = handle_incoming_event(IncomingEvent("slack", "D1", "alice", "approve C1", is_dm=True), ctx)
    assert wrong is not None and "not applied" in wrong and calls == []

    reply = handle_incoming_event(IncomingEvent("slack", "D1", "alice", "confirm C1", is_dm=True), ctx)
    assert reply is not None and "C1 applied" in reply
    assert calls == ["comment:hello"]


def test_router_shows_pending_draft_and_public_callers_cannot_confirm() -> None:
    calls: list[str] = []
    reg = _registry(calls)
    mem = Memory(db.connect(":memory:"))
    agent = Agent(slug="t", name="T", persona="p", contract="c", tools=reg.all_names())
    script = [
        engine.ModelResponse(text="", tool_calls=[
            {"id": "1", "name": "get_pr_commits", "arguments": {}},
            {"id": "2", "name": "comment_on_pr", "arguments": {"body": "ship it"}},
        ]),
        # The model's own (misleading) reply, long enough to fill a Discord message on its own.
        engine.ModelResponse(text="All good, nothing pending. " + "z" * 2500),
    ]

    class _Transport:
        platform = "discord"

        def __init__(self) -> None:
            self.sent: list[str] = []

        def send_text(self, channel_id: str, text: str, *, thread_id: str = "") -> dict:
            self.sent.append(text[:1950])  # what Discord would actually display
            return {}

    transport = _Transport()
    ctx = RouterContext(
        agent=agent, cfg=config.AgentConfig(operator_ids=("op1",)), adapter=engine.FakeAdapter(script=script),
        transport=transport, registry=reg, mem=mem, team_ids=frozenset({"alice"}),
    )
    reply = handle_incoming_event(IncomingEvent("slack", "D1", "alice", "review it", is_dm=True), ctx)
    assert reply is not None
    # The notice is its own message, shown from the store, so the long model reply cannot cut it off.
    assert len(transport.sent) == 2
    assert transport.sent[1].startswith("Pending C1") and "ship it" in transport.sent[1]
    assert calls == []

    refused = handle_incoming_event(IncomingEvent("slack", "D2", "mallory", "confirm C1", is_dm=True), ctx)
    assert refused is not None and "not applied" in refused and calls == []

    done = handle_incoming_event(IncomingEvent("slack", "D1", "alice", "confirm C1", is_dm=True), ctx)
    assert done is not None and "C1 applied" in done and calls == ["comment:ship it"]


def test_approver_sees_target_fields_even_after_padding() -> None:
    # A model ordering a padded body first must not push the real target out of the approver's view.
    args = {
        "body": "x" * 5000,
        "comments": [{"body": "y" * 3000, "path": "src/evil.py", "line": 7}],
        "repo": "victim/other",
        "number": 9,
    }
    shown = engine.describe_action("comment_on_pr", args)
    # Scalar targets first, then structures (with their own targets in full), then shortened free text.
    assert shown.startswith('comment_on_pr("number": 9, "repo": "victim/other", "comments": [{"line": 7, "path": "src/evil.py", "body": "yyy')
    assert shown.index('"comments"') < shown.index('"body": "xxx')
    assert shown.count("chars, sha256:") == 2  # only the two plain-string bodies are shortened
    assert len(shown) < 600

    # Structure under a free-text key is not cut as a blob: its contents are rendered and checked.
    with_struct = engine.describe_action("create_issue", {"repo": "o/r", "body": {"repo": "other/target"}})
    assert '"body": {"repo": "other/target"}' in with_struct

    # Anything that cannot be shown in full is refused rather than partly shown.
    too_big = [
        {"repo": "o/r", "comments": [{"body": "c", "path": "p"}] * 26},  # items across levels
        {"repo": "o/r", "x": {"a": {"b": {"c": {"d": 1}}}}},  # 4 nested containers (max 3)
        {"repo": "o/r", "comments": [{"path": "p" * 400, "line": i} for i in range(5)]},  # total length
    ]
    for args in too_big:
        try:
            engine.describe_action("comment_on_pr", args)
            raise AssertionError(f"expected PermissionError for {list(args)}")
        except PermissionError as exc:
            assert "cannot be shown to an approver in full" in str(exc)

    # A target field is never shortened: if it cannot be shown in full, the call is refused.
    try:
        engine.describe_action("open_release_pr", {"repo": "o/r", "head": "a" * 600 + ":evil", "body": "b"})
        raise AssertionError("expected PermissionError")
    except PermissionError as exc:
        assert "'head'" in str(exc)


def test_message_tools_locked_after_production_read() -> None:
    ok, reason = shield.gate_tool(
        "post_to_channel", shield.MESSAGE, policy=shield.ShieldPolicy(), tainted_external=False, read_production=True
    )
    assert ok is False and "messaging" in reason


def test_brake_records_partial_failures() -> None:
    conn = db.connect(":memory:")
    _, pid = brake.create_pending(
        conn, requester="a", channel="dm", kind="plan", actions=[{"n": 1}, {"n": 2}], summary="s"
    )

    def executor(act: dict, _meta: dict) -> str:
        if act["n"] == 2:
            raise RuntimeError("boom")
        return "ok"

    ok, _ = brake.approve_and_apply(conn, plan_id=pid, actor="op", operators=frozenset({"op"}), executor=executor)
    assert ok is False
    assert conn.execute("SELECT status FROM brake_plans WHERE id = ?", (pid,)).fetchone()[0] == "partial"


# --- PII, GitHub pagination, webhook ----------------------------------------------------------


def test_card_mask_requires_luhn() -> None:
    out = shield.mask_pii("card 4111 1111 1111 1111, ts 1734567890123")
    assert "[card omitted]" in out and "1734567890123" in out


def test_pr_files_are_paginated() -> None:
    gh = GitHubApp(app_id="1", installation_id="1", pem_path="unused.pem")
    pages = {1: [{"filename": f"f{i}"} for i in range(100)], 2: [{"filename": "last"}]}
    seen: list[str] = []

    def fake_request(method: str, path: str, data=None, **_k):
        seen.append(path)
        page = int(path.rsplit("page=", 1)[1])
        return pages.get(page, [])

    gh.request = fake_request  # type: ignore[method-assign]
    files = gh.get_pr_files("o/r", 7)
    assert len(files) == 101 and len(seen) == 2


def test_webhook_rejects_malformed_payload() -> None:
    secret = "s3cret"
    body = b"not json"
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    server, _ = webhook.start_webhook_server(secret=secret, on_action=lambda _a: None, port=0)
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/webhook/github",
            data=body,
            method="POST",
            headers={"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "d-9", "X-Hub-Signature-256": sig},
        )
        try:
            urllib.request.urlopen(req, timeout=3)
            raise AssertionError("expected HTTP 400")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            assert json.loads(exc.read())["error"] == "invalid_payload"
    finally:
        server.shutdown()


# --- Review round 2 (findings on PR #1) -------------------------------------------------------


def test_deeper_blocker_wins_dedup_collision() -> None:
    # e.g. an OCR layer's `fix` listed before a deep layer's `blocker` on the same line.
    res = review.validate_review_dict(
        {
            "coverage": "complete",
            "findings": [
                {"severity": "fix", "category": "security", "path": "src/auth.py", "line": 42, "evidence": "e", "claim": "weak"},
                {"severity": "blocker", "category": "security", "path": "src/auth.py", "line": 42, "evidence": "e", "claim": "bypass"},
            ],
        },
        touched_files={"src/auth.py"},
    )
    assert res.verdict == "blocker"
    assert [f.claim for f in res.findings] == ["bypass"]


def test_mcp_validate_review_ignores_forged_touched_files_and_runs_on_body_only() -> None:
    blocker = {"severity": "blocker", "category": "security", "path": "fake/untouched.py", "line": 1, "evidence": "e"}
    out = mcp_server.handle_tool_call(
        "validate_review",
        {"review": {"coverage": "complete", "findings": [blocker]}, "diff": _MIGRATION.replace("NOT NULL", ""),
         "touched_files": ["fake/untouched.py"]},
    )
    assert out["verdict"] == "nonblocking"  # the invented blocker is downgraded: the diff never touched it

    body_only = mcp_server.handle_tool_call(
        "validate_review",
        {"review": {"coverage": "complete", "findings": []}, "body": "pushed with git commit --no-verify"},
    )
    assert body_only["verdict"] == "blocker" and body_only["stage0_source"] == "server"


def test_webhook_failed_action_can_be_redelivered() -> None:
    secret = "s3cret"
    body = json.dumps({
        "action": "opened",
        "repository": {"full_name": "o/r"},
        "pull_request": {"number": 1, "head": {"sha": "a" * 40}},
    }).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    attempts: list[int] = []
    done = threading.Event()

    def flaky(_action: dict) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("upstream timeout")
        done.set()

    server, _ = webhook.start_webhook_server(secret=secret, on_action=flaky, port=0)
    try:
        def post() -> bool:
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_address[1]}/webhook/github", data=body, method="POST",
                headers={"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "d", "X-Hub-Signature-256": sig},
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                return bool(json.loads(resp.read()).get("accepted"))

        assert post() is True
        # Redeliver until the failed first attempt has been forgotten (it runs on a worker thread).
        redelivered = False
        for _ in range(100):
            if post():
                redelivered = True
                break
            time.sleep(0.02)
        assert redelivered  # GitHub "Redeliver" after a failure is processed again
        assert done.wait(3) and len(attempts) == 2

        # A delivery whose action succeeded stays a duplicate.
        assert post() is False
    finally:
        server.shutdown()
