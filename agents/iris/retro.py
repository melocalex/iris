"""Team-level weekly engineering retrospective (never individual scoreboards)."""
from __future__ import annotations

import json
from typing import Any

from core import reports
from core.memory import Memory


def build_weekly_retro(mem: Memory, *, since_iso: str) -> dict[str, Any]:
    """Aggregate weekly PR reviews and finding categories purely at team level."""
    ev_rows = mem.conn.execute(
        "SELECT payload FROM events WHERE kind = 'pr_reviewed' AND ts >= ? ORDER BY ts ASC",
        (since_iso,),
    ).fetchall()
    f_rows = mem.conn.execute(
        "SELECT category, severity FROM review_findings WHERE ts >= ?",
        (since_iso,),
    ).fetchall()
    reviews = [json.loads(r[0] or "{}") for r in ev_rows]
    findings_by_verdict: dict[str, int] = {}
    for r in reviews:
        v = str(r.get("verdict") or "inconclusive")
        findings_by_verdict[v] = findings_by_verdict.get(v, 0) + 1
    cat_counts: dict[str, int] = {}
    for cat, _ in f_rows:
        cat_counts[str(cat)] = cat_counts.get(str(cat), 0) + 1
    top = sorted(cat_counts.items(), key=lambda x: x[1], reverse=True)[:5]
    stats = {
        "PRs reviewed": len(reviews),
        "By verdict": findings_by_verdict or {"none": 0},
        "Top finding categories": [f"{c}: {n}" for c, n in top] or ["none"],
    }
    return {
        "stats": stats,
        "markdown": reports.default_markdown_render("Weekly Review Retrospective", stats),
    }
