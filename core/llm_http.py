"""Stdlib-HTTP chat adapters: Anthropic Messages API and any OpenAI-compatible Chat Completions endpoint."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from . import config, secrets
from .llm_types import CreditExhaustedError, ModelResponse, ProviderUnavailableError

# --------------------------------------------------------------------------------------------
# HTTP helper shared by every stdlib adapter
# --------------------------------------------------------------------------------------------

INVALID_ARGUMENTS_KEY = "__invalid_json_arguments__"
_UNAVAILABLE_CODES = frozenset({401, 403, 408, 409, 429, 500, 502, 503, 504, 529})
_CREDIT_MARKERS = ("credit balance", "spend_limit", "insufficient_quota")


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], *, label: str) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = secrets.redact(exc.read().decode("utf-8", "ignore")[:300])
        if exc.code == 402 or any(m in body.lower() for m in _CREDIT_MARKERS):
            raise CreditExhaustedError(f"{label} billing/credit limit ({exc.code}): {body}") from exc
        if exc.code in _UNAVAILABLE_CODES:
            raise ProviderUnavailableError(f"{label} HTTP {exc.code}: {body}") from exc
        raise RuntimeError(f"{label} HTTP {exc.code}: {body}") from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise ProviderUnavailableError(f"{label} unreachable: {secrets.redact(str(exc))[:200]}") from exc


def _with_cache_breakpoint(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark the last block, so the next step of a tool loop reads this prefix from the prompt cache."""
    content = messages[-1]["content"]
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
    blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
    return [*messages[:-1], {**messages[-1], "content": blocks}]


class AnthropicAdapter:
    """Direct Anthropic Messages API adapter using stdlib HTTP (zero mandatory SDK dependency)."""

    provider = "anthropic"

    def __init__(self, model: str, api_key: str, *, effort: str = "medium", base_url: str = "") -> None:
        self.model = model
        self.api_key = api_key
        self.effort = config.parse_effort(effort)
        self.base_url = (base_url or "https://api.anthropic.com/v1").rstrip("/")

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
        allow_tools: bool = True,
    ) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": messages,
        }
        if tools:
            if allow_tools:
                payload["messages"] = _with_cache_breakpoint(messages)
            else:
                payload["tool_choice"] = {"type": "none"}  # This also misses the message cache, so mark nothing.
            payload["tools"] = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
                }
                for t in tools
            ]
        data = _post_json(
            f"{self.base_url}/messages",
            payload,
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            label="Anthropic",
        )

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


class OpenAICompatibleAdapter:
    """Chat Completions adapter for any OpenAI-compatible endpoint (OpenAI, OpenRouter, Gemini, Ollama, ...)."""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        api_key: str,
        base_url: str,
        label: str = "",
        token_param: str = "max_tokens",
        extra_payload: dict[str, Any] | None = None,
        supports_tool_choice: bool = True,
    ) -> None:
        self.provider = provider
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.label = label or provider
        self.token_param = token_param
        self.extra_payload = dict(extra_payload or {})
        self.supports_tool_choice = supports_tool_choice

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
        allow_tools: bool = True,
    ) -> ModelResponse:
        msgs = [{"role": "system", "content": system_prompt}, *messages]
        payload: dict[str, Any] = {
            "model": self.model,
            self.token_param: max_tokens,
            "messages": msgs,
            **self.extra_payload,
        }
        # A server without `tool_choice` ignores it, so there the tools must go.
        if tools and (allow_tools or self.supports_tool_choice):
            if not allow_tools:
                payload["tool_choice"] = "none"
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
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = _post_json(f"{self.base_url}/chat/completions", payload, headers, label=self.label)

        msg = ((data.get("choices") or [{}])[0]).get("message") or {}
        calls: list[dict[str, Any]] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                # Truncated/malformed arguments (common with small local models) must not crash the turn:
                # the unknown key makes the tool call fail, and the error goes back to the model.
                args = {INVALID_ARGUMENTS_KEY: raw_args[:500]}
            if not isinstance(args, dict):
                args = {INVALID_ARGUMENTS_KEY: str(raw_args)[:500]}
            calls.append({"id": tc.get("id", ""), "name": fn.get("name", ""), "arguments": args})
        usage = data.get("usage") or {}
        return ModelResponse(
            text=str(msg.get("content") or "").strip(),
            tool_calls=calls,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )


class OpenRouterAdapter(OpenAICompatibleAdapter):
    """OpenRouter OpenAI-compatible adapter enforcing `provider.data_collection`."""

    def __init__(self, model: str, api_key: str, *, data_collection: str = "deny", base_url: str = "") -> None:
        super().__init__(
            provider="openrouter",
            model=model,
            api_key=api_key,
            base_url=base_url or "https://openrouter.ai/api/v1",
            label="OpenRouter",
            extra_payload={"provider": {"data_collection": data_collection}},
        )
        self.data_collection = data_collection


