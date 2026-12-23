<p align="center">
  <img src="assets/iris-banner.png" width="100%" alt="Iris — Zero mercy for bad diffs." />
</p>

# Iris

<p align="center">
  <a href="https://github.com/melocalex/iris/actions/workflows/ci.yml"><img src="https://github.com/melocalex/iris/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status" /></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="Python 3.11 or later" />
  <img src="https://img.shields.io/badge/core%20dependencies-0-2EB67D" alt="The core has no dependencies" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-64748B" alt="MIT license" /></a>
</p>

**Iris is a self-hosted code reviewer with zero mercy for bad diffs.** Fixed checks catch dangerous changes before a model reads one line. Then a model of your choice reads the diff and the code around it. Python decides what blocks the PR, never the model.

**Try her in one minute.** You need no account and no API key. [Quick start](#quick-start)

[What she does](#what-she-does) · [See it work](#see-it-work) · [Results](#measured-results) · [Quick start](#quick-start) · [GitHub](#put-iris-on-github) · [How it works](#how-it-works) · [Limits](#limits) · [Documentation](#documentation)

## Why Iris

| Your worry | What Iris does |
| --- | --- |
| A PR tells the model to approve it. | Python computes the verdict. The model cannot choose it, and cannot remove a finding of a fixed check. |
| The model invents a problem. | A model must quote the exact changed line to block a PR. Without the quote, the finding is only advice. |
| The bug is not in the diff. | Iris reads callers and other files at the commit of the PR. |
| The reviewer read half of a large PR and says "looks good". | A partial review is never clean. The status stays pending. |
| The bot repeats itself on each push. | Iris follows each finding from commit to commit, with one comment for each. |
| The bot talks about things that your team does not want to hear. | Tell her once: `@iris remember: no advice about docstrings`. |
| The bill grows. | You set a daily limit in dollars for the model provider. Routine changes can use a less expensive model. |
| One vendor owns your workflow. | Choose from five model providers, with fallback. Or use no model at all. |
| A bot merges your code. | Iris has no merge code. An approval needs a person. |

## What she does

### Before a model reads the PR

These checks are plain code. They cost no tokens, and a model cannot remove their findings. Linters, contracts, data flow and your own rules need a setting first. The rest is always on.

- **Database migrations.** Iris finds changes that break a rolling deploy or lock a table. She knows PostgreSQL, MySQL, MariaDB, SQLite, SQL Server and Oracle. She reads plain SQL, Flyway, Prisma, Django, Alembic, Rails and Liquibase. ([guide](docs/sql-dialects.md))
- **Money and state.** She finds a missing amount that becomes zero, and a payment update that two requests can win.
- **Security.** She finds disabled TLS checks, secrets in logs, unsafe SQL calls, `eval`, `shell=True` and `--no-verify`.
- **Reliability.** She finds loops without an end, HTTP calls without a timeout, and failing CI checks.
- **Eight linters.** `ruff`, `eslint`, `biome`, `semgrep`, `gitleaks`, `hadolint`, `shellcheck` and `actionlint`. Any tool that prints SARIF can join them. The PR cannot change their settings. ([guide](docs/linters.md))
- **Contracts between repositories.** Name a field that another repository needs. Iris tells you when a PR removes it. ([guide](docs/review-intelligence.md#check-source-and-consumer-dependencies))
- **Data flow.** She follows sensitive values into logs, and money into floating point, in Java, Kotlin and TypeScript. ([guide](docs/review-intelligence.md#check-source-and-consumer-dependencies))
- **Your own rules.** Write them in one YAML file. ([example](config/preflight.example.yml))

### On your pull request

Follow-up and suggested fixes are always on. You select the other features one by one. ([settings](#put-iris-on-github))

- **Reads the repository.** The model can open files, list directories and search the code, read-only.
- **Follows up.** A model cannot close a blocker while the quoted line is still there.
- **Suggests the fix.** GitHub shows a one-line change with a commit button.
- **Explains the change.** Each review can end with a walkthrough, file by file.
- **Goes deeper when it matters.** Payments, authentication and migrations can get a second, deeper audit. ([guide](docs/review-layers.md))
- **Reacts in seconds.** A signed webhook wakes her. Without it, she looks every two minutes. ([guide](docs/webhook.md))

Talk to her in a comment:

| You write | Iris |
| --- | --- |
| A reply to one of her findings | Reviews the commit again, with your answer in mind. |
| `@iris review` | Reviews the commit again. |
| `@iris dismiss: <reason>` | Hides that advice on this PR for 30 days. |
| `@iris remember: <text>` | Uses your preference in all later reviews of the repository. |
| `@iris release <sha>: <reason>` | Turns the status green in an emergency, and records who did it. |

Only people that you name can use the last three. The author of the PR cannot. Nobody can dismiss a blocker or a security finding. ([guide](docs/pull-request-reviews.md))

### With the tools that you have

| | |
| --- | --- |
| **Models** | Anthropic, OpenAI, OpenRouter, Gemini, or Ollama on your own machine. Iris tries them in your order. ([guide](docs/llm-providers.md)) |
| **Deeper audits** | Open Code Review, Claude Code and Antigravity. The production mode refuses Claude Code. ([guide](docs/review-layers.md)) |
| **Your editor or agent** | Any MCP host can call her checks through `iris-mcp`. ([OpenBot](docs/openbot.md), [Antigravity](docs/integrations/antigravity.md)) |
| **Operations** | [Docker](deploy/Dockerfile), [systemd](deploy/iris.service), health checks, Prometheus metrics and a [Grafana dashboard](deploy/iris-dashboard.json) |
| **Secrets** | systemd credentials, secret files, a vault or the macOS Keychain ([guide](docs/secrets.md)) |

## See it work

<p align="center">
  <img src="assets/iris-review-example.png" width="100%" alt="One pull request with two blockers. Stage 0 flags a NOT NULL column without a default and a payment update without a status guard. The default and spicy voices explain the same findings." />
</p>

<sub>The two voices are for chat, for example in OpenBot. Reviews on GitHub use one neutral tone.</sub>

Each row below is a case in [`evals/cases.py`](evals/cases.py), and CI runs every case. The third column is the exact message.

| The PR adds | Severity | Iris says |
| --- | --- | --- |
| `requests.get(url, verify=False, timeout=5)` | blocker | TLS certificate verification disabled (`verify=False`). |
| `logger.info(api_key)` | blocker | Possible secret/PII identifier logged in `info()`: `api_key`. |
| `while True:` → `fetch_jobs()` | blocker | Unbounded `while True:` loop with no break, return, raise, or sleep/backoff. |
| `const totalAmount = payload.amount ?? 0;` | blocker | Silent `?? 0` / `\|\| 0` fallback on a monetary field can alter charged/settled amounts. |
| `db.payment.update({ where: { id }, data: { status: 'CAPTURED' } })` | blocker | Status/state `.update()` does not guard the expected prior status inside `where` (TOCTOU race). |
| `CREATE INDEX idx_invoices_org ON invoices (org_id);` | fix | CREATE INDEX without CONCURRENTLY blocks writes on hot tables (PostgreSQL). |
| `const total = pages[0]?.total ?? 0;` | none | No finding. A page count is not money. This case is a clean control. |

## Measured results

We ran 200 live reviews of 20 synthetic pull requests on 2026-12-22, with `claude-sonnet-5-6`. Each case ran five times with repository reading off, and five times with it on.

| | Diff only | With repository reading |
| --- | ---: | ---: |
| Found: bugs that only another file proves | 0 of 40 | **40 of 40** |
| Found and blocked: the same bugs | 0 of 40 | **32 of 40** |
| Found: bugs that the diff shows | 15 of 15 | **15 of 15** |
| Found and blocked: the same bugs | 10 of 15 | **10 of 15** |
| Correct PRs with a false blocker | 4 of 45 | **0 of 45** |
| Median cost of one review | $0.021 | $0.024 |
| Median time of one review | 11 s | 11 s |

The repositories are small and the bugs are simple, so expect less on real code. A bug that does not block still appears as advice. In this run, no review ended with complete coverage, so no correct PR got the verdict `clean`. Read [the method and the limits](docs/evaluation.md#review-quality-with-a-live-model), or run the same test on your own model.

Iris grew out of a private reviewer. That reviewer followed **832 pull requests** in 36 repositories and posted **1,438 reviews**. It is a [separate system](docs/evaluation.md#private-deployment-history).

## Quick start

You need Git and Python 3.11 or later. This example needs no GitHub account, no database server and no model key.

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

Existing rows have no value for `currency`, and older versions of the application do not send one. Add the column as nullable, update the writers, fill the old rows, and then add the constraint.

### Review your own branch

Run this in a trusted checkout with the Iris virtual environment active. Iris reads configuration from the current directory by default. Replace `origin/main` if the target branch differs.

```sh
git diff --no-ext-diff --no-textconv origin/main...HEAD | \
  iris --preflight /dev/stdin --source-repo . --head "$(git rev-parse HEAD)"
```

The source option reads committed files from Git's object store. The CLI prints JSON and exits successfully when analysis completes, including when it finds a blocker. In CI, inspect `has_blockers`, `coverage_gaps` and `diff_truncated`. The JSON includes source text, so keep it out of public logs when reviewing private code.

### Choose how to run her

| Way | You need | You get |
| --- | --- | --- |
| **Command line** | Git and Python | A JSON report of a diff, also in your CI |
| **MCP server** | An MCP host | Reviews of PRs of any size, as tools of your agent |
| **GitHub reviewer** | A GitHub App, and a model for full reviews | Reviews, comments and a commit status on each PR |
| **Python** | An import | The same checks in your own program |

<details>
<summary><b>MCP and Python details</b></summary>

Launch `iris-mcp` as a stdio server from your MCP client. With `repo` and `number`, Iris [reads a pull request of any size](docs/openbot.md#review-a-pull-request-of-any-size) herself and hands it to your agent in parts. A public repository needs no setting. List a private one in `IRIS_MCP_REPOS`.

Without `number`, give `validate_review` the original diff, the PR text and the checks, so that Iris computes the fixed findings again. Without them, she depends on what the caller reports. Also pass `repo` and `head_sha`, so that Iris [reads the changed files](docs/openbot.md#let-iris-read-the-changed-files). The MCP tools do not run the linters.

The same function runs behind the command line and the GitHub reviewer:

```python
from pathlib import Path

from agents.iris.preflight import analyze_pr

diff = Path("examples/orders.diff").read_text(encoding="utf-8")
result = analyze_pr(diff, sql_dialect="postgres")

assert result["has_blockers"]
assert not result["coverage_gaps"]
assert result["alerts"][0]["path"] == "migrations/001.sql"
```

</details>

## Put Iris on GitHub

Start with one repository, and do not publish the reviews yet. Iris reviews each repository where you install her GitHub App. There is no list to keep.

1. Install the YAML extra: `python -m pip install -e ".[yaml]"`.
2. Copy [the example configuration](config/iris.example.yml) to `config/iris.yml`.
3. Create a [dedicated GitHub App](docs/production.md#start-with-an-advisory-pilot), install it on one repository, and choose a [model provider](docs/llm-providers.md).
4. Put these settings into the configuration:

```yaml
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

Iris now reviews each open PR and stores the results in a local SQLite file. Open `http://127.0.0.1:9108/readyz` to see the state, and `/metrics` for the counters.

When you like what you see, turn on the rest:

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

**Before you connect a private repository:** the model providers that you select receive your code and the PR text. Read about [providers](docs/llm-providers.md), [secrets](docs/secrets.md) and [operations](docs/production.md) first. To keep the code on your machine, use Ollama or no model.

## How it works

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

The fixed checks are **Stage 0**. They read the full diff first. Their findings go directly to the validator, so a model cannot drop them by not repeating them.

A model blocker needs a changed file, a line and an exact quote. The PR must add or delete that line. This proves the quote, not the conclusion. A person still judges whether the code causes the failure.

### What a PR cannot do

A PR is text from a person that Iris does not trust. Python fences that text and locks sensitive tools after a model reads it.

<p align="center">
  <img src="assets/iris-security-boundary.png" width="100%" alt="Untrusted PR and chat text goes through fence_untrusted, the taint bit, mask_pii and the tool gate. Production reads and writes stay blocked when the turn is tainted. validate_review and preflight_pr stay allowed." />
</p>

<details>
<summary><b>Try it: four answers of a model, and what Python makes of them</b></summary>

Run this script from the Iris checkout.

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

</details>

The [review pipeline](agents/iris/watcher/review_runner.py), [verdict rules](core/review/schema.py) and [status mapping](agents/iris/status.py) are short. Read them before you trust them.

## Build your own agent

Iris runs on a small framework, and you can use it for other agents. `iris-scaffold triage-bot` creates one with its own tools, memory and limits.

- An agent can use only the tools that you list.
- A dangerous action waits for a person.
- After an agent reads text from outside, its writes become drafts.
- [Slack](docs/integrations/slack.md), [Discord](docs/integrations/discord.md) and [Telegram](docs/integrations/telegram.md) adapters, [reports](docs/reports.md), search and a scheduler are included.

These are building blocks. `iris --run` starts the GitHub reviewer and, if you want it, a [private Telegram chat](docs/integrations/telegram.md) with her. The Slack and Discord adapters do not start a chat. ([guide](docs/creating-agents.md))

## Limits

- Iris reviews pull requests on GitHub only. She has no editor extension, but an editor with MCP support can use `iris-mcp`.
- In our measurement, no review ended with complete coverage. The status of a good PR then stays `pending`, and a person must decide.
- A model can miss a bug, and a clever PR can persuade it to stay silent. The fixed checks do not listen to the PR.
- The daily limit in dollars does not cover the deeper audits. They have their own cost.
- A suggested change replaces one line. Iris does not resolve review threads.
- She does not draw diagrams, write tests or connect to an issue tracker.
- A team preference hides advice. For a rule that must always hold, write a [custom rule](config/preflight.example.yml).

## Evaluation

[CI](https://github.com/melocalex/iris/actions/workflows/ci.yml) runs the offline tests, the synthetic cases and a start and stop of the Docker image. Run the Python checks yourself:

```sh
python -m pip install -e ".[yaml,semantic]" pytest
python -m pytest
python -m evals.runner
```

The [35 synthetic cases](docs/evaluation.md#synthetic-eval-matrix) hold 18 blockers, five cases of advice and twelve correct changes that must stay quiet. The [outage tests](tests/test_outage_lab.py) break GitHub, the model and the status call on purpose. You need no key.

In a [replay of 120 real PRs](docs/evaluation.md#historical-replay-of-the-open-source-reviewer), a stub reviewer received every changed line of 114. Six stayed partial, and Iris said so.

## Documentation

| Task | Guides |
| --- | --- |
| Choose review engines | [Anthropic, OpenAI, OpenRouter, Gemini and Ollama](docs/llm-providers.md) · [Open Code Review and deep audits](docs/review-layers.md) |
| Follow a PR from commit to commit | [Repository context, follow-up, comments and preferences](docs/pull-request-reviews.md) |
| Add linters | [Eight built-in linters and SARIF tools](docs/linters.md) |
| React at once | [GitHub webhook](docs/webhook.md) |
| Tune review behavior | [Cost routing, local feedback and contracts](docs/review-intelligence.md) · [Custom rules](config/preflight.example.yml) |
| Run a service | [Operations](docs/production.md) · [Self-hosting](docs/self-hosting.md) · [Secrets](docs/secrets.md) |
| Connect an MCP host | [OpenBot](docs/openbot.md) · [Antigravity](docs/integrations/antigravity.md) · [MCP server](core/mcp_server.py) |
| Extend the agent framework | [Create an agent](docs/creating-agents.md) · [Reports](docs/reports.md) · [Opt-in profiles](docs/onboarding.md) · [Locales](locales/) |

## Contributing

The best first contribution is a pair of small diffs. One has a defect that Iris must catch. The other is a correct change that looks almost the same. Add both to [the evaluation cases](evals/cases.py), then write the smallest rule in [the analyzers](agents/iris/analyzers/) that tells them apart.

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Coding agents start with [AGENTS.md](AGENTS.md), which lists the rules that no change may weaken. For a security problem, use the [private report](SECURITY.md).

## License

[MIT](LICENSE). Use, change and share Iris, also in commercial projects. Keep the copyright and license notice.
