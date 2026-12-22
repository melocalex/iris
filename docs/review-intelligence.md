# Review controls for an advisory pilot

Use an isolated Iris database and leave publishing disabled during rollout. These settings do not require sending PRs to an additional provider. The optional routing feature can change which of your enabled providers receives a request.

## Run the outage tests

```sh
pip install -e ".[yaml,semantic]" pytest
pytest -q tests/test_outage_lab.py tests/test_review_batches.py tests/test_review_intelligence.py
```

The lab uses loopback HTTP, placeholder credentials and temporary SQLite databases. It exercises GitHub discovery failures, a model HTTP 503, a failed commit status after a successful review, a fresh watcher using the same database, and readiness recovery. It checks counts for posted reviews, paid-response accounting and status retries. The duplicate-event test checks that a second database writer can proceed.

## Record and reverse false positives

Run the following locally as the operator. Replace the database path and numeric ID with your own.

```sh
python -m agents.iris.feedback store/iris.db
python -m agents.iris.feedback store/iris.db --false-positive 42
python -m agents.iris.feedback store/iris.db --restore 42
```

The list shows the 100 most recent eligible rows in ID, repository, PR, file, line, claim, status and expiry order. Protect the terminal output as review data. Each decision applies to exact repetitions of a model advisory within the same repository and file for 30 days. On the PR of the decision, it applies to all advice of the same category about the same quoted line. The fingerprint includes category, severity, claim, the added line and up to two surrounding diff lines on each side. A restore clears all matching decisions. Expiration ends filtering while preserving the historical disposition.

The display filter runs after verdict calculation. It retains the original findings in SQLite and reports the count hidden. It cannot create a clean verdict or an approval request. Deterministic checks, blockers, unproven findings and security, integrity, concurrency and cross-repository findings are ineligible. No model-facing tool can set feedback. The database upgrades from version 1 to 2 using the existing pre-migration backup. Old findings have no source fingerprint and remain ineligible.

## Check source and consumer dependencies

Place the following in the operator-controlled `preflight.yml` alongside `iris.yml`. Keep the manifest outside the PR being reviewed. List only consumer names and paths that may be disclosed in the provider repository and review prompt.

```yaml
semantic: true
contracts:
  - provider: your-org/api
    path: openapi.json
    consumer: your-org/mobile
    consumer_path: src/Order.kt
    pointer: /components/schemas/Order/properties/amount/type
    equals: string
```

Each rule checks a changed JSON or YAML provider document against one declared consumer requirement. Omit `equals` to require presence only. Use JSON Pointer escapes `~1` for slash and `~0` for tilde. A missing field, changed expected value, deletion or rename raises a cross-repository advisory and triggers elevated risk. This is a check against a declared dependency. It does not infer consumers or resolve external schema references. A pre-existing mismatch can be reported when the document changes.

The watcher reads source at the PR head. For offline review use a local Git repository and the full head SHA.

```sh
iris --config config/iris.yml --preflight change.diff --repo your-org/api \
  --source-repo /path/to/api --head "$(git -C /path/to/api rev-parse HEAD)"
```

With the semantic extra installed, `semantic: true` enables local tree-sitter parsing of Java, Kotlin, TypeScript and TSX. It tracks direct aliases from sensitive identifiers into logs and floating-point conversions of monetary fields into payment or decimal calls. The analysis considers changed source or destination lines, follows simple assignments, and drops assumptions across ambiguous branches. It does not infer arbitrary helper functions, interprocedural flows or compiler types. These are advisory findings. A missing or mismatched snapshot or incomplete parse creates a coverage gap. A lone CR in a Java or Kotlin file also creates a coverage gap. A Unicode escape of a line end in a Java file does the same. Existing diff rules still run. The extra is bundled in the Docker image and optional for the CLI.

## Select an economical model for routine changes

In `iris.yml`, merge these fields into the existing review section. The optional economy model uses the primary provider's configured endpoint and credentials.

```yaml
review:
  cost_routing: true
  economy_model: claude-haiku-4-5  # example for an Anthropic primary
```

The default is off. With routing enabled, audit triggers, large or truncated diffs, structural alerts and coverage gaps keep the configured primary and fallback order. For routine changes Iris compares known prices among active providers and the optional economy model. It estimates input at four characters per token and assumes 1,024 output tokens. Ties or unknown primary prices keep the primary. The lower estimate is a selection heuristic. It cannot guarantee savings or equivalent quality.

Use the existing `IRIS_PRICE_<MODEL>` overrides in input, cache write, cache read and output USD per million tokens. All routes share one budget check and charge the model that answered. Monitor `iris_route_economy_total` for attempts, `iris_review_model_cost_usd_total` for estimated spend, and `iris_advisories_hidden_total` for feedback filtering. Set `review.cost_routing` to false and remove `economy_model` to revert to the original order.
