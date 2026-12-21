"""Org-agnostic parser for repository `.capabilities.yml` maps."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .config import load_yaml_file


@dataclass(frozen=True)
class Capability:
    key: str
    title: str
    what: str
    stakes: str = ""
    spans: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class CapabilityMap:
    repo: str
    capabilities: tuple[Capability, ...] = ()
    ignore: tuple[str, ...] = ()


def _normalize_rel_path(raw: str) -> str:
    norm = raw.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def load_capability_map(repo: str, yaml_path: Path) -> CapabilityMap:
    data = load_yaml_file(yaml_path)
    caps: list[Capability] = []
    for key, val in (data.get("capabilities") or {}).items():
        if not isinstance(val, dict):
            continue
        caps.append(
            Capability(
                key=str(key),
                title=str(val.get("title") or key),
                what=str(val.get("what") or ""),
                stakes=str(val.get("stakes") or ""),
                spans=tuple(str(s) for s in (val.get("spans") or [])),
                paths=tuple(_normalize_rel_path(str(p)) for p in (val.get("paths") or [])),
            )
        )
    ignore = tuple(_normalize_rel_path(str(p)) for p in (data.get("ignore") or []))
    return CapabilityMap(repo=repo, capabilities=tuple(caps), ignore=ignore)


def map_files(cap_map: CapabilityMap, files: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Map changed file paths to capabilities by longest matching prefix. Returns (mapped, unmapped)."""
    mapped: dict[str, list[str]] = {}
    unmapped: list[str] = []
    for raw in files:
        path = _normalize_rel_path(raw)
        if any(path.startswith(ig) for ig in cap_map.ignore):
            continue
        best_key: str | None = None
        best_len = -1
        for cap in cap_map.capabilities:
            for prefix in cap.paths:
                if path.startswith(prefix) and len(prefix) > best_len:
                    best_key = cap.key
                    best_len = len(prefix)
        if best_key:
            mapped.setdefault(best_key, []).append(path)
        else:
            unmapped.append(path)
    return mapped, unmapped
