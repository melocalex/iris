"""Sandboxed read-only Claude Code CLI runner.

Defense-in-depth guarantees:
1. Snapshot extracted via `git archive` (no `.git`, no worktree `.env`, no checkout mutation).
2. Strict CLI isolation flags (`--safe-mode`, `--restricted`, `--setting-sources ""`,
   `--strict-mcp-config`, `--tools Read,Grep,Glob`, `--no-session-persistence`, deny globs).
3. Daily verification of every isolation flag against `claude --help`; fails closed if any disappears.
4. Scrubbed environment: API keys and bot tokens are never passed to the CLI subprocess.
5. Account health state machine parsing login, credit, and quota reset timestamps.
"""
from __future__ import annotations

import datetime
import json
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from zoneinfo import ZoneInfo

from . import secrets, shield

DEFAULT_CLI_MODEL = "claude-opus-4-5"
DEFAULT_CLI_EFFORT = "high"

ISOLATION_FLAGS = (
    "--safe-mode",
    "--restricted",
    "--setting-sources",
    "--settings",
    "--strict-mcp-config",
    "--mcp-config",
    "--tools",
    "--allowedTools",
    "--disallowedTools",
    "--permission-mode",
    "--permission-prompts",
    "--no-session-persistence",
)

DENIED_TOOLS = ("Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task", "Agent", "Workflow", "Skill")

_LOGIN_ERROR_RE = re.compile(
    r"Not logged in|.+ · Please run /login|Login expired · Run /login\b.*|"
    r"Authentication required · Sign in again to continue|Failed to authenticate.*",
    re.S,
)
_QUOTA_ERROR_RE = re.compile(
    r"You've hit your (?P<limit>(?:5-hour|session|weekly|Opus|Sonnet|usage) limit|limit)(?: · .+)?",
    re.S,
)
_RESET_TIME_RE = re.compile(
    r" · resets (?:(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?P<day>\d{1,2}), "
    r"(?:(?P<year>\d{4}), )?)?(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?(?P<ap>am|pm) \((?P<tz>[\w/+-]+)\)"
)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_CLONE_LOCKS: dict[str, threading.Lock] = {}
_CLONE_LOCKS_GUARD = threading.Lock()


class AccountError(ValueError):
    kind: str = ""
    reset_at: str | None = None


class NotLoggedInError(AccountError):
    kind = "login"


class OutOfCreditsError(AccountError):
    kind = "credit"


class QuotaExceededError(AccountError):
    kind = "quota"

    def __init__(self, msg: str, reset_at: str | None = None) -> None:
        super().__init__(msg)
        self.reset_at = reset_at


def clone_lock(clone: Path) -> threading.Lock:
    key = str(Path(clone).resolve())
    with _CLONE_LOCKS_GUARD:
        return _CLONE_LOCKS.setdefault(key, threading.Lock())


def claude_env() -> dict[str, str]:
    """Minimal environment ensuring no bot tokens or API keys override the CLI login."""
    return secrets.scrubbed_env(
        extra={
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
        }
    )


def verify_isolation_flags(exe: str) -> list[str]:
    """Return any required isolation flag missing from `claude --help`."""
    proc = subprocess.run(
        [exe, "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        env=claude_env(),
        stdin=subprocess.DEVNULL,
    )
    help_text = (proc.stdout or "") + (proc.stderr or "")
    return [
        flag
        for flag in ISOLATION_FLAGS
        if not re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text)
    ]


def build_settings(workspace_dir: Path | None = None) -> dict:
    deny = [f"Read(//{glob})" for glob in secrets.SECRET_PATH_GLOBS]
    deny.extend(["Read(//etc/**)", "Read(//private/**)"])
    if workspace_dir is not None:
        deny.append(f"Read(/{workspace_dir}/store/**)")
        deny.append(f"Read(/{workspace_dir}/secrets/**)")
    deny.extend(DENIED_TOOLS)
    return {
        "disableAllHooks": True,
        "autoMemoryEnabled": False,
        "permissions": {"deny": deny},
    }


