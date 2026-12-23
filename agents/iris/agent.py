"""Iris agent definition: explicit tool allowlist, Shield policy, voice selector, and loops."""
from __future__ import annotations

from pathlib import Path

from core.agent import Agent, register
from core.shield import ShieldPolicy

HERE = Path(__file__).resolve().parent

PRODUCTION_TOOLS = frozenset({
    "grafana_map",
    "grafana_dashboards",
    "metrics_query",
    "logs_query",
    "alert_rules",
    "loki_labels",
})

LOCAL_EXEC_TOOLS = frozenset({"ask_claude"})
WEB_EGRESS_TOOLS = frozenset({"web_search", "web_fetch"})

IRIS_TOOLS = frozenset({
    # GitHub read
    "list_repos",
    "list_prs",
    "get_pr",
    "get_pr_diff",
    "get_pr_commits",
    "get_pr_reviews",
    "get_checks",
    "get_ci_failure",
    "list_workflow_runs",
    "get_run_jobs",
    "get_file",
    "list_dir",
    "search_code",
    "grep_code",
    "git_blame",
    "get_pr_for_commit",
    "compare",
    "search_issues",
    "get_issue",
    "list_branches",
    "list_releases",
    "blast_radius",
    "team_activity",
    "audit_pr",
    "how_i_review",
    "release_radar",
    "incident_xray",
    "design_review",
    "review_stats",
    # GitHub write (never includes merge)
    "comment_on_pr",
    "create_issue",
    "open_release_pr",
    "request_review",
    # Chat, web, local audit
    "thread_history",
    "channel_history",
    "post_to_channel",
    "send_file",
    "web_search",
    "web_fetch",
    "ask_claude",
    # Memory, RAG, reports, scheduling
    "recall",
    "remember",
    "commitments",
    "rag_search",
    "run_report",
    "schedule_reminder",
    "list_schedules",
    "cancel_schedule",
    "help",
    "llm_spend",
}) | PRODUCTION_TOOLS


def load_voice(name: str = "default") -> str:
    safe = "spicy" if name.strip().lower() == "spicy" else "default"
    return (HERE / "voices" / f"{safe}.md").read_text(encoding="utf-8")


def build_iris(voice: str = "default") -> Agent:
    persona = load_voice(voice)
    contract = (
        (HERE / "contract.md").read_text(encoding="utf-8")
        + "\n\n"
        + (HERE / "reviewer.md").read_text(encoding="utf-8")
    )
    return Agent(
        slug="iris",
        name="Iris",
        persona=persona,
        contract=contract,
        tools=IRIS_TOOLS,
        deny=frozenset(),
        shield=ShieldPolicy(
            public_profile=frozenset({"help"}),
            production_tools=PRODUCTION_TOOLS,
            local_exec_tools=LOCAL_EXEC_TOOLS,
            web_egress_tools=WEB_EGRESS_TOOLS,
        ),
        help_summary={
            "code_review": [
                "Review PRs with Six Lenses + Stage 0 structural preflight",
                "Run deep isolated Claude Code audits on high-risk diffs",
                "Explain CI failures, commit blast radius, and cross-repo consumers",
            ],
            "ops_and_reports": [
                "Read-only Grafana/Prometheus/Loki investigation (never modifies prod)",
                "Run deterministic scheduled or on-demand reports (`core/reports.py`)",
                "Open promotion PRs (never merges)",
            ],
            "limits": [
                "Never merges PRs, executes PR code, or edits repository files",
                "Never self-approves or dismisses REQUEST_CHANGES without an operator confirmation",
            ],
        },
        on_first_contact="I am Iris. I review pull requests line by line and help keep production boring. Ask `what can you do` for my scope.",
    )


IRIS = register(build_iris("default"))
