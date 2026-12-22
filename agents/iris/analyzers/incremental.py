"""Match Python AST findings to changed statements and actual RIGHT-side lines."""

import ast
import textwrap

from core.review.diff import Patch
from .python_analyzer import PARSE_ERRORS, analyze_python_source


def python_changes(path: str, patch: Patch, added: str, source: str | None, gaps: list):
    if not patch.lines:
        return analyze_python_source(path, textwrap.dedent(added))

    if source is not None:
        lines = source.split("\n")
        if any(n < 1 or n > len(lines) or lines[n - 1].rstrip("\r") != s for n, s in patch.lines.items()):
            gaps.append(f"{path}: source differs from diff")
            source = None
    chunks = []
    if source is not None:
        chunks.append(list(enumerate(lines, start=1)))
    else:
        group = []
        for n, line in patch.lines.items():
            if group and n != group[-1][0] + 1:
                chunks.append(group)
                group = []
            group.append((n, line))
        if group:
            chunks.append(group)

    results = []
    for rows in chunks:
        # Python also ends a line at a lone CR; the diff does not. `numbers` holds the diff line of each Python line.
        parts = [(n, part) for n, row in rows for part in row.rstrip("\r").split("\r")]
        numbers = [n for n, _ in parts]
        chunk = "\n".join(part for _, part in parts)
        if source is None:
            chunk = textwrap.dedent(chunk)
        try:
            tree = ast.parse(chunk)
        except PARSE_ERRORS:
            gaps.append(f"{path}: Python parse incomplete near line {numbers[0]}")
            # Run dedent/wrap + comment/string-aware fallback scanner instead of skipping the chunk silently.
            for item in analyze_python_source(path, chunk):
                if item.pop("coverage_gap", False):
                    continue
                line = numbers[item["line"] - 1]
                end = numbers[item.pop("end_line", item["line"]) - 1]
                changes = [n for n in patch.added if line <= n <= end]
                if changes or any(line < n <= end for n in patch.removed_at):
                    results.append({**item, "line": line, "file_line": min(changes, default=line)})
            continue
        for item in analyze_python_source(path, chunk, tree=tree):
            line = numbers[item["line"] - 1]
            end = numbers[item.pop("end_line", item["line"]) - 1]
            changes = [n for n in patch.added if line <= n <= end]
            # A deletion inside a multiline call can remove its timeout.
            if changes or any(line < n <= end for n in patch.removed_at):
                results.append({**item, "line": line, "file_line": min(changes, default=line)})
    return results
