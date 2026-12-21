"""Provider-agnostic tool-calling loop with Shield enforcement, token caps, and credit tracking."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from . import config, secrets, shield
from .memory import Memory
from .tools.registry import ToolRegistry


@dataclass
class TurnState:
    person_id: str
    channel_id: str
    origin: str = "chat"  # chat | watch | report
    nonce: str = field(default_factory=shield.new_nonce)
    is_public_caller: bool = False
    tainted_external: bool = False
    read_production: bool = False
    input_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    tools_called: list[str] = field(default_factory=list)


class CreditExhaustedError(RuntimeError):
    """Raised when the LLM provider rejects requests due to depleted credits or spend limits."""


@dataclass
class ModelResponse:
    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0


class ModelAdapter(Protocol):
    provider: str
    model: str

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
    ) -> ModelResponse: ...


class FakeAdapter:
    """Deterministic offline adapter for tests and local smoke runs."""

    provider = "fake"

    def __init__(self, script: list[ModelResponse] | None = None, model: str = "fake-deterministic") -> None:
        self.model = model
        self._script = list(script or [ModelResponse(text="ok (fake adapter)")])
        self.calls = 0

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
    ) -> ModelResponse:
        _ = (system_prompt, messages, tools, max_tokens)
        idx = min(self.calls, len(self._script) - 1)
        self.calls += 1
        return self._script[idx]


class AnthropicAdapter:
    """Direct Anthropic Messages API adapter using stdlib HTTP (zero mandatory SDK dependency)."""

    provider = "anthropic"

    def __init__(self, model: str, api_key: str, *, effort: str = "medium") -> None:
        self.model = model
        self.api_key = api_key
        self.effort = config.parse_effort(effort)

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
    ) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": messages,
        }
        if tools:
            payload["tools"] = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
                }
                for t in tools
            ]
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = secrets.redact(exc.read().decode("utf-8", "ignore")[:300])
            if exc.code in (402,) or "credit balance" in body.lower() or "spend_limit" in body.lower():
                raise CreditExhaustedError(f"Anthropic billing/credit limit ({exc.code}): {body}") from exc
            raise RuntimeError(f"Anthropic HTTP {exc.code}: {body}") from exc

        text_parts: list[str] = []
        calls: list[dict[str, Any]] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(str(block.get("text") or ""))
            elif block.get("type") == "tool_use":
                calls.append({"id": block["id"], "name": block["name"], "arguments": block.get("input") or {}})
        usage = data.get("usage") or {}
        return ModelResponse(
            text="\n".join(text_parts).strip(),
            tool_calls=calls,
            input_tokens=int(usage.get("input_tokens") or 0),
            cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
            cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
        )


class OpenRouterAdapter:
    """OpenRouter OpenAI-compatible adapter with `provider.data_collection: 'deny'` enforced."""

    provider = "openrouter"

    def __init__(self, model: str, api_key: str, *, data_collection: str = "deny") -> None:
        self.model = model
        self.api_key = api_key
        self.data_collection = data_collection

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
    ) -> ModelResponse:
        msgs = [{"role": "system", "content": system_prompt}, *messages]
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": msgs,
            "provider": {"data_collection": self.data_collection},
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                    },
                }
                for t in tools
            ]
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = secrets.redact(exc.read().decode("utf-8", "ignore")[:300])
            if exc.code == 402:
                raise CreditExhaustedError(f"OpenRouter out of credits (402): {body}") from exc
            raise RuntimeError(f"OpenRouter HTTP {exc.code}: {body}") from exc

        msg = ((data.get("choices") or [{}])[0]).get("message") or {}
        calls: list[dict[str, Any]] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = json.loads(fn.get("arguments") or "{}") if isinstance(fn.get("arguments"), str) else (fn.get("arguments") or {})
            calls.append({"id": tc.get("id", ""), "name": fn.get("name", ""), "arguments": args})
        usage = data.get("usage") or {}
        return ModelResponse(
            text=str(msg.get("content") or "").strip(),
            tool_calls=calls,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )


def build_adapter(cfg: config.AgentConfig, *, environ: dict[str, str] | None = None) -> ModelAdapter:
    if cfg.llm.provider == "fake":
        return FakeAdapter()
    key_env = cfg.llm.api_key_env(cfg.prefix)
    api_key = secrets.get_secret(key_env, required=True, environ=environ) or ""
    if cfg.llm.provider == "anthropic":
        return AnthropicAdapter(cfg.llm.model, api_key, effort=cfg.llm.effort)
    if cfg.llm.provider == "openrouter":
        return OpenRouterAdapter(cfg.llm.model, api_key, data_collection=cfg.llm.data_collection)
    raise ValueError(f"Unknown LLM provider: {cfg.llm.provider!r}")


def run_turn(
    adapter: ModelAdapter,
    *,
    system_prompt: str,
    user_message: str,
    turn: TurnState,
    registry: ToolRegistry,
    allowed_tools: frozenset[str],
    policy: shield.ShieldPolicy,
    mem: Memory | None = None,
    max_steps: int = 8,
    max_tokens: int = 8192,
    turn_token_cap: int = 2_000_000,
    prefix: str = "IRIS",
    external_tools: frozenset[str] = frozenset({"get_pr_diff", "get_pr", "get_issue", "web_fetch", "web_search"}),
    on_step_limit: Callable[[TurnState], str] | None = None,
) -> str:
    """Execute a bounded tool-calling turn with Shield gating, nonce fencing, and spend accounting."""
    full_system = f"{system_prompt}\n\n{shield.fence_rule(turn.nonce)}"
    messages: list[dict[str, Any]] = [{"role": "user", "content": user_message}]
    tool_defs = [
        {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters or {"type": "object", "properties": {}},
        }
        for name in sorted(allowed_tools)
        if name in registry.all_names()
        for spec in (registry.get(name),)
    ]

    final_text = ""
    for _ in range(max_steps):
        if turn.input_tokens + turn.output_tokens >= turn_token_cap:
            final_text = "Turn token cap reached before completing the request."
            break
        resp = adapter.call(full_system, messages, tool_defs, max_tokens=max_tokens)
        turn.input_tokens += resp.input_tokens
        turn.cache_write_tokens += resp.cache_write_tokens
        turn.cache_read_tokens += resp.cache_read_tokens
        turn.output_tokens += resp.output_tokens
        turn.cost_usd += config.estimate_cost_usd(
            adapter.model,
            resp.input_tokens,
            resp.cache_write_tokens,
            resp.cache_read_tokens,
            resp.output_tokens,
            prefix=prefix,
        )

        if not resp.tool_calls:
            final_text = shield.sanitize_output(resp.text)
            break

        tool_results: list[dict[str, Any]] = []
        for tc in resp.tool_calls:
            name = tc["name"]
            turn.tools_called.append(name)
            try:
                raw_out = registry.execute_guarded(
                    name,
                    allowed_tools=allowed_tools,
                    policy=policy,
                    tainted_external=turn.tainted_external,
                    read_production=turn.read_production,
                    is_public_caller=turn.is_public_caller,
                    is_background_turn=(turn.origin == "watch"),
                    **(tc.get("arguments") or {}),
                )
                if name in external_tools:
                    turn.tainted_external = True
                    content = shield.fence(
                        json.dumps(raw_out, ensure_ascii=False) if not isinstance(raw_out, str) else raw_out,
                        turn.nonce,
                        provenance=shield.Provenance(source_type=f"tool:{name}", external=True),
                    )
                elif name in policy.production_tools:
                    turn.read_production = True
                    content = shield.mask_pii(json.dumps(raw_out, ensure_ascii=False))
                else:
                    content = json.dumps(raw_out, ensure_ascii=False) if not isinstance(raw_out, str) else raw_out
            except Exception as exc:
                content = f"ERROR: {secrets.redact(str(exc))[:300]}"
            tool_results.append({"type": "tool_result", "tool_use_id": tc.get("id", ""), "content": content})

        messages.append({"role": "assistant", "content": resp.text or "(calling tools)"})
        messages.append({"role": "user", "content": json.dumps(tool_results, ensure_ascii=False)})
    else:
        final_text = on_step_limit(turn) if on_step_limit else "Tool step limit reached before finishing."

    if mem is not None:
        mem.record_usage(
            origin=turn.origin,
            provider=adapter.provider,
            model=adapter.model,
            input_tokens=turn.input_tokens,
            cache_write_tokens=turn.cache_write_tokens,
            cache_read_tokens=turn.cache_read_tokens,
            output_tokens=turn.output_tokens,
            cost_usd=turn.cost_usd,
            person_id=turn.person_id,
        )
    return final_text
