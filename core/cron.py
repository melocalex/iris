"""Minimal dependency-free 5-field cron expression matcher (`min hour dom month dow`)."""
from __future__ import annotations

import datetime


def _match_field(expr: str, value: int, *, min_val: int, max_val: int) -> bool:
    for part in expr.split(","):
        part = part.strip()
        if part == "*":
            return True
        if part.startswith("*/"):
            step = int(part[2:])
            if step > 0 and (value - min_val) % step == 0:
                return True
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            step = 1
            if "/" in hi_s:
                hi_s, step_s = hi_s.split("/", 1)
                step = int(step_s)
            lo, hi = int(lo_s), int(hi_s)
            if lo <= value <= hi and (value - lo) % step == 0:
                return True
            continue
        if int(part) == value:
            return True
    return False


def matches_cron(expr: str, dt: datetime.datetime) -> bool:
    """Return True if UTC/local `dt` matches a standard 5-field cron expression (0=Sun..6=Sat)."""
    fields = expr.strip().split()
    if len(fields) != 5:
        raise ValueError(f"Expected 5-field cron expression, got {expr!r}")
    cron_dow = (dt.weekday() + 1) % 7
    return (
        _match_field(fields[0], dt.minute, min_val=0, max_val=59)
        and _match_field(fields[1], dt.hour, min_val=0, max_val=23)
        and _match_field(fields[2], dt.day, min_val=1, max_val=31)
        and _match_field(fields[3], dt.month, min_val=1, max_val=12)
        and _match_field(fields[4], cron_dow, min_val=0, max_val=6)
    )
