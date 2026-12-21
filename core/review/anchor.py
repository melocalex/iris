"""Parse unified diff hunks and anchor inline PR review comments onto exact RIGHT-side lines."""
from __future__ import annotations

from typing import Any

from .schema import Finding
from .diff import parse_patches


def parse_commentable_lines(diff: str) -> dict[str, set[int]]:
    return {path: set(patch.lines) for path, patch in parse_patches(diff).items()}


def format_inline_body(finding: Finding) -> str:
    parts = [f"**{finding.id} · [{finding.category}] {finding.claim}** (`{finding.severity}`)"]
    if finding.scenario:
        parts.append(f"\n**Scenario:** {finding.scenario}")
    if finding.mechanism:
        parts.append(f"\n**Why:** {finding.mechanism}")
    if finding.fix:
        parts.append(f"\n**Fix:** {finding.fix}")
    if finding.code_suggestion:
        parts.append(f"\n```suggestion\n{finding.code_suggestion}\n```")
    return "\n".join(parts)


def build_inline_comments(
    findings: list[Finding],
    commentable: dict[str, set[int]],
    *,
    already_commented: set[tuple[str, int, str]] | None = None,
) -> tuple[list[dict[str, Any]], list[Finding]]:
    """Split findings into (inline GitHub comment payloads, findings remaining for the summary body)."""
    seen = already_commented or set()
    inline: list[dict[str, Any]] = []
    body_only: list[Finding] = []
    for f in findings:
        valid_lines = commentable.get(f.path or "", set())
        if f.path and f.line and f.line in valid_lines:
            key = (f.path, f.line, f.claim[:80])
            if key in seen:
                body_only.append(f)
                continue
            inline.append({
                "path": f.path,
                "line": f.line,
                "side": "RIGHT",
                "body": format_inline_body(f),
            })
        else:
            body_only.append(f)
    return inline, body_only
