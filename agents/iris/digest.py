"""Daily opening digest and post-deploy changelog notice."""
from __future__ import annotations

import datetime
from typing import Any

from core.memory import Memory


def build_deploy_notice(mem: Memory, *, current_sha: str, changelog_headline: str = "") -> str | None:
    """Emit a single team-channel notice whenever the running commit SHA changes."""
    prev_sha = mem.get_state("deployed_sha")
    if prev_sha == current_sha:
        return None
    mem.set_state("deployed_sha", current_sha)
    if prev_sha is None:
        return None
    short = current_sha[:7]
    msg = f"Iris updated to `{short}`."
    if changelog_headline:
        msg += f" {changelog_headline.strip()}"
    return msg


def build_daily_opening(
    *,
    open_prs_by_repo: dict[str, list[dict[str, Any]]],
    now: datetime.datetime | None = None,
) -> str:
    """Format a compact weekday opening listing open PRs by repository."""
    day = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%d")
    total = sum(len(v) for v in open_prs_by_repo.values())
    lines = [f"**Daily PR Snapshot ({day})** — {total} open PR(s)"]
    for repo, prs in sorted(open_prs_by_repo.items()):
        if not prs:
            continue
        lines.append(f"\n**{repo}** ({len(prs)})")
        for pr in prs[:10]:
            lines.append(f"- #{pr.get('number')}: {pr.get('title')}")
    return "\n".join(lines)
