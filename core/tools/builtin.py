"""Built-in memory, RAG, web, report, scheduler, and optional read-only Grafana tools."""
from __future__ import annotations

import datetime
from typing import Any

from .. import rag as rag_mod
from .. import reports, scheduler, shield, web
from ..grafana import GrafanaClient
from ..memory import Memory
from .registry import ToolRegistry, ToolSpec


def register_builtin_tools(
    registry: ToolRegistry,
    *,
    mem: Memory,
    rag_store: rag_mod.HybridRAG | None = None,
    report_registry: reports.ReportRegistry | None = None,
    grafana: GrafanaClient | None = None,
    default_owner: str = "system",
    default_channel: str = "dm",
) -> None:
    registry.register(ToolSpec(
        name="recall",
        description="Search scoped notes in memory.",
        tool_class=shield.READ,
        group="memory",
        fn=lambda query="", limit=20: mem.recall(default_owner, query=query, limit=int(limit)),
        parameters={"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}},
    ))
    registry.register(ToolSpec(
        name="remember",
        description="Save a durable note or decision to memory.",
        tool_class=shield.LOCAL_EFFECT,
        group="memory",
        fn=lambda body, subject="", scope="team", kind="note": {
            "id": mem.remember(default_owner, body, scope=scope, kind=kind, subject=subject)
        },
        parameters={"type": "object", "properties": {"body": {"type": "string"}, "subject": {"type": "string"}}, "required": ["body"]},
    ))
    registry.register(ToolSpec(
        name="web_fetch",
        description="Read a public web page (SSRF-hardened, IP-pinned).",
        tool_class=shield.EXFILTRATION,
        group="web",
        fn=lambda url: {"status": (r := web.fetch_url(url))[0], "content_type": r[1], "body": r[2][:12_000]},
        parameters={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
    ))
    registry.register(ToolSpec(
        name="schedule_reminder",
        description="Schedule a reminder at an ISO-8601 UTC timestamp.",
        tool_class=shield.LOCAL_EFFECT,
        group="scheduler",
        fn=lambda run_at, message: {
            "id": scheduler.add_schedule(
                mem.conn,
                owner=default_owner,
                channel_id=default_channel,
                run_at=datetime.datetime.fromisoformat(run_at.replace("Z", "+00:00")),
                message=message,
            )
        },
        parameters={"type": "object", "properties": {"run_at": {"type": "string"}, "message": {"type": "string"}}, "required": ["run_at", "message"]},
    ))
    if rag_store is not None:
        registry.register(ToolSpec(
            name="rag_search",
            description="Hybrid FTS5 BM25 + graph (+ optional semantic vector) search across indexed repos.",
            tool_class=shield.READ,
            group="rag",
            fn=lambda query, repo="", limit=10: rag_store.search(
                query, repo=repo or None, trust_only="team", limit=int(limit)
            ),
            parameters={"type": "object", "properties": {"query": {"type": "string"}, "repo": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["query"]},
        ))
    if report_registry is not None:
        registry.register(ToolSpec(
            name="run_report",
            description="Run a registered deterministic report.",
            tool_class=shield.READ,
            group="reports",
            fn=lambda name: reports.run_report(report_registry.get(name)),
            parameters={"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
        ))
    if grafana is not None:
        _register_grafana(registry, grafana)


def _register_grafana(registry: ToolRegistry, grafana: GrafanaClient) -> None:
    registry.register(ToolSpec(
        name="grafana_map",
        description="List Grafana datasources (read-only).",
        tool_class=shield.READ,
        group="observability",
        fn=lambda: grafana.list_datasources(),
    ))
    registry.register(ToolSpec(
        name="grafana_dashboards",
        description="Search Grafana dashboards (read-only).",
        tool_class=shield.READ,
        group="observability",
        fn=lambda query="": grafana.list_dashboards(query=query),
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
    ))
    registry.register(ToolSpec(
        name="metrics_query",
        description="Run a read-only PromQL instant query.",
        tool_class=shield.READ,
        group="observability",
        fn=lambda query, datasource_uid="": grafana.prom_query(query, datasource_uid=datasource_uid),
        parameters={"type": "object", "properties": {"query": {"type": "string"}, "datasource_uid": {"type": "string"}}, "required": ["query"]},
    ))
    registry.register(ToolSpec(
        name="logs_query",
        description="Run a read-only LogQL query (PII/secret redacted).",
        tool_class=shield.READ,
        group="observability",
        fn=lambda logql, limit=50, datasource_uid="": grafana.loki_query(logql, limit=int(limit), datasource_uid=datasource_uid),
        parameters={"type": "object", "properties": {"logql": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["logql"]},
    ))
    registry.register(ToolSpec(
        name="alert_rules",
        description="List Grafana alert rules (read-only).",
        tool_class=shield.READ,
        group="observability",
        fn=lambda: grafana.alert_rules(),
    ))


def describe_tools(registry: ToolRegistry) -> list[dict[str, Any]]:
    return [
        {"name": name, "class": spec.tool_class, "group": spec.group, "risk": spec.risk}
        for name in sorted(registry.all_names())
        for spec in (registry.get(name),)
    ]
