"""Review engines: pluggable producers of an Iris review dict (native LLM, OCR, Claude Code CLI, Antigravity).

A chat provider (`core.llm_adapters.ModelAdapter`) answers messages; a review engine reviews a PR. Engines
that need a repository snapshot (OCR, Claude Code CLI) receive the local clone through `ReviewContext`.
Every engine is read-only and returns JSON that `core.review.validate_review_dict` validates; the
verdict is always derived in code from that validated result.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from core import claude_cli, secrets, shield
from core.config import AgentConfig
from core.llm_adapters import ModelAdapter
from core.repo_reader import RepoReader

from .repo_context import answer_with_repo

_REVIEWER_RULES = Path(__file__).with_name("reviewer.md")


@dataclass
class ReviewContext:
    repo: str
    pr_number: int
    head_sha: str
    title: str
    body: str
    diff: str
    prompt: str
    reviewer_prompt: str
    nonce: str
    stage0: dict[str, Any] = field(default_factory=dict)
    base_sha: str = ""
    fetch_ref: str = ""
    clone: Path | None = None
    open_repo: Callable[[], RepoReader] | None = None  # set when `review.repo_context` is on
    prior_ids: frozenset[str] = frozenset()  # earlier findings that this prompt asks about


class ReviewEngine(Protocol):
    name: str

    def review(self, ctx: ReviewContext) -> dict[str, Any]: ...


def extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("Model output did not contain a JSON object")
    return json.loads(raw[start : end + 1])


class LLMEngine:
    """Native review through any chat provider (or a FallbackAdapter chain)."""

    name = "llm"

    def __init__(self, adapter: ModelAdapter, *, max_tokens: int = 4096, max_steps: int = 8) -> None:
        self.adapter = adapter
        self.max_tokens = max_tokens
        self.max_steps = max_steps

    def review(self, ctx: ReviewContext) -> dict[str, Any]:
        if ctx.open_repo is not None:
            text, gaps = answer_with_repo(self.adapter, ctx, max_steps=self.max_steps)
            result = extract_json_object(text)
            if gaps:
                # The validator never accepts complete coverage with a note.
                result["coverage_notes"] = [*(result.get("coverage_notes") or []), *gaps]
            return result
        resp = self.adapter.call(
            f"{ctx.reviewer_prompt}\n\n{shield.fence_rule(ctx.nonce)}",
            [{"role": "user", "content": ctx.prompt}],
            [],
            max_tokens=self.max_tokens,
        )
        return extract_json_object(resp.text)


class FnEngine:
    """Wraps a caller-supplied `review_fn(prompt, stage0) -> dict` (tests, custom engines)."""


    def __init__(self, fn: Callable[[str, dict[str, Any]], dict[str, Any]], *, name: str = "custom") -> None:
        self.fn = fn
        self.name = name

    def review(self, ctx: ReviewContext) -> dict[str, Any]:
        return self.fn(ctx.prompt, ctx.stage0)


def _require_clone(ctx: ReviewContext, engine: str) -> Path:
    if ctx.clone is None or not ctx.head_sha:
        raise RuntimeError(f"{engine} needs a local clone and head SHA")
    return ctx.clone


class OCREngine:
    """Open Code Review on a sanitized two-commit snapshot. It never sees Stage 0 alerts."""

    name = "ocr"

    def __init__(
        self,
        *,
        rule_file: Path | None = None,
        explicit_bin: str = "",
        model: str = "",
        provider_key_name: str = "",
        provider_key_value: str = "",
    ) -> None:
        self.rule_file = rule_file or _REVIEWER_RULES
        self.explicit_bin = explicit_bin
        self.model = model
        self.provider_key_name = provider_key_name
        self.provider_key_value = provider_key_value

    def review(self, ctx: ReviewContext) -> dict[str, Any]:
        from .ocr_engine import run_ocr_review

        clone = _require_clone(ctx, "OCR")
        if not ctx.base_sha:
            raise RuntimeError("OCR needs the PR base SHA")
        return run_ocr_review(
            clone,
            ctx.base_sha,
            ctx.head_sha,
            ctx.fetch_ref,
            rule_file=self.rule_file,
            explicit_bin=self.explicit_bin,
            model=self.model,
            provider_key_name=self.provider_key_name,
            provider_key_value=self.provider_key_value,
        )


class ClaudeCLIEngine:
    """Deep read-only audit with the local Claude Code CLI inside an ephemeral `git archive` snapshot."""

    name = "claude_cli"

    def __init__(
        self,
        *,
        snapshot_root: Path,
        model: str = claude_cli.DEFAULT_CLI_MODEL,
        effort: str = claude_cli.DEFAULT_CLI_EFFORT,
        max_budget_usd: float = 10.0,
    ) -> None:
        self.snapshot_root = snapshot_root
        self.model = model
        self.effort = effort
        self.max_budget_usd = max_budget_usd
        self._missing_flags: list[str] | None = None
        self._lock = threading.Lock()

    def _verified_missing_flags(self) -> list[str]:
        """Check the isolation flags once per process; `run_isolated` refuses to run if any is missing."""
        with self._lock:
            if self._missing_flags is None:
                exe = shutil.which("claude")
                if not exe:
                    raise RuntimeError("`claude` CLI not found on PATH")
                self._missing_flags = claude_cli.verify_isolation_flags(exe)
            return self._missing_flags

    def review(self, ctx: ReviewContext) -> dict[str, Any]:
        clone = _require_clone(ctx, "Claude Code CLI")
        result = claude_cli.run_isolated(
            clone,
            ctx.head_sha,
            ctx.fetch_ref,
            ctx.prompt,
            ctx.reviewer_prompt,
            ctx.nonce,
            snapshot_root=self.snapshot_root,
            model=self.model,
            effort=self.effort,
            max_budget_usd=self.max_budget_usd,
            missing_flags=self._verified_missing_flags(),
        )
        return extract_json_object(result["text"])


class AntigravityEngine:
    """Deep read-only audit through the optional `google-antigravity` SDK (diff only, no snapshot)."""

    name = "antigravity"

    def review(self, ctx: ReviewContext) -> dict[str, Any]:
        from .antigravity_engine import run_antigravity_review

        return run_antigravity_review(
            repo=ctx.repo,
            pr_number=ctx.pr_number,
            head_sha=ctx.head_sha,
            title=ctx.title,
            body=ctx.body,
            diff=str(ctx.stage0.get("prioritized_diff") or ctx.diff),
            stage0_alerts=list(ctx.stage0.get("alerts") or []),
        )


def _ocr_credentials(cfg: AgentConfig, environ: dict[str, str] | None) -> dict[str, str]:
    """OCR calls a model itself: hand it the first keyed provider's key under the conventional unprefixed
    name (e.g. `ANTHROPIC_API_KEY`), only inside OCR's isolated subprocess environment.

    Uses the configured providers even when `llm.enabled` is false, so OCR-only mode keeps working.
    """
    for settings in (p for p in cfg.llm.providers if p.enabled):
        env_name = cfg.llm.api_key_env(cfg.prefix, settings.name)
        value = secrets.get_secret(env_name, environ=environ) if env_name else None
        if value:
            return {
                "provider_key_name": f"{settings.name.upper().replace('-', '_')}_API_KEY",
                "provider_key_value": value,
            }
    return {}


# Plug-in engines: name -> factory(cfg) returning an engine, or None when it does not apply to this config.
_EXTRA_ENGINES: dict[str, Callable[[AgentConfig], ReviewEngine | None]] = {}


def register_engine(name: str, factory: Callable[[AgentConfig], ReviewEngine | None]) -> None:
    _EXTRA_ENGINES[name.strip().lower()] = factory


def build_engines(
    cfg: AgentConfig,
    *,
    adapter: ModelAdapter | None = None,
    ocr_rule_file: Path | None = None,
    snapshot_root: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, ReviewEngine]:
    """Instantiate every engine this config allows. Missing tools fail at review time, not at boot.

    `claude_cli` is only built when `enable_claude_cli` is on, so the prod boot check keeps covering it.
    """
    engines: dict[str, ReviewEngine] = {}
    if adapter is not None:
        engines["llm"] = LLMEngine(adapter)
    engines["ocr"] = OCREngine(rule_file=ocr_rule_file, **_ocr_credentials(cfg, environ))
    if cfg.enable_claude_cli:
        root = snapshot_root or Path(cfg.workspace_dir or tempfile.gettempdir()) / "snapshots"
        engines["claude_cli"] = ClaudeCLIEngine(
            snapshot_root=root,
            effort=cfg.llm.review_effort,
            max_budget_usd=cfg.budget.audit_max_usd,
        )
    engines["antigravity"] = AntigravityEngine()
    for name, factory in _EXTRA_ENGINES.items():
        engine = factory(cfg)
        if engine is not None:
            engines[name] = engine
    return engines
