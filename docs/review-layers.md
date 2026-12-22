# Layered Reviews

Every PR goes through **Stage 0** (the deterministic preflight: SQL and ORM migrations, Python AST,
JS/TS, CI checks, custom rules). Stage 0 always runs and spends no tokens. After it, Iris runs the
optional layers you choose:

| Layer | Engine(s) | Needs |
| --- | --- | --- |
| `ocr` | Open Code Review on a sanitized two-commit snapshot | `ocr` binary, local clone |
| `llm` | Native review through the LLM provider chain ([`llm-providers.md`](llm-providers.md)) | an enabled provider |
| `deep` | `claude_cli` (read-only `git archive` snapshot), then `antigravity` (SDK), in order | `review.enable_claude_cli` / `google-antigravity` |

Layers run in a fixed order: `ocr`, then `llm`, then `deep`.

## Configuration

```yaml
review:
  layers: [stage0, llm, deep]     # stage0 is implicit; [] or [stage0] = Stage 0 only
  deep:
    engines: [claude_cli, antigravity]   # ordered fallback
    when: risk                   # always | risk (auth, payments, migrations, CI, large diffs) | never
  overrides:                     # YAML only; the first match wins
    - repo: your-org/docs-site
      layers: [stage0]           # no LLM spend on docs
    - repo: your-org/api
      paths: ["migrations/*", "src/billing/*"]
      layers: [ocr, llm, deep]
      deep_when: always
```

Common setups:

- **Only OCR, no deep review:** `layers: [ocr]`
- **Stage 0 only (no LLM at all):** `layers: [stage0]` plus `llm.enabled: false`
- **LLM always, deep audit on risky PRs:** `layers: [llm, deep]` with `deep.when: risk`

A path-scoped override applies only when **every** file in the PR matches one of its `paths`. A PR author
cannot pull a whole PR under a lighter override by adding one file there. To escalate risky paths, use
`deep.when: risk`: it fires when any touched file is risky (auth, payments, migrations, CI) or the diff is
large.

Env overrides: `IRIS_REVIEW_LAYERS=ocr,llm`, `IRIS_REVIEW_DEEP_ENGINES=antigravity`,
`IRIS_REVIEW_DEEP_WHEN=always`. The legacy `review.engine: native|ocr` still works and maps to
`layers: [llm]` / `layers: [ocr]` when `review.layers` is not set. `override.paths` patterns use
`fnmatch`, so `*` also matches `/`.

## Invariants

- **The verdict is derived in code** from the merged, validated findings (`core/review/`); no layer
  picks a label.
- **A layer that was planned but produced nothing** (tool missing, error, quota, every deep engine
  failed) makes coverage `partial`, so the verdict cannot be `clean`.
- **A remark is not a gap.** An entry in `coverage_notes` makes coverage `partial`. An entry in `review_notes`, for
  example "did not run the PR code", is only shown.
- **Stage 0 alone is never `clean`.** With zero alerts it is `inconclusive` (no operator approval
  prompt); with alerts, they become findings and set the verdict.
- **No Stage 0 finding is dropped.** `validate_review_dict(stage0_alerts=...)` adds every Stage 0 alert
  as a finding in code, whatever a layer returned, so no model can drop or downgrade a deterministic
  blocker. Layers never add Stage 0 findings themselves, so they are not duplicated.
- Findings are ordered most severe first, so a `fix` from an earlier layer never shadows a `blocker` that
  a later layer found on the same line.
- When several layers run, findings are concatenated with layer-prefixed ids (`L1.A1`, `L2.A1`). The
  summary comes from the deepest layer that ran.

## Programmatic use

```python
from agents.iris.review_engines import build_engines
from agents.iris.watcher import execute_pr_review
from core import config, engine

cfg = config.AgentConfig.from_sources(yaml_path=Path("config/iris.yml"))
adapter = engine.build_adapter(cfg) if cfg.llm.active_providers else None
engines = build_engines(cfg, adapter=adapter)

result = execute_pr_review(
    mem=mem, repo=repo, pr=pr, diff=diff, checks=checks, reviewer_prompt=rules,
    layers_config=cfg.review_layers, engines=engines, clone=Path(cfg.clones_dir) / repo,
)
```

OCR calls a model itself. It receives the first configured provider's key (even with `llm.enabled: false`, so OCR-only mode works), under its conventional unprefixed
name (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...), and only inside its isolated subprocess environment.
The Claude Code CLI never receives any provider key; it uses its own login.

The `ocr` and `claude_cli` engines need `clone`, the local object clone used to export snapshots.
Without it, those layers report a coverage gap instead of failing the review.

`execute_pr_review(review_fn=...)` and `execute_pr_review(adapter=...)` without `layers_config` keep
the previous single-engine behaviour.

Enable `review.watch_enabled` to run these layers in the daemon. See the [operating guide](production.md) for GitHub App permissions, clone layout and advisory mode.

## Adding an engine

```python
from agents.iris.review_engines import register_engine

class SemgrepEngine:
    name = "semgrep"

    def review(self, ctx):     # ctx: ReviewContext (diff, prompt, clone, head/base SHA, Stage 0)
        return {"coverage": "complete", "findings": [...]}

register_engine("semgrep", lambda cfg: SemgrepEngine())
```

Then use it as a deep engine: `review.deep.engines: [semgrep, claude_cli]`.
