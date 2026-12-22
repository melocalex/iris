"""Layered review: pick optional layers per repo/path/risk, run them, and merge their results.

Stage 0 (deterministic preflight) always runs before this module. Optional layers run in a fixed
order (ocr -> llm -> deep). Invariants:
- A layer that was planned but produced nothing (missing tool, error, quota) makes coverage partial,
  so the derived verdict can never be `clean` on a review that did not happen.
- Stage 0 alerts are not merged here: `review_runner` passes them to `validate_review_dict(stage0_alerts=...)`,
  which adds them as findings in code, so no layer can drop or downgrade a deterministic blocker.
- The merged dict is still validated by `core.review.validate_review_dict`; the verdict is derived in code.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

from core import secrets
from core.review.schema import as_list
from core.review_config import ReviewLayersConfig

from ..review_engines import ReviewContext, ReviewEngine
from . import followup

LAYER_ORDER = ("ocr", "llm", "deep")
_LIST_KEYS = ("before_merge", "capabilities", "unmapped", "prior_findings", "walkthrough", "review_notes")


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
        paths_ok = not ov.paths or (
            bool(files) and all(any(fnmatchcase(f, g) for g in ov.paths) for f in files)
        )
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


def run_layers(
    plan: LayerPlan,
    engines: dict[str, ReviewEngine],
    ctx: ReviewContext,
    *,
    batches: list[ReviewContext] | None = None,
) -> dict[str, Any]:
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
                if layer == "llm" and batches:
                    for index, batch in enumerate(batches, 1):
                        result = engine.review(batch)
                        findings = result.get("findings")
                        if not isinstance(findings, list) or not all(isinstance(f, dict) for f in findings):
                            raise ValueError(f"Invalid findings in batch {index}")
                        priors = followup.batch_answers(result.get("prior_findings"), batch.prior_ids)
                        result = {**result, "prior_findings": priors}
                        outputs.append((layer, engine, result))
                else:
                    outputs.append((layer, engine, engine.review(ctx)))
                break
            except Exception as exc:  # noqa: BLE001 - any engine failure degrades coverage, never crashes the review
                failures.append(f"`{name}` failed: {secrets.redact(str(exc))[:160]}")
        else:
            gaps.append(f"{layer} layer did not run to completion ({'; '.join(failures) or 'no engine'})")
            continue
        engine_notes.extend(f"{layer}: {f}" for f in failures)

    # Every engine gets the same prompt. Only the `llm` layer writes the walkthrough, or files appear twice.
    merged = _merge([out if layer == "llm" else {**out, "walkthrough": []} for layer, _, out in outputs])
    # Most severe first, whatever the layer order: a `fix` from an earlier layer must never shadow a
    # `blocker` a later layer found on the same line (the validator also keeps the more severe one).
    merged["findings"] = sorted(merged["findings"], key=_severity_rank)
    if not outputs:
        gaps.insert(0, "Only the Stage 0 deterministic preflight ran; no review layer produced a result.")
    if gaps:
        merged["coverage"] = "partial"
        merged["coverage_notes"] = [*merged["coverage_notes"], *gaps]
    merged["layer_failed"] = bool(plan.layers and gaps)
    merged["layers_run"] = [f"{layer}:{engine.name}" for layer, engine, _ in outputs]
    merged["layer_notes"] = engine_notes
    return merged


def _severity_rank(finding: Any) -> int:
    if not isinstance(finding, dict):
        return 9
    return _SEV_RANK.get(str(finding.get("severity") or "fix").strip().lower(), 9)


def _merge(results: list[dict[str, Any]]) -> dict[str, Any]:
    if len(results) == 1:
        single = dict(results[0])
        single["findings"] = as_list(single.get("findings"))
        single["coverage_notes"] = as_list(single.get("coverage_notes"))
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
        merged["coverage_notes"].extend(as_list(res.get("coverage_notes")))
        for j, finding in enumerate(as_list(res.get("findings")), start=1):
            if isinstance(finding, dict):
                finding = {**finding, "id": f"L{idx}.{finding.get('id') or j}"}
            merged["findings"].append(finding)  # the validator reports one that it cannot read
        for key in ("summary", "good"):  # the deepest layer (last) wins
            if str(res.get(key) or "").strip():
                merged[key] = res[key]
        if not merged["question"] and str(res.get("question") or "").strip():
            merged["question"] = res["question"]
        for key in _LIST_KEYS:
            for item in as_list(res.get(key)):
                if item not in merged[key]:
                    merged[key].append(item)
    return merged
