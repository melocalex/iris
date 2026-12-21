# Iris

**Iris** is a security-hardened, multilingual, local-first AI code reviewer and multi-agent harness. She runs **headless on her own machine** (Linux VM, mini-PC, or Docker) or **inside [OpenBot](https://openbot.run)** via MCP while keeping every safety guarantee enforced in Python.

## Why Iris exists (and what's enforced in code)

Most open-source AI code reviewers are a single prompt in a CI workflow. Iris separates **reasoning** (replaceable LLM) from **enforcement** (deterministic Python harness):

- **Prompt-injection Shield (`core/shield.py`):** Every tool declares a sink class (`read`, `local_effect`, `message`, `write`, `destructive`, `exfiltration`). External content is wrapped in per-turn cryptographic nonce fences. Bidirectional taint locks prevent reading untrusted PR text and querying production/local CLI tools in the same turn, and prevent reading production data and sending to web egress.
- **Action Brake (`core/brake.py`):** Rate limits, audit logs, destructive plans (`L<n>`), and outbound confirmation drafts (`C<n>`) after reading untrusted input.
- **Structural Stage 0 Preflight (`agents/iris/preflight.py`):** Zero-token checks before any LLM call — quote/comment-aware **SQL statement parser** (multi-line rolling-deploy hazards), real **Python `ast` analyzer**, and comment-stripping **JS/TS structural scanner** — plus custom rules in `config/preflight.yml`.
- **Sandboxed Deep Audit (`core/claude_cli.py`):** Runs Claude Code CLI strictly read-only inside an ephemeral `git archive` snapshot (no `.git`, no worktree `.env`), scrubbed environment, deny globs, and daily verification of every isolation flag.
- **Supply-Chain-Verified Self-Updates (`agents/iris/maintenance.py`):** Auto-updates Open Code Review (`alibaba/open-code-review`) only after a 3-day soak, SHA-256 check, `gh attestation verify`, smoke test, and atomic symlink swap — with automatic rollback after 3 consecutive failures. Daily `claude update` re-verifies every isolation flag.
- **Deterministic Verdicts & Human Gates (`core/review/`, `agents/iris/approval.py`, `agents/iris/status.py`):** Code derives the verdict from structured findings. Iris never merges, never self-approves, never lets a PR author self-release, and rejects edited release comments from third parties.
- **Hybrid Local RAG (`core/rag.py`):** SQLite FTS5 BM25 + cross-repo edge graph + optional real semantic embeddings (`fastembed` ONNX or OpenAI/Ollama HTTP). No pseudo-hash vectors.
- **Generic Deterministic Reports (`core/reports.py`):** Compute numbers in code, mask PII via Shield, optionally add LLM narrative from locked figures.
- **Multi-Agent Ready (`core/scaffold.py`):** Scaffold new isolated agents with one command (`python -m core.scaffold <slug>`), each with its own credentials, SQLite DB, explicit allowlist, budget caps, and OpenBot workspace.
- **Multilingual:** Replies automatically in the user's or repository's language. Ships with a calm, sharp, zero-fluff default voice (`agents/iris/voices/default.md`) and an opt-in `spicy` voice pack (`agents/iris/voices/spicy.md`).

## Quick Start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[yaml]"
cp config/iris.example.yml config/iris.yml

# Validate config and run offline tests
python -m agents.iris --check
pytest

# Run Stage 0 structural preflight on any unified diff
python -m agents.iris --preflight path/to/pr.diff

# Start the MCP harness server for OpenBot
python -m core.mcp_server

# Scaffold a second isolated agent
python -m core.scaffold triage-bot
```

## Documentation

| Topic | Guide |
| --- | --- |
| Running Iris on her own PC / VM / Docker | [`docs/self-hosting.md`](docs/self-hosting.md) |
| Secrets management (replacing plaintext `.env`) | [`docs/secrets.md`](docs/secrets.md) |
| Running Iris inside OpenBot | [`docs/openbot.md`](docs/openbot.md) |
| Verified self-updates (Claude Code CLI & OCR) | [`docs/self-updates.md`](docs/self-updates.md) |
| Creating additional agents | [`docs/creating-agents.md`](docs/creating-agents.md) |
| Building custom deterministic reports | [`docs/reports.md`](docs/reports.md) |
| **Integrations** | [GitHub](docs/integrations/github.md) · [Discord](docs/integrations/discord.md) · [Telegram](docs/integrations/telegram.md) · [Slack](docs/integrations/slack.md) · [Observability](docs/integrations/observability.md) |

## License

[MIT](LICENSE)
