"""Per-PR review pipeline: Stage 0 preflight -> configurable review layers (OCR / LLM / deep audit) -> publish."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from core import engine, review, shield
from core.memory import Memory

from core.review_config import ReviewLayersConfig

from .. import approval, audit, preflight, status
from ..review_engines import FnEngine, LLMEngine, ReviewContext, ReviewEngine
from . import layers


def execute_pr_review(
    *,
    mem: Memory,
    repo: str,
    pr: dict[str, Any],
    diff: str,
    checks: list[dict[str, Any]],
    reviewer_prompt: str,
    review_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    adapter: engine.ModelAdapter | None = None,
    audit_fn: Callable[[str, int, str, list[str]], str] | None = None,
    post_review_fn: Callable[[str, int, str, str, str, list[dict[str, Any]]], Any] | None = None,
    set_status_fn: Callable[[str, str, str, str, str], Any] | None = None,
    post_reviews: bool = False,
    post_status: bool = False,
    is_post_merge: bool = False,
    custom_rules_path: Path | None = None,
    layers_config: ReviewLayersConfig | None = None,
    engines: dict[str, ReviewEngine] | None = None,
    clone: Path | None = None,
    retry_attempt: int = 0,
    diff_limit: int = 12_000,
    load_source: Callable[[str, str, str], str] | None = None,
) -> dict[str, Any]:
    """Run one complete deterministic PR review pipeline with its own SQLite connection."""
    pr_num = int(pr["number"])
    head_sha = str((pr.get("head") or {}).get("sha") or "")
    title = shield.disarm_title(str(pr.get("title") or ""))
    body = str(pr.get("body") or "")

    # Stage 0: structural preflight (SQL statement parser, Python AST, JS/TS scanner)
    stage0 = preflight.analyze_pr(
        diff, body=body, checks=checks, diff_limit=diff_limit, custom_rules_path=custom_rules_path,
        load_source=(lambda path: load_source(repo, head_sha, path)) if load_source else None,
    )
    touched = set(stage0["touched_files"])
    diff_lines = sum(
        1 for ln in (diff or "").splitlines() if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
    )

    if post_status and set_status_fn and not is_post_merge:
        set_status_fn(repo, head_sha, status.STATUS_CONTEXT, "pending", "Iris review in progress.")

    # Optional deep audit trigger (whole-token matching only)
    reasons = audit.audit_reasons(list(touched), diff_lines=diff_lines)
    audit_note = ""
    if reasons and audit_fn is not None:
        audit_note = audit_fn(repo, pr_num, head_sha, reasons)

    # Review generation via custom/OCR function or native LLM adapter
    nonce = shield.new_nonce()
    fenced_body = shield.fence(body, nonce, provenance=shield.Provenance("github:body", True, ref=f"{repo}#{pr_num}"))
    fenced_diff = shield.fence(
        stage0["prioritized_diff"], nonce, provenance=shield.Provenance("github:diff", True, ref=f"{repo}#{pr_num}")
    )
    fenced_alerts = shield.fence(
        json.dumps(stage0["alerts"], ensure_ascii=False), nonce, provenance=shield.Provenance("github:alerts", True)
    )
    prompt = (
        f"Review pull request {repo}#{pr_num} ({title}) at commit `{head_sha[:7]}`.\n"
        f"Stage 0 structural alerts: {fenced_alerts}\n"
        + (f"Deep audit notes:\n{audit_note}\n" if audit_note else "")
        + f"\nPR description:\n{fenced_body}\n\nPrioritized diff:\n{fenced_diff}\n\n"
        "For each blocker, set path and RIGHT-side line and copy the exact added source line into evidence (without +). "
        "Respond ONLY with valid JSON matching keys: coverage, coverage_notes, summary, findings, "
        "question, before_merge, good, capabilities, unmapped."
    )

    ctx = ReviewContext(
        repo=repo,
        pr_number=pr_num,
        head_sha=head_sha,
        title=title,
        body=body,
        diff=diff,
        prompt=prompt,
        reviewer_prompt=reviewer_prompt,
        nonce=nonce,
        stage0=stage0,
        base_sha=str((pr.get("base") or {}).get("sha") or ""),
        fetch_ref=f"pull/{pr_num}/head",
        clone=clone,
    )
    single: ReviewEngine | None = None
    if review_fn is not None:
        single = FnEngine(review_fn, name="llm")
    elif adapter is not None:
        single = LLMEngine(adapter)

    if layers_config is not None:
        # Layered mode: Stage 0 always ran above; optional layers come from config, repo, paths and risk.
        available = dict(engines or {})
        if single is not None:
            available.setdefault("llm", single)
        plan = layers.plan_layers(layers_config, repo=repo, touched_files=touched, risk_reasons=reasons)
        raw_result = layers.run_layers(plan, available, ctx)
    elif single is not None:
        raw_result = single.review(ctx)
    else:
        raise ValueError("Either review_fn, adapter, or layers_config must be provided")

    # Stage 0 alerts and diff truncation are merged in code: the model cannot drop or override them.
    validated = review.validate_review_dict(
        raw_result,
        touched_files=touched or None,
        stage0_alerts=stage0["alerts"],
        diff=diff,
        coverage_gaps=tuple(stage0["coverage_gaps"]),
        diff_truncated=bool(stage0.get("diff_truncated")),
    )
    commentable = review.parse_commentable_lines(diff)
    inline_comments, body_only = review.build_inline_comments(validated.findings, commentable)
    markdown = review.render_github_review(validated, body_findings=body_only)

    # Post-merge reviews always use COMMENT (never REQUEST_CHANGES on an already merged PR)
    if is_post_merge:
        gh_event = "COMMENT"
    else:
        gh_event = "REQUEST_CHANGES" if validated.verdict == "blocker" else "COMMENT"

    # Transient engine errors should not permanently consume this head or duplicate public reviews.
    if (layers_config is not None and raw_result.get("layer_failed")
            and validated.verdict == "inconclusive" and retry_attempt in (1, 2)):
        mem.event("review_retry", {"repo": repo, "pr_number": pr_num, "head_sha": head_sha},
                  dedup_key=f"retry:{repo}#{pr_num}:{head_sha}:{retry_attempt}")
        return {"repo": repo, "pr_number": pr_num, "head_sha": head_sha,
                "verdict": "retry", "stage0_alerts": len(stage0["alerts"])}

    if post_reviews and post_review_fn is not None:
        post_review_fn(repo, pr_num, head_sha, gh_event, markdown, inline_comments)

    if post_status and set_status_fn and not is_post_merge:
        state, desc = status.status_for_verdict(validated.verdict, summary=validated.summary)
        set_status_fn(repo, head_sha, status.STATUS_CONTEXT, state, desc)

    mem.record_findings(
        repo,
        pr_num,
        head_sha,
        [
            {
                "id": f.id,
                "severity": f.severity,
                "category": f.category,
                "path": f.path,
                "line": f.line,
                "claim": f.claim,
            }
            for f in validated.findings
        ],
    )
    mem.event(
        "pr_reviewed",
        {
            "repo": repo,
            "pr_number": pr_num,
            "head_sha": head_sha,
            "verdict": validated.verdict,
            "event": gh_event,
            "post_merge": is_post_merge,
            "finding_count": len(validated.findings),
            "stage0_alerts": len(stage0["alerts"]),
        },
        actor="watcher",
        source_type="github:review",
        dedup_key=f"review:{repo}#{pr_num}:{head_sha}",
    )

    approval_msg = ""
    if not is_post_merge and validated.verdict == "clean":
        approval_msg = approval.request_operator_approval(
            mem,
            repo=repo,
            pr_number=pr_num,
            head_sha=head_sha,
            title=title,
            action="approve",
            operator_channel="operator_dm",
        )

    return {
        "repo": repo,
        "pr_number": pr_num,
        "head_sha": head_sha,
        "verdict": validated.verdict,
        "event": gh_event,
        "post_merge": is_post_merge,
        "inline_count": len(inline_comments),
        "stage0_alerts": len(stage0["alerts"]),
        "markdown": markdown,
        "card": review.render_card_summary(repo, pr_num, title, validated),
        "approval_prompt": approval_msg,
    }
