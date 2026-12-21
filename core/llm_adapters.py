"""Provider-specific LLM adapters and native tool-calling message formatters."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from . import config, secrets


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


def format_assistant_tool_message(provider: str, response: ModelResponse) -> dict[str, Any]:
    """Build a provider-native assistant message preserving exact tool call IDs and arguments."""
    if provider == "anthropic":
        content: list[dict[str, Any]] = []
        if response.text:
            content.append({"type": "text", "text": response.text})
        for tc in response.tool_calls:
            content.append({
                "type": "tool_use",
                "id": tc["id"],
                "name": tc["name"],
                "input": tc.get("arguments") or {},
            })
        return {"role": "assistant", "content": content}

    if provider == "openrouter":
        return {
            "role": "assistant",
            "content": response.text or None,
            "tool_calls": [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                    },
                }
                for tc in response.tool_calls
            ],
        }

    return {"role": "assistant", "content": response.text or "(tool_calls)"}


def format_tool_result_messages(provider: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build provider-native tool result messages matching Anthropic or OpenAI/OpenRouter APIs."""
    if provider == "anthropic":
        return [{
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": r["id"],
                    "content": r["content"],
                    **({"is_error": True} if r.get("is_error") else {}),
                }
                for r in results
            ],
        }]

    if provider == "openrouter":
        return [
            {"role": "tool", "tool_call_id": r["id"], "content": r["content"]}
            for r in results
        ]

    return [{"role": "user", "content": json.dumps(results, ensure_ascii=False)}]


class FakeAdapter:
    """Deterministic offline adapter that captures every message batch for protocol assertions."""

    def __init__(
        self,
        script: list[ModelResponse] | None = None,
        *,
        model: str = "fake-deterministic",
        provider: str = "fake",
    ) -> None:
        self.model = model
        self.provider = provider
        self._script = list(script or [ModelResponse(text="ok (fake adapter)")])
        self.calls = 0
        self.recorded_messages: list[list[dict[str, Any]]] = []

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
    ) -> ModelResponse:
        _ = (system_prompt, tools, max_tokens)
        self.recorded_messages.append([dict(m) for m in messages])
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
            if exc.code == 402 or "credit balance" in body.lower() or "spend_limit" in body.lower():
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
    """OpenRouter OpenAI-compatible adapter enforcing `provider.data_collection`."""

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
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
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
            raw_args = fn.get("arguments") or "{}"
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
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
