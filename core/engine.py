"""Provider-agnostic tool-calling loop with native wire formats, Shield gating, and credit tracking."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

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
    "get_pr_reviews",
    "get_issue",
    "list_prs",
    "get_pr_commits",
    "get_checks",
    "get_file",
    "list_dir",
    "search_code",
    "web_fetch",
    "web_search",
})


# Free-text content keys: only a plain string stored directly under one of these keys may be
# shortened in an approval summary. Everything else (repo, number, head, base, commit_id, an inline
# comment's path/line, ...) can decide where an action lands, so it is always shown in full.
FREE_TEXT_FIELDS = frozenset({"body", "description", "message"})
_TOP_TEXT_LIMIT = 300  # chars shown of a top-level free-text value
_NESTED_TEXT_LIMIT = 80  # chars shown of a free-text value inside a list/dict (e.g. inline comment bodies)
_TARGET_FIELD_LIMIT = 500
_MAX_ITEMS = 25  # across all levels
_MAX_DEPTH = 3
_MAX_SUMMARY = 1500  # stays well inside chat platform message limits (Discord: 2000)


class _Budget:
    def __init__(self, tool: str) -> None:
        self.tool = tool
        self.items = 0

    def refuse(self, why: str) -> PermissionError:
        return PermissionError(f"{self.tool}: cannot be shown to an approver in full ({why}); split it up")


def _render_value(value: Any, key: str, *, free_text: bool, depth: int, budget: _Budget) -> str:
    """Render one argument value; recurse into dicts/lists so nested target fields stay visible."""
    if isinstance(value, str):
        shown = json.dumps(value, ensure_ascii=False)
        if free_text:
            limit = _TOP_TEXT_LIMIT if depth == 0 else _NESTED_TEXT_LIMIT
            if len(shown) > limit:
                digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
                shown = f"{shown[:limit]}… [{len(value)} chars, sha256:{digest}]"
            return shown
        if len(shown) > _TARGET_FIELD_LIMIT:
            raise budget.refuse(f"argument {key!r} is {len(shown)} chars")
        return shown
    if isinstance(value, (dict, list, tuple)):
        if depth + 1 > _MAX_DEPTH:
            raise budget.refuse(f"argument {key!r} nests deeper than {_MAX_DEPTH} levels")
        if isinstance(value, dict):
            return "{" + _render_mapping(value, depth=depth + 1, budget=budget) + "}"
        budget.items += len(value)
        if budget.items > _MAX_ITEMS:
            raise budget.refuse(f"more than {_MAX_ITEMS} list items")
        return "[" + ", ".join(
            _render_value(item, key, free_text=False, depth=depth + 1, budget=budget) for item in value
        ) + "]"
    shown = json.dumps(value, ensure_ascii=False, default=str)
    if len(shown) > _TARGET_FIELD_LIMIT:
        raise budget.refuse(f"argument {key!r} is {len(shown)} chars")
    return shown


def _render_mapping(mapping: dict[str, Any], *, depth: int, budget: _Budget) -> str:
    # Order at every level: scalar target fields, then nested structures, then shortenable free text.
    # A padded text or a large structure can therefore never push a scalar target out of view.
    def rank(k: Any) -> tuple[int, str]:
        v = mapping[k]
        if k in FREE_TEXT_FIELDS and isinstance(v, str):
            return 2, str(k)
        return (1 if isinstance(v, (dict, list, tuple)) else 0), str(k)

    ordered = sorted(mapping, key=rank)
    return ", ".join(
        f"{json.dumps(str(k), ensure_ascii=False)}: "
        f"{_render_value(mapping[k], str(k), free_text=rank(k)[0] == 2, depth=depth, budget=budget)}"
        for k in ordered
    )


def describe_action(tool: str, arguments: dict[str, Any]) -> str:
    """Render a queued tool call for the approver without hiding anything that changes its target.

    - Only a plain string directly under a FREE_TEXT_FIELDS key (e.g. a comment body) may be shortened,
      with its full length and SHA-256.
    - Everything else, including nested dicts and lists (e.g. inline comments' path/line), is shown in
      full. Scalar target fields (repo, number, head, base, ...) come first at every level.
    - A call that cannot be shown in full is refused instead of being queued: a target value over
      500 chars, more than 25 list items in total, nesting deeper than 3, or a summary over 1500 chars.
    """
    budget = _Budget(tool)
    summary = f"{tool}(" + _render_mapping(arguments, depth=0, budget=budget) + ")"
    if len(summary) > _MAX_SUMMARY:
        raise budget.refuse(f"summary is {len(summary)} chars, max {_MAX_SUMMARY}")
    return summary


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
    expected_kind: str,
    actor: str,
    operators: frozenset[str],
    allowed_tools: frozenset[str],
    caps: brake.BrakeCaps = brake.BrakeCaps(),
) -> tuple[bool, str]:
    """Execute an approved L<n> (expected_kind='plan') or C<n> ('draft'), each queued call exactly once.

    Every queued tool must still be in this agent's allowlist: a plan queued by another agent sharing
    the store, or a tool removed from the allowlist since, is refused.
    """
    row = mem.conn.execute("SELECT actions_json FROM brake_plans WHERE id = ?", (plan_id,)).fetchone()
    if row:
        tools = {str(a.get("tool")) for a in json.loads(row[0] or "[]")}
        outside = sorted(tools - allowed_tools)
        if outside:
            return False, f"Refused: {', '.join(outside)} not in this agent's tool allowlist."

    def executor(action: dict[str, Any], _meta: dict[str, Any]) -> str:
        out = registry.get(str(action["tool"])).fn(**(action.get("arguments") or {}))
        return json.dumps(out, ensure_ascii=False, default=str)[:500]

    return brake.approve_and_apply(
        mem.conn,
        plan_id=plan_id,
        expected_kind=expected_kind,
        actor=actor,
        operators=operators,
        executor=executor,
        caps=caps,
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
    final_instruction: str = "",
    brake_caps: brake.BrakeCaps = brake.BrakeCaps(),
    history: Sequence[dict[str, Any]] = (),
) -> str:
    """Execute a bounded tool-calling turn with native wire formats, Shield gating, and spend accounting.

    With `final_instruction`, the last step sends that text and forbids tool calls, so the turn ends with an answer.
    """
    full_system = f"{system_prompt}\n\n{shield.fence_rule(turn.nonce)}"
    messages: list[dict[str, Any]] = [*history, {"role": "user", "content": user_message}]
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
    for step in range(max_steps):
        if turn.input_tokens + turn.output_tokens >= turn_token_cap:
            final_text = "Turn token cap reached before completing the request."
            break
        last_step = bool(final_instruction) and step == max_steps - 1
        if last_step:
            messages.append({"role": "user", "content": final_instruction})
        options = {"allow_tools": False} if last_step else {}
        resp = adapter.call(full_system, messages, tool_defs, max_tokens=max_tokens, **options)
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

        if last_step or not resp.tool_calls:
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
