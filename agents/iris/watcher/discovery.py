"""PR discovery helpers: draft filtering, app-opened PR real-author resolution, and post-merge detection."""
from __future__ import annotations

from typing import Any


def resolve_app_author(commits: list[dict[str, Any]], team_github_logins: frozenset[str]) -> str | None:
    """Resolve the human teammate behind an app-opened PR from authenticated commit authors (never emails)."""
    team_lower = {login.lower(): login for login in team_github_logins}
    counts: dict[str, tuple[int, int]] = {}  # login -> (commit_count, latest_index)
    for idx, commit in enumerate(commits or []):
        author = commit.get("author") or {}
        login = str(author.get("login") or "").strip()
        if not login or login.endswith("[bot]"):
            continue
        canonical = team_lower.get(login.lower())
        if not canonical:
            continue
        prev_cnt, _ = counts.get(canonical, (0, -1))
        counts[canonical] = (prev_cnt + 1, idx)
    if not counts:
        return None
    return max(counts.items(), key=lambda item: (item[1][0], item[1][1]))[0]


def should_review_pr(
    pr: dict[str, Any],
    *,
    review_drafts: bool = False,
    reviewed_heads: frozenset[str] = frozenset(),
) -> tuple[bool, str]:
    """Decide deterministically whether a PR head needs a new review."""
    if pr.get("state") and str(pr["state"]).lower() != "open":
        return False, "closed"
    if pr.get("draft") and not review_drafts:
        return False, "draft_skipped"
    head_sha = str((pr.get("head") or {}).get("sha") or "")
    if head_sha and head_sha in reviewed_heads:
        return False, "already_reviewed"
    return True, "ready"


def detect_post_merge_prs(
    merged_prs: list[dict[str, Any]],
    reviewed_pr_heads: set[tuple[int, str]],
) -> list[dict[str, Any]]:
    """Find recently merged PRs that bypassed review so Iris can post a post-merge review."""
    missed: list[dict[str, Any]] = []
    for pr in merged_prs or []:
        if not pr.get("merged_at"):
            continue
        num = int(pr.get("number") or 0)
        head_sha = str((pr.get("head") or {}).get("sha") or "")
        if num and head_sha and (num, head_sha) not in reviewed_pr_heads:
            missed.append(pr)
    return missed
