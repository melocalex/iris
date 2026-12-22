"""Opt-in review routing among configured providers with known prices."""

from __future__ import annotations

import math
import os
from dataclasses import replace
from threading import Lock

from core.config import DEFAULT_PRICING, estimate_cost_usd
from core.llm_adapters import FallbackAdapter, build_adapter
from ..review_engines import LLMEngine
from .usage import MeteredAdapter


def known_price(model):
    key = model.upper().replace("-", "_").replace(".", "_")
    if any(model.startswith(m) for m in DEFAULT_PRICING):
        return True
    try:
        values = [float(v) for v in os.getenv("IRIS_PRICE_" + key, "").split(",")]
    except ValueError:
        return False
    return len(values) == 4 and all(math.isfinite(v) and v >= 0 for v in values)


def risk_class(stage0, reasons):
    # Style advice from an external linter is no reason to pay for the stronger model.
    alerts = [
        a for a in stage0["alerts"]
        if not a.get("linter") or a["severity"] == "blocker" or a["category"] != "pattern"
    ]
    if reasons or alerts or stage0["coverage_gaps"] or stage0["diff_truncated"]:
        return "elevated"
    return "routine"


class RoutedEngine:
    name = "llm"

    def __init__(self, primary, path, metrics, daily_limit, economy=None, max_steps=8):
        self.primary = primary
        self.max_steps = max_steps
        self.candidates = list(primary.adapters) if isinstance(primary, FallbackAdapter) else [primary]
        if economy is not None:
            self.candidates.append(economy)
        self.path, self.metrics, self.limit = path, metrics, daily_limit
        self.lock = Lock()

    def review(self, ctx):
        route = ctx.stage0.get("risk", "elevated")
        selected = self.primary
        if route == "routine":
            # Unknown prices cannot justify a change from the operator's primary.
            candidates = [a for a in self.candidates if known_price(a.model)]
            if candidates and candidates[0] is self.candidates[0]:
                tokens = max(1, (len(ctx.prompt) + len(ctx.reviewer_prompt)) // 4)

                def price(a):
                    return estimate_cost_usd(a.model, tokens, 0, 0, 1024)

                best = min(candidates, key=price)
                if price(best) < price(candidates[0]):
                    normal = (
                        self.primary.adapters if isinstance(self.primary, FallbackAdapter) else [self.primary]
                    )
                    selected = FallbackAdapter([best] + [a for a in normal if a is not best])
                    self.metrics.inc("iris_route_economy_total")
        adapter = MeteredAdapter(selected, self.path, self.metrics, self.limit, lock=self.lock)
        return LLMEngine(adapter, max_steps=self.max_steps).review(ctx)


def configured_router(cfg, adapter, path, metrics):
    economy = None
    if cfg.economy_model:
        settings = replace(cfg.llm.active_providers[0], model=cfg.economy_model)
        economy = build_adapter(replace(cfg, llm=replace(cfg.llm, providers=(settings,))))
    return RoutedEngine(adapter, path, metrics, cfg.budget.day_usd, economy, cfg.llm.max_tool_steps)
