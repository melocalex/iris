"""End-to-end subprocess tests with stubbed `claude`, `ocr`, and `gh` binaries, plus full eval suite check."""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from pathlib import Path

from agents.iris import maintenance, ocr_engine
from core import claude_cli, db
from core.memory import Memory
from evals.runner import run_all


def _make_stub(directory: Path, name: str, script: str) -> Path:
    path = directory / name
    path.write_text(f"#!/usr/bin/env python3\n{script}\n", encoding="utf-8")
    os.chmod(path, stat.S_IRWXU)
    return path


def _init_two_commit_repo(repo: Path) -> tuple[str, str]:
    repo.mkdir(parents=True)
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    (repo / "src").mkdir()
    (repo / "src" / "main.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=never_leak\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True, env=env)
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (repo / "src" / "main.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "head"], check=True, env=env)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    return base, head


def test_stubbed_claude_cli_run_isolated_and_updater(monkeypatch) -> None:
    flags_out = " ".join(claude_cli.ISOLATION_FLAGS)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        _make_stub(
            bin_dir,
            "claude",
            f"""
import json, os, sys
if "--help" in sys.argv:
    print({flags_out!r})
elif "--version" in sys.argv:
    print("2.5.0 (Claude Code)")
elif "update" in sys.argv:
    print("Already up to date")
else:
    assert "ANTHROPIC_API_KEY" not in os.environ, "API key leaked into CLI!"
    assert not os.path.exists(".git"), ".git must not exist in snapshot!"
    print(json.dumps({{"result": "Audit clean", "total_cost_usd": 0.12, "duration_ms": 1500, "usage": {{"input_tokens": 50}}}}))
""",
        )
        repo = root / "repo"
        _, head = _init_two_commit_repo(repo)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-be-scrubbed")

        res = claude_cli.run_isolated(
            repo, head, head, "audit this", "system", "nonce123", snapshot_root=root / "snaps"
        )
        assert res["text"] == "Audit clean"
        assert res["cost_usd"] == 0.12

        mem = Memory(db.connect(":memory:"))
        upd = maintenance.update_claude_cli(mem)
        assert upd["ran"] is True and upd["missing_flags"] == []


def test_stubbed_ocr_and_gh_attestation(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        _make_stub(
            bin_dir,
            "ocr",
            """
import json, os
assert not os.path.exists(".env"), ".env must be stripped from OCR snapshot!"
assert not os.path.exists(".opencodereview"), ".opencodereview must be stripped!"
print(json.dumps({
    "status": "success",
    "findings": [{"severity": "high", "category": "bug", "path": "src/main.py", "line": 2, "title": "Changed return"}]
}))
""",
        )
        _make_stub(
            bin_dir,
            "gh",
            """
import os, sys
assert os.environ.get("GH_TOKEN") == "app-token"
assert "attestation" in sys.argv and "verify" in sys.argv
print("Verified!")
""",
        )
        repo = root / "repo"
        base, head = _init_two_commit_repo(repo)
        rule = root / "rule.json"
        rule.write_text('{"rules": ["Check bugs"]}', encoding="utf-8")
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")

        parsed = ocr_engine.run_ocr_review(
            repo, base, head, head, rule_file=rule, explicit_bin=str(bin_dir / "ocr")
        )
        assert parsed["coverage"] == "complete"
        assert parsed["findings"][0]["path"] == "src/main.py"

        dummy_bin = root / "dummy_ocr"
        dummy_bin.write_bytes(b"bin")
        maintenance.verify_github_attestation(dummy_bin, "v1.2.3", "app-token")


def test_eval_suite_all_cases_pass() -> None:
    summary = run_all()
    assert summary["false_blockers"] == 0, f"False blockers: {summary}"
    assert summary["passed"] == summary["total"], f"Eval failures: {[r for r in summary['results'] if not r['passed']]}"
