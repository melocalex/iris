"""Locale-aware post-LLM guardrails: tic blocker, claim verifier, and output cleaner."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import load_yaml_file


@dataclass
class LocalePack:
    code: str
    tics: dict[str, re.Pattern[str]] = field(default_factory=dict)
    claims: dict[str, re.Pattern[str]] = field(default_factory=dict)


def load_locale_pack(locales_dir: Path, code: str) -> LocalePack:
    """Load tic/claim regex packs from `locales/<code>.yml` (never hardcodes one language)."""
    path = locales_dir / f"{code}.yml"
    data = load_yaml_file(path) if path.exists() else {}
    tics = {k: re.compile(v, re.I) for k, v in (data.get("tics") or {}).items()}
    claims = {k: re.compile(v, re.I) for k, v in (data.get("claims") or {}).items()}
    return LocalePack(code=code, tics=tics, claims=claims)


def find_tics(text: str, user_input: str, pack: LocalePack) -> list[str]:
    """Return banned catchphrases that the model introduced without the user using them first."""
    low_in = (user_input or "").lower()
    hits: list[str] = []
    for label, pat in pack.tics.items():
        if pat.search(text or "") and not pat.search(low_in):
            hits.append(label)
    return hits


def find_unbacked_claims(
    text: str,
    pack: LocalePack,
    verifiers: dict[str, Callable[[], bool]],
) -> list[str]:
    """Flag claims like 'I approved/merged/scheduled' when no tool confirmed them in this turn."""
    violations: list[str] = []
    for label, pat in pack.claims.items():
        if pat.search(text or ""):
            check = verifiers.get(label)
            if check is not None and not check():
                violations.append(label)
    return violations
