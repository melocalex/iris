"""Stage 0 deterministic PR preflight combining structural analyzers and diff prioritization.

Supports user-defined custom rules via `config/preflight.yml` with zero hardcoded company names.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.config import load_yaml_file

from .analyzers import analyze_js_ts_source, analyze_python_source, analyze_sql_migration
from .analyzers.treesitter_analyzer import analyze_with_treesitter

_GENERATED_RE = re.compile(
    r"(?:^|/)(?:CHANGELOG\.md|README\.md|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|"
    r"poetry\.lock|uv\.lock|.*\.golden\.json|openapi/.*\.json|__snapshots__/.*|.*\.snap)$",
    re.I,
)
_TEST_RE = re.compile(
    r"(?:^|/)(?:__tests__/|test/|tests/|src/test/|.*\.(?:spec|test)\.[a-z]+$|.*Test\.kt$|test_.*\.py$)",
    re.I,
)
_CRITICAL_PATH_RE = re.compile(
    r"(?:migrations?/|schema\.prisma|\.github/workflows/|"
    r"(?:auth|payment|charge|settle|refund|reversal|billing|outbox|session|cert|mtls|permission|rbac))",
    re.I,
)
_NO_VERIFY_RE = re.compile(r"--no-verify\b", re.I)
TRUNCATION_MARKER = "\n... [diff prioritized and truncated; inspect remaining files individually]"


def prioritize_diff(diff: str, limit: int = 12_000) -> str:
    """Order diff blocks: critical code -> app code -> tests -> generated/docs."""
    if not diff or len(diff) <= limit or "diff --git " not in diff:
        return diff
    blocks = re.split(r"(?m)^(?=diff --git )", diff)
    head = "" if blocks[0].startswith("diff --git ") else blocks.pop(0)

    def rank(block: str) -> int:
        m = re.match(r"diff --git a/\S+ b/(\S+)", block)
        path = m.group(1) if m else ""
        if _GENERATED_RE.search(path):
            return 3
        if _TEST_RE.search(path):
            return 2
        if _CRITICAL_PATH_RE.search(path):
            return 0
        return 1

    ordered = head + "".join(sorted(blocks, key=rank))
    return ordered[:limit] + TRUNCATION_MARKER


def _added_lines(diff_block: str) -> str:
    return "\n".join(
        line[1:]
        for line in diff_block.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )


def analyze_pr(
    diff: str,
    *,
    files: list[str] | None = None,
    body: str = "",
    checks: list[dict[str, Any]] | None = None,
    custom_rules_path: Path | None = None,
) -> dict[str, Any]:
    """Run Stage 0 structural checks across SQL migrations, Python AST, JS/TS, CI checks, and custom rules."""
    alerts: list[dict[str, Any]] = []
    touched = list(files or [])

    if _NO_VERIFY_RE.search(body or ""):
        alerts.append({
            "severity": "blocker",
            "category": "security",
            "path": None,
            "message": "PR description references `--no-verify` (bypassed git/CI gate).",
        })

    for chk in checks or []:
        if str(chk.get("conclusion") or "").lower() in ("failure", "timed_out", "action_required"):
            alerts.append({
                "severity": "blocker",
                "category": "pattern",
                "path": None,
                "message": f"Failing CI check: `{chk.get('name')}` ({chk.get('conclusion')}).",
            })

    custom_rules = (load_yaml_file(custom_rules_path).get("rules") or []) if custom_rules_path else []

    for block in re.split(r"(?m)^(?=diff --git )", diff or ""):
        m = re.match(r"diff --git a/\S+ b/(\S+)", block)
        if not m:
            continue
        path = m.group(1)
        if path not in touched:
            touched.append(path)
        added = _added_lines(block)
        if not added.strip():
            continue

        if path.lower().endswith(".sql"):
            alerts.extend(analyze_sql_migration(path, added))
        elif path.lower().endswith(".py") and not _TEST_RE.search(path):
            alerts.extend(analyze_python_source(path, added))
        elif path.lower().endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")) and not _TEST_RE.search(path):
            alerts.extend(analyze_js_ts_source(path, added))
            alerts.extend(analyze_with_treesitter(path, added))
        elif not _TEST_RE.search(path):
            alerts.extend(analyze_with_treesitter(path, added))

        for rule in custom_rules:
            pat = rule.get("pattern")
            path_glob = rule.get("path_regex")
            if pat and (not path_glob or re.search(path_glob, path)) and re.search(pat, added):
                alerts.append({
                    "severity": str(rule.get("severity") or "fix"),
                    "category": str(rule.get("category") or "pattern"),
                    "path": path,
                    "message": str(rule.get("message") or f"Matched custom rule {rule.get('id', '')}"),
                })

    has_critical_code = any(
        _CRITICAL_PATH_RE.search(p) and not _TEST_RE.search(p) and not p.lower().endswith(".sql")
        for p in touched
    )
    has_tests = any(_TEST_RE.search(p) for p in touched)
    if has_critical_code and not has_tests:
        alerts.append({
            "severity": "fix",
            "category": "pattern",
            "path": None,
            "message": "Critical path modified without accompanying test changes.",
        })

    prioritized = prioritize_diff(diff or "")
    return {
        "alert_count": len(alerts),
        "has_blockers": any(a.get("severity") == "blocker" for a in alerts),
        "alerts": alerts,
        "prioritized_diff": prioritized,
        "diff_truncated": prioritized.endswith(TRUNCATION_MARKER),
        "touched_files": touched,
    }
