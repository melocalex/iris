"""Shared LLM types: response container, adapter protocol, and provider error classes."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class CreditExhaustedError(RuntimeError):
    """Raised when the LLM provider rejects requests due to depleted credits or spend limits."""


class ProviderUnavailableError(RuntimeError):
    """Raised for transient or account-level provider failures (auth, rate limit, 5xx, network).

    The fallback chain moves to the next provider on this error and on `CreditExhaustedError`;
    any other error (e.g. a malformed request) is raised immediately.
    """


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
        allow_tools: bool = True,
    ) -> ModelResponse:
        """With `allow_tools=False` the model must answer in text. `tools` still lists what earlier steps used."""
        ...

