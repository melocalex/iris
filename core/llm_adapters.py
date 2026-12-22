"""Provider-specific LLM adapters, a pluggable provider registry, ordered fallback, and native wire formatters."""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Any, Callable

from . import config, secrets
from .llm_http import AnthropicAdapter, OpenAICompatibleAdapter, OpenRouterAdapter
from .llm_types import CreditExhaustedError, ModelAdapter, ModelResponse, ProviderUnavailableError

__all__ = [
    "AnthropicAdapter",
    "CreditExhaustedError",
    "FakeAdapter",
    "FallbackAdapter",
    "ModelAdapter",
    "ModelResponse",
    "OpenAICompatibleAdapter",
    "OpenRouterAdapter",
    "ProviderSpec",
    "ProviderUnavailableError",
    "build_adapter",
    "format_assistant_tool_message",
    "format_tool_result_messages",
    "provider_spec",
    "register_provider",
    "registered_providers",
    "wire_format",
]

# --------------------------------------------------------------------------------------------
# Provider registry
# --------------------------------------------------------------------------------------------

WIRE_ANTHROPIC = "anthropic"
WIRE_OPENAI = "openai"


@dataclass(frozen=True)
class ProviderSpec:
    """How to build one chat provider.

    `wire` selects the native tool-calling message format (`anthropic` or `openai`); anything else
    falls back to a plain JSON transcript. `factory(settings, api_key, llm_cfg)` returns a `ModelAdapter`.
    """

    name: str
    wire: str
    factory: Callable[[config.ProviderSettings, str, config.LLMConfig], ModelAdapter]
    needs_key: bool = True
    default_base_url: str = ""


_PROVIDERS: dict[str, ProviderSpec] = {}


def register_provider(spec: ProviderSpec) -> None:
    """Register (or replace) a chat provider. Plug-ins call this at import time."""
    _PROVIDERS[spec.name.strip().lower()] = spec


def provider_spec(name: str) -> ProviderSpec:
    try:
        return _PROVIDERS[name.strip().lower()]
    except KeyError:
        raise ValueError(
            f"Unknown LLM provider: {name!r} (registered: {', '.join(sorted(_PROVIDERS))})"
        ) from None


def registered_providers() -> tuple[str, ...]:
    return tuple(sorted(_PROVIDERS))


def wire_format(provider: str) -> str:
    spec = _PROVIDERS.get((provider or "").strip().lower())
    return spec.wire if spec else ""


def format_assistant_tool_message(provider: str, response: ModelResponse) -> dict[str, Any]:
    """Build a provider-native assistant message preserving exact tool call IDs and arguments."""
    wire = wire_format(provider)
    if wire == WIRE_ANTHROPIC:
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

    if wire == WIRE_OPENAI:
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
    """Build provider-native tool result messages matching Anthropic or OpenAI-compatible APIs."""
    wire = wire_format(provider)
    if wire == WIRE_ANTHROPIC:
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

    if wire == WIRE_OPENAI:
        return [
            {"role": "tool", "tool_call_id": r["id"], "content": r["content"]}
            for r in results
        ]

    return [{"role": "user", "content": json.dumps(results, ensure_ascii=False)}]


# --------------------------------------------------------------------------------------------
# Adapters
# --------------------------------------------------------------------------------------------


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
        allow_tools: bool = True,
    ) -> ModelResponse:
        _ = (system_prompt, tools, max_tokens, allow_tools)
        self.recorded_messages.append([dict(m) for m in messages])
        idx = min(self.calls, len(self._script) - 1)
        self.calls += 1
        item = self._script[idx]
        if isinstance(item, BaseException):
            raise item
        return item


class FallbackAdapter:
    """Ordered provider chain. Moves to the next provider on credit/availability errors.

    Provider-native tool messages cannot be replayed to a provider with another wire format, so once the
    messages carry tool-call history only providers with that wire format are tried (read from the
    messages, not from shared state). `provider`/`model` reflect the provider that answered last in the
    calling thread (the engine reads them for message formatting, cost, and usage records).
    """

    def __init__(self, adapters: list[ModelAdapter]) -> None:
        if not adapters:
            raise ValueError("FallbackAdapter needs at least one adapter")
        self.adapters = list(adapters)
        # Watcher workers share one chain: the active provider and last errors are per thread.
        self._local = threading.local()

    @property
    def _active(self) -> ModelAdapter:
        return getattr(self._local, "active", self.adapters[0])

    @property
    def errors(self) -> list[str]:
        return list(getattr(self._local, "errors", []))

    @property
    def provider(self) -> str:
        return self._active.provider

    @property
    def model(self) -> str:
        return self._active.model

    def call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
        allow_tools: bool = True,
    ) -> ModelResponse:
        wire = _history_wire(messages)
        candidates = [a for a in self.adapters if wire is None or wire_format(a.provider) == wire]
        errors: list[str] = []
        only_credit = True
        options = {} if allow_tools else {"allow_tools": False}
        for adapter in candidates:
            try:
                resp = adapter.call(system_prompt, messages, tools, max_tokens=max_tokens, **options)
            except (CreditExhaustedError, ProviderUnavailableError) as exc:
                only_credit = only_credit and isinstance(exc, CreditExhaustedError)
                errors.append(f"{adapter.provider}: {secrets.redact(str(exc))[:200]}")
                continue
            self._local.active = adapter
            self._local.errors = errors
            return resp
        self._local.errors = errors
        if not candidates:
            raise ProviderUnavailableError(f"No provider in the chain speaks the {wire!r} tool-call format")
        if only_credit:
            raise CreditExhaustedError("All LLM providers are out of credits: " + "; ".join(errors))
        raise ProviderUnavailableError("All LLM providers failed: " + "; ".join(errors))


