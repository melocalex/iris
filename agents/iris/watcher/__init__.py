"""Modular PR watcher package (replaces the monolithic watch script)."""

from .discovery import detect_post_merge_prs, resolve_app_author, should_review_pr
from .loop import run_watch_sweep
from .review_runner import execute_pr_review

__all__ = [
    "detect_post_merge_prs",
    "execute_pr_review",
    "resolve_app_author",
    "run_watch_sweep",
    "should_review_pr",
]
