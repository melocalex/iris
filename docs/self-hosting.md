# Self-Hosting ("Her Own PC")

Iris is designed as a **local-first, single-tenant agent**: give her one dedicated Linux user on a small VM, a spare mini-PC, or a Docker container.

## Why a dedicated machine?
1. **Local org clones:** Reading file context, running `git blame`, indexing RAG, and exporting `git archive` snapshots happen locally at disk speed with zero extra API calls.
2. **Isolation:** PR text, OCR snapshots, and the Claude Code CLI run under a dedicated non-root user with no access to your personal SSH keys, browser cookies, or `~/.env`.
3. **One instance per bot token:** Never run two copies of Iris with the same Slack/Discord/Telegram credentials simultaneously — event streams split and messages are lost or duplicated.

## Recommended Layout
```text
~/iris/
├── .venv/               # Python 3.11+ virtualenv
├── config/iris.yml      # Non-secret config (gitignored)
├── store/               # SQLite DB (WAL mode), RAG DB, rotating JSONL logs
├── clones/              # Object-only org clones (refreshed on schedule)
├── tmp/                 # Ephemeral git archive snapshots (auto-deleted)
└── secrets/             # Encrypted systemd credentials (mode 0600)
```

## Operations Built Into the Harness
- **Structured rotating logs (`core/logging.py`):** JSONL output rotated by `max_bytes`/`backup_count`, with automatic secret redaction on every log line.
- **Health & Prometheus metrics (`core/health.py`):** Bound to `127.0.0.1:9108` by default:
  - `GET /healthz` — process liveness
  - `GET /readyz` — readiness checks
  - `GET /metrics` — Prometheus exposition format
- **Online SQLite backups (`agents/iris/memory_cli.py`):**
  ```bash
  python -m agents.iris.memory_cli store/iris.db --reason daily
  ```
  Creates a `0600` backup via SQLite's online backup API, runs `PRAGMA integrity_check`, and prints its SHA-256.

## Running with systemd
See [`deploy/iris.service`](../deploy/iris.service) (enforces `NoNewPrivileges=true`, `PrivateTmp=true`, `ProtectSystem=strict`, and supports `LoadCredentialEncrypted`).

## Running with Docker
See [`deploy/Dockerfile`](../deploy/Dockerfile). Mount `/data` as a persistent volume and pass secrets via Docker secrets (`*_FILE`) or an external injector.
