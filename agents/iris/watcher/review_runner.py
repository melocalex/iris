"""Per-PR review pipeline: Stage 0 preflight -> configurable review layers (OCR / LLM / deep audit) -> publish."""

from __future__ import annotations

import json
from collections import Counter
from copy import copy
from pathlib import Path
from typing import Any, Callable

from core import engine, review, shield
from core.memory import Memory
from core.repo_reader import RepoReader

from core.review.schema import NOTES_PROMPT
from core.review_config import LinterConfig, ReviewLayersConfig

from .. import approval, audit, feedback, preferences, preflight, status
from ..review_engines import FnEngine, LLMEngine, ReviewContext, ReviewEngine
from . import conversation, followup, layers
from .batches import plan_batches
from .routing import risk_class


WALKTHROUGH_PROMPT = (
    ", walkthrough. `walkthrough` describes the change for a person who has not read it: a list of at most 10 "
    "objects with `files` (paths of this PR that change together) and `change` (at most 20 words)."
)


def review_key(kind: str, repo: str, number: int, head_sha: str, review_round: int) -> str:
    """Dedup key of one review. Each review request for the same commit starts a new round."""
    return f"{kind}:{repo}#{number}:{head_sha}" + (f":{review_round}" if review_round else "")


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
    linters: tuple[LinterConfig, ...] = (),
    walkthrough: bool = False,
    layers_config: ReviewLayersConfig | None = None,
    engines: dict[str, ReviewEngine] | None = None,
    clone: Path | None = None,
    retry_attempt: int = 0,
    max_batches: int = 1,
    diff_limit: int = 12_000,
    load_source: Callable[[str, str, str], str] | None = None,
    open_repo: Callable[[str, str], RepoReader] | None = None,
    review_round: int = 0,
    replies: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one complete deterministic PR review pipeline with its own SQLite connection."""
    pr_num = int(pr["number"])
    head_sha = str((pr.get("head") or {}).get("sha") or "")
    title = shield.disarm_title(str(pr.get("title") or ""))
    body = str(pr.get("body") or "")

    # Stage 0: structural preflight (SQL statement parser, Python AST, JS/TS scanner)
    stage0 = preflight.analyze_pr(
        diff,
        repo=repo,
        body=body,
        checks=checks,
        diff_limit=diff_limit,
        custom_rules_path=custom_rules_path,
        linters=linters,
        load_source=(lambda path: load_source(repo, head_sha, path)) if load_source else None,
    )
    touched = set(stage0["touched_files"])
    diff_lines = sum(
        1
        for ln in (diff or "").splitlines()
        if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
    )

    if post_status and set_status_fn and not is_post_merge:
        set_status_fn(repo, head_sha, status.STATUS_CONTEXT, "pending", "Iris review in progress.")

    # Optional deep audit trigger (whole-token matching only)
    reasons = audit.audit_reasons(list(touched), diff_lines=diff_lines)
    if any(a.get("category") == "cross-repo" for a in stage0["alerts"]):
        reasons.append("consumer_contract")
    stage0["risk"] = risk_class(stage0, reasons)
    audit_note = ""
    if reasons and audit_fn is not None:
        audit_note = audit_fn(repo, pr_num, head_sha, reasons)

    priors = mem.open_findings(repo, pr_num, limit=followup.MAX_PRIORS + 1)
    team = preferences.active(mem.conn, repo)

    # Review generation via custom/OCR function or native LLM adapter
    def context(content: str, scope: str = "") -> ReviewContext:
        nonce = shield.new_nonce()
        fenced_body = shield.fence(
            body, nonce, provenance=shield.Provenance("github:body", True, ref=f"{repo}#{pr_num}")
        )
        fenced_diff = shield.fence(
            content, nonce, provenance=shield.Provenance("github:diff", True, ref=f"{repo}#{pr_num}")
        )
        fenced_alerts = shield.fence(
            json.dumps(stage0["alerts"], ensure_ascii=False),
            nonce,
            provenance=shield.Provenance("github:alerts", True),
        )
        prior_block, prior_ids = followup.prompt_block(priors, diff, content if scope else diff, nonce)
        prior_block += conversation.reply_block(replies or [], nonce)
        team_block = preferences.prompt_block(team, nonce)
        prompt = (
            scope + f"Review pull request {repo}#{pr_num} ({title}) at commit `{head_sha[:7]}`.\n"
            f"Stage 0 structural alerts: {fenced_alerts}\n"
            + (f"Deep audit notes:\n{audit_note}\n" if audit_note else "")
            + f"\nPR description:\n{fenced_body}\n\nPrioritized diff:\n{fenced_diff}\n{prior_block}{team_block}\n"
            "For each finding, set id, severity (blocker | fix | suggestion), category, claim, mechanism, scenario, fix, "
            "path, RIGHT-side line, and evidence: the exact added source line (without +). "
            "When a replacement of exactly that one line fixes the problem, put the replacement in code_suggestion. "
            + NOTES_PROMPT
            + "Respond ONLY with valid JSON matching keys: coverage, coverage_notes, review_notes, summary, findings, "
            "question, before_merge, good, capabilities, unmapped" + (", prior_findings" if prior_block else "")
            + (WALKTHROUGH_PROMPT if walkthrough else ".")
        )

        return ReviewContext(
            repo=repo,
            pr_number=pr_num,
            head_sha=head_sha,
            title=title,
            body=body,
            diff=content if scope else diff,
            prompt=prompt,
            reviewer_prompt=reviewer_prompt,
            nonce=nonce,
            stage0={**stage0, "prioritized_diff": content, "diff_truncated": False} if scope else stage0,
            base_sha=str((pr.get("base") or {}).get("sha") or ""),
            fetch_ref=f"pull/{pr_num}/head",
            clone=clone,
            open_repo=(lambda: open_repo(repo, head_sha)) if open_repo else None,
            prior_ids=prior_ids,
        )

    ctx = context(stage0["prioritized_diff"])
    batches = []
    single: ReviewEngine | None = None
    if review_fn is not None:
        single = FnEngine(review_fn, name="llm")
    elif adapter is not None:
        single = LLMEngine(adapter)

    if layers_config is not None or (max_batches > 1 and single is not None):
        # Layered mode: Stage 0 always ran above; optional layers come from config, repo, paths and risk.
        available = dict(engines or {})
        if single is not None:
            available.setdefault("llm", single)
        plan = layers.plan_layers(
            layers_config or ReviewLayersConfig(), repo=repo, touched_files=touched, risk_reasons=reasons
        )
        if stage0["diff_truncated"] and plan.layers == ("llm",) and "llm" in available:
            parts = plan_batches(diff, diff_limit, max_batches)
            batches = [
                context(part, f"Batch {i} of {len(parts)}. Report coverage for this batch only. ")
                for i, part in enumerate(parts, 1)
            ]
        raw_result = layers.run_layers(plan, available, ctx, batches=batches)
        if batches:
            raw_result["summary"] = (
                f"Native review split across {len(batches)} batches. See findings and coverage."
            )

    elif single is not None:
        raw_result = single.review(ctx)
    else:
        raise ValueError("Either review_fn, adapter, or layers_config must be provided")

    too_many = ("More open findings than one review can follow up",) if len(priors) > followup.MAX_PRIORS else ()
    # Stage 0 alerts and diff truncation are merged in code: the model cannot drop or override them.
    validated = review.validate_review_dict(
        raw_result,
        touched_files=touched or None,
        stage0_alerts=stage0["alerts"],
        diff=diff,
        coverage_gaps=(*stage0["coverage_gaps"], *too_many),
        diff_truncated=stage0["diff_truncated"] and not batches,
        walkthrough=walkthrough,
        preferences=team,
    )
    follow = followup.follow_up(
        validated, priors, mem.finding_ids(repo, pr_num), diff, head_sha, same_commit=review_round > 0
    )
    validated = follow.review
    carried = {id(f) for f in follow.carried}
    visible, fingerprints = feedback.apply_feedback(mem.conn, repo, validated, diff, pr_num)
    repeated = len(validated.findings) - len(visible)
    visible = preferences.visible(visible, team)
    hidden = len(validated.findings) - len(visible)
    shown = {id(f) for f in visible}
    commentable = review.parse_commentable_lines(diff)
    # A carried finding already has a comment on the PR. The "Prior findings" list shows its state.
    # Stage 0 finds the same problem again on each commit. Comment again only when there are more of them.
    reported = mem.last_reported(repo, pr_num)
    now = Counter((f.path, f.claim) for f in visible if f.deterministic and f.path)
    repeats = [
        f for f in visible if f.deterministic and f.path and now[f.path, f.claim] <= reported.get((f.path, f.claim), 0)
    ]
    known = carried | {id(f) for f in repeats}
    inline_comments, body_only = review.build_inline_comments(
        [f for f in visible if id(f) not in known], commentable
    )
    body_only += repeats
    display = copy(validated)
    display.findings = visible
    hidden_notes = []
    if repeated:
        hidden_notes.append(f"{repeated} repeated advisory finding(s) hidden by earlier feedback.")
    if team:
        hidden_notes.append(
            f"Team preferences for this repository: {', '.join(team)}. "
            f"They hide {hidden - repeated} advisory finding(s) of this review."
        )
    # Append, never replace: the summary may describe a real blocker that is still shown.
    display.summary = "\n\n".join([s for s in (validated.summary, *hidden_notes) if s])
    markdown = review.render_github_review(display, body_findings=body_only)


    # Post-merge reviews always use COMMENT (never REQUEST_CHANGES on an already merged PR)
    if is_post_merge:
        gh_event = "COMMENT"
    else:
        gh_event = "REQUEST_CHANGES" if validated.verdict == "blocker" else "COMMENT"

    # Transient engine errors should not permanently consume this head or duplicate public reviews.
    if (
        layers_config is not None
        and raw_result.get("layer_failed")
        and validated.verdict == "inconclusive"
        and retry_attempt in (1, 2)
    ):
        mem.event(
            "review_retry",
            {"repo": repo, "pr_number": pr_num, "head_sha": head_sha},
            dedup_key=f"retry:{repo}#{pr_num}:{head_sha}:{retry_attempt}",
        )
        return {
            "repo": repo,
            "pr_number": pr_num,
            "head_sha": head_sha,
            "verdict": "retry",
            "stage0_alerts": len(stage0["alerts"]),
        }

    if post_reviews and post_review_fn is not None:
        post_review_fn(repo, pr_num, head_sha, gh_event, markdown, inline_comments)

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
                "digest": fingerprints.get(id(f)),
                "hidden": id(f) not in shown,
                # Only a finding with stored evidence is followed up. One that the operator hid is not, and
                # neither is one that cites `path:line`: that text cannot show when the code changes.
                "evidence": (
                    f.evidence
                    if f.evidence
                    and id(f) in shown
                    and not f.deterministic
                    and f.evidence != f"{f.path}:{f.line}"
                    else None
                ),
            }
            for f in validated.findings
            if id(f) not in carried
        ],
        closed=follow.closed,
    )
    receipt = {
        "repo": repo,
        "pr_number": pr_num,
        "head_sha": head_sha,
        "round": review_round,
        "verdict": validated.verdict,
        "event": gh_event,
        "post_merge": is_post_merge,
        "risk": stage0["risk"],
        "hidden_advisories": hidden,
        "native_batches": len(batches),
        "coverage": validated.coverage,
        "finding_count": len(validated.findings),
        "stage0_alerts": len(stage0["alerts"]),
    }
    if post_status and set_status_fn and not is_post_merge:
        # Persist the completed review before the separate status write. A failed status
        # can then be retried without running the model or posting a second review.
        mem.event(
            "review_ready",
            receipt,
            actor="watcher",
            source_type="github:review",
            dedup_key=review_key("ready", repo, pr_num, head_sha, review_round),
        )
        # The commit status describes the verdict itself, not the hidden-advisory note.
        state, desc = status.status_for_verdict(validated.verdict, summary=validated.summary)
        set_status_fn(repo, head_sha, status.STATUS_CONTEXT, state, desc)

    approval_msg = finish_review(mem, receipt, title)
    return {
        "repo": repo,
        "pr_number": pr_num,
        "head_sha": head_sha,
        "verdict": validated.verdict,
        "event": gh_event,
        "post_merge": is_post_merge,
        "risk": stage0["risk"],
        "hidden_advisories": hidden,
        "native_batches": len(batches),
        "coverage": validated.coverage,
        "inline_count": len(inline_comments),
        "prior_states": [p.status for p in validated.prior_findings],
        "stage0_alerts": len(stage0["alerts"]),
        "markdown": markdown,
        "card": review.render_card_summary(repo, pr_num, title, display),
        "approval_prompt": approval_msg,
    }


def finish_review(mem: Memory, receipt: dict[str, Any], title: str) -> str:
    repo, pr_num, head_sha = receipt["repo"], receipt["pr_number"], receipt["head_sha"]
    mem.event(
        "pr_reviewed",
        receipt,
        actor="watcher",
        source_type="github:review",
        dedup_key=review_key("review", repo, pr_num, head_sha, int(receipt.get("round") or 0)),
    )
    if not receipt["post_merge"] and receipt["verdict"] == "clean":
        return approval.request_operator_approval(
            mem,
            repo=repo,
            pr_number=pr_num,
            head_sha=head_sha,
            title=title,
            action="approve",
            operator_channel="operator_dm",
        )
    return ""
