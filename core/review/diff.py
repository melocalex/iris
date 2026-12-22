"""RIGHT-side hunk content indexed by actual file coordinates."""

import ast
import re
from dataclasses import dataclass, field


@dataclass
class Patch:
    lines: dict[int, str] = field(default_factory=dict)
    added: set[int] = field(default_factory=set)
    removed_at: set[int] = field(default_factory=set)
    # Text of deleted lines, keyed by the RIGHT-side line the deletion sits before.
    removed: dict[int, list[str]] = field(default_factory=dict)


def git_path(header: str) -> str | None:
    match = re.fullmatch(r'diff --git (?:"a/(?:[^"\\]|\\.)*"|a/.+?) ("b/.*"|b/.+)', header.rstrip("\r"))
    if not match:
        return None
    path = match[1]
    if path.startswith('"'):
        try:
            path = ast.literal_eval("b" + path).decode("utf-8")
        except (ValueError, SyntaxError, UnicodeError):
            return None
    return path[2:]


def parse_patches(diff: str) -> dict[str, Patch]:
    patches = {}
    current = None
    number = None
    for raw in diff.split("\n"):
        if raw.startswith("diff --git "):
            path = git_path(raw)
            current = patches.setdefault(path, Patch()) if path else None
            number = None
        elif current is not None:
            if raw.startswith("@@ "):
                hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
                number = int(hunk[1]) if hunk else None
            elif number is not None:
                if raw.startswith((" ", "+")):
                    current.lines[number] = raw[1:].rstrip("\r")
                    if raw.startswith("+"):
                        current.added.add(number)
                    number += 1
                elif raw.startswith("-"):
                    current.removed_at.add(number)
                    current.removed.setdefault(number, []).append(raw[1:].rstrip("\r"))
    return patches
