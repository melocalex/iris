"""Stage 0 deterministic PR preflight combining structural analyzers and diff prioritization.

Supports user-defined custom rules via `config/preflight.yml` with zero hardcoded company names.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from core.review.diff import git_path, parse_patches
from .analyzers import contracts, flow
from .analyzers.incremental import python_changes
from .analyzers.jvm import analyze_jvm, decode_unicode_escapes
from .analyzers.linters import run_linters

from core.config import load_yaml_file
from core.review_config import LinterConfig

from .analyzers import (
    analyze_js_ts_source,
    analyze_liquibase_changelog,
    analyze_prisma_diff,
    analyze_python_migration,
    analyze_rails_migration,
    analyze_sql_migration,
    migration_kind,
    normalize_dialect,
)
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


def path_rank(path: str) -> int:
    """Reading order: critical code -> app code -> tests -> generated/docs."""
    if _GENERATED_RE.search(path):
        return 3
    if _TEST_RE.search(path):
        return 2
    if _CRITICAL_PATH_RE.search(path):
        return 0
    return 1


def prioritize_diff(diff: str, limit: int = 12_000) -> str:
    """Order diff blocks: critical code -> app code -> tests -> generated/docs."""
    if not diff or len(diff) <= limit or "diff --git " not in diff:
        return diff
    blocks = re.split(r"(?m)^(?=diff --git )", diff)
    head = "" if blocks[0].startswith("diff --git ") else blocks.pop(0)

    def rank(block: str) -> int:
        return path_rank(git_path(block.partition("\n")[0]) or "")

    ordered = head + "".join(sorted(blocks, key=rank))
    return ordered[:limit] + TRUNCATION_MARKER


def _added_lines(diff_block: str) -> str:
    return "\n".join(
        line[1:]
        for line in diff_block.split("\n")
        if line.startswith("+") and not line.startswith("+++")
    )


def resolve_sql_dialect(path: str, sql_cfg: dict[str, Any], default: str | None = None) -> str | None:
    """Configured dialect for `path`: first matching `sql.dialect_paths` entry, then `sql.dialect`, then `default`.

    None means "auto-detect from path and syntax" (falling back to PostgreSQL).
    """
    for entry in sql_cfg.get("dialect_paths") or []:
        if entry.get("path_regex") and re.search(str(entry["path_regex"]), path):
            return normalize_dialect(str(entry.get("dialect") or ""))
    return normalize_dialect(str(sql_cfg.get("dialect") or "")) or normalize_dialect(default)


def _migration_alerts(path: str, kind: str, added: str, dialect: str | None, block: str) -> list[dict[str, Any]]:
    if kind == "python":
        return analyze_python_migration(path, added, dialect)
    if kind == "rails":
        return analyze_rails_migration(path, added, dialect)
    if kind == "prisma":
        return analyze_prisma_diff(path, block)
    return analyze_liquibase_changelog(path, added, dialect)


def analyze_pr(
    diff: str,
    *,
    repo: str = "",
    diff_limit: int = 12_000,
    load_source: Callable[[str], str] | None = None,
    files: list[str] | None = None,
    body: str = "",
    checks: list[dict[str, Any]] | None = None,
    custom_rules_path: Path | None = None,
    sql_dialect: str | None = None,
    linters: tuple[LinterConfig, ...] = (),
) -> dict[str, Any]:
    """Run Stage 0 structural checks across SQL/ORM migrations, Python AST, JS/TS, CI checks, and custom rules."""
    alerts: list[dict[str, Any]] = []
    touched = list(files or [])
    patches = parse_patches(diff)
    gaps = []
    if len(re.findall(r"(?m)^diff --git ", diff)) > len(patches):
        gaps.append("Unsupported or duplicate diff paths")

    if _NO_VERIFY_RE.search(body or ""):
        alerts.append({
            "severity": "blocker",
            "category": "security",
            "path": None,
            "message": "PR description references `--no-verify` (bypassed git/CI gate).",
        })

    for chk in checks or []:
        conclusion = str(chk.get("conclusion") or "").lower()
        if conclusion not in ("failure", "timed_out", "action_required", "success", "neutral", "skipped"):
            gaps.append("CI checks incomplete")
        if conclusion in ("failure", "timed_out", "action_required"):
            alerts.append({
                "severity": "blocker",
                "category": "pattern",
                "path": None,
                "message": f"Failing CI check: `{chk.get('name')}` ({chk.get('conclusion')}).",
            })

    rules_cfg = load_yaml_file(custom_rules_path) if custom_rules_path else {}
    semantic, dependencies = contracts.settings(rules_cfg)
    if dependencies and not repo:
        gaps.append("Repository identity required for contract checks")
    custom_rules = rules_cfg.get("rules") or []
    sql_cfg = rules_cfg.get("sql") or {}

    for block in re.split(r"(?m)^(?=diff --git )", diff or ""):
        block = block.replace("\r\n", "\n")
        path = git_path(block.partition("\n")[0])
        if not path:
            continue
        if path not in touched:
            touched.append(path)
        patch = patches[path]
        rename = re.search(r"(?m)^rename from (.+)$",block)
        if rename:
            old_rules = [r for r in dependencies if r["provider"] == repo and r["path"] == rename[1]]
            alerts.extend(contracts.evaluate(rename[1],None,old_rules))
        required = [r for r in dependencies if r["provider"] == repo and r["path"] == path]
        deleted = "\n+++ /dev/null\n" in block or "\ndeleted file mode " in block
        analyze_flow = (semantic and Path(path).suffix.lower() in flow.LANGUAGES
                        and not _TEST_RE.search(path) and not deleted and patch.added)
        if required or analyze_flow:
            try:
                if not deleted:
                    if not load_source:
                        raise ValueError("Missing snapshot")
                    snapshot = load_source(path)
                    lines = snapshot.split("\n")
                    if any(n < 1 or n > len(lines) or lines[n-1].rstrip("\r") != line
                           for n,line in patch.lines.items()):
                        raise ValueError("Snapshot mismatch")
                else:
                    snapshot = None
                if required:
                    alerts.extend(contracts.evaluate(path,snapshot,required))
                if analyze_flow:
                    alerts.extend(flow.analyze_flow(path,snapshot,patch))
            except flow.IncompleteTree as exc:
                gaps.append(f"{path}: {exc}")
            except Exception as exc:
                gaps.append(f"{path}: contract or semantic analysis incomplete ({type(exc).__name__})")
        added = "\n".join(patch.lines[n] for n in sorted(patch.added)) if patch.lines else _added_lines(block)
        # A lone CR ends a line in most languages, but not in the diff. Without this, a comment hides the code after it.
        # SQL and custom rules also read `raw`: in some languages the CR stays inside the line.
        raw = added
        if path.lower().endswith(".java"):
            added = decode_unicode_escapes(added)
        added = added.replace("\r", "\n")
        if not added.strip() and not (path.endswith(".py") and patch.removed_at and patch.lines):
            continue

        kind = migration_kind(path)
        if kind is not None and not _TEST_RE.search(path):
            alerts.extend(
                _migration_alerts(path, kind, added, resolve_sql_dialect(path, sql_cfg, sql_dialect), block)
            )

        if path.lower().endswith(".sql"):
            alerts.extend(analyze_sql_migration(path, raw, resolve_sql_dialect(path, sql_cfg, sql_dialect)))
        elif path.lower().endswith(".py") and not _TEST_RE.search(path):
            source = None
            if load_source:
                try:
                    source = load_source(path)
                except Exception:
                    gaps.append(f"{path}: commit source unavailable")
            alerts.extend(python_changes(path, patch, added, source, gaps))
        elif path.lower().endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")) and not _TEST_RE.search(path):
            alerts.extend(analyze_js_ts_source(path, added))
            if "onKeyDown" in added and "<svg" not in added:
                context = "\n".join(patch.lines.values())
                alerts.extend(a for a in analyze_js_ts_source(path, context) if "onKeyDown" in a["message"])
            if not analyze_flow:
                alerts.extend(analyze_with_treesitter(path, added))
        elif not _TEST_RE.search(path):
            if path.lower().endswith((".kt", ".java")):
                alerts.extend(analyze_jvm(path, added))
            if not analyze_flow:
                alerts.extend(analyze_with_treesitter(path, added))

        for rule in custom_rules:
            pat = rule.get("pattern")
            path_glob = rule.get("path_regex")
            if pat and (not path_glob or re.search(path_glob, path)) and (re.search(pat, added) or re.search(pat, raw)):
                alerts.append({
                    "severity": str(rule.get("severity") or "fix"),
                    "category": str(rule.get("category") or "pattern"),
                    "path": path,
                    "message": str(rule.get("message") or f"Matched custom rule {rule.get('id', '')}"),
                })

    found, missed = run_linters(linters, patches, load_source)
    alerts.extend(found)
    gaps.extend(missed)

    has_critical_code = any(
        _CRITICAL_PATH_RE.search(p)
        and not _TEST_RE.search(p)
        and not p.lower().endswith(".sql")
        and migration_kind(p) is None  # migrations are checked structurally above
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

    prioritized = prioritize_diff(diff or "", limit=diff_limit)
    return {
        "coverage_gaps": gaps,
        "alert_count": len(alerts),
        "has_blockers": any(a.get("severity") == "blocker" for a in alerts),
        "alerts": alerts,
        "prioritized_diff": prioritized,
        "diff_truncated": prioritized.endswith(TRUNCATION_MARKER),
        "touched_files": touched,
    }
