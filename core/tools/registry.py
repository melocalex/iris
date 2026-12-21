"""Tool registry & execution wrapper guaranteeing every call passes Shield checks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .. import shield


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    tool_class: str  # read | local_effect | message | write | destructive | exfiltration
    fn: Callable[..., Any]
    group: str = "general"
    risk: str = "none"  # none | write | destructive
    parameters: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        shield.validate_tool_class(self.name, self.tool_class, self.risk)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        self._tools[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec:
        if name not in self._tools:
            raise KeyError(f"Tool not registered: {name!r}")
        return self._tools[name]

    def all_names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def execute_guarded(
        self,
        name: str,
        *,
        allowed_tools: frozenset[str],
        policy: shield.ShieldPolicy,
        tainted_external: bool,
        read_production: bool,
        is_public_caller: bool = False,
        is_background_turn: bool = False,
        **kwargs: Any,
    ) -> Any:
        spec = self.authorize(
            name,
            allowed_tools=allowed_tools,
            policy=policy,
            tainted_external=tainted_external,
            read_production=read_production,
            is_public_caller=is_public_caller,
            is_background_turn=is_background_turn,
        )
        return spec.fn(**kwargs)

    def authorize(
        self,
        name: str,
        *,
        allowed_tools: frozenset[str],
        policy: shield.ShieldPolicy,
        tainted_external: bool,
        read_production: bool,
        is_public_caller: bool = False,
        is_background_turn: bool = False,
    ) -> ToolSpec:
        """Run the allowlist and Shield checks without executing; returns the spec or raises PermissionError."""
        if name not in allowed_tools:
            raise PermissionError(f"Tool {name!r} is not in this agent's explicit allowlist")
        spec = self.get(name)
        ok, reason = shield.gate_tool(
            spec.name,
            spec.tool_class,
            policy=policy,
            tainted_external=tainted_external,
            read_production=read_production,
            is_public_caller=is_public_caller,
            is_background_turn=is_background_turn,
        )
        if not ok:
            raise PermissionError(f"Shield blocked {name!r}: {reason}")
        return spec


REGISTRY = ToolRegistry()


def register_tool(
    name: str,
    *,
    description: str,
    tool_class: str,
    group: str = "general",
    risk: str = "none",
    parameters: dict[str, Any] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        REGISTRY.register(
            ToolSpec(
                name=name,
                description=description,
                tool_class=tool_class,
                fn=fn,
                group=group,
                risk=risk,
                parameters=parameters,
            )
        )
        return fn

    return decorator
