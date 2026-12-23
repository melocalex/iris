# Running Iris as a reviewer

## Start with an advisory pilot

Use a dedicated GitHub App installation and a fresh SQLite file. Run one daemon per database. Use the same configuration for both commands.

```sh
python -m agents.iris --config config/iris.yml --check
python -m agents.iris --config config/iris.yml --run
```

Merge the following settings into the existing YAML. Configure a real provider or disable the LLM explicitly. Keep production boot checks enabled in production.

```yaml
scheduler_transport: "off"
review:
  watch_enabled: true
  post_reviews: false
  post_status: false
  post_merge: false
  enable_claude_cli: false
  layers: [stage0, llm]
  diff_limit: 12000
  max_batches: 1
```

- Provide `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID` and `GITHUB_APP_PRIVATE_KEY_PATH`. Allow reads of metadata, pull requests, checks and contents. Add pull request or commit status write permissions only when enabling the corresponding output.
- Install the App on the repositories that Iris must review. To cover fewer, set `watched_repos` ([details](integrations/github.md#2-choose-the-repositories)).
- The watcher polls every 120 seconds after each sweep. A [webhook](webhook.md) can wake it earlier. Open PRs with pending check runs wait for another sweep. The optional post-merge pass covers merges in the last 24 hours among the 100 most recently updated closed PRs. It only comments.
- Advisory mode still stores local findings and can send code to the chosen model. The native adapter records estimated usage in SQLite and stops starting calls once the daily estimate reaches `budget.day_usd`. The last call can exceed the threshold. Set model pricing overrides where appropriate. External engines have separate costs.
- For OCR and CLI engines provide an object clone under `clones_dir/owner/repo`. Missing layers, unavailable Python source, unsupported paths and truncated context degrade coverage. A partial review stays pending unless a blocker forces failure. A failed review layer gets up to two additional sweeps before publishing an inconclusive result. A new commit triggers a fresh review. For a repeat on the same head, comment `@iris review` ([setup](pull-request-reviews.md#answer-comments)) or use a separate pilot database with publication disabled. A completed pilot review is deduplicated even after enabling publication.
- Blockers from the model must quote the exact trimmed text of an added line in `evidence`. The watcher checks the PR head after downloading the diff and before publishing a review. Source correspondence does not prove a causal claim. Human review remains necessary.
- Default Kotlin and Java payment checks are advisory pattern matches on additions. For optional full-file analysis, consumer contracts and operator feedback, see [review controls](review-intelligence.md). They cover floating-point conversion, zero defaults, sensitive logs and retries. They cannot prove transaction semantics. Python uses the commit file in the watcher and falls back to hunk context in offline diff mode.
- To talk with Iris, set `chat_transport: telegram` ([setup](integrations/telegram.md)). She answers only the IDs in `operator_ids`, in a private chat.
- Install `.[yaml,slack]`, set `SLACK_BOT_TOKEN` and choose `scheduler_transport: slack` only for a queue of Slack destinations. An unconfirmed send consumes a retry. With transport off, pending rows remain untouched. Inspect rows left in `sending` after a crash before retrying to avoid duplicate deliveries.

## Large pull requests and delivery recovery

Set `review.max_batches` (or `IRIS_MAX_BATCHES`) above one to opt in when the only active layer after preflight is the native LLM. The limit applies per attempt. The default of one keeps existing provider usage unchanged. Each request repeats the description and structural alerts, which use additional context beyond `diff_limit`. A failed attempt can run again on up to two subsequent sweeps, so four batches can mean up to twelve native calls, plus any provider fallback attempts.

The planner packs files in order and can divide a file at hunk boundaries, repeating its header. It divides a hunk between its lines only when the hunk alone is above `diff_limit`. If a lossless plan cannot fit, Iris uses one prioritized request and keeps coverage partial. Each batch must return complete coverage, valid findings and no coverage notes. Findings remain subject to the evidence gate. Separate batches may miss relationships across files. Keep the pilot advisory while measuring this tradeoff.

GitHub makes no diff above 300 files or 20,000 lines. Iris then reads the two commits with git and makes the diff herself. She keeps the commits under `clones_dir`, or in a `clones` folder next to the database. The GitHub App needs read access to contents.

A pull request that fits in `diff_limit` × `max_batches` characters can get a complete read. With 96,000 characters and 40 batches, that is about 3.8 million characters. The calls run one after another, so a very large pull request can take half an hour, and the other repositories wait. Each new commit is a new review with the full cost. When a day has used up `budget.day_usd`, Iris starts no new review with the `llm` layer and posts nothing. She starts it on the next day (UTC). `review.overrides` counts here: a pull request whose layers have no `llm` does not wait. A review that is already in progress at that moment ends as `inconclusive`, so give a day more budget than your largest pull request costs.

After recording a review with pending status delivery, Iris retries the status for the same PR and commit without posting another review or paying for a new model call. A changed head or failing checks prevent replay of an earlier success. A network interruption before the local receipt is saved can still require manual reconciliation. Track `iris_reviews_batched_total` and `iris_status_recovered_total` on the metrics endpoint.

## Observe and evaluate

Use `/healthz` for liveness, `/readyz` for the last outcome of each enabled task, and `/metrics` for Prometheus. A health-only instance reports zero tasks. Import [the Grafana dashboard](../deploy/iris-dashboard.json) and select a Prometheus source. Counters restart with the daemon. Model time and estimated cost cover successful native calls. Inconclusive reviews are counted separately from task errors.

Replay local merge commits without posting or calling a model.

```sh
python -m evals.history --limit 30 /path/to/repo1 /path/to/repo2
python -m evals.history --diff-limit 96000 --max-batches 4 --labels labels.json /path/to/repo1
```

Use complete local history. The runner selects distinct GitHub PR numbers from standard two-parent merge subjects and compares the merge base to the original PR head. Squash and rebase merges are excluded. The optional JSON maps full merge hashes to boolean human blocker decisions. Missing labels are excluded from precision and recall. Times cover local preflight including Python source reads and exclude initial Git diff generation.

A local replay of 120 merged PRs from four repositories initially flagged two blockers. Manual inspection identified pagination counts in both cases. After adding regression controls and narrowing the monetary rule, neither was flagged. The context limit truncated 72 inputs at 12,000 characters and 22 at 96,000. With up to four batches of 96,000 characters, an offline stub received all hunks for 114 PRs in a replay totaling 142 calls. Six PRs remained partial. No provider was billed. Neither single-call run reported source or path gaps. The remaining PRs have no independent human labels. It measures input handling only. Larger limits can increase model cost and must fit the provider's context.

Before requiring the check, compare human labels on representative PRs, verify status publication and recovery in a test repository, test transport outages and confirm the cost envelope. To disable publishing, turn off both output flags and restart. Remove any required status dependency before disabling the watcher.
