"""Account for shared native review calls, including malformed model responses."""

from contextlib import closing
from threading import Lock
from time import monotonic

from core import db
from core.config import estimate_cost_usd
from core.memory import Memory


class MeteredAdapter:
    def __init__(self, adapter, path, metrics, daily_limit, *, lock=None):
        self.adapter = adapter
        self.path = path
        self.metrics = metrics
        self.daily_limit = daily_limit
        self.lock = lock or Lock()

    @property
    def model(self):
        return self.adapter.model

    @property
    def provider(self):
        return self.adapter.provider

    def call(self, *args, **kwargs):
        # Serialize the check and charge within this daemon. A final call can exceed the limit.
        with self.lock, closing(db.connect(self.path)) as conn:
            mem = Memory(conn)
            if mem.spend_today_usd() >= self.daily_limit:
                self.metrics.inc("iris_review_budget_exhausted_total")
                raise RuntimeError("Daily model budget reached")
            start = monotonic()
            response = self.adapter.call(*args, **kwargs)
            tokens = {
                key: getattr(response, key)
                for key in ("input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens")
            }
            cost = estimate_cost_usd(self.model, **tokens)
            mem.record_usage(
                origin="watcher", provider=self.provider, model=self.model, cost_usd=cost, **tokens
            )
            self.metrics.inc("iris_review_model_cost_usd_total", cost)
            self.metrics.inc("iris_review_model_seconds_total", monotonic() - start)
            self.metrics.inc("iris_review_model_calls_total")
            return response
