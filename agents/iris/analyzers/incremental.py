"""Match Python AST findings to changed statements and actual RIGHT-side lines."""

import ast
import textwrap

from core.review.diff import Patch
from .python_analyzer import analyze_python_source


def python_changes(path: str, patch: Patch, added: str, source: str | None, gaps: list):
    if not patch.lines:
        return analyze_python_source(path, textwrap.dedent(added))

    if source is not None:
        lines = source.split("\n")
        if any(n < 1 or n > len(lines) or lines[n - 1].rstrip("\r") != s for n, s in patch.lines.items()):
            gaps.append(f"{path}: source differs from diff")
            source = None
    chunks = []
    start = 1
    if source is not None:
        chunks.append((1, source))
    else:
        group = []
        for n, line in patch.lines.items():
            if group and n != start + len(group):
                chunks.append((start, textwrap.dedent("\n".join(group))))
                group = []
            if not group:
                start = n
            group.append(line)
        if group:
            chunks.append((start, textwrap.dedent("\n".join(group))))

    results = []
    for start, chunk in chunks:
        try:
            tree = ast.parse(chunk)
        except (SyntaxError, ValueError, RecursionError):
            gaps.append(f"{path}: Python parse incomplete near line {start}")
            # Run dedent/wrap + comment/string-aware fallback scanner instead of skipping the chunk silently.
            for item in analyze_python_source(path, chunk):
                if item.pop("coverage_gap", False):
                    continue
                line = start + item["line"] - 1
                end = start + item.pop("end_line", item["line"]) - 1
                changes = [n for n in patch.added if line <= n <= end]
                if changes or any(line < n <= end for n in patch.removed_at):
                    results.append({**item, "line": line, "file_line": min(changes, default=line)})
            continue
        for item in analyze_python_source(path, chunk, tree=tree):
            line = start + item["line"] - 1
            end = start + item.pop("end_line", item["line"]) - 1
            changes = [n for n in patch.added if line <= n <= end]
            # A deletion inside a multiline call can remove its timeout.
            if changes or any(line < n <= end for n in patch.removed_at):
                results.append({**item, "line": line, "file_line": min(changes, default=line)})
    return results
