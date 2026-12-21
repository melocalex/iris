# Using Antigravity Instead of Claude Code CLI

Iris can run her deep PR reviews and harness checks through **Google Antigravity** instead of Claude Code CLI in two ways:

## Option A — Inside Antigravity App / IDE / `agy` CLI (MCP)
Register Iris's deterministic Python harness in `~/.gemini/config/mcp_config.json`:

```json
{
  "mcpServers": {
    "iris-harness": {
      "command": "/path/to/iris/.venv/bin/python",
      "args": ["-m", "core.mcp_server"],
      "env": {
        "PYTHONPATH": "/path/to/iris"
      }
    }
  }
}
```
This gives Antigravity direct access to `preflight_pr`, `fence_untrusted`, `mask_pii`, and `validate_review`. Load Iris's rules (`agents/iris/reviewer.md` and `agents/iris/contract.md`) via workspace `AGENTS.md` or a custom skill/rule.

## Option B — Headless via the Public Python SDK (`agents/iris/antigravity_engine.py`)
```bash
pip install google-antigravity
export GEMINI_API_KEY="your_api_key_here"
```
`run_antigravity_review()` spawns `LocalAgentConfig` in **read-only mode** (no write/shell tools), fences untrusted PR body/diff behind a cryptographic nonce, and returns structured JSON validated by `core/review/`.

## Pairing with OpenBot
1. Create an **Iris** agent in OpenBot (`OpenBot.app` → New Agent), set her avatar to `assets/iris-avatar.png`, and paste `openbot/AGENTS.md` + `agents/iris/reviewer.md` as her instructions.
2. Add the same `iris-harness` MCP entry to OpenBot's MCP servers so OpenBot always runs Iris's Python Shield & Stage 0 checks before finalizing reviews.
3. Optional: enable **Local scripts** on that OpenBot agent so `openbot-cli` can trigger her from scripts, git hooks, or Antigravity workflows.
