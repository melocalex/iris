"""Structured review schema and deterministic verdict derivation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Collection

from .. import shield
from .diff import parse_patches

SEVERITIES = ("blocker", "fix", "suggestion")
CATEGORIES = (
    "cross-repo",
    "concurrency",
    "integrity",
    "contract",
    "input",
    "policy",
    "scale",
    "security",
    "pattern",
    "unproven",
)
MAX_WALKTHROUGH = 30
MAX_WALKTHROUGH_CHARS = 200
MAX_REVIEW_NOTES = 5
MAX_REVIEW_NOTE_CHARS = 300
NOTES_PROMPT = (
    "In coverage_notes, list only what the review needs and you did not read. Put any other remark about your work "
    "in review_notes, for example that you did not run the code. "
)
VERDICTS = ("blocker", "nonblocking", "clean", "inconclusive")


@dataclass
class Finding:
    id: str
    severity: str
    category: str
    claim: str
    mechanism: str = ""
    scenario: str = ""
    evidence: str = ""
    fix: str = ""
    path: str | None = None
    line: int | None = None
    code_suggestion: str = ""
    analysis_limit: str = ""
    model_advisory: bool = False
    deterministic: bool = False  # from Stage 0, never from a model
    preference: str = ""  # ID of the team preference that asks not to show this, as the model says


@dataclass
class PriorStatus:
    id: str
    status: str  # resolved | kept | withdrawn from the model; the watcher adds unconfirmed | replaced
    category: str
    claim: str
    reason: str = ""
    commit: str = ""


@dataclass
class ReviewResult:
    coverage: str  # complete | partial
    coverage_notes: list[str] = field(default_factory=list)
    summary: str = ""
    findings: list[Finding] = field(default_factory=list)
    prior_findings: list[PriorStatus] = field(default_factory=list)
    question: str = ""
    before_merge: list[str] = field(default_factory=list)
    good: str = ""
    capabilities: list[str] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    walkthrough: list[tuple[list[str], str]] = field(default_factory=list)  # files and what changed there
    review_notes: list[str] = field(default_factory=list)  # remarks of the model for display, never a coverage gap
    verdict: str = "inconclusive"

    def __post_init__(self) -> None:
        self.verdict = derive_verdict(self)


def derive_verdict(review: ReviewResult) -> str:
    """Derive the review verdict deterministically in code — never trust an LLM-picked label."""
    if any(f.severity == "blocker" and f.category != "unproven" for f in review.findings):
        return "blocker"
    if review.coverage != "complete":
        return "inconclusive"
    if review.findings or review.question or review.before_merge:
        return "nonblocking"
    return "clean"


def stage0_findings(alerts: list[dict[str, Any]] | None) -> list[Finding]:
    """Convert deterministic Stage 0 alerts into findings the LLM cannot drop or downgrade."""
    out: list[Finding] = []
    for i, alert in enumerate(alerts or [], start=1):
        if not isinstance(alert, dict):
            continue
        sev = str(alert.get("severity") or "fix").strip().lower()
        if sev not in SEVERITIES:
            sev = "fix"
        cat = str(alert.get("category") or "pattern").strip().lower()
        if cat not in CATEGORIES or cat == "unproven":
            cat = "pattern"
        message = str(alert.get("message") or "").strip()
        out.append(
            Finding(
                id=f"S{i}",
                severity=sev,
                category=cat,
                claim=message,
                evidence=f"Stage 0 deterministic check: {message}",
                path=str(alert["path"]) if alert.get("path") else None,
                line=alert.get("file_line"),
                deterministic=True,
            )
        )
    return out


def as_list(value: Any) -> list[Any]:
    """The items of a list field. A model can return one bare value for it."""
    return list(value) if isinstance(value, (list, tuple)) else [value] if value else []


def _review_notes(raw: Any) -> list[str]:
    """Remarks such as "did not run the code". Python never moves a coverage note here, whatever its text says."""
    notes = [shield.mask_pii(str(x).strip()) for x in as_list(raw) if str(x).strip()]
    return [note[:MAX_REVIEW_NOTE_CHARS] for note in notes[:MAX_REVIEW_NOTES]]


def _walkthrough(raw: Any, touched_files: set[str]) -> list[tuple[list[str], str]]:
    """Entries of the model about files of this PR. They are for display: a wrong one is dropped, nothing more."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("files"), list):
            continue
        files = [f for f in item["files"] if isinstance(f, str) and f in touched_files]
        change = shield.mask_pii(str(item.get("change") or "").strip())  # before the cut: a half email is not masked
        if files and change:
            out.append((files, change[:MAX_WALKTHROUGH_CHARS]))
    return out[:MAX_WALKTHROUGH]


