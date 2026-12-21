"""GitHub read/write tool implementations registered on a ToolRegistry with Shield classes."""
from __future__ import annotations

from typing import Any

from .. import shield
from ..github_app import GitHubApp
from .registry import ToolRegistry


def register_github_tools(registry: ToolRegistry, github: GitHubApp) -> None:
    """Attach read-first GitHub tools (never registers a merge tool)."""
    registry.register(_spec(
        "list_prs", "List open pull requests for a repository.", shield.READ,
        lambda repo, per_page=30: github.list_open_prs(repo, per_page=per_page),
        {"type": "object", "properties": {"repo": {"type": "string"}, "per_page": {"type": "integer"}}, "required": ["repo"]},
    ))
    registry.register(_spec(
        "get_pr", "Fetch metadata for a single pull request.", shield.READ,
        lambda repo, number: github.get_pr(repo, int(number)),
        {"type": "object", "properties": {"repo": {"type": "string"}, "number": {"type": "integer"}}, "required": ["repo", "number"]},
    ))
    registry.register(_spec(
        "get_pr_diff", "Fetch unified diff for a pull request.", shield.READ,
        lambda repo, number: github.get_pr_diff(repo, int(number)),
        {"type": "object", "properties": {"repo": {"type": "string"}, "number": {"type": "integer"}}, "required": ["repo", "number"]},
    ))
    registry.register(_spec(
        "get_pr_commits", "List commits belonging to a pull request.", shield.READ,
        lambda repo, number: github.get_pr_commits(repo, int(number)),
        {"type": "object", "properties": {"repo": {"type": "string"}, "number": {"type": "integer"}}, "required": ["repo", "number"]},
    ))
    registry.register(_spec(
        "get_checks", "Read CI check-runs for a commit ref.", shield.READ,
        lambda repo, ref: github.get_checks(repo, ref),
        {"type": "object", "properties": {"repo": {"type": "string"}, "ref": {"type": "string"}}, "required": ["repo", "ref"]},
    ))
    registry.register(_spec(
        "comment_on_pr", "Post a COMMENT or REQUEST_CHANGES review on a PR (never self-approves).",
        shield.WRITE,
        lambda repo, number, commit_id, body, event="COMMENT", comments=None: github.post_review(
            repo,
            int(number),
            commit_id=commit_id,
            event="REQUEST_CHANGES" if event == "REQUEST_CHANGES" else "COMMENT",
            body=body,
            comments=comments,
        ),
        {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "number": {"type": "integer"},
                "commit_id": {"type": "string"},
                "body": {"type": "string"},
                "event": {"type": "string"},
            },
            "required": ["repo", "number", "commit_id", "body"],
        },
        risk="write",
    ))
    registry.register(_spec(
        "create_issue", "Create a GitHub issue in a repository.",
        shield.WRITE,
        lambda repo, title, body, labels=None: github.create_issue(repo, title=title, body=body, labels=labels),
        {
            "type": "object",
            "properties": {"repo": {"type": "string"}, "title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["repo", "title", "body"],
        },
        risk="write",
    ))
    registry.register(_spec(
        "open_release_pr", "Open a promotion PR (never merges).",
        shield.WRITE,
        lambda repo, head, base, title, body: github.open_release_pr(
            repo, head=head, base=base, title=title, body=body
        ),
        {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "head": {"type": "string"},
                "base": {"type": "string"},
                "title": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["repo", "head", "base", "title", "body"],
        },
        risk="write",
    ))


def _spec(
    name: str,
    description: str,
    tool_class: str,
    fn: Any,
    parameters: dict[str, Any],
    *,
    risk: str = "none",
):
    from .registry import ToolSpec

    return ToolSpec(
        name=name,
        description=description,
        tool_class=tool_class,
        fn=fn,
        group="github",
        risk=risk,
        parameters=parameters,
    )
