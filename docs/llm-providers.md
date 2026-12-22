# LLM Providers and Fallback

Iris talks to chat models through one interface (`core.llm_adapters.ModelAdapter`). Every built-in
provider uses stdlib HTTP, so no SDK is required.

| Provider | Wire format | Key env var | Default endpoint |
| --- | --- | --- | --- |
| `anthropic` | Anthropic Messages (`tool_use` / `tool_result`) | `IRIS_ANTHROPIC_API_KEY` | `https://api.anthropic.com/v1` |
| `openai` | OpenAI Chat Completions (`tool_calls` / `role: tool`) | `IRIS_OPENAI_API_KEY` | `https://api.openai.com/v1` |
| `openrouter` | OpenAI-compatible, sends `provider.data_collection` | `IRIS_OPENROUTER_API_KEY` | `https://openrouter.ai/api/v1` |
| `gemini` | Gemini's OpenAI-compatible endpoint | `IRIS_GEMINI_API_KEY` | `https://generativelanguage.googleapis.com/v1beta/openai` |
| `ollama` | OpenAI-compatible (local, no key) | `IRIS_OLLAMA_API_KEY` (optional) | `http://127.0.0.1:11434/v1` |
| `fake` | Offline deterministic adapter (tests only, forbidden in prod) | none | none |

Keys are always read with the `IRIS_` prefix, so isolated subprocesses (Claude Code CLI, OCR) never
inherit them by accident. See [`secrets.md`](secrets.md) for `*_FILE`, systemd credentials, and vaults.

The Claude Code CLI, Antigravity SDK and Open Code Review are **review engines**, not chat providers:
they review a whole PR (sometimes inside a repository snapshot) and return a structured review. They
are configured as review layers; see [`review-layers.md`](review-layers.md).

## Ordered fallback chain

```yaml
llm:
  enabled: true                 # false = no LLM at all (Stage 0 / OCR-only reviews still work)
  providers:                    # tried in order
    - name: anthropic
      model: claude-sonnet-4-5
    - name: openai
      model: gpt-6.2-sol
    - name: ollama
      model: qwen2.5-coder
      base_url: http://gpu-box:11434/v1
      enabled: false            # switched off without deleting the entry
```

The legacy single-provider form (`llm.provider` + `llm.model`) still works and is a chain of one.

Environment overrides (they beat YAML):

| Variable | Effect |
| --- | --- |
| `IRIS_LLM_PROVIDERS=anthropic,openai` | Chain order (entries not in YAML use defaults) |
| `IRIS_LLM_DISABLED=openai` | Switch providers off |
| `IRIS_LLM_ENABLED=false` | Switch every LLM off |
| `IRIS_<NAME>_MODEL`, `IRIS_<NAME>_BASE_URL` | Per-provider model / endpoint (e.g. `IRIS_OLLAMA_BASE_URL`) |
| `IRIS_LLM_PROVIDER`, `IRIS_LLM_MODEL` | Legacy: primary provider and its model |

### What triggers a fallback

- `CreditExhaustedError`: HTTP 402, or bodies mentioning credit balance, spend limits or `insufficient_quota`.
- `ProviderUnavailableError`: HTTP 401/403/408/409/429/5xx, timeouts and network errors.

Any other error (for example a 400 caused by a malformed request) is raised immediately, because the
next provider would fail the same way. Malformed tool-call arguments (truncated JSON, common with small
local models) do not crash the turn: the call fails as a tool error and the model sees the error.

Tool-call history is provider-native. Once a turn has tool calls, the chain only falls back to
providers with the **same wire format** (for example `openai` to `openrouter`, never `anthropic` to
`openai`). `adapter.provider` and `adapter.model` always name the provider that answered last, so usage
and cost records stay accurate.

Every enabled provider must resolve its key at boot (`python -m agents.iris --run` fails fast), so a
broken fallback is found before it is needed.

### Production rules

`env: prod` refuses to boot when `fake` appears anywhere in the chain (checked in `shield.prod_boot_check`), and keeps the existing checks
(`data_collection: deny`, local Claude CLI disabled).

## Adding a provider

Any OpenAI-compatible endpoint (vLLM, LM Studio, Together, Groq, Azure OpenAI behind a proxy...) only
needs a registration:

```python
from core import llm_adapters
from core.llm_adapters import OpenAICompatibleAdapter, ProviderSpec

llm_adapters.register_provider(ProviderSpec(
    name="vllm",
    wire="openai",
    needs_key=False,
    factory=lambda s, key, llm: OpenAICompatibleAdapter(
        provider="vllm", model=s.model, api_key=key, base_url=s.base_url or "http://127.0.0.1:8000/v1",
    ),
))
```

Then list `vllm` in `llm.providers`. `OpenAICompatibleAdapter` sends `tool_choice: none` in the last step of a review with repository context.
Pass `supports_tool_choice=False` for a server that ignores or refuses it. The adapter then sends no tools in that step.
Iris does this for Ollama and Gemini.

A provider with its own protocol implements `ModelAdapter.call()`, including the `allow_tools` argument,
and registers with `wire="anthropic"`, `wire="openai"`, or another name (plain-JSON tool transcript).
