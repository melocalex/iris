"""Follow the findings of one PR from commit to commit.

The model proposes a state for each open finding. Python decides it:
- A finding that the model does not mention stays open.
- A blocker stays a blocker while its quoted line is in the diff and the model does not say otherwise.
- "resolved" or "withdrawn" for a blocker counts only when the quoted line left the diff, in a new commit,
  and the review read the whole PR. Otherwise the result is `unconfirmed`. That makes coverage partial, so
  the PR can be neither green nor blocked on the word of the model alone.
- The same rule applies when the file left the PR: the author can rename it and edit the line in one commit.
- Unknown ids are ignored. For two answers about one id, the more careful one counts.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any

from core import shield
from core.review.diff import Patch, parse_patches
from core.review.schema import Finding, PriorStatus, ReviewResult

MAX_PRIORS = 50
_RANK = {"blocker": 0, "fix": 1, "suggestion": 2}
_CARE = {"resolved": 0, "withdrawn": 1, "kept": 2}


@dataclass
class FollowUp:
    review: ReviewResult  # includes the findings that stay open, so the verdict counts them
    carried: list[Finding]  # already on the PR: never posted inline again
    closed: dict[int, str]  # stored row id -> resolved | withdrawn


def _line_of(patch: Patch | None, evidence: str, near: int | None) -> int | None:
    """RIGHT-side line where the quoted text is now an added or deleted line, or None."""
    if patch is None or not evidence:
        return None
    found = [n for n in patch.added if patch.lines.get(n, "").strip() == evidence]
    found += [n for n, texts in patch.removed.items() if any(t.strip() == evidence for t in texts)]
    return min(found, key=lambda n: abs(n - (near or 0)), default=None)


def _locate(patches: dict[str, Patch], prior: dict[str, Any]) -> tuple[str | None, int | None]:
    """Where the quoted line is now. The author can rename a file, so look elsewhere when the path is gone."""
    path = prior["path"]
    if path is None or path in patches:
        return path, _line_of(patches.get(path), prior["evidence"], prior["line"])
    for other, patch in patches.items():
        line = _line_of(patch, prior["evidence"], prior["line"])
        if line is not None:
            return other, line
    return path, None


def prompt_block(
    priors: list[dict[str, Any]], diff: str, content: str, nonce: str
) -> tuple[str, frozenset[str]]:
    """Describe the open findings to the model, and return their ids. A batch gets only those it can judge."""
    whole = parse_patches(diff)
    part = whole if content == diff else parse_patches(content)
    rows = [
        {
            **{key: p[key] for key in ("id", "severity", "category", "path", "claim")},
            "quoted_line": p["evidence"][:300],
            "quoted_line_now": f"{path}:{line}" if line is not None else "not in the diff",
        }
        for p in priors
        for path, line in (_locate(whole, p),)
        if path in part or path not in whole
    ]
    if not rows:
        return "", frozenset()
    fenced = shield.fence(
        json.dumps(rows, ensure_ascii=False), nonce, provenance=shield.Provenance("review:prior", True)
    )
    text = (
        f"\nOpen findings from earlier commits of this PR:\n{fenced}\n"
        "Check each one against the current code. Add one entry for each to `prior_findings` with keys id, "
        "status (resolved | kept | withdrawn), and reason. Use `resolved` only when the code now prevents the "
        "failure, and `withdrawn` only when the finding was wrong. Do not repeat them in `findings`.\n"
    )
    return text, frozenset(row["id"] for row in rows)


def batch_answers(raw: Any, ids: frozenset[str]) -> list[dict[str, Any]]:
    """Answers of one batch about the findings that it received. As for a whole review, silence means `kept`."""
    answers = [p for p in raw or [] if isinstance(p, dict) and str(p.get("id")) in ids]
    answered = {str(p["id"]) for p in answers if str(p.get("status")).lower() in _CARE}
    return answers + [{"id": i, "status": "kept"} for i in sorted(ids - answered)]


def _same(finding: Finding, prior: dict[str, Any], path: str | None, line: int | None) -> bool:
    if finding.deterministic or finding.path != path or finding.category != prior["category"]:
        return False
    if finding.evidence == prior["evidence"]:
        return bool(finding.evidence) or finding.claim == prior["claim"]
    # Models number from A1 again in each answer. An id alone counts only after the quoted line is gone.
    return line is None and finding.id == prior["id"]


def _rename_new(findings: list[Finding], used_ids: set[str]) -> None:
    """Give a new finding a free id when an earlier finding of this PR already has its id."""
    used = used_ids | {f.id for f in findings if f.deterministic}
    numbers = [int(m[1]) for m in (re.fullmatch(r"A(\d{1,6})", i) for i in used | {f.id for f in findings}) if m]
    following = max(numbers, default=0) + 1
    for finding in findings:
        if not finding.deterministic and finding.id in used:
            finding.id = f"A{following}"
            following += 1


def _doubt(state: str, line: int | None, *, new_code: bool, complete: bool) -> str:
    """Why the proposed state of a blocker is not proven. Empty when it is."""
    if line is not None:
        return "" if state == "kept" else f"the review calls it {state}, but the quoted line did not change"
    if state == "kept":
        return "the quoted line changed, but the review does not confirm a fix"
    if not new_code:
        return f"the review calls it {state}, but there is no new commit"
    return "" if complete else f"the review calls it {state}, but it did not read the whole PR"


def follow_up(
    review: ReviewResult,
    priors: list[dict[str, Any]],
    used_ids: set[str],
    diff: str,
    head_sha: str,
    *,
    same_commit: bool = False,
) -> FollowUp:
    patches = parse_patches(diff)
    claims: dict[str, PriorStatus] = {}
    for claim in review.prior_findings:
        known = claims.get(claim.id)
        if claim.status in _CARE and (known is None or _CARE[claim.status] > _CARE[known.status]):
            claims[claim.id] = claim

    findings = list(review.findings)
    carried: list[Finding] = []
    states: list[PriorStatus] = []
    closed: dict[int, str] = {}
    notes = list(review.coverage_notes)
    replaced: list[tuple[PriorStatus, Finding]] = []

    for prior in priors:
        claim = claims.get(prior["id"])
        state = claim.status if claim else "kept"
        if same_commit and state == "resolved":
            state = "kept"  # nothing changed since the last review
        reason = claim.reason[:300] if claim else ""
        path, line = _locate(patches, prior)
        repeat = next((f for f in findings if _same(f, prior, path, line)), None)
        if repeat is not None:
            new, old = _RANK[repeat.severity], _RANK[prior["severity"]]
            if new < old or (new == old and repeat.evidence != prior["evidence"]):
                # The new report is at least as severe and quotes current code. It takes over.
                entry = PriorStatus(prior["id"], "replaced", prior["category"], prior["claim"])
                states.append(entry)
                replaced.append((entry, repeat))
                closed[prior["row_id"]] = "withdrawn"
                repeat.preference = ""  # a preference applies to new advice, and this one is already on the PR
                continue
            if repeat.evidence == prior["evidence"]:
                findings.remove(repeat)  # the same report again: the comment is already on the PR
                state = "kept"

        why = ""
        if prior["severity"] == "blocker":
            why = _doubt(state, line, new_code=not same_commit, complete=review.coverage == "complete")
        if why:
            notes.append(f"Blocker {prior['id']} from an earlier commit is unconfirmed: {why}.")
            states.append(PriorStatus(prior["id"], "unconfirmed", prior["category"], prior["claim"], reason))
            continue
        if state == "kept":
            kept = Finding(
                id=prior["id"], severity=prior["severity"], category=prior["category"], claim=prior["claim"],
                evidence=prior["evidence"], path=path, line=line,
            )
            carried.append(kept)
            where = f"See `{path}:{line}`." if line is not None else ""
            states.append(PriorStatus(prior["id"], "kept", prior["category"], prior["claim"], reason or where))
            continue
        closed[prior["row_id"]] = state
        commit = head_sha[:7] if state == "resolved" else ""
        states.append(PriorStatus(prior["id"], state, prior["category"], prior["claim"], reason, commit))

    _rename_new(findings, used_ids)
    for entry, finding in replaced:
        entry.reason = f"See {finding.id}."
    everything = sorted([*findings, *carried], key=lambda f: _RANK[f.severity])
    return FollowUp(
        review=replace(
            review,
            findings=everything,
            prior_findings=states,
            coverage=review.coverage if notes == review.coverage_notes else "partial",
            coverage_notes=notes,
        ),
        carried=carried,
        closed=closed,
    )
