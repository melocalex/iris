"""Review layer configuration: which optional layers run after the always-on Stage 0 preflight.

Kept free of `core.config` imports so `config` can depend on it without a cycle.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Optional review layers that run after the always-on Stage 0 preflight.
REVIEW_LAYERS = ("ocr", "llm", "deep")
DEEP_WHEN = ("always", "risk", "never")


def _names(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    items = value if isinstance(value, (list, tuple, set, frozenset)) else str(value).split(",")
    return tuple(str(x).strip() for x in items if str(x).strip())


@dataclass(frozen=True)
class LayerOverride:
    """Per-repo / per-path review layer selection (YAML only). First matching override wins."""

    repo: str = "*"
    paths: tuple[str, ...] = ()
    layers: tuple[str, ...] | None = None
    deep_when: str | None = None


def normalize_layers(value: Any) -> tuple[str, ...]:
    """Parse a layer list. `stage0` is always on, so it (and `none`) are accepted and dropped."""
    out: list[str] = []
    for name in _names(value):
        norm = name.lower()
        if norm in ("stage0", "none"):
            continue
        if norm not in REVIEW_LAYERS:
            raise ValueError(f"Unknown review layer {name!r} (expected: stage0, {', '.join(REVIEW_LAYERS)})")
        if norm not in out:
            out.append(norm)
    return tuple(out)


def _check_deep_when(value: str) -> str:
    norm = value.strip().lower()
    if norm not in DEEP_WHEN:
        raise ValueError(f"Invalid review.deep.when {value!r} (expected one of {', '.join(DEEP_WHEN)})")
    return norm


@dataclass
class ReviewLayersConfig:
    layers: tuple[str, ...] = ("llm",)
    deep_engines: tuple[str, ...] = ("claude_cli", "antigravity")
    deep_when: str = "risk"
    overrides: tuple[LayerOverride, ...] = ()

    def __post_init__(self) -> None:
        self.layers = normalize_layers(self.layers)
        self.deep_when = _check_deep_when(self.deep_when)
        for ov in self.overrides:
            if ov.layers is not None:
                normalize_layers(ov.layers)
            if ov.deep_when is not None:
                _check_deep_when(ov.deep_when)


def parse_layer_overrides(raw: Any) -> tuple[LayerOverride, ...]:
    out: list[LayerOverride] = []
    for item in raw or []:
        if not isinstance(item, dict):
            raise ValueError("review.overrides entries must be mappings")
        out.append(
            LayerOverride(
                repo=str(item.get("repo") or "*"),
                paths=_names(item.get("paths")),
                layers=normalize_layers(item["layers"]) if "layers" in item else None,
                deep_when=str(item["deep_when"]) if item.get("deep_when") else None,
            )
        )
    return tuple(out)