def _evidence_in_patch(patch: Any, line: int | None, evidence: str) -> bool:
    """True when a blocker's evidence is a line this PR changed at `line`.

    Either the added line at `line`, or a line the PR deleted right at that spot (deletions sit
    before RIGHT-side line `line`, or just after line `line - 1`), so removing an auth check, a
    timeout or a rate limit can still be blocked with verifiable evidence.
    """
    if patch is None or line is None or not evidence:
        return False
    if line in patch.added and patch.lines.get(line, "").strip() == evidence:
        return True
    deleted = patch.removed.get(line, []) + patch.removed.get(line + 1, [])
    return any(text.strip() == evidence for text in deleted)


def _one_line_suggestion(text: str, patch: Any, path: str | None, line: int | None, evidence: str) -> str:
    """Return a replacement that GitHub can apply to exactly `line`, or nothing.

    One click commits this text, so the finding must quote the added line that the text replaces.
    `path:line` is the evidence format of the Open Code Review engine.
    """
    if patch is None or line not in patch.added:
        return ""
    current = patch.lines[line]
    if evidence not in (current.strip(), f"{path}:{line}") or "```" in text or len(text) > 2000:
        return ""
    if not text.strip() or text.strip() == current.strip():
        return ""
    indent = current[: len(current) - len(current.lstrip())]
    if indent and not text[0].isspace():
        text = "\n".join(indent + row if row.strip() else row for row in text.split("\n"))
    return text


