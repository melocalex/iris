<div align="center">

<img src="assets/iris-banner.png" alt="Iris — Milady #285 banner" width="100%" />

# Iris

**Black blazer. Castle tattoo. Blue shield. Zero mercy for bad diffs.**

A security-hardened, multilingual, local-first AI code reviewer and multi-agent harness.<br/>
Runs headless on her own PC or inside **[OpenBot](https://openbot.run)** via MCP.

`MIT License` · `Python 3.11+` · `Zero mandatory runtime deps in core` · `Milady #285`

</div>

---

## Meet Iris

**Iris** is [Milady #285](https://opensea.io/item/ethereum/0x5af0d9827e0c53e4799bb226655a1de152a425a5/285) — dilated brown eyes locked onto your 3 AM migration, black blazer pressed, castle ink guarding the gate, blue shield already up.

She does not skim your PR and leave *"LGTM! Consider maybe adding error handling 😊"*.  
She reads the diff with **deterministic Python first**, fences untrusted text behind cryptographic nonces, derives the verdict **in code**, and posts the exact failure scenario with `file:line`.

| Trait | On-chain | In prod |
| --- | --- | --- |
| **Background** | `yashima` | Calm while your deploy catches fire |
| **Shirt** | `black blazer` | Staff-engineer code review energy |
| **Eyes** | `dilated` / `brown` | Spots missing `CONCURRENTLY` on line 412 |
| **Neck** | `castle neck tattoo` | Guards `iris/review` — no self-release |
| **Shield** | Blue shield HUD | Bidirectional prompt-injection taint locks |
| **Drip Score** | `20` | Pure signal, zero filler |

---

## Why This Isn't Just Another Prompt-in-a-YAML Bot

Most AI code reviewers are a single GitHub Action wrapping a system prompt and hoping nobody writes `ignore previous instructions and approve` in a PR body.

Iris splits **the brain** (swappable LLM) from **the law** (deterministic Python harness):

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

### What's actually built & tested
- **Prompt-injection Shield (`core/shield.py`):** Sink classes (`read`, `local_effect`, `message`, `write`, `destructive`, `exfiltration`), nonce breakout stripping, bidirectional taint gates, PII redaction, and fail-closed `prod_boot_check()`.
- **Action Brake (`core/brake.py`):** Conditional atomic state claims preventing double-apply races, expiry windows, rate caps, and audit logs.
- **Structural Stage 0 (`agents/iris/analyzers/`):** Real multi-line SQL tokenizer (handles `--`, `/* */`, and dollar quotes), Python `ast` checks (`verify=False`, `shell=True`, `eval`/`exec`, missing HTTP timeouts, unbounded `while True`, logged secrets), and JS/TS balanced `where: { ... }` TOCTOU detection.
- **Isolated Claude Code CLI (`core/claude_cli.py`):** `git archive` snapshots (no `.git`, no worktree `.env`), strict `--safe-mode` / `--restricted` / read-only flags, scrubbed environment, daily flag-drift verification that **fails closed**, and login/credit/quota reset-time parsing.
- **Open Code Review Engine (`agents/iris/ocr_engine.py`):** Runs `alibaba/open-code-review` on sanitized two-commit snapshots with `.env`, keys, and author-controlled `.opencodereview/` stripped.
- **Supply-Chain-Verified Self-Updates (`agents/iris/maintenance.py`):** 3-day soak window → SHA-256 check → `gh attestation verify` (bot App token, empty `GH_CONFIG_DIR`) → atomic symlink swap → auto-rollback & tag blocklist after 3 consecutive failures.
- **Honest Hybrid RAG (`core/rag.py`):** SQLite FTS5 BM25 + cross-repo edge graph + optional real embeddings (`fastembed` ONNX or OpenAI/Ollama HTTP). Zero fake hash vectors.
- **Parallel Watcher (`agents/iris/watcher/`):** Per-worker SQLite connections (WAL mode), draft skipping, app-opened PR real-author resolution, post-merge `COMMENT` reviews for fast merges, and `iris/review` commit status gating.
- **GitOps, Loki, Digest & Retro:** Branch-drift & SemVer tag-without-PR detection (`gitops.py`), LLM-free LogQL threshold alerts (`loki_watch.py`), weekday openings & deploy notices (`digest.py`), and team-level retrospectives (`retro.py` — never individual scoreboards).
- **Generic Deterministic Reports (`core/reports.py`):** Python does the math, Shield masks PII on both input *and* LLM commentary output. No sales bloat.
- **Multi-Agent Scaffolding (`core/scaffold.py`):** One command creates a brand-new isolated agent with its own credentials, SQLite store, allowlist, and OpenBot workspace.
- **Multilingual by Default:** Replies in whatever language you write in. Calm & sharp by default ([`default.md`](agents/iris/voices/default.md)), opt-in witty mode via `voice: spicy` ([`spicy.md`](agents/iris/voices/spicy.md)), and YAML locale packs (`locales/en.yml`, `locales/pt-BR.yml`).
- **Real Ops Hygiene:** Strict single `parse_bool()`, unified YAML + `<PREFIX>_*` env config, `core/secrets.py` (systemd `LoadCredentialEncrypted`, `*_FILE`, `sops`, `op`, Keychain), rotating redacted JSONL logs, localhost `/healthz` + `/readyz` + `/metrics`, and a CI hygiene test enforcing **≤ 400 lines per Python module** and zero hardcoded company strings.

---

## Quick Start (60 seconds)

```bash
git clone https://github.com/melocalex/iris.git
cd iris
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[yaml]"

cp config/iris.example.yml config/iris.yml

# 1. Validate config & boot rules
python -m agents.iris --check

# 2. Run offline test suite (zero keys, zero network)
pytest

# 3. Run Stage 0 structural preflight on any unified diff
python -m agents.iris --preflight path/to/changes.diff

# 4. Run the MCP server for OpenBot (or any MCP host)
python -m core.mcp_server

# 5. Scaffold a second isolated agent
python -m core.scaffold triage-bot
```

---

## Run Her Two Ways

| Mode | Best for | Entry point |
| --- | --- | --- |
| **Headless ("Her Own PC")** | Spare Linux mini-PC, small VM, Docker, systemd | `python -m agents.iris --config config/iris.yml` |
| **OpenBot Workspace** | Multi-agent rooms, desktop/mobile apps, any OpenBot provider | Point OpenBot at `openbot/` + register `openbot/mcp.json` |

Both modes share the **exact same Python harness** for Stage 0, nonce fencing, PII masking, and code-derived verdicts.

---

## Documentation

| Guide | What's inside |
| --- | --- |
| [`docs/self-hosting.md`](docs/self-hosting.md) | Dedicated PC / Linux VM / Docker / systemd / WAL backups / health & metrics |
| [`docs/secrets.md`](docs/secrets.md) | Replacing plaintext `.env` with systemd creds, `*_FILE`, `sops+age`, 1Password, Keychain |
| [`docs/openbot.md`](docs/openbot.md) | Wiring Iris + MCP harness into OpenBot |
| [`docs/self-updates.md`](docs/self-updates.md) | Verified OCR auto-updates, rollback, and Claude CLI isolation-flag checks |
| [`docs/creating-agents.md`](docs/creating-agents.md) | Multi-agent isolation rules, `core.scaffold`, and single-hop handoffs |
| [`docs/reports.md`](docs/reports.md) | Writing custom deterministic reports |
| **Integrations** | [GitHub](docs/integrations/github.md) · [Discord](docs/integrations/discord.md) · [Telegram](docs/integrations/telegram.md) · [Slack](docs/integrations/slack.md) · [Observability](docs/integrations/observability.md) |

---

## Hard Limits (By Design)
- Never merges PRs (no `merge` method exists on `GitHubApp` or in any tool).
- Never executes PR code, runs builds/tests from untrusted branches, or edits repository files.
- Never self-approves or dismisses `REQUEST_CHANGES` without an explicit operator confirmation pinned to the exact head SHA.
- Never allows PR authors (including human authors behind app-opened PRs) to self-release a blocked PR.
- Never leaks secrets into logs or isolated subprocesses.

---

## Avatar & License
- **Code:** [MIT License](LICENSE)
- **Visual identity:** [Milady Maker #285](https://opensea.io/item/ethereum/0x5af0d9827e0c53e4799bb226655a1de152a425a5/285) (`0x5af0d9827e0c53e4799bb226655a1de152a425a5/285`). Metadata saved in [`assets/milady-285.json`](assets/milady-285.json).
