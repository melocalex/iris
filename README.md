<p align="center">
  <img src="assets/iris-banner.png" width="100%" alt="Iris — Zero mercy for bad diffs." />
</p>

# Iris

**Iris is a self-hosted code reviewer for pull requests.** Run checks on a local Git diff, embed the reviewer in an MCP host, or connect it to GitHub. The core uses only the Python standard library. Language models are optional.

[See it work](#see-it-work) · [Quick start](#quick-start) · [Architecture](#architecture) · [GitHub](#github) · [Limits](#limits) · [Evaluation](#evaluation) · [Documentation](#documentation) · [Contributing](#contributing) · [MIT license](LICENSE)

Iris separates finding a problem from deciding whether it blocks a change. A model can propose a finding. Python checks the evidence, preserves deterministic findings and computes the verdict. If the review missed part of the diff, the GitHub check stays pending unless a blocker already requires changes.

Iris grew out of a private reviewer that observed **832 pull requests across 36 repositories** and posted **1,438 reviews**. The [deployment history](docs/evaluation.md#private-deployment-history) and the [public test suite](#evaluation) describe separate systems.

## See it work

<p align="center">
  <img src="assets/iris-review-example.png" width="100%" alt="One pull request with two blockers. Stage 0 flags a NOT NULL column without a default and a payment update without a status guard. The default and spicy voices explain the same findings." />
</p>

### What Stage 0 catches

Each row is a case in [`evals/cases.py`](evals/cases.py). The third column is the exact Stage 0 message. CI runs every case. No model and no key are needed.

| The PR adds | Severity | Iris says |
| --- | --- | --- |
| `requests.get(url, verify=False, timeout=5)` | blocker | TLS certificate verification disabled (`verify=False`). |
| `logger.info(api_key)` | blocker | Possible secret/PII identifier logged in `info()`: `api_key`. |
| `while True:` → `fetch_jobs()` | blocker | Unbounded `while True:` loop with no break, return, raise, or sleep/backoff. |
| `const totalAmount = payload.amount ?? 0;` | blocker | Silent `?? 0` / `\|\| 0` fallback on a monetary field can alter charged/settled amounts. |
| `db.payment.update({ where: { id }, data: { status: 'CAPTURED' } })` | blocker | Status/state `.update()` does not guard the expected prior status inside `where` (TOCTOU race). |
| `CREATE INDEX idx_invoices_org ON invoices (org_id);` | fix | CREATE INDEX without CONCURRENTLY blocks writes on hot tables (PostgreSQL). |
| `const total = pages[0]?.total ?? 0;` | none | No finding. A page count is not money. This case is a clean control. |

### What a model cannot do

A model can propose findings. Python decides which findings count. Run this script from the Iris checkout.

```python
from agents.iris.preflight import analyze_pr
from core.review.schema import validate_review_dict


def review(diff, model_review, **kwargs):
    stage0 = analyze_pr(diff)
    result = validate_review_dict(
        model_review, stage0_alerts=stage0["alerts"],
        touched_files=set(stage0["touched_files"]), diff=diff, **kwargs,
    )
    return result.verdict, [(f.severity, f.category) for f in result.findings]


tls = ("diff --git a/app/client.py b/app/client.py\n@@ -0,0 +1,2 @@\n"
       "+import requests\n+r = requests.get(url, verify=False, timeout=5)\n")
calc = "diff --git a/app/calc.py b/app/calc.py\n@@ -0,0 +1 @@\n+total = amount * 100\n"
lgtm = {"coverage": "complete", "findings": []}
fake = {"coverage": "complete", "findings": [{
    "severity": "blocker", "category": "integrity", "path": "app/calc.py", "line": 1,
    "evidence": "total = amount * 100 * 100"}]}
real = {"coverage": "complete", "findings": [{
    "severity": "blocker", "category": "integrity", "path": "app/calc.py", "line": 1,
    "evidence": "total = amount * 100"}]}

print(review(tls, lgtm))                         # 1. LGTM on a Stage 0 blocker
print(review(calc, fake))                        # 2. invented quote
print(review(calc, real))                        # 3. exact quote
print(review(calc, lgtm, diff_truncated=True))   # 4. partial read, "complete" claim
```

```text
('blocker', [('blocker', 'security')])
('nonblocking', [('fix', 'unproven')])
('blocker', [('blocker', 'integrity')])
('inconclusive', [])
```

1. The model says "LGTM". Stage 0 found `verify=False`, so the verdict stays `blocker`.
2. The model quotes a line that the diff does not contain. Python changes the finding to `fix` / `unproven`.
3. The model quotes the added line exactly. The blocker stays.
4. The diff was truncated. The model claims complete coverage. Python sets the verdict to `inconclusive`.

Text in a PR can also try to give orders to the model. Python code fences that text and locks sensitive tools.

<p align="center">
  <img src="assets/iris-security-boundary.png" width="100%" alt="Untrusted PR and chat text goes through fence_untrusted, the taint bit, mask_pii and the tool gate. Production reads and writes stay blocked when the turn is tainted. validate_review and preflight_pr stay allowed." />
</p>

## Quick start

The example runs locally without a GitHub account, database server or model key. From Bash or Zsh with Git and Python 3.11 or later, install Iris from source.

```sh
git clone https://github.com/melocalex/iris.git
cd iris
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
iris --preflight examples/orders.diff
```

The [example migration](examples/orders.diff) adds a required column to an existing table.

```diff
+ALTER TABLE orders ADD COLUMN currency TEXT NOT NULL;
```

Iris reports one finding in the JSON `alerts` array.

```json
{
  "severity": "blocker",
  "category": "integrity",
  "path": "migrations/001.sql",
  "message": "ADD COLUMN ... NOT NULL without DEFAULT breaks rolling deploys and older app replicas.",
  "dialect": "postgres"
}
```

Existing rows have no value for `currency`. Older application versions may also omit it on insert. For a rolling deployment, add the column as nullable, update writers, backfill existing rows, then enforce the constraint. Remove `NOT NULL` in the example and run the command again to see the alert disappear.

### Review your own branch

Run this in a trusted checkout with the Iris virtual environment active. Iris reads configuration from the current directory by default. Replace `origin/main` if the target branch differs.

```sh
git diff --no-ext-diff --no-textconv origin/main...HEAD | \
  iris --preflight /dev/stdin --source-repo . --head "$(git rev-parse HEAD)"
```

The source option reads committed files from Git's object store. The CLI prints JSON and exits successfully when analysis completes, including when it finds a blocker. In CI, inspect `has_blockers`, `coverage_gaps` and `diff_truncated`. The JSON includes source text, so keep it out of public logs when reviewing private code.

### Use Iris from Python

The same preflight function powers the CLI and the GitHub watcher. Run this example from the Iris checkout.

```python
from pathlib import Path

from agents.iris.preflight import analyze_pr

diff = Path("examples/orders.diff").read_text(encoding="utf-8")
result = analyze_pr(diff, sql_dialect="postgres")

assert result["has_blockers"]
assert not result["coverage_gaps"]
assert result["alerts"][0]["path"] == "migrations/001.sql"
```

## Architecture

The watcher runs a deterministic preflight, called **Stage 0**, on the full diff before deciding how much context to send to a review engine. Its findings also go directly to the validator. A model cannot remove them by omitting them from its response.

```mermaid
flowchart TD
    A[Git diff and CI checks] --> B["Stage 0 · deterministic checks and optional linters"]
    B -->|Findings| D[Evidence and coverage validation]
    B -->|Prioritized diff| C[Optional review engines]
    C -->|Structured findings| D
    D --> E[Python verdict]
    E --> F[Local review record]
    E --> G[Optional GitHub review and status]
```

| Verdict | Condition, in evaluation order | GitHub status |
| --- | --- | --- |
| `blocker` | A blocking finding survives validation, even on a partial read. | `failure` |
| `inconclusive` | Coverage is incomplete and no blocker survives. | `pending` |
| `nonblocking` | Coverage is complete with advisory findings, questions or follow-up actions. | `success` |
| `clean` | Coverage is complete with no outstanding findings or questions. | `success` |

For a model blocker, the watcher requires a changed file, a line number on the new side of the diff and an exact quote, after trimming whitespace, of the line the PR added there or deleted at that spot. This checks the citation. A reviewer still needs to judge whether the code causes the claimed failure.

The [review pipeline](agents/iris/watcher/review_runner.py), [verdict rules](core/review/schema.py) and [status mapping](agents/iris/status.py) are small enough to read together.

## What Iris checks

| Area | Examples | Implementation |
| --- | --- | --- |
| Database migrations | Required columns, destructive changes and index locking across PostgreSQL, MySQL/MariaDB, SQLite, SQL Server and Oracle | [SQL and ORM guide](docs/sql-dialects.md) |
| Python | Missing HTTP timeouts, disabled TLS verification, unbounded retries and sensitive logging | [AST analyzer](agents/iris/analyzers/python_analyzer.py) |
| JavaScript and TypeScript | Unguarded state transitions, monetary defaults and keyboard focus | [JS/TS analyzer](agents/iris/analyzers/js_ts_analyzer.py) |
| Java, Kotlin, TypeScript and TSX | Local aliases that carry sensitive values into logs or monetary values through floating point | [Optional data flow analysis](agents/iris/analyzers/flow.py) |
| Shell scripts, GitHub Actions workflows, JavaScript, Python, Docker files and secrets | Results of `shellcheck`, `actionlint`, `biome`, `ruff`, `eslint`, `hadolint`, `semgrep` and `gitleaks` on the added lines. Any tool that prints SARIF can join them. | [Optional linters](docs/linters.md) |
| API contracts | Removed fields and incompatible values required by a declared consumer in another repository | [Consumer requirements](docs/review-intelligence.md#check-source-and-consumer-dependencies) |

Copy [the example rules](config/preflight.example.yml) to `config/preflight.yml` to customize the checks. YAML configuration requires `python -m pip install -e ".[yaml]"`. Full-file data flow analysis also requires the `semantic` extra and a source snapshot.

### Use Iris over MCP

Launch `iris-mcp` as a stdio server from your MCP client. Use `preflight_pr` to inspect a diff and `validate_review` to check a proposed review. Pass the original diff, PR body and checks to the validator so Iris can recompute the deterministic findings. Also pass `repo` and `head_sha`, and list the repository in `IRIS_MCP_REPOS`, so Iris can [read the changed files](docs/openbot.md#let-iris-read-the-changed-files). Without those inputs, it relies on the caller for preflight results. The MCP tools do not run the optional linters.

## GitHub

Start with one repository and publishing disabled. Install `.[yaml]`, copy [the example configuration](config/iris.example.yml) to `config/iris.yml` and configure a [dedicated GitHub App](docs/production.md#start-with-an-advisory-pilot) and a [model provider](docs/llm-providers.md). Merge these settings into the existing configuration.

```yaml
watched_repos: [your-org/your-repo]
review:
  watch_enabled: true
  layers: [stage0, llm]
  post_reviews: false
  post_status: false
  post_merge: false
  enable_claude_cli: false
```

```sh
iris --check
iris --run
```

The daemon polls GitHub every 120 seconds and stores findings in SQLite. An optional [webhook](docs/webhook.md) makes it react after about three seconds. Check `http://127.0.0.1:9108/readyz` for task readiness and `/metrics` for Prometheus counters. With polling disabled, a healthy process may have zero active tasks.

### From the first commit to the merge

- **Repository context.** With `review.repo_context`, the model reads callers and other files at the PR head commit. The tools are read-only.
- **Follow-up.** On each new commit, Iris checks its open findings again. A model cannot close a blocker while the quoted line is still in the diff.
- **Suggested changes.** GitHub shows a one-line fix with a commit button. The finding must quote the exact line that the fix replaces.
- **Comments.** With `review.pr_comments`, people reply to a finding or write `@iris review`. Iris then reviews the commit again.
- **Dismissed advice.** A person that you trust writes `@iris dismiss: <reason>`. Iris hides that advice on the PR for 30 days. Nobody can dismiss a blocker or a security finding.
- **Team preferences.** The same person writes `@iris remember: <text>`. Iris uses it in all later reviews of the repository. It can hide advice, but never a blocker or a security finding. ([guide](docs/pull-request-reviews.md#team-preferences))
- **Release.** A person that you trust writes `@iris release <sha>: <reason>`. Iris stores the name and the reason. The PR author cannot do this.
- **Walkthrough.** With `review.walkthrough`, each review ends with an explanation of the change, file by file.

Follow-up and suggested changes are always on. The other features are off until you select them.

```yaml
clones_dir: /data/clones        # repo_context needs it
release_logins: [your-lead]     # who can dismiss, release and teach
review:
  post_reviews: true            # pr_comments needs it
  post_status: true             # release needs it
  repo_context: true
  pr_comments: true
  walkthrough: true
  webhook: true                 # needs IRIS_WEBHOOK_SECRET
  linters: [shellcheck, actionlint, gitleaks]   # install them first
```

See [Repository context, follow-up and comments](docs/pull-request-reviews.md) for the rules and limits.

**Data boundary.** Disabling publication still allows configured providers to receive source code and PR text. Review the [provider chain](docs/llm-providers.md), [secret handling](docs/secrets.md) and [deployment guide](docs/production.md) before connecting private repositories. Iris exposes no merge operation.

## Limits

- Iris works with GitHub only. It has no editor extension, but an editor with MCP support can use `iris-mcp`.
- A team preference hides advice. For a rule that must always hold, write a [custom rule](config/preflight.example.yml).
- A suggested change replaces one line. Iris does not resolve review threads.
- It does not draw diagrams, write tests or connect to an issue tracker.
- The tests prove the rules, not how many defects a model finds. Nobody has measured that for this version yet.

## Evaluation

[CI](https://github.com/melocalex/iris/actions/workflows/ci.yml) runs the offline tests, synthetic evaluations and a container startup and shutdown check. Reproduce the Python checks from the source tree.

```sh
python -m pip install -e ".[yaml,semantic]" pytest
python -m pytest
python -m evals.runner
```

The [35 synthetic cases](docs/evaluation.md#synthetic-eval-matrix) cover 18 expected blockers, five advisory cases and twelve clean controls. The [outage tests](tests/test_outage_lab.py) use local HTTP servers and temporary databases. No provider credentials are required.

In a separate [120-PR replay](docs/evaluation.md#historical-replay-of-the-open-source-reviewer), a stub reviewer received every changed hunk for 114 PRs. Six remained partial. This measures how much code reached the reviewer. Measuring defect recall requires independently labeled changes.

## Documentation

| Task | Guides |
| --- | --- |
| Choose review engines | [Anthropic, OpenAI, OpenRouter, Gemini and Ollama](docs/llm-providers.md) · [Open Code Review and deep audits](docs/review-layers.md) |
| Follow a PR from commit to commit | [Repository context, follow-up and comments](docs/pull-request-reviews.md) |
| Add linters | [Eight built-in linters and SARIF tools](docs/linters.md) |
| React at once | [GitHub webhook](docs/webhook.md) |
| Tune review behavior | [Cost routing, local feedback and contracts](docs/review-intelligence.md) · [Custom rules](config/preflight.example.yml) |
| Run a service | [Operations](docs/production.md) · [Docker](deploy/Dockerfile) · [systemd](deploy/iris.service) · [Grafana dashboard](deploy/iris-dashboard.json) |
| Connect an MCP host | [OpenBot](docs/openbot.md) · [Antigravity](docs/integrations/antigravity.md) · [MCP server](core/mcp_server.py) |
| Integrate chat adapters | [Slack](docs/integrations/slack.md) · [Discord](docs/integrations/discord.md) · [Telegram](docs/integrations/telegram.md) |
| Extend the agent framework | [Create an agent](docs/creating-agents.md) · [Reports](docs/reports.md) · [Opt-in profiles](docs/onboarding.md) · [Locales](locales/) |

## Contributing

A useful first contribution is a pair of small diffs. Show a defect Iris should catch and a nearby valid change it should leave alone. Add both to [the evaluation cases](evals/cases.py), then implement the smallest rule that distinguishes them in [the analyzers](agents/iris/analyzers/).

Read [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow. Coding agents (Codex, Claude Code, Cursor…) should start with [AGENTS.md](AGENTS.md), which lists the invariants a change must never weaken. For security issues, follow the [private reporting process](SECURITY.md).

## License

Iris is distributed under the [MIT License](LICENSE). You may use, modify and redistribute it, including in commercial projects, with the copyright and license notice included.
