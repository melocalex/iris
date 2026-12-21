"""Plan a bounded native review without splitting hunks or dropping files."""

from __future__ import annotations

import re


def plan_batches(diff: str, limit: int, maximum: int) -> list[str]:
    """Return a lossless plan or [] to keep the single, explicitly truncated review.

    Preserve file order. Repeat file metadata only when a file crosses a batch
    boundary. Never divide an individual hunk, including its context.
    """
    if maximum <= 1 or len(diff) <= limit or len(diff) > limit * maximum:
        return []
    if not diff.startswith("diff --git "):
        return []
    batches = []
    current = ""
    for block in re.split(r"(?m)^(?=diff --git )", diff)[1:]:
        if len(block) <= limit:
            if len(current) + len(block) > limit:
                batches.append(current)
                current = ""
            current += block
        else:
            header, *hunks = re.split(r"(?m)^(?=@@ -\d+)", block)
            if not hunks:
                return []
            piece = header
            for hunk in hunks:
                if len(header) + len(hunk) > limit:
                    return []
                if len(current) + len(piece) + len(hunk) > limit:
                    batches.append(current + (piece if piece != header else ""))
                    current, piece = "", header
                piece += hunk
            current += piece
        if len(batches) >= maximum:
            return []
    return [*batches, current]
