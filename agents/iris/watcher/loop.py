"""Parallel watcher sweep: each PR runs in its own worker thread with its own SQLite connection."""
from __future__ import annotations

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
        rows = conn.execute("SELECT DISTINCT repo, pr_number, head_sha FROM review_findings").fetchall()
        ev_rows = conn.execute(
            "SELECT payload FROM events WHERE kind = 'pr_reviewed' ORDER BY rowid DESC LIMIT 500"
        ).fetchall()
    finally:
        conn.close()

    import json

    reviewed_heads: dict[str, set[str]] = {}
    reviewed_pairs: dict[str, set[tuple[int, str]]] = {}
    for repo, num, sha in rows:
        reviewed_heads.setdefault(str(repo), set()).add(str(sha))
        reviewed_pairs.setdefault(str(repo), set()).add((int(num), str(sha)))
    for (raw,) in ev_rows:
        d = json.loads(raw or "{}")
        r, n, s = d.get("repo"), d.get("pr_number"), d.get("head_sha")
        if r and n and s:
            reviewed_heads.setdefault(str(r), set()).add(str(s))
            reviewed_pairs.setdefault(str(r), set()).add((int(n), str(s)))

    jobs: list[tuple[str, dict[str, Any], bool]] = []
    for repo in repos:
        for pr in list_open_prs(repo):
            ok, _ = should_review_pr(
                pr,
                review_drafts=review_drafts,
                reviewed_heads=frozenset(reviewed_heads.get(repo, set())),
            )
            if ok:
                jobs.append((repo, pr, False))
        if review_post_merge and list_merged_prs is not None:
            for mpr in detect_post_merge_prs(list_merged_prs(repo), reviewed_pairs.get(repo, set())):
                jobs.append((repo, mpr, True))

    if not jobs:
        return []

    def _worker(job: tuple[str, dict[str, Any], bool]) -> dict[str, Any]:
        repo, pr, is_post_merge = job
        num = int(pr["number"])
        head_sha = str((pr.get("head") or {}).get("sha") or "")
        wconn = db.connect(db_path)
        try:
            return execute_pr_review(
                mem=Memory(wconn),
                repo=repo,
                pr=pr,
                diff=get_diff(repo, num),
                checks=get_checks(repo, head_sha) if head_sha else [],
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
            results.append(fut.result())
    return results
