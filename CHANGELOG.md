# Changelog

## Unreleased
### Pull request reviews ([guide](docs/pull-request-reviews.md))
- **Repository context** (`review.repo_context`, off by default): the native reviewer reads files, lists directories and searches code at the PR head commit. Code sets the repository and commit. If the fetch fails after the model asks for a file, coverage is `partial`.
- **Follow-up:** Iris gives the open model findings back to the model on each new commit. Python decides the state of a blocker from the quoted line. A finding without a quoted line is not followed. **Behavior change:** a blocker no longer disappears when a later review does not mention it, and Iris does not post the same inline comment again.
- **Suggested changes:** the prompt asks for one-line replacements. Iris posts one only when the finding quotes the exact added line, and keeps its indentation. **Behavior change:** the validator drops any other `code_suggestion` when it has the diff.
- **Comments** (`review.pr_comments`, off by default): `@iris review` and replies to findings start another review of the same commit, at most two for each commit. `@iris release <sha>: <reason>` now works. The guide described it, but no code called it.
- The last step of a review tool loop forbids tool calls, so the review ends with an answer. It still lists the tools, because OpenRouter needs them in every request. A custom provider must accept `allow_tools`. The Anthropic adapter marks tool loops for the prompt cache.
- SQLite schema version 3 adds `review_findings.evidence`. Iris makes a backup before the upgrade. **Breaking:** an older version of Iris refuses the upgraded database.
- **Measurement:** `python -m evals.review_quality` compares reviews with `review.repo_context` off and on. It uses 20 labelled synthetic pull requests, a live model and a spend limit. It is opt-in ([guide](docs/evaluation.md#review-quality-with-a-live-model)).
- **Behavior change:** coverage is `partial` when the model returns a finding that Iris cannot read. Before, Iris dropped it, and the verdict could be `clean`. One bare value for a list field no longer stops the review.
- New metrics: `iris_prior_findings_<state>_total`, `iris_comment_requests_total` and `iris_releases_total`.
### Private chat ([guide](docs/integrations/telegram.md))
- `chat_transport: telegram` (off by default): `iris --run` answers the IDs in `operator_ids` in a private chat. She reads watched repositories and her own reviews, and she can ask for one more review. Before, the adapter existed, but no code started it.
- After she reads text of a pull request, that request is a draft until the owner sends `confirm C<n>`. This stays so for the whole conversation.
- **Behavior change:** the watcher serves stored review requests also when `review.pr_comments` is off.
- Telegram: a text above 4000 characters becomes several messages. Before, the end was lost.
### Repositories ([guide](docs/integrations/github.md#2-choose-the-repositories))
- **Behavior change:** without `watched_repos`, the watcher covers each repository where the GitHub App is installed. Before, an empty list was an error. A list still limits the watcher to its names.
- The setup wizard no longer needs a repository name.

### External linters ([guide](docs/linters.md))
- `review.linters` (off by default) runs `shellcheck`, `actionlint`, `biome`, `gitleaks` or any tool that prints SARIF on the changed files. Results are Stage 0 alerts on added lines. A linter that does not finish is a coverage gap. Linter settings in the PR have no effect.
- Four more built-in linters: `ruff`, `hadolint`, `semgrep` and `eslint`. The last two need `config`, the full path of your rules file.
- Docs: the old example for `semgrep` let a `nosem` comment hide a result, and the old advice for ESLint checked no file. Use the built-in linters instead.
- **Behavior change:** Iris no longer posts the same Stage 0 comments again for each commit. The later reviews list them in the body.
### Webhook ([guide](docs/webhook.md))
- `review.webhook` (off by default): signed GitHub events wake the watcher, so Iris reacts in seconds. A delivery starts a sweep and nothing else. The sweep reads all facts from the GitHub API. Needs `IRIS_WEBHOOK_SECRET`.
- The webhook receiver closes a connection that sends nothing for 10 seconds.
- New metric: `iris_webhook_wakes_total`.
### Dismiss advice ([guide](docs/pull-request-reviews.md#dismiss-advice))
- A login in `release_logins` can answer a finding with `@iris dismiss: <reason>`. Iris hides that advice on later commits of the PR, for 30 days. Blockers, security findings and Stage 0 findings cannot be dismissed. The PR author and the commit writers cannot dismiss.
- **Behavior change:** operator feedback also hides the same kind of advice about the same quoted line on the PR of the decision, not only an exact repeat.
- New metric: `iris_dismissals_total`.
### Team preferences ([guide](docs/pull-request-reviews.md#team-preferences))
- A login in `release_logins` can write `@iris remember: <text>` on a PR of another person. The operator can use `python -m agents.iris.preferences`. Iris gives these preferences to the model in all later reviews of the repository.
- The model names the preference on a finding, and Python decides whether to hide it. Python hides only advice. The verdict does not change, and the review gives the number of hidden findings.
- SQLite schema version 4 adds `review_preferences` and `review_findings.hidden`. Iris makes a backup before the upgrade. **Breaking:** an older version of Iris refuses the upgraded database.
- **Behavior change:** with `review.pr_comments` and a login in `release_logins`, the watcher reads new comments also when all open PRs are clean.
- New metric: `iris_preferences_total`.
### Walkthrough ([guide](docs/pull-request-reviews.md#walkthrough))
- `review.walkthrough` (off by default): each review ends with a closed section that explains the change file by file. It never changes the verdict.
### Large pull requests in the service ([guide](docs/production.md#large-pull-requests-and-delivery-recovery))
- `iris --run` reviews a pull request above 300 files or 20,000 lines. GitHub makes no diff for it, so Iris makes the diff from the two commits. Before, each sweep failed for that pull request.
- **Behavior change:** when `budget.day_usd` is used up, the watcher waits for the next day. Before, it posted an `inconclusive` review on each open pull request. Only a pull request whose layers have `llm` waits, with `review.overrides` applied. New metric: `iris_review_budget_waits_total`.
- A hunk above `review.diff_limit` no longer cancels the plan for the batches. The planner cuts it between its lines.
### Pull requests of any size over MCP ([guide](docs/openbot.md#review-a-pull-request-of-any-size))
- `preflight_pr` and `validate_review` accept `repo` and `number`. Iris reads the commits from GitHub and makes the diff from git. Before, a pull request above 96,000 characters was always `inconclusive`, and GitHub returns no diff for more than 300 files.
- The new tool `read_pr` hands out the diff in parts. Python records them. A part that nobody read makes coverage `partial`.
- **Behavior change:** `preflight_pr` no longer requires `diff`.
- **Action needed:** restart the MCP server, and copy `openbot/AGENTS.md` again if your host holds a copy. For a private repository, the GitHub App needs read access to pull requests.
- MCP, security: a Stage 0 alert no longer shows the text of a file with a secret name, for example `secrets/keys.py`. `validate_review` no longer tells if a quote from such a file is right. Stage 0 still checks the file, so its blockers stay.
- MCP: `preflight_pr` without `number` and without `diff` is now an error. Before, a wrong argument name gave an empty result with no alert. `validate_review` with `repo` has the same rule. Before, it gave `clean`.
- MCP: a binary file is no longer counted as an image when its name is not UTF-8.
- **Behavior change:** with `number`, a public repository needs no entry in `IRIS_MCP_REPOS`. Iris reads it without a credential. The list is now for private repositories, and the credential of the GitHub App works only for them.
- Linters: a pull request with more than 300 changed files is no longer a coverage gap when no linter is configured.
### Complete coverage over MCP ([guide](docs/openbot.md#let-iris-read-the-changed-files))
- `preflight_pr` and `validate_review` accept `repo` and `head_sha`, and read the changed files at that commit. Before, a Python change inside a function was often a coverage gap, so the verdict was `inconclusive`. The operator lists the repositories in `IRIS_MCP_REPOS`.
- The MCP tools accept a diff of up to 96,000 characters. The limit was 12,000.
- **Remarks:** the new field `review_notes` holds remarks such as "did not run the PR code". Before, models wrote them in `coverage_notes`, where each entry makes coverage `partial`. That rule does not change.
- **Action needed:** set `IRIS_MCP_REPOS`, restart the MCP server, and copy `openbot/AGENTS.md` again if your host holds a copy.
### Other
- Docs: the README now shows first what Iris does, with a guide for each feature. It has the first measured results. [The evaluation guide](docs/evaluation.md#results) has the full table and the limits.
- Docs: added a root `AGENTS.md` for coding agents working on the repository (setup, repo map, invariants that must never be weakened, test and PR rules), with `CLAUDE.md` importing it.
- Docs: restructured `AGENTS.md` as a full repository guide: agent working rules and limits, ASD-STE100 writing rules, domain rules and pitfalls each with a _Why_ line and the enforcing file, integrations, database rules with in-repo examples, and security rules.
- Python: the missing-timeout rule no longer fires on a local variable with the name `requests` or `httpx`.
- Comments: a long comment with many spaces no longer blocks the watcher while it reads the release command.
- SQL: `EXECUTE IMMEDIATE '...'` literals in PL/SQL blocks are unescaped (`''`) and analyzed as complete statements, so a `DEFAULT` on one column of `ADD (a ..., b ...)` no longer hides `b ... NOT NULL`. New eval `oracle-execute-immediate-not-null`.
### Security / correctness
- Python Stage 0 on a piece of a file (no full source): code after the end of a docstring no longer looks like text. Before, an added `verify=False` below the end of a docstring gave no blocker. When Python can read the piece in two ways, Iris reports the coverage gap "Python string unclear". Code in an f-string stays visible to the scanner.
- Python Stage 0 fallback scanner: a docstring line such as `Never pass verify=False here` is no longer a blocker. A line with two names in a row cannot be Python.
- Python Stage 0 fallback scanner: only the body of a `while True:` loop can end it. Before, a `return` or a `break` anywhere in the piece hid the loop. **Behavior change:** the finding is a blocker when the piece shows the whole body, and a `fix` when it does not.
- Python Stage 0 fallback scanner: it now reports every matching line, not only the first line per rule. An unchanged `verify=False` line no longer hides an added one.
- Python Stage 0: source that makes `ast.parse` or `tokenize` raise `RecursionError`, `MemoryError`, `ValueError` or `SystemError` no longer stops `analyze_pr`. It becomes a coverage gap, and the fallback scanner still runs.
- Python Stage 0 line numbers: a lone CR, a form feed or a Unicode line separator no longer moves a finding to another diff line. Before, `python_changes` could drop an added blocker, with no coverage gap for a lone CR. `--preflight` now keeps a lone CR in the diff file.
- Python Stage 0 fallback scanner: the log rule now takes linear time on one long line. The rule finds the same lines as before.
- Python Stage 0 analyzer (`agents/iris/analyzers/python_analyzer.py` and `incremental.py`): partial/indented diff hunks no longer fail open with `[]`. Parses via direct AST, `textwrap.dedent`, `if True:` wrapper, and normalized wrapper while keeping `tree=` and `end_line`; unparseable chunks always record `coverage_gaps` and run a comment/string/docstring-aware fallback scanner (`tokenize` + stateful fallback, bounded `while True:` excluded and downgraded to `fix`). Added evals `py-unparseable-hunk-verify-false` and `clean-py-docstring-and-bounded-while`.
- Stage 0 alerts are now merged into the review findings in code, so the model can no longer turn a deterministic blocker into `clean`.
- A diff truncated by the prioritizer now forces `coverage: partial` (never `clean`); `analyze_pr` returns `diff_truncated`.
- Model blockers now need evidence, a touched file path, and a line; otherwise they are downgraded to `fix`.
- The Action Brake is now wired into `engine.run_turn`: destructive tools become plans `L<n>`, writes after untrusted input become drafts `C<n>`, other writes are capped per turn/hour and logged. `approve L<n>` / `confirm C<n>` in chat applies them via `engine.apply_pending`; the chat reply lists each pending item with its exact arguments from the store, and drafts from public/external callers need an operator.
- MCP `validate_review` accepts `diff`/`body`/`checks` and runs Stage 0 server-side.
- Stage 0 findings are kept in the review body (analyzer line numbers index the added lines, not the file).
- `list_prs`, `get_pr_commits`, and `get_checks` now taint the turn and are nonce-fenced; external/public chat callers start the turn tainted.
- Shield now also locks `message`-class tools after a turn reads production data.
- MCP `get_my_profile` takes the owner identity from `IRIS_MCP_OWNER_ID` (server launch env) instead of model-supplied arguments, and no longer accepts a `db_path` argument. **Breaking:** set `IRIS_MCP_OWNER_ID` to keep using it.
- MCP stdio loop answers `ping`, returns JSON-RPC errors for unknown methods and malformed lines instead of hanging or crashing.
- GitHub webhook: rejects replays of an already-seen signed body (keyed on the body digest, since `X-GitHub-Delivery` is not signed), returns 400 on malformed length/JSON, acknowledges before running the action.
- `get_pr_files` / `get_pr_commits` now paginate (large PRs were read only in part).
- Brake plans that fail midway are recorded as `partial` instead of `cancelled`; plan size and destructive-per-hour caps are enforced.
- Card masking now requires a valid Luhn checksum (timestamps and numeric ids are no longer masked).
- Brake approvals: `approve` only applies plans `L<n>` and `confirm` only drafts `C<n>` (ids share one sequence); queued tools must still be in the agent's allowlist; each pending notice is sent as its own chat message so a long model reply cannot push it past the transport's length cut.
- Brake caps count destructive actions actually run (per action, including plans that fail midway) instead of one per plan; an old `brake_plans` table without the `partial` status is migrated in place.
- Webhook actions run on a bounded worker pool (503 when the backlog is full), and a delivery whose action failed can be redelivered.
- Model findings that collide on (category, path, line) keep the more severe one.
- MCP `validate_review`: with `diff`, touched files come only from the diff; Stage 0 also runs server-side when only `body` or `checks` are passed.
- Stage 0 for SQL, JS/TS, Java, Kotlin, Prisma and custom rules: a lone CR in a diff line now ends the line. JS/TS lines also end at U+2028 and U+2029. Before, a comment could hide the code after it, with no coverage gap. SQL and custom rules read a lone CR both ways, because SQLite does not end a comment there. Semantic analysis of a Java or Kotlin file with a lone CR is now a coverage gap.
- Stage 0 for Java now translates ASCII Unicode escapes before it reads comments, as the compiler does. Before, an escaped line end in a comment hid the code after it. An escaped line end is a coverage gap for semantic analysis.
- Stage 0 for Java and Kotlin: the character literal `'"'` no longer starts a string. Before, it hid the code up to the next quote.
- A diff with CRLF in its headers now gives the same Stage 0 alerts as an LF diff. Before, each path kept the CR, and most file checks did not run.

### Providers, review layers, multi-database
- **LLM providers:** registry with built-in `anthropic`, `openai`, `openrouter`, `gemini` (OpenAI-compatible endpoint), `ollama` (local, no key) and `fake`; ordered fallback chain (`llm.providers`) with per-provider on/off, model and base URL, `IRIS_LLM_PROVIDERS` / `IRIS_LLM_DISABLED` / `IRIS_LLM_ENABLED`. Fallback only on credit/availability errors and never switches wire format mid tool loop. Prod refuses `fake` anywhere in the chain.
- **Layered reviews:** Stage 0 always runs; `review.layers` picks `ocr`, `llm` and/or `deep` (Claude Code CLI, then Antigravity, as ordered deep engines) with per-repo/path overrides and risk-gated deep audits. A planned layer that does not run forces partial coverage; the Stage 0 floor comes from `validate_review_dict(stage0_alerts=...)` for every layer; path overrides apply only when every touched file matches. `review.engine` still works.
- **Multi-database Stage 0:** dialect-aware SQL splitter and rules for PostgreSQL, MySQL/MariaDB, SQLite, SQL Server and Oracle (config > path > syntax > PostgreSQL); Django, Alembic, Rails, Prisma schema and Liquibase migration analyzers.
- DDL inside `DO $$` blocks, functions and T-SQL transactions is checked; dialect detection ignores file names, comments and strings, and expand-contract blockers apply to every dialect. Gemini API keys are redacted.
- Review fixes: layer findings are ordered by severity before de-duplication (a `fix` can no longer shadow a `blocker` on the same line); OCR keeps its model key in OCR-only mode; the `fake`-in-chain prod check lives in `shield.prod_boot_check`; Oracle anonymous blocks and quoted/bracketed table names are checked; Prisma analysis resets per hunk; malformed tool-call JSON becomes a tool error; the Antigravity engine reads `IRIS_GEMINI_API_KEY` (falls back to `GEMINI_API_KEY`) and passes it explicitly.
- Eval suite grows to 26 cases (per-dialect hazards plus clean controls). New `antigravity` optional extra.

## 0.1.0 (2026-12-21)
- Initial open-source release of **Iris** — security-hardened, multilingual AI code reviewer & multi-agent harness.
- Core harness: `shield`, `brake`, `config`, `secrets`, `logging`, `health`, `db` (WAL + `0600` backups), `memory`, `rag` (BM25 + graph + optional real embeddings), `reports` (deterministic + cron schedules), `scheduler`, `daemon` (graceful `SIGTERM`), `webhook` (HMAC-SHA256), `clones` (object-only sync + RAG indexer), `handoff`, `scaffold`, `mcp_server`, and `transports` (`slack`, `discord`, `telegram`, `openbot`).
- Native wire formats for Anthropic (`tool_use`/`tool_result`) and OpenRouter (`tool_calls`/`role: "tool"`).
- Stage 0 structural analyzers: multiline SQL statement parser, Python stdlib AST analyzer, JS/TS comment-stripping balanced-brace scanner, and optional `tree-sitter` hook.
- Iris agent: parallel PR watcher, post-merge review, operator-only approval gate, `iris/review` status gate with anti-self-release & edit-ownership checks, OCR engine on sanitized snapshots, isolated Claude Code CLI runner, verified OCR/Claude self-updaters, GitOps/tag watcher, Loki rule watcher, digest, weekly retro, and interactive `--init` wizard.
- Public synthetic multi-stack eval suite (`evals/`): 12 cases (9 bug classes + 3 clean controls).
- OpenBot workspace (`openbot/`), systemd unit, Dockerfile, GitHub Actions CI & PyPI release workflow.
