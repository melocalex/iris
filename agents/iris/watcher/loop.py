"""Parallel watcher sweep: each PR runs in its own worker thread with its own SQLite connection."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from core import db, shield
from core.memory import Memory

from . import conversation
from .discovery import detect_post_merge_prs, should_review_pr
from .. import status
from .review_runner import execute_pr_review, finish_review, review_key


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
    collect_comments: Callable[[str, list[dict[str, Any]], conversation.LastReviews], Any] | None = None,
    may_start: Callable[[], bool] | None = None,
    **runner_kwargs: Any,
) -> list[dict[str, Any]]:
    """Run one parallel watcher cycle across `repos`, isolating SQLite connections per worker thread."""
    conn = db.connect(db_path)
    try:
        retries = {}
        reviewed_pairs: dict[str, set[tuple[int, str]]] = {}
        last_reviews: dict[str, conversation.LastReviews] = {}
        served: dict[tuple[str, int, str], int] = {}  # review requests that a finished review has answered
        for kind, ts, raw in conn.execute(
            "SELECT kind, ts, payload FROM events WHERE kind IN ('pr_reviewed','review_retry') ORDER BY rowid"
        ):
            d = json.loads(raw)
            if d.get("repo") and d.get("pr_number") and d.get("head_sha"):
                if kind == "review_retry":
                    key = (d["repo"], int(d["pr_number"]), d["head_sha"])
                    retries[key] = retries.get(key, 0) + 1
                    continue
                pair = (int(d["pr_number"]), d["head_sha"])
                reviewed_pairs.setdefault(d["repo"], set()).add(pair)
                # A clean review leaves nothing to discuss, and its approval request must stay the last word.
                open_reviews = last_reviews.setdefault(d["repo"], {})
                open_reviews.pop(pair, None)
                if d.get("verdict") != "clean":
                    open_reviews[pair] = ts
                served[(d["repo"], *pair)] = int(d.get("round") or 0)
    finally:
        conn.close()

    jobs: list[tuple[str, dict[str, Any], bool, list[dict[str, Any]]]] = []
    for repo in repos:
        open_prs = list_open_prs(repo)
        requests: dict[tuple[int, str], list[dict[str, Any]]] = {}
        if collect_comments is not None:
            collect_comments(repo, open_prs, last_reviews.get(repo, {}))
            conn = db.connect(db_path)
            try:
                requests = conversation.load_requests(conn, repo)
            finally:
                conn.close()
        for pr in open_prs:
            pair = (int(pr["number"]), str((pr.get("head") or {}).get("sha") or ""))
            asked = requests.get(pair, [])
            if pair in reviewed_pairs.get(repo, set()) and len(asked) <= served[(repo, *pair)]:
                continue
            ok, _ = should_review_pr(
                pr,
                review_drafts=review_drafts,
            )
            if ok:
                jobs.append((repo, pr, False, asked))
        if review_post_merge and list_merged_prs is not None:
            for mpr in detect_post_merge_prs(list_merged_prs(repo), reviewed_pairs.get(repo, set())):
                jobs.append((repo, mpr, True, []))

    if not jobs:
        return []

    def _worker(job: tuple[str, dict[str, Any], bool, list[dict[str, Any]]]) -> dict[str, Any] | None:
        repo, pr, is_post_merge, asked = job
        num = int(pr["number"])
        head_sha = str((pr.get("head") or {}).get("sha") or "")
        wconn = db.connect(db_path)
        try:
            checks = get_checks(repo, head_sha) if head_sha else []
            if verify_head and not is_post_merge and any(not c.get("conclusion") for c in checks):
                return None  # Rediscover after CI completes, without spending model tokens.
            ready = wconn.execute(
                "SELECT payload FROM events WHERE kind='review_ready' AND dedup_key=?",
                (review_key("ready", repo, num, head_sha, len(asked)),),
            ).fetchone()
            if ready and is_post_merge:
                # Already published before the merge. Do not post another comment or request approval.
                receipt = {**json.loads(ready[0]), "post_merge": True}
                finish_review(Memory(wconn), receipt, "")
                return receipt
            if ready:
                publish_status = runner_kwargs.get("set_status_fn")
                if not runner_kwargs.get("post_status") or not publish_status:
                    return None
                if verify_head:
                    verify_head(repo, num, head_sha)
                receipt = json.loads(ready[0])
                state, description = status.status_for_verdict(receipt["verdict"])
                if state == "success" and any(
                    str(c.get("conclusion")).lower() not in ("success", "neutral", "skipped") for c in checks
                ):
                    # A PR-level block, not an outage: withhold the green status and look again next
                    # sweep (CI may go green, or a new commit triggers a fresh review). Raising here
                    # would fail the whole sweep and keep /readyz unhealthy until the PR changes.
                    return {**receipt, "status_withheld": "ci_changed"}
                publish_status(repo, head_sha, status.STATUS_CONTEXT, state, description)
                prompt = finish_review(
                    Memory(wconn), receipt, shield.disarm_title(str(pr.get("title") or ""))
                )
                return {**receipt, "status_recovered": True, "approval_prompt": prompt}
            if may_start is not None and not may_start():
                return None  # Nothing is stored or posted, so a later sweep starts this review.
            diff = get_diff(repo, num)
            if verify_head:
                expected = verify_head(repo, num, head_sha)
                if not diff.startswith("diff --git "):
                    raise ValueError("Missing PR diff")
                if (
                    expected is not None
                    and sum(s.startswith("diff --git ") for s in diff.split("\n")) != expected
                ):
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
                review_round=len(asked),
                replies=[r for a in asked[served.get((repo, num, head_sha), 0):] for r in a["replies"]],
                **runner_kwargs,
            )
        finally:
            wconn.close()

    results: list[dict[str, Any]] = []
    errors: list[Exception] = []
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        futs = [pool.submit(_worker, job) for job in jobs]
        for fut in as_completed(futs):
            # One PR's failure must not drop the results (and metrics) of the others in the sweep.
            try:
                result = fut.result()
            except Exception as exc:  # noqa: BLE001 - collected and re-raised below
                errors.append(exc)
                continue
            if result is not None:
                results.append(result)
    if errors:
        raise WatchSweepError(results, errors)
    return results


class WatchSweepError(RuntimeError):
    """Some PRs in a sweep failed; `results` still holds every PR that completed."""

    def __init__(self, results: list[dict[str, Any]], errors: list[Exception]) -> None:
        self.results = results
        self.errors = errors
        super().__init__("; ".join(f"{type(e).__name__}: {e}" for e in errors))
