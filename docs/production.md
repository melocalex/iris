# Running Iris as a reviewer

## Start with an advisory pilot

Use a dedicated GitHub App installation and a fresh SQLite file. Run one daemon per database. Use the same configuration for both commands.

```sh
python -m agents.iris --config config/iris.yml --check
python -m agents.iris --config config/iris.yml --run
```

Merge the following settings into the existing YAML. Configure a real provider or disable the LLM explicitly. Keep production boot checks enabled in production.

```yaml
watched_repos: [your-org/your-repo]
scheduler_transport: "off"
review:
  watch_enabled: true
  post_reviews: false
  post_status: false
  post_merge: false
  enable_claude_cli: false
  layers: [stage0, llm]
  diff_limit: 12000
```

- Provide `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID` and `GITHUB_APP_PRIVATE_KEY_PATH`. Allow reads of metadata, pull requests, checks and contents. Add pull request or commit status write permissions only when enabling the corresponding output.
- The watcher polls every 120 seconds after each sweep. Open PRs with pending check runs wait for another sweep. The optional post-merge pass covers merges in the last 24 hours among the 100 most recently updated closed PRs. It only comments.
- Advisory mode still stores local findings and can send code to the chosen model. The native adapter records estimated usage in SQLite and stops starting calls once the daily estimate reaches `budget.day_usd`. The last call can exceed the threshold. Set model pricing overrides where appropriate. External engines have separate costs.
- For OCR and CLI engines provide an object clone under `clones_dir/owner/repo`. Missing layers, unavailable Python source, unsupported paths and truncated context degrade coverage. A partial review stays pending unless a blocker forces failure. A failed review layer gets up to two additional sweeps before publishing an inconclusive result. A new commit triggers a fresh review. For a repeat on the same head, use a separate pilot database with publication disabled. A completed pilot review is deduplicated even after enabling publication.
- Blockers from the model must quote the exact trimmed text of an added line in `evidence`. The watcher checks the PR head after downloading the diff and before publishing a review. Source correspondence does not prove a causal claim. Human review remains necessary.
- Kotlin and Java payment checks are advisory pattern matches on additions. They cover floating-point conversion, zero defaults, sensitive logs and retries. They cannot prove transaction semantics. Python uses the commit file in the watcher and falls back to hunk context in offline diff mode.
- Install `.[yaml,slack]`, set `SLACK_BOT_TOKEN` and choose `scheduler_transport: slack` only for a queue of Slack destinations. An unconfirmed send consumes a retry. With transport off, pending rows remain untouched. Inspect rows left in `sending` after a crash before retrying to avoid duplicate deliveries.

## Observe and evaluate

Use `/healthz` for liveness, `/readyz` for the last outcome of each enabled task, and `/metrics` for Prometheus. A health-only instance reports zero tasks. Import [the Grafana dashboard](../deploy/iris-dashboard.json) and select a Prometheus source. Counters restart with the daemon. Model time and estimated cost cover successful native calls. Inconclusive reviews are counted separately from task errors.

Replay local merge commits without posting or calling a model.

```sh
python -m evals.history --limit 30 /path/to/repo1 /path/to/repo2
python -m evals.history --diff-limit 96000 --labels labels.json /path/to/repo1
```

Use complete local history. The runner selects distinct GitHub PR numbers from standard two-parent merge subjects and compares the merge base to the original PR head. Squash and rebase merges are excluded. The optional JSON maps full merge hashes to boolean human blocker decisions. Missing labels are excluded from precision and recall. Times cover local preflight including Python source reads and exclude initial Git diff generation.

A local replay of 120 merged PRs from four repositories initially flagged two blockers. Manual inspection identified pagination counts in both cases. After adding regression controls and narrowing the monetary rule, neither was flagged. The context limit truncated 72 inputs at 12,000 characters and 22 at 96,000. Neither run reported source or path gaps. The remaining PRs have no independent human labels. It measures input handling only. Larger limits can increase model cost and must fit the provider's context.

Before requiring the check, compare human labels on representative PRs, verify status publication and recovery in a test repository, test transport outages and confirm the cost envelope. To disable publishing, turn off both output flags and restart. Remove any required status dependency before disabling the watcher.
