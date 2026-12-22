"""Tests for approval/status gates, audit word boundaries, maintenance updaters, and watcher discovery."""
from __future__ import annotations

import datetime
import hashlib
from pathlib import Path
import tempfile
import time

from agents.iris import approval, audit, maintenance, status
from agents.iris.watcher import detect_post_merge_prs, resolve_app_author, should_review_pr
from core import claude_cli, db
from core.memory import Memory


def test_approval_requires_operator_and_exact_head() -> None:
    mem = Memory(db.connect(":memory:"))
    approval.request_operator_approval(
        mem, repo="org/api", pr_number=10, head_sha="aaa1111", title="Fix", action="approve", operator_channel="dm"
    )
    assert approval.parse_explicit_command("yes") is None
    assert approval.parse_explicit_command("approve org/api#10") == ("approve", "org/api", 10)

    ok, _, _ = approval.verify_and_consume_approval(
        mem, actor_id="other", operators=frozenset({"op"}), action="approve",
        repo="org/api", pr_number=10, current_head_sha="aaa1111", pr_is_open=True,
    )
    assert ok is False

    ok, msg, _ = approval.verify_and_consume_approval(
        mem, actor_id="op", operators=frozenset({"op"}), action="approve",
        repo="org/api", pr_number=10, current_head_sha="bbb2222", pr_is_open=True,
    )
    assert ok is False and "Head SHA changed" in msg

    ok, _, _ = approval.verify_and_consume_approval(
        mem, actor_id="op", operators=frozenset({"op"}), action="approve",
        repo="org/api", pr_number=10, current_head_sha="aaa1111", pr_is_open=True,
    )
    assert ok is True

    # Replay denied
    ok, _, _ = approval.verify_and_consume_approval(
        mem, actor_id="op", operators=frozenset({"op"}), action="approve",
        repo="org/api", pr_number=10, current_head_sha="aaa1111", pr_is_open=True,
    )
    assert ok is False


def test_release_command_with_long_whitespace_is_fast() -> None:
    """Anyone can comment on a public PR. The time must not grow with the square of the length."""
    gap = " " * 30_000
    started = time.monotonic()
    ok, _, note = status.parse_release_command(
        f"@iris release {'a' * 40}: x{gap}y{gap}z{gap}",
        bot_handle="iris", comment_author="lead", pr_author="dev", allowed_logins=frozenset({"lead"}), head_sha="a" * 40,
    )
    assert ok and note == f"x{gap}y{gap}z" and time.monotonic() - started < 1


def test_release_command_anti_gaming() -> None:
    ok, _, _ = status.parse_release_command(
        "@iris release abc1234: urgent fix",
        bot_handle="iris",
        comment_author="alice",
        pr_author="bot[bot]",
        app_on_behalf_of="alice",
        allowed_logins=frozenset({"alice", "bob"}),
        head_sha="abc1234def5678",
    )
    assert ok is False  # Author behind app cannot self-release

    ok, _, _ = status.parse_release_command(
        "@iris release abc1234: urgent fix",
        bot_handle="iris",
        comment_author="bob",
        pr_author="alice",
        allowed_logins=frozenset({"bob"}),
        head_sha="abc1234def5678",
        was_edited=True,
        last_editor="mallory",
    )
    assert ok is False  # Third-party edit rejected

    ok, _, note = status.parse_release_command(
        "@iris release abc1234: verified rollback ready",
        bot_handle="iris",
        comment_author="bob",
        pr_author="alice",
        allowed_logins=frozenset({"bob"}),
        head_sha="abc1234def5678",
    )
    assert ok is True and note == "verified rollback ready"


def test_audit_word_boundaries() -> None:
    assert audit.audit_reasons(["src/feedback.py", "src/AuthorProfile.ts"]) == []
    assert audit.audit_reasons(["src/auth/login.py"]) == ["risk_path:src/auth/login.py"]
    assert audit.audit_reasons([".github/workflows/ci.yml"]) == ["ci_workflow:.github/workflows/ci.yml"]


def test_ocr_updater_soak_sha_and_rollback() -> None:
    now = datetime.datetime(2026, 12, 21, tzinfo=datetime.timezone.utc)
    releases = [
        {
            "tag_name": "v2.0.0",
            "published_at": "2026-12-20T00:00:00Z",  # Too fresh (< 3d soak)
            "assets": [{"name": "opencodereview-linux-amd64"}, {"name": "sha256sum.txt"}],
        },
        {
            "tag_name": "v1.9.0",
            "published_at": "2026-12-10T00:00:00Z",
            "assets": [{"name": "opencodereview-linux-amd64"}, {"name": "sha256sum.txt"}],
        },
    ]
    picked = maintenance.select_ocr_candidate(
        releases, "v1.8.0", now=now, blocked_tags=set(), soak_days=3, asset_name="opencodereview-linux-amd64"
    )
    assert picked is not None and picked["tag_name"] == "v1.9.0"

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        bin_file = d / "ocr"
        bin_file.write_bytes(b"binary-data")
        digest = hashlib.sha256(b"binary-data").hexdigest()
        sums = d / "sha256sum.txt"
        sums.write_text(f"{digest}  ocr\n", encoding="utf-8")
        maintenance.verify_sha256(bin_file, sums, "ocr")


def test_claude_quota_parser_and_missing_flags() -> None:
    ref = datetime.datetime(2026, 12, 21, 10, 0, tzinfo=datetime.timezone.utc)
    reset = claude_cli.parse_quota_reset("You've hit your 5-hour limit · resets 3pm (UTC)", now=ref)
    assert reset == "2026-12-21T15:00:00+00:00"
    try:
        claude_cli.build_command("claude", "hi", Path("/tmp/x"), missing_flags=["--safe-mode"])
        raise AssertionError("Should refuse missing isolation flag")
    except RuntimeError as exc:
        assert "--safe-mode" in str(exc)


def test_watcher_discovery_helpers() -> None:
    commits = [
        {"author": {"login": "dependabot[bot]"}},
        {"author": {"login": "alice"}},
        {"author": {"login": "bob"}},
        {"author": {"login": "bob"}},
    ]
    assert resolve_app_author(commits, frozenset({"alice", "bob"})) == "bob"
    assert should_review_pr({"state": "open", "draft": True, "head": {"sha": "1"}})[0] is False
    missed = detect_post_merge_prs(
        [{"number": 5, "merged_at": "2026-12-20", "head": {"sha": "abc"}}],
        reviewed_pr_heads=set(),
    )
    assert len(missed) == 1
