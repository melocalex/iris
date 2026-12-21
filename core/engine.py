"""Provider-agnostic tool-calling loop with native wire formats, Shield gating, and credit tracking."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from . import brake, config, secrets, shield
from .llm_adapters import (
    AnthropicAdapter,
    CreditExhaustedError,
    FakeAdapter,
    ModelAdapter,
    ModelResponse,
    OpenRouterAdapter,
    build_adapter,
    format_assistant_tool_message,
    format_tool_result_messages,
)
from .memory import Memory
from .tools.registry import ToolRegistry

__all__ = [
    "AnthropicAdapter",
    "CreditExhaustedError",
    "FakeAdapter",
    "ModelAdapter",
    "ModelResponse",
    "OpenRouterAdapter",
    "DEFAULT_EXTERNAL_TOOLS",
    "TurnState",
    "apply_pending",
    "build_adapter",
    "format_assistant_tool_message",
    "format_tool_result_messages",
    "run_turn",
]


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
    writes_this_turn: int = 0
    tools_called: list[str] = field(default_factory=list)
    pending_labels: list[str] = field(default_factory=list)


# Tools whose output is attacker-controllable text (PR bodies, titles, commit messages, CI output, web pages).
DEFAULT_EXTERNAL_TOOLS = frozenset({
    "get_pr_diff",
    "get_pr",
    "get_issue",
    "list_prs",
    "get_pr_commits",
    "get_checks",
    "web_fetch",
    "web_search",
})


# Free-text content keys: only a plain string stored directly under one of these keys may be
# shortened in an approval summary. Everything else (repo, number, head, base, commit_id, an inline
# comment's path/line, ...) can decide where an action lands, so it is always shown in full.
FREE_TEXT_FIELDS = frozenset({"body", "description", "message"})
_DISPLAY_TEXT_LIMIT = 300
_TARGET_FIELD_LIMIT = 500
_MAX_ITEMS = 50


def _render_value(tool: str, key: str, value: Any, *, free_text: bool) -> str:
    """Render one argument value; recurse into dicts/lists so nested target fields stay visible."""
    if isinstance(value, str):
        shown = json.dumps(value, ensure_ascii=False)
        if free_text:
            if len(shown) > _DISPLAY_TEXT_LIMIT:
                digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
                shown = f"{shown[:_DISPLAY_TEXT_LIMIT]}… [{len(value)} chars, sha256:{digest}]"
            return shown
        if len(shown) > _TARGET_FIELD_LIMIT:
            raise PermissionError(
                f"{tool}: argument {key!r} is too long to show an approver in full ({len(shown)} chars)"
            )
        return shown
    if isinstance(value, dict):
        return "{" + _render_mapping(tool, value) + "}"
    if isinstance(value, (list, tuple)):
        if len(value) > _MAX_ITEMS:
            raise PermissionError(f"{tool}: argument {key!r} has {len(value)} items (max {_MAX_ITEMS})")
        return "[" + ", ".join(_render_value(tool, key, item, free_text=False) for item in value) + "]"
    shown = json.dumps(value, ensure_ascii=False, default=str)
    if len(shown) > _TARGET_FIELD_LIMIT:
        raise PermissionError(f"{tool}: argument {key!r} is too long to show an approver in full")
    return shown


def _render_mapping(tool: str, mapping: dict[str, Any]) -> str:
    # Target fields first, shortenable free text last, so a padded text can never push a target out of view.
    def is_text(k: Any) -> bool:
        return k in FREE_TEXT_FIELDS and isinstance(mapping[k], str)

    ordered = sorted(mapping, key=lambda k: (is_text(k), str(k)))
    return ", ".join(
        f"{json.dumps(str(k), ensure_ascii=False)}: {_render_value(tool, str(k), mapping[k], free_text=is_text(k))}"
        for k in ordered
    )


def describe_action(tool: str, arguments: dict[str, Any]) -> str:
    """Render a queued tool call for the approver without hiding anything that changes its target.

    - Only a plain string directly under a FREE_TEXT_FIELDS key (e.g. a comment body) may be shortened,
      with its full length and SHA-256; it is placed after the target fields at its level.
    - Every other value, including nested dicts and lists (e.g. inline comments' path/line), is shown
      in full. A call that cannot be shown in full (a target over 500 chars, a list over 50 items)
      is refused instead of being queued.
    """
    return f"{tool}(" + _render_mapping(tool, arguments) + ")"


def _brake_tool_call(
    spec: Any,
    arguments: dict[str, Any],
    *,
    turn: TurnState,
    mem: Memory | None,
    caps: brake.BrakeCaps,
) -> Any:
    """Route write/destructive tools through the Action Brake before anything touches the outside world.

    - destructive: never runs inline; becomes a plan L<n> that only an operator can approve.
    - write after reading untrusted external text: becomes a draft C<n> the requester or an operator confirms.
    - other writes: run inline, bounded by per-turn and per-hour caps, and logged.
    """
    if mem is None:
        raise PermissionError(f"{spec.name!r} needs the Action Brake (no memory store attached to this turn)")
    action = {"tool": spec.name, "arguments": arguments}
    if spec.risk == "destructive" or (spec.risk == "write" and turn.tainted_external):
        kind = "plan" if spec.risk == "destructive" else "draft"
        label, _ = brake.create_pending(
            mem.conn,
            requester=turn.person_id,
            channel=turn.channel_id,
            kind=kind,
            actions=[action],
            summary=f"{describe_action(spec.name, arguments)} requested by {turn.person_id}",
            caps=caps,
        )
        turn.pending_labels.append(label)
        who = "an operator" if kind == "plan" else "the requester or an operator"
        return {"status": "pending_approval", "label": label, "note": f"Not executed. {who} must approve {label}."}

    if turn.writes_this_turn >= caps.writes_per_turn:
        raise PermissionError(f"Write cap reached ({caps.writes_per_turn} per turn)")
    if brake.recent_count(mem.conn) >= caps.writes_per_hour:
        raise PermissionError(f"Write cap reached ({caps.writes_per_hour} per hour)")
    turn.writes_this_turn += 1
    try:
        out = spec.fn(**arguments)
    except Exception as exc:
        brake.log_action(mem.conn, actor=turn.person_id, action=spec.name, ok=False, detail=str(exc))
        raise
    brake.log_action(mem.conn, actor=turn.person_id, action=spec.name, ok=True)
    return out


def apply_pending(
    mem: Memory,
    registry: ToolRegistry,
    *,
    plan_id: int,
    actor: str,
    operators: frozenset[str],
    caps: brake.BrakeCaps = brake.BrakeCaps(),
) -> tuple[bool, str]:
    """Execute an approved L<n>/C<n> by running each queued tool call exactly once."""

    def executor(action: dict[str, Any], _meta: dict[str, Any]) -> str:
        out = registry.get(str(action["tool"])).fn(**(action.get("arguments") or {}))
        return json.dumps(out, ensure_ascii=False, default=str)[:500]

    return brake.approve_and_apply(
        mem.conn, plan_id=plan_id, actor=actor, operators=operators, executor=executor, caps=caps
    )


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
    external_tools: frozenset[str] = DEFAULT_EXTERNAL_TOOLS,
    on_step_limit: Callable[[TurnState], str] | None = None,
    brake_caps: brake.BrakeCaps = brake.BrakeCaps(),
) -> str:
    """Execute a bounded tool-calling turn with native wire formats, Shield gating, and spend accounting."""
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
            is_err = False
            try:
                spec = registry.authorize(
                    name,
                    allowed_tools=allowed_tools,
                    policy=policy,
                    tainted_external=turn.tainted_external,
                    read_production=turn.read_production,
                    is_public_caller=turn.is_public_caller,
                    is_background_turn=(turn.origin == "watch"),
                )
                arguments = dict(tc.get("arguments") or {})
                if spec.risk in ("write", "destructive"):
                    raw_out = _brake_tool_call(spec, arguments, turn=turn, mem=mem, caps=brake_caps)
                else:
                    raw_out = spec.fn(**arguments)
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
                is_err = True
                content = f"ERROR: {secrets.redact(str(exc))[:300]}"
            tool_results.append({"id": tc.get("id", ""), "content": content, "is_error": is_err})

        messages.append(format_assistant_tool_message(adapter.provider, resp))
        messages.extend(format_tool_result_messages(adapter.provider, tool_results))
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