def _history_wire(messages: list[dict[str, Any]]) -> str | None:
    """Wire format already committed to by tool-call history in `messages` (None when there is none)."""
    for m in messages:
        if m.get("role") == "tool" or m.get("tool_calls"):
            return WIRE_OPENAI
        content = m.get("content")
        if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") in ("tool_use", "tool_result") for b in content
        ):
            return WIRE_ANTHROPIC
    return None


# --------------------------------------------------------------------------------------------
# Built-in providers
# --------------------------------------------------------------------------------------------


def _openai_compatible(
    name: str, label: str, base_url: str, *, token_param: str = "max_tokens", supports_tool_choice: bool = True
) -> ProviderSpec:
    def factory(s: config.ProviderSettings, key: str, _llm: config.LLMConfig) -> ModelAdapter:
        return OpenAICompatibleAdapter(
            provider=name,
            model=s.model,
            api_key=key,
            base_url=s.base_url or base_url,
            label=label,
            token_param=token_param,
            supports_tool_choice=supports_tool_choice,
        )

    return ProviderSpec(name=name, wire=WIRE_OPENAI, factory=factory, default_base_url=base_url)


register_provider(ProviderSpec(
    name="anthropic",
    wire=WIRE_ANTHROPIC,
    factory=lambda s, key, llm: AnthropicAdapter(s.model, key, effort=llm.effort, base_url=s.base_url),
))
register_provider(ProviderSpec(
    name="openrouter",
    wire=WIRE_OPENAI,
    factory=lambda s, key, llm: OpenRouterAdapter(
        s.model, key, data_collection=llm.data_collection, base_url=s.base_url
    ),
))
# OpenAI reasoning models reject `max_tokens`; `max_completion_tokens` works for every current model.
register_provider(_openai_compatible(
    "openai", "OpenAI", "https://api.openai.com/v1", token_param="max_completion_tokens"
))
# The Gemini documentation does not list `tool_choice: none`. An HTTP 400 would stop the review.
register_provider(_openai_compatible(
    "gemini", "Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", supports_tool_choice=False
))
register_provider(ProviderSpec(
    name="ollama",
    wire=WIRE_OPENAI,
    needs_key=False,
    default_base_url="http://127.0.0.1:11434/v1",
    factory=lambda s, key, llm: OpenAICompatibleAdapter(
        provider="ollama",
        model=s.model,
        api_key=key,
        base_url=s.base_url or "http://127.0.0.1:11434/v1",
        label="Ollama",
        supports_tool_choice=False,
    ),
))
register_provider(ProviderSpec(
    name="fake",
    wire="",
    needs_key=False,
    factory=lambda s, key, llm: FakeAdapter(),
))


def build_adapter(cfg: config.AgentConfig, *, environ: dict[str, str] | None = None) -> ModelAdapter:
    """Build the configured provider chain. One provider returns its adapter; several return a FallbackAdapter.

    Every enabled provider must resolve its key at boot (fail fast), so a broken fallback is caught
    before it is needed.
    """
    active = cfg.llm.active_providers
    if not active:
        raise ValueError("No LLM provider is enabled (llm.enabled=false or every provider disabled)")
    adapters: list[ModelAdapter] = []
    for settings in active:
        spec = provider_spec(settings.name)
        key = ""
        if spec.needs_key:
            key = secrets.get_secret(cfg.llm.api_key_env(cfg.prefix, settings.name), required=True, environ=environ) or ""
        elif cfg.llm.api_key_env(cfg.prefix, settings.name):
            key = secrets.get_secret(cfg.llm.api_key_env(cfg.prefix, settings.name), environ=environ) or ""
        adapters.append(spec.factory(settings, key, cfg.llm))
    return adapters[0] if len(adapters) == 1 else FallbackAdapter(adapters)
