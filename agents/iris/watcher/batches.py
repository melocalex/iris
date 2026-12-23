"""Plan a bounded native review without dropping a line."""

from __future__ import annotations

import re

from core.pull_reader import split_hunk

MIN_ROOM = 1_000  # `split_hunk` needs space for the line `@@` and for a long line


def plan_batches(diff: str, limit: int, maximum: int) -> list[str]:
    """Return a lossless plan or [] to keep the single, explicitly truncated review.

    Preserve file order. Repeat file metadata only when a file crosses a batch
    boundary. Divide a hunk, between its lines, only when it alone is above the limit.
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
            piece, room = header, limit - len(header)
            if room < MIN_ROOM and any(len(hunk) > room for hunk in hunks):
                return []
            for hunk in [part for hunk in hunks for part in (split_hunk(hunk, room) if len(hunk) > room else [hunk])]:
                if len(current) + len(piece) + len(hunk) > limit:
                    batches.append(current + (piece if piece != header else ""))
                    current, piece = "", header
                piece += hunk
            current += piece
        if len(batches) >= maximum:
            return []
    return [*batches, current]
