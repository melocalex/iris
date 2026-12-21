"""Generic YAML-driven, LLM-free Loki rule watcher (posts alerts only once per dedup window)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.config import load_yaml_file
from core.grafana import GrafanaClient
from core.memory import Memory


def load_loki_rules(yaml_path: Path) -> list[dict[str, Any]]:
    data = load_yaml_file(yaml_path)
    return [r for r in (data.get("rules") or []) if isinstance(r, dict) and r.get("logql")]


def evaluate_loki_rules(
    mem: Memory,
    grafana: GrafanaClient,
    rules: list[dict[str, Any]],
    *,
    dedup_bucket: str,
) -> list[dict[str, Any]]:
    """Evaluate read-only LogQL threshold rules without calling any LLM."""
    triggered: list[dict[str, Any]] = []
    for rule in rules:
        name = str(rule.get("name") or "unnamed")
        query = str(rule["logql"])
        threshold = int(rule.get("min_matches") or 1)
        lines = grafana.loki_query(query, limit=max(threshold, 20))
        if len(lines) < threshold:
            continue
        dedup_key = f"loki_alert:{name}:{dedup_bucket}"
        if mem.has_dedup(dedup_key):
            continue
        mem.event(
            "loki_alert",
            {"rule": name, "match_count": len(lines), "threshold": threshold},
            actor="loki_watch",
            source_type="loki",
            dedup_key=dedup_key,
        )
        triggered.append({
            "rule": name,
            "match_count": len(lines),
            "threshold": threshold,
            "message": str(rule.get("message") or f"Loki rule `{name}` matched {len(lines)} line(s)."),
        })
    return triggered
