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
        "PYTHONPATH": "/path/to/iris",
        "IRIS_MCP_REPOS": "your-org/your-repo",
        "IRIS_CLONES_DIR": "/path/to/iris/store/clones"
      }
    }
  }
}
```
This gives Antigravity direct access to `preflight_pr`, `read_pr`, `fence_untrusted`, `mask_pii`, and `validate_review`. Load Iris's rules (`agents/iris/reviewer.md` and `agents/iris/contract.md`) via workspace `AGENTS.md` or a custom skill/rule. Iris can [review a pull request of any size](../openbot.md#review-a-pull-request-of-any-size): ask for a review by repository and number.

## Option B — Headless via the Public Python SDK (`agents/iris/antigravity_engine.py`)
```bash
pip install google-antigravity
export IRIS_GEMINI_API_KEY="your_api_key_here"   # GEMINI_API_KEY is also accepted
```
The key is passed to `LocalAgentConfig(api_key=...)` explicitly and never exported into the process environment. `run_antigravity_review()` spawns `LocalAgentConfig` in **read-only mode** (no write/shell tools), fences untrusted PR body/diff behind a cryptographic nonce, and returns structured JSON validated by `core/review/`.

### As a review layer
The SDK engine is registered as the `antigravity` deep engine ([`../review-layers.md`](../review-layers.md)).
Install it with `pip install -e ".[antigravity]"`, then:
```yaml
review:
  layers: [stage0, llm, deep]
  deep:
    engines: [antigravity]        # or [claude_cli, antigravity] to fall back from Claude Code CLI
    when: risk
```
If the SDK or the key is missing, the deep layer reports a coverage gap, so the review is
`partial` and never `clean`. It does not crash.

Gemini models can also be the native `llm` layer through Gemini's OpenAI-compatible endpoint
(`llm.providers: [{name: gemini}]` with `IRIS_GEMINI_API_KEY`). See [`../llm-providers.md`](../llm-providers.md).

## Pairing with OpenBot
1. Create an **Iris** agent in OpenBot (`OpenBot.app` → New Agent), set her avatar to `assets/iris-avatar.png`, and paste `openbot/AGENTS.md` + `agents/iris/reviewer.md` as her instructions.
2. Add the same `iris-harness` MCP entry to OpenBot's MCP servers so OpenBot always runs Iris's Python Shield & Stage 0 checks before finalizing reviews.
3. Optional: enable **Local scripts** on that OpenBot agent so `openbot-cli` can trigger her from scripts, git hooks, or Antigravity workflows.
