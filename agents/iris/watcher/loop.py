"""Parallel watcher sweep: each PR runs in its own worker thread with its own SQLite connection."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from core import db
from core.memory import Memory

from .discovery import detect_post_merge_prs, should_review_pr
from .review_runner import execute_pr_review


def run_watch_sweep(
    *,
    db_path: str | Path,
    repos: list[str],
    list_open_prs: Callable[[str], list[dict[str, Any]]],
    get_diff: Callable[[str, int], str],
    verify_head: Callable[[str, int, str], int | None] | None = None,
    get_checks: Callable[[str, str], list[dict[str, Any]]],
    reviewer_prompt: str,
    list_merged_prs: Callable[[str], list[dict[str, Any]]] | None = None,
    max_workers: int = 3,
    review_drafts: bool = False,
    review_post_merge: bool = True,
    **runner_kwargs: Any,
) -> list[dict[str, Any]]:
    """Run one parallel watcher cycle across `repos`, isolating SQLite connections per worker thread."""
    conn = db.connect(db_path)
    try:
        retries = {}
        reviewed_pairs: dict[str, set[tuple[int, str]]] = {}
        for kind, raw in conn.execute("SELECT kind, payload FROM events WHERE kind IN ('pr_reviewed','review_retry')"):
            d = json.loads(raw)
            if d.get("repo") and d.get("pr_number") and d.get("head_sha"):
                if kind == "review_retry":
                    key = (d["repo"], int(d["pr_number"]), d["head_sha"])
                    retries[key] = retries.get(key, 0) + 1
                    continue
                reviewed_pairs.setdefault(d["repo"], set()).add((int(d["pr_number"]), d["head_sha"]))
    finally:
        conn.close()

    jobs: list[tuple[str, dict[str, Any], bool]] = []
    for repo in repos:
        for pr in list_open_prs(repo):
            if (int(pr["number"]), (pr.get("head") or {}).get("sha")) in reviewed_pairs.get(repo, set()):
                continue
            ok, _ = should_review_pr(
                pr,
                review_drafts=review_drafts,
            )
            if ok:
                jobs.append((repo, pr, False))
        if review_post_merge and list_merged_prs is not None:
            for mpr in detect_post_merge_prs(list_merged_prs(repo), reviewed_pairs.get(repo, set())):
                jobs.append((repo, mpr, True))

    if not jobs:
        return []

    def _worker(job: tuple[str, dict[str, Any], bool]) -> dict[str, Any] | None:
        repo, pr, is_post_merge = job
        num = int(pr["number"])
        head_sha = str((pr.get("head") or {}).get("sha") or "")
        wconn = db.connect(db_path)
        try:
            checks = get_checks(repo, head_sha) if head_sha else []
            if verify_head and not is_post_merge and any(not c.get("conclusion") for c in checks):
                return None  # Rediscover after CI completes, without spending model tokens.
            diff = get_diff(repo, num)
            if verify_head:
                expected = verify_head(repo, num, head_sha)
                if not diff.startswith("diff --git "):
                    raise ValueError("Missing PR diff")
                if expected is not None and sum(s.startswith("diff --git ") for s in diff.split("\n")) != expected:
                    raise ValueError("Incomplete PR file list")
            return execute_pr_review(
                mem=Memory(wconn),
                retry_attempt=1 + retries.get((repo, num, head_sha), 0) if verify_head else 0,
                repo=repo,
                pr=pr,
                diff=diff,
                checks=checks,
                reviewer_prompt=reviewer_prompt,
                is_post_merge=is_post_merge,
                **runner_kwargs,
            )
        finally:
            wconn.close()

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        futs = [pool.submit(_worker, job) for job in jobs]
        for fut in as_completed(futs):
            result = fut.result()
            if result is not None:
                results.append(result)
    return results
