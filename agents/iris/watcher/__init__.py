"""Modular PR watcher package (replaces the 2,931-line monolith)."""

from .discovery import detect_post_merge_prs, resolve_app_author, should_review_pr

__all__ = ["detect_post_merge_prs", "resolve_app_author", "should_review_pr"]
