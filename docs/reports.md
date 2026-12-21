# Generic Report Builder

All company-specific sales reporting code has been removed. Instead, `core/reports.py` gives any agent a reusable, hallucination-proof reporting pipeline:

1. **`fetch()`** — pulls raw data from an API, SQLite DB, GitHub, or read-only observability source.
2. **`aggregate(raw)`** — computes totals, rates, deltas, rankings, and SLAs deterministically in Python (**zero LLM arithmetic**).
3. **Shield pass** — masks PII and replaces sensitive names with aliases (`mask_and_alias()`).
4. **`render(title, stats)`** — produces clean Markdown (or custom channel blocks).
5. **Optional `commentary_fn`** — receives *only* the locked, masked numbers to add a concise narrative summary in Level 1 neutral tone. If the LLM call fails, the raw deterministic report still ships.

## Example: Registering a Custom Report
```python
from core.reports import ReportDefinition, ReportRegistry, pr_health_aggregator, run_report

registry = ReportRegistry()
registry.register(ReportDefinition(
    name="weekly_pr_health",
    title="Weekly PR Review Health",
    fetch=lambda: {"reviews": []},
    aggregate=pr_health_aggregator,
    language="auto",
    commentary_enabled=False,
))
output = run_report(registry.get("weekly_pr_health"))
print(output["markdown"])
```
See [`config/reports.example.yml`](../config/reports.example.yml) for declarative scheduling.
