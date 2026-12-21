"""Offline Stage 0 replay of local GitHub merge commits. Outputs aggregates only."""

import argparse
from collections import Counter
import json
from math import ceil
from pathlib import Path
import re
import statistics
import subprocess
import time

from agents.iris.preflight import analyze_pr
from agents.iris.watcher.batches import plan_batches


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=60
    ).stdout.decode("utf-8", errors="replace")


def summarize(rows):
    latencies = sorted(r["ms"] for r in rows)
    labeled = [r for r in rows if isinstance(r.get("expected"), bool)]
    tp = sum(r["blocked"] and r["expected"] for r in labeled)
    positives = sum(r["expected"] for r in labeled)
    predicted = sum(r["blocked"] for r in labeled)
    return {
        "samples": len(rows),
        "blocked": sum(r["blocked"] for r in rows),
        "coverage_gaps": sum(r["gap"] for r in rows),
        "planned_native_calls": sum(r.get("calls", 1) for r in rows),
        "truncated": sum(r["truncated"] for r in rows),
        "p50_ms": round(statistics.median(latencies), 2) if rows else None,
        "p95_ms": round(latencies[ceil(len(rows) * 0.95) - 1], 2) if rows else None,
        "labeled": len(labeled),
        "false_blockers": predicted - tp if labeled else None,
        "precision": tp / predicted if predicted else None,
        "recall": tp / positives if positives else None,
    }


def replay(repos, limit, labels, diff_limit=12_000, max_batches=1):
    rows, counts = [], Counter()
    for repo in repos:
        commits = git(repo, "log", "--merges", "--grep=^Merge pull request #", "--format=%H %P %s")
        seen = set()
        for entry in commits.splitlines():
            match = re.match(r"^(\w+) (\w+) (\w+) Merge pull request #(\d+)\b", entry)
            if not match or match[4] in seen:
                continue
            seen.add(match[4])
            merge, base, head, _ = match.groups()
            diff = git(repo, "diff", "--no-ext-diff", "--no-textconv", f"{base}...{head}")
            start = time.perf_counter()
            result = analyze_pr(
                diff, diff_limit=diff_limit, load_source=lambda path: git(repo, "show", f"{head}:{path}")
            )
            batches = plan_batches(diff, diff_limit, max_batches) if result["diff_truncated"] else []
            rows.append(
                dict(
                    ms=(time.perf_counter() - start) * 1000,
                    blocked=result["has_blockers"],
                    gap=bool(result["coverage_gaps"]),
                    truncated=result["diff_truncated"] and not batches,
                    calls=len(batches) or 1,
                    expected=labels.get(merge),
                )
            )
            counts.update(a["category"] for a in result["alerts"])
            if len(seen) >= limit:
                break
    return {**summarize(rows), "alert_categories": dict(counts)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repos", type=Path, nargs="+")
    parser.add_argument("--limit", type=int, default=30, help="PRs per repository")
    parser.add_argument("--diff-limit", type=int, default=12_000)
    parser.add_argument("--max-batches", type=int, default=1)
    parser.add_argument("--labels", type=Path, help="JSON mapping full merge SHA to expected blocker boolean")
    args = parser.parse_args()
    labels = json.loads(args.labels.read_text()) if args.labels else {}
    print(json.dumps(replay(args.repos, args.limit, labels, args.diff_limit, args.max_batches), indent=2))
