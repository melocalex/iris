"""Public-repository hygiene guard: zero company leaks, zero ghosts, zero god-files."""
from __future__ import annotations

import re
from pathlib import Path

from agents.iris.agent import IRIS

ROOT = Path(__file__).resolve().parent.parent

_FORBIDDEN_RE = re.compile(
    r"bloomx|cdxnext|nextpos|atlas-raven|platform-atlas|raccoon|rabbit|rhino|"
    r"auttar|daje|vendas_relatorio|ops-chaves-criticas|rooster",
    re.I,
)
_MAX_MODULE_LINES = 400


_SKIP_DIRS = frozenset({".git", ".venv", "__pycache__", ".pytest_cache", "store", "clones", "tmp", "secrets"})


def test_zero_company_strings_or_legacy_ghosts() -> None:
    hits: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in _SKIP_DIRS for part in path.parts):
            continue
        if path.name == "test_hygiene_and_leaks.py":
            continue
        if path.suffix in (".py", ".md", ".yml", ".yaml", ".json", ".toml", ".service") or path.name == "Dockerfile":
            text = path.read_text(encoding="utf-8", errors="ignore")
            for m in _FORBIDDEN_RE.finditer(text):
                hits.append(f"{path.relative_to(ROOT)}: {m.group(0)}")
    assert not hits, f"Proprietary/legacy strings leaked:\n" + "\n".join(hits)


def test_no_god_files_in_source() -> None:
    oversized: list[str] = []
    for folder in ("core", "agents"):
        for path in (ROOT / folder).rglob("*.py"):
            count = len(path.read_text(encoding="utf-8").splitlines())
            if count > _MAX_MODULE_LINES:
                oversized.append(f"{path.relative_to(ROOT)}: {count} lines (max {_MAX_MODULE_LINES})")
    assert not oversized, f"Oversized modules found:\n" + "\n".join(oversized)


def test_agent_uses_explicit_allowlist() -> None:
    assert isinstance(IRIS.tools, frozenset)
    assert len(IRIS.tools) > 0
