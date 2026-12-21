# Changelog

## 0.1.0 (2026-12-21)
- Initial open-source release of **Iris** — security-hardened, multilingual AI code reviewer & multi-agent harness.
- Core harness: `shield`, `brake`, `config`, `secrets`, `logging`, `health`, `db` (WAL + `0600` backups), `memory`, `rag` (BM25 + graph + optional real embeddings), `reports` (deterministic + cron schedules), `scheduler`, `daemon` (graceful `SIGTERM`), `webhook` (HMAC-SHA256), `clones` (object-only sync + RAG indexer), `handoff`, `scaffold`, `mcp_server`, and `transports` (`slack`, `discord`, `telegram`, `openbot`).
- Native wire formats for Anthropic (`tool_use`/`tool_result`) and OpenRouter (`tool_calls`/`role: "tool"`).
- Stage 0 structural analyzers: multiline SQL statement parser, Python stdlib AST analyzer, JS/TS comment-stripping balanced-brace scanner, and optional `tree-sitter` hook.
- Iris agent: parallel PR watcher, post-merge review, operator-only approval gate, `iris/review` status gate with anti-self-release & edit-ownership checks, OCR engine on sanitized snapshots, isolated Claude Code CLI runner, verified OCR/Claude self-updaters, GitOps/tag watcher, Loki rule watcher, digest, weekly retro, and interactive `--init` wizard.
- Public synthetic multi-stack eval suite (`evals/`): 12 cases (9 bug classes + 3 clean controls).
- OpenBot workspace (`openbot/`), systemd unit, Dockerfile, GitHub Actions CI & PyPI release workflow.
