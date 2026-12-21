"""Org-agnostic GitOps & branch-drift watcher (staging <-> main drift and SemVer tags without PRs)."""
from __future__ import annotations

import re
from typing import Any

from core.memory import Memory

_SEMVER_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?$")


def detect_branch_drift(
    *,
    repo: str,
    base_branch: str,
    prod_branch: str,
    ahead_by: int,
    behind_by: int,
) -> list[dict[str, Any]]:
    """Report actionable drift when production contains commits missing from the integration branch."""
    alerts: list[dict[str, Any]] = []
    if behind_by > 0:
        alerts.append({
            "kind": "missing_back_merge",
            "repo": repo,
            "message": f"`{prod_branch}` has {behind_by} commit(s) not back-merged into `{base_branch}`.",
        })
    if ahead_by > 0:
        alerts.append({
            "kind": "pending_promotion",
            "repo": repo,
            "message": f"`{base_branch}` is {ahead_by} commit(s) ahead of `{prod_branch}`.",
        })
    return alerts


def detect_unreviewed_semver_tags(
    mem: Memory,
    *,
    repo: str,
    tags: list[str],
    merged_tag_shas: set[str],
    tag_to_sha: dict[str, str],
) -> list[dict[str, str]]:
    """Seed known tags on first run; thereafter alert when a new SemVer tag lands without a merged PR."""
    state_key = f"seen_tags:{repo}"
    raw_seen = mem.get_state(state_key)
    semver_tags = [t for t in tags if _SEMVER_TAG_RE.match(t)]
    if raw_seen is None:
        mem.set_state(state_key, "\n".join(sorted(semver_tags)))
        return []
    seen = set(raw_seen.splitlines()) if raw_seen else set()
    alerts: list[dict[str, str]] = []
    for tag in semver_tags:
        if tag in seen:
            continue
        sha = tag_to_sha.get(tag, "")
        if sha and sha not in merged_tag_shas:
            alerts.append({"repo": repo, "tag": tag, "sha": sha, "reason": "semver_tag_without_merged_pr"})
    if set(semver_tags) != seen:
        mem.set_state(state_key, "\n".join(sorted(seen | set(semver_tags))))
    return alerts
