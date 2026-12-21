"""Open Code Review (`alibaba/open-code-review`) runner on sanitized snapshots.

Never exposes real git clones, `.env`, secrets, or `.opencodereview/` rules written by the PR author.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from core import secrets
from core.claude_cli import export_snapshot

SUPPORTED_MANIFESTS = ("ocr.run-manifest/v1",)

_SEVERITY_MAP = {"critical": "blocker", "high": "fix", "medium": "fix", "low": "suggestion"}
_CATEGORY_MAP = {
    "security": "security",
    "bug": "integrity",
    "performance": "scale",
    "maintainability": "pattern",
    "test": "pattern",
    "style": "pattern",
    "documentation": "pattern",
    "other": "pattern",
}


def ocr_home_dir(override: str = "") -> Path:
    return Path(override or Path.home() / ".local" / "opt" / "opencodereview")


def find_ocr_binary(home_dir: Path | None = None, explicit_bin: str = "") -> str | None:
    if explicit_bin:
        return explicit_bin
    current_link = (home_dir or ocr_home_dir()) / "current"
    if current_link.exists():
        return str(current_link)
    return shutil.which("ocr")


def isolated_ocr_env(temp_home: Path, *, provider_key_name: str = "", provider_key_value: str = "") -> dict[str, str]:
    extra = {
        "HOME": str(temp_home),
        "OCR_HOME": str(temp_home / ".ocr"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    if provider_key_name and provider_key_value:
        extra[provider_key_name] = provider_key_value
    return secrets.scrubbed_env(extra=extra)


def _sanitize_snapshot_tree(root: Path) -> None:
    """Remove secret paths and any author-controlled `.opencodereview/` directory before OCR reads it."""
    ocr_cfg = root / ".opencodereview"
    if ocr_cfg.exists():
        shutil.rmtree(ocr_cfg, ignore_errors=True)
    for item in list(root.rglob("*")):
        if not item.is_file():
            continue
        rel = str(item.relative_to(root))
        if secrets.is_secret_path(rel):
            item.unlink(missing_ok=True)


def parse_ocr_manifest(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert an `ocr.run-manifest/v1` JSON report into Iris's normalized review schema."""
    status = str(raw.get("status") or "").lower()
    if status not in ("success", "completed_with_warnings", "complete", "partial"):
        raise ValueError(f"OCR run did not succeed (status={status!r})")
    findings = []
    for i, item in enumerate(raw.get("findings") or [], start=1):
        sev = _SEVERITY_MAP.get(str(item.get("severity") or "medium").lower(), "fix")
        cat = _CATEGORY_MAP.get(str(item.get("category") or "other").lower(), "pattern")
        findings.append({
            "id": f"A{i}",
            "severity": sev,
            "category": cat,
            "claim": str(item.get("title") or item.get("message") or "").strip(),
            "mechanism": str(item.get("explanation") or item.get("message") or "").strip(),
            "path": item.get("path"),
            "line": item.get("line"),
            "evidence": f"{item.get('path')}:{item.get('line')}" if item.get("path") else "",
            "code_suggestion": str(item.get("suggestion") or "").strip(),
        })
    coverage = "partial" if status == "partial" else "complete"
    return {"coverage": coverage, "findings": findings}


def run_ocr_review(
    clone: Path,
    base_sha: str,
    head_sha: str,
    fetch_ref: str,
    *,
    rule_file: Path,
    explicit_bin: str = "",
    model: str = "",
    max_tokens: int = 400_000,
    timeout_s: int = 1200,
    provider_key_name: str = "",
    provider_key_value: str = "",
) -> dict[str, Any]:
    """Build a sanitized two-commit snapshot repo and invoke `ocr review` on it."""
    binary = find_ocr_binary(explicit_bin=explicit_bin)
    if not binary:
        raise RuntimeError("Open Code Review (`ocr`) binary not found")
    with tempfile.TemporaryDirectory(prefix="iris-ocr-") as tmp:
        root = Path(tmp)
        repo = root / "snapshot"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        for label, sha in (("base", base_sha), ("head", head_sha)):
            for child in list(repo.iterdir()):
                if child.name == ".git":
                    continue
                shutil.rmtree(child) if child.is_dir() else child.unlink()
            export_snapshot(clone, sha, repo, fetch_ref)
            _sanitize_snapshot_tree(repo)
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", label],
                check=True,
                env=isolated_ocr_env(root) | {
                    "GIT_AUTHOR_NAME": "iris",
                    "GIT_AUTHOR_EMAIL": "iris@localhost",
                    "GIT_COMMITTER_NAME": "iris",
                    "GIT_COMMITTER_EMAIL": "iris@localhost",
                },
            )
        cmd = [
            binary, "review",
            "--from", "HEAD~1", "--to", "HEAD",
            "--format", "json",
            "--rule", str(rule_file),
            "--max-tokens-budget", str(max_tokens),
        ]
        if model:
            cmd.extend(["--model", model])
        proc = subprocess.run(
            cmd,
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=isolated_ocr_env(root, provider_key_name=provider_key_name, provider_key_value=provider_key_value),
        )
        if proc.returncode != 0:
            raise RuntimeError(f"OCR failed ({proc.returncode}): {secrets.redact((proc.stderr or proc.stdout)[:240])}")
        return parse_ocr_manifest(json.loads(proc.stdout or "{}"))
