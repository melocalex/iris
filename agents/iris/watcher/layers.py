"""Layered review: pick optional layers per repo/path/risk, run them, and merge their results.

Stage 0 (deterministic preflight) always runs before this module. Optional layers run in a fixed
order (ocr -> llm -> deep). Invariants:
- A layer that was planned but produced nothing (missing tool, error, quota) makes coverage partial,
  so the derived verdict can never be `clean` on a review that did not happen.
- Stage 0 alerts are always added as findings (a floor), so no layer can drop or downgrade a
  deterministic blocker.
- The merged dict is still validated by `core.review.validate_review_dict`; the verdict is derived in code.
"""
from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

from core import secrets
from core.review_config import ReviewLayersConfig

from ..review_engines import ReviewContext, ReviewEngine

LAYER_ORDER = ("ocr", "llm", "deep")
_LIST_KEYS = ("before_merge", "capabilities", "unmapped", "prior_findings")


@dataclass(frozen=True)
class LayerPlan:
    layers: tuple[str, ...]
    deep_engines: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()  # layers dropped on purpose by policy (not a coverage gap)


def plan_layers(
    cfg: ReviewLayersConfig,
    *,
    repo: str,
    touched_files: list[str] | set[str],
    risk_reasons: list[str],
) -> LayerPlan:
    """Resolve the layers for one PR. The first override whose repo and paths match wins.

    A path-scoped override matches only when *every* touched file matches one of its globs, so a PR
    author cannot pull a whole PR under a lighter override by adding one file in that path.
    """
    layers, when = cfg.layers, cfg.deep_when
    files = list(touched_files)
    for ov in cfg.overrides:
        repo_ok = fnmatchcase(repo, ov.repo)
        paths_ok = not ov.paths or (bool(files) and all(any(fnmatchcase(f, g) for g in ov.paths) for f in files))
        if repo_ok and paths_ok:
            layers = ov.layers if ov.layers is not None else layers
            when = ov.deep_when or when
            break
    skipped: list[str] = []
    if "deep" in layers and (when == "never" or (when == "risk" and not risk_reasons)):
        layers = tuple(x for x in layers if x != "deep")
        skipped.append("deep: disabled" if when == "never" else "deep: no risk trigger")
    ordered = tuple(x for x in LAYER_ORDER if x in layers)
    return LayerPlan(ordered, cfg.deep_engines if "deep" in ordered else (), tuple(skipped))


_SEV_RANK = {"blocker": 0, "fix": 1, "suggestion": 2}


def stage0_findings(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Stage 0 alerts into findings with deterministic evidence.

    Alerts sharing (category, path) are grouped into one finding at the highest severity: the review
    validator de-duplicates on (category, path, line), and Stage 0 alerts carry no line, so separate
    findings would silently drop all but the first (possibly a blocker).
    """
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for alert in alerts:
        path = alert.get("path")
        sev = str(alert.get("severity") or "fix")
        cat = str(alert.get("category") or "pattern")
        msg = str(alert.get("message") or "")
        group = groups.get((cat, path or ""))
        if group is None:
            groups[(cat, path or "")] = {
                "id": f"S{len(groups) + 1}",
                "severity": sev,
                "category": cat,
                "claim": msg,
                "mechanism": "Deterministic Stage 0 structural analyzer.",
                "path": path,
                # Analyzers only see added lines, so their line numbers are not file lines.
                "line": None,
                "evidence": f"Stage 0 analyzer on `{path}`" if path else "Stage 0 analyzer (PR metadata / CI checks)",
            }
            continue
        if msg and msg not in group["claim"]:
            group["claim"] = f"{group['claim']} {msg}".strip()
        if _SEV_RANK.get(sev, 9) < _SEV_RANK.get(group["severity"], 9):
            group["severity"] = sev
    return list(groups.values())


def run_layers(plan: LayerPlan, engines: dict[str, ReviewEngine], ctx: ReviewContext) -> dict[str, Any]:
    """Run planned layers (deep tries its engines in order) and merge into one review dict."""
    outputs: list[tuple[str, ReviewEngine, dict[str, Any]]] = []
    gaps: list[str] = []
    engine_notes: list[str] = []
    for layer in plan.layers:
        names = plan.deep_engines if layer == "deep" else (layer,)
        failures: list[str] = []
        for name in names:
            engine = engines.get(name)
            if engine is None:
                failures.append(f"`{name}` not configured")
                continue
            try:
                outputs.append((layer, engine, engine.review(ctx)))
                break
            except Exception as exc:  # noqa: BLE001 - any engine failure degrades coverage, never crashes the review
                failures.append(f"`{name}` failed: {secrets.redact(str(exc))[:160]}")
        else:
            gaps.append(f"{layer} layer did not run ({'; '.join(failures) or 'no engine'})")
            continue
        engine_notes.extend(f"{layer}: {f}" for f in failures)

    merged = _merge([out for _, _, out in outputs])
    # Stage 0 floor: deterministic alerts are always findings, whatever a model layer returned, so a
    # model can never drop or downgrade a Stage 0 blocker.
    merged["findings"] = stage0_findings(list(ctx.stage0.get("alerts") or [])) + merged["findings"]
    # The validator keeps the first finding per (category, path, line). Order by severity so a `fix`
    # from an earlier layer can never shadow a `blocker` that a later layer found on the same line.
    merged["findings"] = sorted(merged["findings"], key=_severity_rank)
    if not outputs:
        gaps.insert(0, "Only the Stage 0 deterministic preflight ran; no review layer produced a result.")
    if gaps:
        merged["coverage"] = "partial"
        merged["coverage_notes"] = [*merged["coverage_notes"], *gaps]
    merged["layers_run"] = [f"{layer}:{engine.name}" for layer, engine, _ in outputs]
    merged["layer_notes"] = engine_notes
    return merged


def _severity_rank(finding: dict[str, Any]) -> int:
    return _SEV_RANK.get(str(finding.get("severity") or "fix").strip().lower(), 9)


def _merge(results: list[dict[str, Any]]) -> dict[str, Any]:
    if len(results) == 1:
        single = dict(results[0])
        single["findings"] = list(single.get("findings") or [])
        single["coverage_notes"] = list(single.get("coverage_notes") or [])
        return single
    merged: dict[str, Any] = {
        "coverage": "complete",
        "coverage_notes": [],
        "summary": "",
        "findings": [],
        "question": "",
        "good": "",
        **{k: [] for k in _LIST_KEYS},
    }
    for idx, res in enumerate(results, start=1):
        if str(res.get("coverage") or "partial").strip().lower() != "complete":
            merged["coverage"] = "partial"
        merged["coverage_notes"].extend(res.get("coverage_notes") or [])
        for j, finding in enumerate(res.get("findings") or [], start=1):
            if isinstance(finding, dict):
                merged["findings"].append({**finding, "id": f"L{idx}.{finding.get('id') or j}"})
        for key in ("summary", "good"):  # the deepest layer (last) wins
            if str(res.get(key) or "").strip():
                merged[key] = res[key]
        if not merged["question"] and str(res.get("question") or "").strip():
            merged["question"] = res["question"]
        for key in _LIST_KEYS:
            for item in res.get(key) or []:
                if item not in merged[key]:
                    merged[key].append(item)
    return merged
