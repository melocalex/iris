"""Structured review schema and deterministic verdict derivation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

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


@dataclass
class PriorStatus:
    id: str
    status: str  # resolved | kept | withdrawn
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
    verdict: str = "inconclusive"

    def __post_init__(self) -> None:
        self.verdict = derive_verdict(self)


def derive_verdict(review: ReviewResult) -> str:
    """Derive the review verdict deterministically in code — never trust an LLM-picked label."""
    if any(f.severity == "blocker" and f.category != "unproven" for f in review.findings):
        return "blocker"
    if review.findings or review.question or review.before_merge:
        return "nonblocking"
    if review.coverage == "complete":
        return "clean"
    return "inconclusive"


def validate_review_dict(raw: dict[str, Any], *, touched_files: set[str] | None = None) -> ReviewResult:
    """Validate structured JSON returned by an LLM or OCR engine and normalize edge cases."""
    coverage = str(raw.get("coverage") or "partial").strip().lower()
    notes = [str(x) for x in (raw.get("coverage_notes") or []) if str(x).strip()]
    if coverage == "complete" and notes:
        # Honest invariant: claiming "complete" while listing unread items is partial.
        coverage = "partial"

    findings: list[Finding] = []
    seen_keys: set[tuple[str, str, int | None]] = set()
    for i, item in enumerate(raw.get("findings") or [], start=1):
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "fix").strip().lower()
        if sev not in SEVERITIES:
            sev = "fix"
        cat = str(item.get("category") or "pattern").strip().lower()
        if cat not in CATEGORIES:
            cat = "pattern"
        path = str(item.get("path")).strip() if item.get("path") else None
        line = int(item["line"]) if isinstance(item.get("line"), int) and item["line"] > 0 else None
        evidence = str(item.get("evidence") or "").strip()

        # Findings without verified evidence on a PR file cannot be blockers
        if not evidence:
            cat = "unproven"
            if sev == "blocker":
                sev = "fix"
        elif touched_files is not None and path and path not in touched_files and sev == "blocker":
            sev = "fix"

        dedup_key = (cat, path or "", line)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        findings.append(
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
                code_suggestion=str(item.get("code_suggestion") or "").strip(),
                analysis_limit=str(item.get("analysis_limit") or "").strip(),
            )
        )

    sev_rank = {"blocker": 0, "fix": 1, "suggestion": 2}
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
        for p in (raw.get("prior_findings") or [])
        if isinstance(p, dict)
    ]

    return ReviewResult(
        coverage=coverage,
        coverage_notes=notes,
        summary=str(raw.get("summary") or "").strip(),
        findings=findings,
        prior_findings=priors,
        question=str(raw.get("question") or "").strip(),
        before_merge=[str(x).strip() for x in (raw.get("before_merge") or []) if str(x).strip()],
        good=str(raw.get("good") or "").strip(),
        capabilities=[str(x).strip() for x in (raw.get("capabilities") or []) if str(x).strip()],
        unmapped=[str(x).strip() for x in (raw.get("unmapped") or []) if str(x).strip()],
    )
