"""Verified self-updater for Open Code Review (OCR) and Claude Code CLI, plus account health checks.

Preserves every supply-chain safeguard:
- OCR: configurable soak window (default 3 days), SHA-256 check, GitHub build attestation
  (`gh attestation verify` using the bot's App token and empty GH_CONFIG_DIR), `--version` +
  temp 2-commit `--preview` smoke test, atomic symlink swap, and auto-rollback + blocklist
  after N consecutive failures.
- Claude Code CLI: daily `claude update` followed by isolation-flag verification (fails closed
  if any sandbox flag disappears), plus `auth status --json` health check every 30 min.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from core import claude_cli, secrets
from core.memory import Memory

OCR_REPO = "alibaba/open-code-review"


def parse_version(tag: str | None) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", tag or ""))


def ocr_asset_name() -> str:
    os_name = {"darwin": "darwin", "linux": "linux"}[sys.platform]
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64", "amd64": "amd64"}[
        platform.machine().lower()
    ]
    return f"opencodereview-{os_name}-{arch}"


def select_ocr_candidate(
    releases: list[dict[str, Any]],
    current_tag: str | None,
    *,
    now: datetime.datetime,
    blocked_tags: set[str],
    soak_days: int = 3,
    asset_name: str | None = None,
) -> dict[str, Any] | None:
    """Pick the newest non-prerelease release older than `soak_days`, never downgrading or picking blocked tags."""
    target_asset = asset_name or ocr_asset_name()
    min_age = datetime.timedelta(days=soak_days)
    candidates: list[dict[str, Any]] = []
    for rel in releases or []:
        tag = str(rel.get("tag_name") or "")
        if rel.get("draft") or rel.get("prerelease") or tag in blocked_tags:
            continue
        published = datetime.datetime.fromisoformat(
            str(rel.get("published_at") or "1970-01-01T00:00:00Z").replace("Z", "+00:00")
        )
        if published > now - min_age:
            continue
        assets = {a.get("name") for a in (rel.get("assets") or [])}
        if target_asset in assets and "sha256sum.txt" in assets and parse_version(tag) > parse_version(current_tag):
            candidates.append(rel)
    return max(candidates, key=lambda r: parse_version(r.get("tag_name"))) if candidates else None


def verify_sha256(binary: Path, checksum_file: Path, asset_name: str) -> None:
    expected = next(
        (ln.split()[0] for ln in checksum_file.read_text(encoding="utf-8").splitlines() if ln.split()[-1:] == [asset_name]),
        None,
    )
    actual = hashlib.sha256(binary.read_bytes()).hexdigest()
    if not expected or actual != expected:
        raise ValueError(f"SHA-256 mismatch for {asset_name} (expected {expected}, got {actual})")


def verify_github_attestation(binary: Path, tag: str, github_token: str) -> None:
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("`gh` CLI required to verify GitHub build attestation")
    identity = f"https://github.com/{OCR_REPO}/.github/workflows/release.yml@refs/tags/{tag}"
    with tempfile.TemporaryDirectory() as cfg:
        proc = subprocess.run(
            [gh, "attestation", "verify", str(binary), "-R", OCR_REPO, "--cert-identity", identity],
            env=secrets.scrubbed_env(extra={"HOME": cfg, "GH_CONFIG_DIR": cfg, "GH_TOKEN": github_token}),
            capture_output=True,
            text=True,
            timeout=180,
        )
    if proc.returncode != 0:
        raise ValueError(f"GitHub attestation verification failed: {(proc.stderr or proc.stdout)[-180:]}")


def atomic_swap_symlink(link_path: Path, target_rel: str) -> None:
    tmp = link_path.with_name(f".{link_path.name}.new")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target_rel)
    os.replace(tmp, link_path)


def check_ocr_rollback(mem: Memory, install_dir: Path, *, max_failures: int = 3) -> str | None:
    """Roll back `current` symlink and blocklist the new tag if the last `max_failures` OCR runs all failed."""
    ts, last = mem.latest_event("ocr_updated")
    if not ts or not last.get("ok") or not last.get("from_tag"):
        return None
    link = install_dir / "current"
    if not link.is_symlink():
        return None
    installed_tag = Path(os.readlink(link)).parts[0]
    if installed_tag != last.get("to_tag"):
        return None
    rows = mem.conn.execute(
        "SELECT payload FROM events WHERE kind = 'ocr_run' AND ts > ? ORDER BY rowid DESC LIMIT ?",
        (ts, max_failures),
    ).fetchall()
    if len(rows) < max_failures:
        return None
    if any(json.loads(r[0] or "{}").get("ok") for r in rows):
        return None
    prev_rel = f"{last['from_tag']}/{ocr_asset_name()}"
    if not (install_dir / prev_rel).exists():
        return None
    atomic_swap_symlink(link, prev_rel)
    mem.event("ocr_blocked_tag", {"tag": last["to_tag"], "rolled_back_to": last["from_tag"]}, actor="maintenance")
    mem.event("ocr_updated", {"from_tag": last["to_tag"], "to_tag": last["from_tag"], "ok": True, "rollback": True}, actor="maintenance")
    return str(last["from_tag"])


def update_claude_cli(mem: Memory, *, dry_run: bool = False) -> dict[str, Any]:
    """Run daily `claude update` and re-verify every required isolation flag."""
    exe = shutil.which("claude")
    if not exe:
        return {"ran": False, "reason": "claude_cli_not_found"}

    def _ver() -> str:
        p = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60, env=claude_cli.claude_env())
        return (p.stdout or "").strip().split(" ")[0]

    before = _ver()
    error = ""
    if not dry_run:
        p = subprocess.run([exe, "update"], capture_output=True, text=True, timeout=900, env=claude_cli.claude_env())
        if p.returncode != 0:
            error = secrets.redact((p.stderr or p.stdout).strip())[-200:]
    after = _ver()
    missing = claude_cli.verify_isolation_flags(exe)
    payload = {"ran": True, "before": before, "after": after, "error": error, "missing_flags": missing}
    mem.event("claude_updated", payload, actor="maintenance")
    return payload


def check_claude_auth_status() -> dict[str, Any]:
    """Check `claude auth status --json` without spending tokens or exposing email/orgId."""
    exe = shutil.which("claude")
    if not exe:
        return {"logged_in": False, "org": "", "reason": "claude_cli_not_found"}
    proc = subprocess.run(
        [exe, "auth", "status", "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        env=claude_cli.claude_env(),
    )
    data = json.loads(proc.stdout or "null")
    if not isinstance(data, dict) or not isinstance(data.get("loggedIn"), bool):
        raise ValueError(f"Invalid `claude auth status` output (code {proc.returncode})")
    return {"logged_in": data["loggedIn"], "org": str(data.get("orgName") or "")}


def fetch_ocr_releases() -> list[dict[str, Any]]:
    req = urllib.request.Request(
        f"https://api.github.com/repos/{OCR_REPO}/releases?per_page=30",
        headers={"User-Agent": "iris-agent/0.1", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))
