# Creating Additional Agents

The `core/` harness is intentionally multi-agent. One process runs one isolated agent.

## Scaffold a New Agent
```bash
python -m core.scaffold triage-bot
```
This creates `agents/triage_bot/` containing:
- `agent.py` — explicit `tools` allowlist (never `None`), `deny` list, and `ShieldPolicy`
- `persona.md` — multilingual voice & tone
- `contract.md` — operational rules & honesty guarantees
- `config.example.yml` — `TRIAGE_BOT_*` configuration namespace
- `openbot/AGENTS.md` — ready-to-load OpenBot workspace instructions

## Mandatory Isolation Rules
1. **Separate credentials:** Never share chat tokens or GitHub App keys between agents. A prompt injection in one agent must not inherit another agent's scopes.
2. **Separate SQLite store:** Each agent stores memory in `store/<slug>.db` and enforces its own daily/per-user spend caps.
3. **Explicit allowlist:** `Agent.tools` must be a `frozenset` — passing `None` raises immediately.
4. **Single-process transport:** Never run two instances with the same bot token.

## Optional Agent-to-Agent Handoff (`core/handoff.py`)
When two agents need to consult each other:
- Allowlist sender bot IDs explicitly (`HandoffPolicy.allowed_bots`).
- Restrict communication to one dedicated private channel (`channel_id`).
- Enforce read-only, single-hop (`max_hops=1`), deduplicated, daily-capped exchanges — preventing infinite agent ping-pong.
