"""Risk triggers for dispatching deep isolated Claude Code audits.

Matches whole path/identifier tokens — never naive substrings (so `feedback` != `fee`, `author` != `auth`).
"""
from __future__ import annotations

import re

_RISK_TOKEN_RE = re.compile(
    r"(?:^|[/_\-.])"
    r"(?:auth|oauth|rbac|acl|permission|session|token|jwt|cert|mtls|crypto|secret|"
    r"payment|charge|billing|invoice|refund|reversal|payout|ledger|tax|fee|"
    r"migration|migrations|schema\.prisma|status|state)"
    r"(?:$|[/_\-.])",
    re.I,
)
_CI_WORKFLOW_RE = re.compile(r"(?:^|/)\.github/workflows/", re.I)


def audit_reasons(
    files: list[str],
    *,
    diff_lines: int = 0,
    large_diff_threshold: int = 600,
    step_limit_hit: bool = False,
) -> list[str]:
    """Return concrete reasons why a PR warrants a deep isolated Claude Code audit."""
    reasons: list[str] = []
    if step_limit_hit:
        reasons.append("triage_step_limit_hit")
    if diff_lines > large_diff_threshold:
        reasons.append(f"large_diff({diff_lines}_lines)")
    for path in files:
        if _CI_WORKFLOW_RE.search(path):
            reasons.append(f"ci_workflow:{path}")
        elif _RISK_TOKEN_RE.search(path):
            reasons.append(f"risk_path:{path}")
    return reasons
