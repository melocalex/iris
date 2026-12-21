# Changelog

## Unreleased
### Security / correctness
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

## 0.1.0 (2026-12-21)
- Initial open-source release of **Iris** — security-hardened, multilingual AI code reviewer & multi-agent harness.
- Core harness: `shield`, `brake`, `config`, `secrets`, `logging`, `health`, `db` (WAL + `0600` backups), `memory`, `rag` (BM25 + graph + optional real embeddings), `reports` (deterministic + cron schedules), `scheduler`, `daemon` (graceful `SIGTERM`), `webhook` (HMAC-SHA256), `clones` (object-only sync + RAG indexer), `handoff`, `scaffold`, `mcp_server`, and `transports` (`slack`, `discord`, `telegram`, `openbot`).
- Native wire formats for Anthropic (`tool_use`/`tool_result`) and OpenRouter (`tool_calls`/`role: "tool"`).
- Stage 0 structural analyzers: multiline SQL statement parser, Python stdlib AST analyzer, JS/TS comment-stripping balanced-brace scanner, and optional `tree-sitter` hook.
- Iris agent: parallel PR watcher, post-merge review, operator-only approval gate, `iris/review` status gate with anti-self-release & edit-ownership checks, OCR engine on sanitized snapshots, isolated Claude Code CLI runner, verified OCR/Claude self-updaters, GitOps/tag watcher, Loki rule watcher, digest, weekly retro, and interactive `--init` wizard.
- Public synthetic multi-stack eval suite (`evals/`): 12 cases (9 bug classes + 3 clean controls).
- OpenBot workspace (`openbot/`), systemd unit, Dockerfile, GitHub Actions CI & PyPI release workflow.
