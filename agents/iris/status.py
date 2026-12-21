"""Commit status gate (`iris/review`) and `@bot release <sha>: <reason>` parser."""
from __future__ import annotations

import re

STATUS_CONTEXT = "iris/review"

_RELEASE_CMD_RE = re.compile(
    r"^\s*@([A-Za-z0-9_\-\[\]]+)\s+release\s+([0-9a-fA-F]{7,40})\s*:\s*(.+?)\s*$",
    re.S,
)


def parse_release_command(
    text: str,
    *,
    bot_handle: str,
    comment_author: str,
    pr_author: str,
    app_on_behalf_of: str = "",
    allowed_logins: frozenset[str],
    head_sha: str,
    was_edited: bool = False,
    last_editor: str = "",
) -> tuple[bool, str, str]:
    """Validate an explicit `@iris release <sha>: <reason>` comment deterministically.

    Returns (accepted, reason_or_error, release_note).
    Security rules:
    - Never accepts author self-release (including real author behind app-opened PRs).
    - Rejects comments edited by anyone other than the original comment author (or unknown editor).
    - Requires SHA prefix (>= 7 hex chars) matching the current PR head.
    """
    m = _RELEASE_CMD_RE.match(text or "")
    if not m:
        return False, "not_a_release_command", ""
    handle, sha_prefix, note = m.group(1), m.group(2).lower(), m.group(3).strip()
    if handle.lower() != bot_handle.lower().lstrip("@"):
        return False, "wrong_bot_handle", ""
    if not note:
        return False, "Release reason cannot be empty.", ""
    if comment_author.lower() not in {x.lower() for x in allowed_logins}:
        return False, f"@{comment_author} is not authorized to release blocked PRs.", ""
    blocked_authors = {pr_author.lower()}
    if app_on_behalf_of:
        blocked_authors.add(app_on_behalf_of.lower())
    if comment_author.lower() in blocked_authors:
        return False, "PR authors cannot release their own PRs.", ""
    if was_edited and (not last_editor or last_editor.lower() != comment_author.lower()):
        return False, "Edited release comments are rejected unless edited solely by the original author.", ""
    if not head_sha.lower().startswith(sha_prefix):
        return False, f"Commit `{sha_prefix}` does not match current PR head `{head_sha[:7]}`.", ""
    return True, "ok", note


def status_for_verdict(verdict: str, *, summary: str = "") -> tuple[str, str]:
    """Map deterministic review verdict -> (GitHub commit status state, short description)."""
    if verdict == "blocker":
        return "failure", (summary or "Blocker found — resolve or release explicitly.")[:140]
    if verdict in ("clean", "nonblocking"):
        return "success", (summary or "No blockers found.")[:140]
    return "pending", (summary or "Review incomplete — partial coverage.")[:140]
