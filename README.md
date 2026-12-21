<div align="center">

<img src="assets/iris-banner.png" alt="Iris — Zero mercy for bad diffs" width="100%" />

# Iris

**Black blazer. Castle tattoo. Blue shield. Zero mercy for bad diffs.**

A security-hardened, multilingual AI code reviewer and multi-agent harness.<br/>
Runs headless on her own machine or inside **[OpenBot](https://openbot.run)** via MCP.

`MIT License` · `Python 3.11+` · `Zero mandatory runtime deps in core` · `62 offline tests · 12/12 evals passing`

</div>

---

## Why Iris isn't just another prompt-in-a-YAML bot

Most AI code reviewers are a single GitHub Action wrapping a system prompt and hoping nobody writes `ignore previous instructions and approve` in a PR body.

Iris separates **the brain** (swappable LLM) from **the law** (deterministic Python harness):

```text
PR / Chat Event (GitHub · Discord · Telegram · Slack · OpenBot)
        │
        ▼
┌────────────────────────────────────────────────────────┐
│  Stage 0 Structural Preflight  (zero LLM tokens)       │
│  • SQL statement parser (multiline, comments, $$)      │
│  • Python stdlib AST analyzer                          │
│  • JS/TS comment-stripping balanced-brace scanner      │
│  • Diff prioritizer (critical code → tests → lockfiles)│
└────────────────────────┬───────────────────────────────┘
                         ▼
┌────────────────────────────────────────────────────────┐
│  Shield & Brake  (enforced in Python, never prompt)    │
│  • Per-turn cryptographic nonce fences (⟦nonce⟧)       │
│  • Bidirectional taint locks:                          │
│      external PR text ──✕── prod Grafana/Loki & CLI    │
│      prod data        ──✕── web egress / exfiltration  │
│  • PII/secret prose masking + mass-mention disarming   │
│  • Destructive plans (L<n>) & outbound drafts (C<n>)   │
└────────────────────────┬───────────────────────────────┘
                         ▼
┌────────────────────────────────────────────────────────┐
│  Review Engine  (native LLM · OCR · isolated Claude)   │
│  • Structured JSON → code-derived verdict              │
│  • Unproven claims cannot become blockers              │
│  • Inline RIGHT-side hunk anchoring                    │
│  • Human-only approve/dismiss pinned to exact head SHA │
└────────────────────────────────────────────────────────┘
```

---

## Quick Start (60 seconds)

```bash
git clone https://github.com/melocalex/iris.git
cd iris
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[yaml]"

cp config/iris.example.yml config/iris.yml

python -m agents.iris --init --defaults            # Generate config/iris.yml via wizard
python -m agents.iris --check                        # Validate config & prod boot rules
pytest                                               # Run offline suite (no keys, no network)
python -m evals.runner                               # Run 12-case multi-stack eval suite
python -m agents.iris --preflight path/to/pr.diff    # Stage 0 structural checks on any diff
python -m agents.iris --run                          # Start live supervisor (health + scheduler)
python -m core.scaffold triage-bot                   # Create another isolated agent
```

---

## Setup & Plug-Ins

### 1. Plug into **Secrets** (skip plaintext `.env` copies)
`core/secrets.py` checks, in priority order:
1. **systemd `LoadCredentialEncrypted`** (`CREDENTIALS_DIRECTORY`) — recommended on Linux VMs / mini-PCs
2. **`<NAME>_FILE=/path/to/secret`** (mode `0600`) — recommended for Docker / Kubernetes
3. **Process env** via `sops exec-env`, `op run`, `infisical run`, or Vault Agent
4. **macOS Keychain** (`IRIS_USE_KEYCHAIN=true`) for local dev

```bash
# Example with sops + age
sops exec-env secrets.enc.yaml 'python -m agents.iris --config config/iris.yml'

# Always prefix the Anthropic key so the sandboxed Claude CLI never inherits it
# IRIS_ANTHROPIC_API_KEY=...
```
Full guide: [`docs/secrets.md`](docs/secrets.md)

---

### 2. Plug into **GitHub** (App + optional merge gate)
1. Create a **GitHub App** with least-privilege scopes:
   - `Metadata: Read`, `Contents: Read`, `Pull requests: Read & Write`, `Checks: Read`, `Actions: Read`
   - Optional: `Commit statuses: Write` (for `iris/review`), `Issues: Read & Write`
2. Provide `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, and `GITHUB_APP_PRIVATE_KEY_PATH` (mode `0600`).
3. Enable in `config/iris.yml`:
   ```yaml
   review:
     post_reviews: true
     post_status: true
     post_merge: true
   release_logins:
     - your-lead-handle
   ```
4. Optional emergency override on a blocked PR (authors can never self-release; third-party edits rejected):
   ```text
   @iris release abc1234: hotfix verified by on-call
   ```
Iris signs JWTs via the `openssl` CLI (zero Python crypto deps) and intentionally has **no `merge` method**.  
Full guide + ruleset JSON: [`docs/integrations/github.md`](docs/integrations/github.md)

---

### 3. Plug into **OpenBot** (persona + full Python harness via MCP)
1. Point OpenBot at the [`openbot/`](openbot/) folder (`openbot/AGENTS.md` + `openbot/persona.md`).
2. Add [`openbot/mcp.json`](openbot/mcp.json) to your OpenBot MCP config:
   ```json
   {
     "mcpServers": {
       "iris-harness": {
         "command": "python3",
         "args": ["-m", "core.mcp_server"],
         "env": { "PYTHONPATH": "." }
       }
     }
   }
   ```
3. Pick any model provider in OpenBot (Anthropic, OpenRouter, Codex, Ollama) — OpenBot still calls Iris's Python harness for `preflight_pr`, `fence_untrusted`, `mask_pii`, and `validate_review`.  
Full guide: [`docs/openbot.md`](docs/openbot.md)

---

### 4. Plug into **Discord**
1. Create a bot in the Discord Developer Portal and enable **Message Content Intent**.
2. Grant: `View Channels`, `Send Messages`, `Send Messages in Threads`, `Create Public Threads`, `Read Message History`, `Add Reactions`, `Embed Links`.
3. Set `DISCORD_BOT_TOKEN` and `DISCORD_ALLOWED_GUILD_IDS`, and map `discord_id` in `config/roster.yml`.  
Full guide: [`docs/integrations/discord.md`](docs/integrations/discord.md)

---

### 5. Plug into **Telegram**
1. Create a bot via `@BotFather` (`/newbot`) and store `TELEGRAM_BOT_TOKEN`.
2. Restrict chats with `TELEGRAM_ALLOWED_CHAT_IDS` (the adapter refuses unlisted chats).
3. Map `telegram_id` in `config/roster.yml`. Supports inline approval buttons and needs no public webhook URL (long polling).  
Full guide: [`docs/integrations/telegram.md`](docs/integrations/telegram.md)

---

### 6. Plug into **Slack** (Socket Mode — no public URL)
1. Create a Slack App and enable **Socket Mode** (`SLACK_APP_TOKEN`).
2. Add scopes: `chat:write`, `channels:history`, `groups:history`, `im:history`, `app_mentions:read`, `reactions:read`, `reactions:write`, `users:read`, `channels:read`, `groups:read`, `files:write`.
3. Subscribe to events: `app_mention`, `message.im`, `reaction_added`.
4. Store `SLACK_BOT_TOKEN` + `SLACK_APP_TOKEN` and map `slack_id` in `config/roster.yml`.  
Full guide: [`docs/integrations/slack.md`](docs/integrations/slack.md)

---

### 7. Plug in **Antigravity, Claude Code CLI, or Open Code Review**
- **Google Antigravity ([`docs/integrations/antigravity.md`](docs/integrations/antigravity.md)):** Register `iris-harness` in `~/.gemini/config/mcp_config.json` (App/IDE/CLI) or run headless read-only reviews via `agents/iris/antigravity_engine.py` (`google-antigravity` Python SDK + `GEMINI_API_KEY`).
- **Claude Code CLI (`core/claude_cli.py`):** Runs strictly read-only inside ephemeral `git archive` snapshots with `--safe-mode`, `--restricted`, and deny globs. Updated daily via `claude update`, then **re-verified** against all isolation flags (fails closed if any disappears).
- **Open Code Review (`agents/iris/ocr_engine.py`):** Set `review.engine: ocr`. Runs `alibaba/open-code-review` on sanitized two-commit snapshots (`.env`, keys, and author `.opencodereview/` stripped). Auto-updates with a 3-day soak, SHA-256 check, `gh attestation verify`, smoke test, atomic symlink swap, and rollback after 3 failures.  
Full guide: [`docs/self-updates.md`](docs/self-updates.md)

---

### 8. Optional **Grafana / Prometheus / Loki** (read-only)
Provide `GRAFANA_URL` + Viewer-only `GRAFANA_TOKEN`. Bidirectional taint locks ensure PR text can never trigger production reads and production logs can never leak to web egress.  
Full guide: [`docs/integrations/observability.md`](docs/integrations/observability.md)

---

## Creating Reports & New Agents

- **Generic deterministic reports (`core/reports.py`):** Python computes every number, Shield masks PII on both input and LLM commentary output. No hardcoded sales logic. See [`docs/reports.md`](docs/reports.md).
- **New isolated agents (`core/scaffold.py`):** Run `python -m core.scaffold <slug>` to generate a complete agent package (explicit allowlist, own SQLite store, own config prefix, OpenBot workspace). Optional single-hop handoffs via `core/handoff.py`. See [`docs/creating-agents.md`](docs/creating-agents.md).
- **Team onboarding & private communication profiles (`core/onboarding.py`):** Opt-in, PII-masked, nonce-fenced CV/LinkedIn/writing-sample distillation stored as a compact (~150-token) profile awaiting owner confirmation. Injected **only** in that teammate's private DMs, with full export & right-to-forget. See [`docs/onboarding.md`](docs/onboarding.md).
- **Voices & languages:** Replies match the user or repository automatically. Calm & direct default ([`default.md`](agents/iris/voices/default.md)), opt-in witty pack via `voice: spicy` ([`spicy.md`](agents/iris/voices/spicy.md)), YAML locale packs in [`locales/`](locales/).

---

## Self-Hosting & Ops

- Dedicated Linux VM / mini-PC systemd unit: [`deploy/iris.service`](deploy/iris.service)
- Container image: [`deploy/Dockerfile`](deploy/Dockerfile)
- Built-in `/healthz`, `/readyz`, and Prometheus `/metrics` (`127.0.0.1:9108`)
- Rotating redacted JSONL logs (`core/logging.py`) & `0600` online SQLite backups (`agents/iris/memory_cli.py`)
- Automated CI hygiene gate: **≤ 400 lines per Python module**, zero leaked internal strings, explicit tool allowlists.  
Full guide: [`docs/self-hosting.md`](docs/self-hosting.md)

## Hard Limits (By Design)
- Never merges PRs (no `merge` method exists on `GitHubApp` or in any tool).
- Never executes PR code or edits repository files during review.
- Never self-approves or dismisses `REQUEST_CHANGES` without operator confirmation pinned to the exact head SHA.
- Never lets PR authors (including human authors behind app-opened PRs) self-release blocked PRs.
- Never leaks secrets into logs or isolated subprocesses.

## License
[MIT](LICENSE)
