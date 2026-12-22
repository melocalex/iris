"""Render structured ReviewResult objects into GitHub markdown and compact chat cards."""
from __future__ import annotations

from core import shield

from .schema import Finding, ReviewResult

VERDICT_LABELS = {
    "blocker": "Blocker",
    "nonblocking": "Nonblocking",
    "clean": "Clean",
    "inconclusive": "Inconclusive",
}


def _count_summary(review: ReviewResult) -> str:
    blockers = sum(1 for f in review.findings if f.severity == "blocker")
    fixes = sum(1 for f in review.findings if f.severity == "fix")
    suggestions = sum(1 for f in review.findings if f.severity == "suggestion")
    parts: list[str] = []
    if blockers:
        parts.append(f"{blockers} blocker{'s' if blockers != 1 else ''}")
    if fixes:
        parts.append(f"{fixes} fix{'es' if fixes != 1 else ''}")
    if suggestions:
        parts.append(f"{suggestions} suggestion{'s' if suggestions != 1 else ''}")
    if review.question:
        parts.append("1 question")
    if review.before_merge:
        parts.append(f"{len(review.before_merge)} before-merge check{'s' if len(review.before_merge) != 1 else ''}")
    return ", ".join(parts) if parts else "nothing to fix"


def _render_finding(f: Finding) -> str:
    lines = [f"**{f.id} · [{f.category}] {f.claim}** (`{f.severity}`)"]
    if f.mechanism:
        lines.append(f"- **Cause:** {f.mechanism}")
    if f.scenario:
        lines.append(f"- **Scenario:** {f.scenario}")
    if f.evidence:
        lines.append(f"- **Evidence:** `{f.evidence}`")
    if f.fix:
        lines.append(f"- **Fix:** {f.fix}")
    if f.analysis_limit:
        lines.append(f"- **Limit:** {f.analysis_limit}")
    return "\n".join(lines)


MAX_BODY_WITH_WALKTHROUGH = 50_000


def _render_walkthrough(entries: list[tuple[list[str], str]]) -> str:
    lines = []
    for files, change in entries:
        files = list(dict.fromkeys(files))
        names = ", ".join(f"`{f.replace('`', '')[-100:]}`" for f in files[:3])
        names += f" and {len(files) - 3} more" if files[3:] else ""
        lines.append(f"- {' '.join(names.split())}: {shield.disarm_title(shield.mask_pii(change))}")
    return "<details><summary>Walkthrough</summary>\n\n" + "\n".join(lines) + "\n\n</details>"


def render_github_review(review: ReviewResult, *, body_findings: list[Finding] | None = None) -> str:
    label = VERDICT_LABELS.get(review.verdict, "Inconclusive")
    sections = [f"**{label}** · {_count_summary(review)} · coverage {review.coverage}"]

    if review.summary:
        sections.append(review.summary)

    if review.prior_findings:
        prior_lines = ["**Prior findings**"]
        for p in review.prior_findings:
            ref = f" ({p.commit})" if p.commit else ""
            reason = f" {p.reason}" if p.reason else ""
            prior_lines.append(f"- **{p.id}** {p.status}{ref}: [{p.category}] {p.claim}.{reason}")
        sections.append("\n".join(prior_lines))

    shown = review.findings if body_findings is None else body_findings
    for f in shown:
        sections.append(_render_finding(f))

    if review.question:
        sections.append(f"**Question:** {review.question}")

    if review.before_merge:
        sections.append("**Before merge:**\n" + "\n".join(f"- {item}" for item in review.before_merge))

    if review.good:
        sections.append(f"**Good:** {review.good}")

    meta = [f"Coverage: {review.coverage}"]
    if review.coverage_notes:
        meta.append(f"not read: {', '.join(review.coverage_notes)}")
    if review.review_notes:
        meta.append(f"notes: {', '.join(map(shield.disarm_title, review.review_notes))}")
    if review.capabilities:
        meta.append(f"capabilities: {', '.join(review.capabilities)}")
    if review.unmapped:
        meta.append(f"unmapped: {', '.join(review.unmapped)}")
    footer = f"<sub>{' · '.join(meta)}</sub>"
    if review.walkthrough:
        walkthrough = _render_walkthrough(review.walkthrough)
        # GitHub refuses a body that is too long. The findings matter more.
        if sum(map(len, (*sections, walkthrough, footer))) < MAX_BODY_WITH_WALKTHROUGH:
            sections.append(walkthrough)
    return "\n\n".join([*sections, footer])


def render_card_summary(repo: str, pr_number: int, title: str, review: ReviewResult, *, url: str = "") -> dict[str, str]:
    color_map = {
        "blocker": "#E01E5A",
        "nonblocking": "#ECB22E",
        "clean": "#2EB67D",
        "inconclusive": "#64748B",
    }
    headline = review.summary or (review.findings[0].claim if review.findings else "No issues found.")
    text = f"*{VERDICT_LABELS.get(review.verdict, 'Inconclusive')}:* {headline}"
    if url:
        text += f"\n<{url}|View review on {repo}#{pr_number}>"
    return {
        "title": f"{repo}#{pr_number} · {title}",
        "text": text,
        "footer": f"{_count_summary(review)} · coverage {review.coverage}",
        "color": color_map.get(review.verdict, "#64748B"),
    }
