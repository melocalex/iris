# Running Iris Through OpenBot

Iris supports a **dual-runtime model**:
1. **Standalone Python runtime** (`python -m agents.iris`) for headless VMs, CI-adjacent hosts, or cron jobs.
2. **OpenBot workspace** (`openbot/`) so [OpenBot](https://openbot.run) drives conversations, multi-agent rooms, and providers (Anthropic, OpenRouter, Codex, Ollama, etc.) **while still invoking Iris's deterministic Python harness over MCP**.

## Why connect OpenBot to the MCP harness?
Copying only `persona.md` into OpenBot would drop Stage 0 structural checks, nonce fencing, PII masking, and code-derived verdicts. Wiring `openbot/mcp.json` connects OpenBot directly to `core/mcp_server.py`:

| MCP Tool | What it enforces |
| --- | --- |
| `preflight_pr` | Stage 0 SQL statement parser + Python AST + JS/TS structural checks + diff prioritizer |
| `fence_untrusted` | Wraps external PR/comment/log/web text in a cryptographic per-turn nonce fence |
| `mask_pii` | Redacts emails, card numbers, phone numbers, and formatted tax IDs |
| `validate_review` | Validates structured review JSON, strips unproven blockers, runs Stage 0 itself when given the PR `diff` and merges its alerts in code, forces partial coverage on truncated diffs, derives verdict in code, renders Markdown |
| `get_my_profile` | Returns only the profile of the server's configured owner (`IRIS_MCP_OWNER_ID` in the MCP launch env), only in a 1:1 DM |

## Setup Steps
1. Point OpenBot at the `openbot/` folder inside your Iris checkout (it reads `openbot/AGENTS.md` and `openbot/persona.md`).
2. Register `openbot/mcp.json` in your OpenBot MCP configuration (adjust `cwd`/`PYTHONPATH` to the checkout path).
3. Configure your preferred model provider inside OpenBot (Anthropic, OpenRouter, local Ollama, etc.).
4. Connect OpenBot's Discord / Telegram / Slack / GitHub channels directly — or run Iris's native transport adapters (`core/transports/`).
5. To switch voices, point `openbot/persona.md` at `agents/iris/voices/spicy.md` instead of `default.md`.