def build_command(exe: str, prompt: str, cwd: Path, *, missing_flags: list[str] | None = None) -> list[str]:
    if missing_flags:
        raise RuntimeError(
            f"Claude CLI is missing required isolation flags ({', '.join(missing_flags)}); refusing to run."
        )
    return [
        exe,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--safe-mode",
        "--restricted",
        "--setting-sources",
        "",
        "--settings",
        json.dumps(build_settings()),
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--tools",
        "Read,Grep,Glob",
        "--allowedTools",
        f"Read(/{cwd}/**)",
        "Grep",
        "Glob",
        "--disallowedTools",
        *DENIED_TOOLS,
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--no-session-persistence",
    ]


def parse_quota_reset(text: str, now: datetime.datetime | None = None) -> str | None:
    match = _RESET_TIME_RE.search(text or "")
    if not match or not 1 <= int(match["hour"]) <= 12:
        return None
    try:
        tz = ZoneInfo(match["tz"])
        ref = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(tz)
        hour = int(match["hour"]) % 12 + (12 if match["ap"] == "pm" else 0)
        minute = int(match["min"] or 0)
        if match["mon"]:
            dt = datetime.datetime(
                int(match["year"] or ref.year),
                _MONTHS.index(match["mon"]) + 1,
                int(match["day"]),
                hour,
                minute,
                tzinfo=tz,
            )
        else:
            dt = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if dt <= ref:
                dt += datetime.timedelta(days=1)
        return dt.astimezone(datetime.timezone.utc).isoformat()
    except (ValueError, KeyError):
        return None


def parse_cli_result(stdout: str, stderr: str = "", returncode: int = 0) -> dict:
    try:
        data = json.loads(stdout)
    except Exception as exc:
        raise ValueError(f"Unexpected Claude CLI output (code {returncode}): {(stderr or stdout)[:240]}") from exc

    if data.get("is_error"):
        result = str(data.get("result") or "")
        if _LOGIN_ERROR_RE.fullmatch(result.strip()):
            raise NotLoggedInError(result[:200])
        if result.strip() == "Credit balance is too low":
            raise OutOfCreditsError("Claude account credit balance is too low")
        if _QUOTA_ERROR_RE.fullmatch(result.strip()):
            raise QuotaExceededError(result[:200], parse_quota_reset(result))
        raise ValueError(f"Claude CLI error: {result[:240]}")

    return {
        "text": data.get("result") or "",
        "cost_usd": data.get("total_cost_usd"),
        "duration_s": round((data.get("duration_ms") or 0) / 1000),
        "input_tokens": (data.get("usage") or {}).get("input_tokens"),
    }


def export_snapshot(clone: Path, sha: str, dest: Path, fetch_ref: str) -> None:
    """Export `sha` via `git archive` without `.git` into `dest`."""
    with clone_lock(clone):
        exists = subprocess.run(
            ["git", "-C", str(clone), "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True,
        ).returncode == 0
        if not exists:
            subprocess.run(
                ["git", "-C", str(clone), "fetch", "-q", "origin", fetch_ref],
                check=True,
                capture_output=True,
                timeout=120,
            )
    archive = subprocess.run(
        ["git", "-C", str(clone), "archive", sha], check=True, capture_output=True, timeout=120
    )
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True, capture_output=True)


def run_isolated(
    clone: Path,
    sha: str,
    fetch_ref: str,
    prompt: str,
    system_prompt: str,
    nonce: str,
    *,
    snapshot_root: Path,
    model: str = DEFAULT_CLI_MODEL,
    effort: str = DEFAULT_CLI_EFFORT,
    max_budget_usd: float = 10.0,
    timeout_s: int = 1200,
    extra_files: dict[str, str] | None = None,
    missing_flags: list[str] | None = None,
) -> dict:
    """Run Claude Code read-only inside an ephemeral `git archive` snapshot with nonce-fenced rules."""
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("`claude` CLI not found on PATH")
    snapshot_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="iris-audit-", dir=snapshot_root) as tmp:
        workdir = Path(tmp).resolve()
        export_snapshot(clone, sha, workdir, fetch_ref)
        for rel, content in (extra_files or {}).items():
            target = workdir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        cmd = build_command(exe, prompt, workdir, missing_flags=missing_flags)
        cmd.extend([
            "--system-prompt", f"{system_prompt}\n\n{shield.fence_rule(nonce)}",
            "--model", model,
            "--effort", effort,
            "--max-budget-usd", f"{max_budget_usd:g}",
        ])
        proc = subprocess.run(
            cmd,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=claude_env(),
            stdin=subprocess.DEVNULL,
        )
    return parse_cli_result(proc.stdout, proc.stderr, proc.returncode)