def validate_review_dict(
    raw: dict[str, Any],
    *,
    touched_files: set[str] | None = None,
    stage0_alerts: list[dict[str, Any]] | None = None,
    diff_truncated: bool = False,
    diff: str | None = None,
    coverage_gaps: tuple[str, ...] = (),
    walkthrough: bool = False,
    preferences: Collection[str] = (),
) -> ReviewResult:
    """Validate structured JSON returned by an LLM or OCR engine and normalize edge cases.

    Code-enforced invariants (the model cannot override them):
    - Stage 0 alerts are merged in as findings, so a deterministic blocker always yields `blocker`.
    - A truncated diff can never be reported as `complete` coverage (so never `clean`).
    - A model finding can only be a blocker if it cites evidence, a touched file path, and a line.
    """
    coverage = str(raw.get("coverage") or "partial").strip().lower()
    if coverage not in ("complete", "partial"):
        coverage = "partial"
    notes = [str(x) for x in as_list(raw.get("coverage_notes")) if str(x).strip()]
    items = as_list(raw.get("findings"))
    if not all(isinstance(item, dict) for item in items):
        notes.append("The model returned a finding that Iris cannot read.")

    patches = parse_patches(diff) if diff is not None else None
    notes.extend(coverage_gaps)
    if diff_truncated:
        notes.append("Diff was truncated before review; files beyond the limit were not read.")
    if coverage == "complete" and notes:
        # Honest invariant: claiming "complete" while listing unread items is partial.
        coverage = "partial"

    sev_rank = {"blocker": 0, "fix": 1, "suggestion": 2}
    findings: list[Finding] = stage0_findings(stage0_alerts)
    # Model findings deduplicated by (category, path, line); on a collision the MORE severe one wins,
    # so a shallow `fix` listed first can never swallow a deeper `blocker` on the same line.
    # A finding that names a preference can be hidden, so it never takes the place of one that does not.
    model_findings: dict[tuple[str, str, int | None, bool], Finding] = {}
    for i, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "fix").strip().lower()
        if sev not in SEVERITIES:
            sev = "fix"
        cat = str(item.get("category") or "pattern").strip().lower()
        if cat not in CATEGORIES:
            cat = "pattern"
        path = str(item.get("path")).strip() if item.get("path") else None
        raw_line = item.get("line")
        line = raw_line if isinstance(raw_line, int) and not isinstance(raw_line, bool) and raw_line > 0 else None
        evidence = str(item.get("evidence") or "").strip()

        # Findings without verified evidence on a PR file cannot be blockers
        if not evidence:
            cat = "unproven"
            if sev == "blocker":
                sev = "fix"
        elif sev == "blocker" and (
            not path or line is None or (touched_files is not None and path not in touched_files)
        ):
            # A blocker must point at a concrete `file:line` inside this PR.
            sev = "fix"

        if sev == "blocker" and patches is not None and not _evidence_in_patch(patches.get(path), line, evidence):
            sev, cat = "fix", "unproven"

        suggestion = str(item.get("code_suggestion") or "").strip("\r\n").rstrip()
        if patches is not None:
            suggestion = _one_line_suggestion(suggestion, patches.get(path), path, line, evidence)

        advisory = str(item.get("severity")).strip().lower() in ("fix", "suggestion") and cat not in (
            "unproven", "security", "integrity", "concurrency", "cross-repo"
        )
        # A name that cannot hide this finding does not count, so the same problem does not appear twice.
        preference = str(item.get("preference") or "").strip()
        if not advisory or preference not in preferences:
            preference = ""
        dedup_key = (cat, path or "", line, bool(preference))
        kept = model_findings.get(dedup_key)
        if kept is not None and sev_rank[kept.severity] <= sev_rank[sev]:
            continue

        model_findings[dedup_key] = (
            Finding(
                id=str(item.get("id") or f"A{i}"),
                severity=sev,
                category=cat,
                claim=str(item.get("claim") or "").strip(),
                mechanism=str(item.get("mechanism") or "").strip(),
                scenario=str(item.get("scenario") or "").strip(),
                evidence=evidence,
                fix=str(item.get("fix") or "").strip(),
                path=path,
                line=line,
                code_suggestion=suggestion,
                model_advisory=advisory,
                analysis_limit=str(item.get("analysis_limit") or "").strip(),
                preference=preference,
            )
        )

    findings.extend(model_findings.values())
    findings.sort(key=lambda f: sev_rank.get(f.severity, 9))

    priors = [
        PriorStatus(
            id=str(p.get("id") or ""),
            status=str(p.get("status") or "kept").lower(),
            category=str(p.get("category") or "pattern"),
            claim=str(p.get("claim") or ""),
            reason=str(p.get("reason") or ""),
            commit=str(p.get("commit") or ""),
        )
        for p in as_list(raw.get("prior_findings"))
        if isinstance(p, dict)
    ]

    return ReviewResult(
        coverage=coverage,
        coverage_notes=notes,
        summary=str(raw.get("summary") or "").strip(),
        findings=findings,
        prior_findings=priors,
        question=str(raw.get("question") or "").strip(),
        before_merge=[str(x).strip() for x in as_list(raw.get("before_merge")) if str(x).strip()],
        good=str(raw.get("good") or "").strip(),
        capabilities=[str(x).strip() for x in as_list(raw.get("capabilities")) if str(x).strip()],
        unmapped=[str(x).strip() for x in as_list(raw.get("unmapped")) if str(x).strip()],
        review_notes=_review_notes(raw.get("review_notes")),
        walkthrough=_walkthrough(raw.get("walkthrough"), touched_files or set()) if walkthrough else [],
    )
