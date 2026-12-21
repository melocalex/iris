"""Generic deterministic report builder (replaces all hardcoded sales/business report code).

Design invariant:
- Numbers, counts, deltas, rankings, and SLA checks are ALWAYS computed deterministically in Python.
- Sensitive identifiers are masked/aliased through Shield before touching any LLM.
- The LLM is optional and only writes narrative commentary from locked figures.
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Any, Callable

from . import cron, shield
from .config import load_yaml_file


@dataclass
class ReportDefinition:
    name: str
    title: str
    fetch: Callable[[], dict[str, Any]]
    aggregate: Callable[[dict[str, Any]], dict[str, Any]]
    render: Callable[[str, dict[str, Any]], str] | None = None
    channel: str = ""
    language: str = "auto"
    schedule_cron: str = ""
    commentary_enabled: bool = False
    aliases: dict[str, str] = field(default_factory=dict)


class ReportRegistry:
    def __init__(self) -> None:
        self._reports: dict[str, ReportDefinition] = {}

    def register(self, report: ReportDefinition) -> ReportDefinition:
        self._reports[report.name] = report
        return report

    def get(self, name: str) -> ReportDefinition:
        if name not in self._reports:
            raise KeyError(f"Unknown report: {name!r}")
        return self._reports[name]

    def names(self) -> list[str]:
        return sorted(self._reports)


def default_markdown_render(title: str, stats: dict[str, Any]) -> str:
    generated = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"## {title}", f"_Generated {generated}_", ""]
    for key, val in stats.items():
        if isinstance(val, list):
            lines.append(f"**{key}**")
            for item in val:
                lines.append(f"- {shield.mask_pii(str(item))}")
            lines.append("")
        elif isinstance(val, dict):
            lines.append(f"**{key}**")
            for sub_k, sub_v in val.items():
                lines.append(f"- {sub_k}: `{shield.mask_pii(str(sub_v))}`")
            lines.append("")
        else:
            lines.append(f"- **{key}:** `{shield.mask_pii(str(val))}`")
    return "\n".join(lines).strip()


def mask_and_alias(stats: dict[str, Any], aliases: dict[str, str]) -> dict[str, Any]:
    def _clean(val: Any) -> Any:
        if isinstance(val, str):
            out = shield.mask_pii(val)
            for real, alias in aliases.items():
                out = out.replace(real, alias)
            return out
        if isinstance(val, list):
            return [_clean(x) for x in val]
        if isinstance(val, dict):
            return {k: _clean(v) for k, v in val.items()}
        return val

    return _clean(stats)


def run_report(
    report: ReportDefinition,
    *,
    commentary_fn: Callable[[str, dict[str, Any], str], str] | None = None,
) -> dict[str, Any]:
    """Execute fetch -> deterministic aggregate -> Shield mask -> render -> optional LLM commentary."""
    raw = report.fetch()
    stats = report.aggregate(raw)
    renderer = report.render or default_markdown_render
    markdown = renderer(report.title, stats)

    commentary = ""
    if report.commentary_enabled and commentary_fn is not None:
        safe_stats = mask_and_alias(stats, report.aliases)
        try:
            raw_commentary = commentary_fn(report.title, safe_stats, report.language)
            commentary = shield.sanitize_output(shield.mask_pii(raw_commentary))
        except Exception:
            commentary = ""

    final_text = f"{markdown}\n\n**Summary:** {commentary}" if commentary else markdown
    return {
        "name": report.name,
        "title": report.title,
        "stats": stats,
        "markdown": final_text,
        "commentary_used": bool(commentary),
    }


def pr_health_aggregator(raw: dict[str, Any]) -> dict[str, Any]:
    """Built-in example aggregator: computes PR review health deterministically."""
    reviews = raw.get("reviews") or []
    total = len(reviews)
    by_verdict: dict[str, int] = {}
    categories: dict[str, int] = {}
    for r in reviews:
        v = str(r.get("verdict") or "inconclusive")
        by_verdict[v] = by_verdict.get(v, 0) + 1
        for f in r.get("findings") or []:
            c = str(f.get("category") or "pattern")
            categories[c] = categories.get(c, 0) + 1
    top_categories = sorted(categories.items(), key=lambda x: x[1], reverse=True)[:5]
    blocker_rate = round((by_verdict.get("blocker", 0) / total) * 100, 1) if total else 0.0
    return {
        "Total reviews": total,
        "Blocker rate (%)": blocker_rate,
        "By verdict": by_verdict,
        "Top finding categories": [f"{cat}: {cnt}" for cat, cnt in top_categories] or ["none"],
    }


def load_report_schedules(yaml_path: Any) -> list[dict[str, Any]]:
    """Load declarative report schedules from `config/reports.yml`."""
    from pathlib import Path

    data = load_yaml_file(Path(yaml_path))
    return [r for r in (data.get("reports") or []) if isinstance(r, dict) and r.get("name")]


def due_reports(schedules: list[dict[str, Any]], now: datetime.datetime) -> list[dict[str, Any]]:
    """Return report entries whose 5-field cron schedule matches `now`."""
    due: list[dict[str, Any]] = []
    for entry in schedules:
        expr = str(entry.get("schedule") or "").strip()
        if expr and cron.matches_cron(expr, now):
            due.append(entry)
    return due
