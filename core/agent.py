"""Agent identity and registry. One process runs one isolated agent."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .shield import ShieldPolicy

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Agent:
    slug: str
    name: str
    persona: str
    contract: str
    tools: frozenset[str]  # Explicit allowlist required; never None
    deny: frozenset[str] = frozenset()
    shield: ShieldPolicy = field(default_factory=ShieldPolicy)
    voice_footer: str = ""
    loops: tuple[Callable, ...] = ()
    help_summary: dict[str, list[str]] = field(default_factory=dict)
    on_first_contact: str = "Ask me 'what can you do' to see my scope."
    on_message: Callable | None = None
    on_reaction: Callable | None = None
    request_approval: Callable | None = None
    fast_path: Callable | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.tools, frozenset):
            raise TypeError(f"{self.slug}: Agent.tools must be an explicit frozenset (never None)")
        overlap = self.tools & self.deny
        if overlap:
            raise ValueError(f"{self.slug}: tools appear in both allowlist and deny list: {sorted(overlap)}")

    @property
    def prefix(self) -> str:
        return self.slug.upper().replace("-", "_")

    @property
    def db_path(self) -> Path:
        return ROOT / "store" / f"{self.slug}.db"


REGISTRY: dict[str, Agent] = {}
_CURRENT: Agent | None = None


def register(agent: Agent) -> Agent:
    REGISTRY[agent.slug] = agent
    return agent


def use(agent: Agent) -> Agent:
    global _CURRENT
    _CURRENT = agent
    return agent


def current() -> Agent:
    if _CURRENT is None:
        raise RuntimeError("No active agent; call core.agent.use(agent) before starting runtime.")
    return _CURRENT
