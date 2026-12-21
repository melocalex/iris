"""Parse unified diff hunks and anchor inline PR review comments onto exact RIGHT-side lines."""
from __future__ import annotations

import re
from typing import Any

from .schema import Finding

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_commentable_lines(diff: str) -> dict[str, set[int]]:
    """Map each file path in a unified diff to the RIGHT-side line numbers visible in hunks."""
    lines_by_file: dict[str, set[int]] = {}
    current_path: str | None = None
    new_line = 0
    in_hunk = False

    for raw in (diff or "").splitlines():
        if raw.startswith("diff --git "):
            m = re.match(r"diff --git a/\S+ b/(\S+)", raw)
            current_path = m.group(1) if m else None
            in_hunk = False
            if current_path:
                lines_by_file.setdefault(current_path, set())
            continue
        if current_path is None:
            continue
        if raw.startswith("@@ "):
            hm = _HUNK_RE.match(raw)
            if hm:
                new_line = int(hm.group(1))
                in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            lines_by_file[current_path].add(new_line)
            new_line += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            continue
        elif raw.startswith(" "):
            lines_by_file[current_path].add(new_line)
            new_line += 1
    return lines_by_file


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
