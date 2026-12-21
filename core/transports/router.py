"""Channel-neutral inbound event router shared by Slack, Discord, Telegram, and OpenBot."""
from __future__ import annotations

import re
from dataclasses import dataclass

from core import config, engine, onboarding, shield
from core.agent import Agent
from core.memory import Memory
from core.tools.registry import ToolRegistry

from .base import IncomingEvent, TransportAdapter

_BRAKE_CMD_RE = re.compile(r"^(?:approve|confirm)\s+([LC])(\d+)$", re.I)


def _pending_notice(mem: Memory, label: str, platform: str) -> str:
    row = mem.conn.execute("SELECT kind, summary FROM brake_plans WHERE id = ?", (int(label[1:]),)).fetchone()
    if not row:
        return f"{label}: pending approval."
    verb = "approve" if row[0] == "plan" else "confirm"
    return shield.sanitize_output(f"Pending {label} (reply `{verb} {label}` to run it): {row[1]}", platform)


@dataclass
class RouterContext:
    agent: Agent
    cfg: config.AgentConfig
    adapter: engine.ModelAdapter
    transport: TransportAdapter
    registry: ToolRegistry
    mem: Memory
    team_ids: frozenset[str] = frozenset()


def is_authorized_caller(event: IncomingEvent, ctx: RouterContext) -> bool:
    if event.is_dm:
        return True
    if not event.is_mention:
        return False
    scope = ctx.cfg.mention_scope
    if scope == "operator":
        return event.sender_id in ctx.cfg.operator_ids
    if scope == "team":
        return event.sender_id in ctx.cfg.operator_ids or event.sender_id in ctx.team_ids
    return True


def handle_incoming_event(event: IncomingEvent, ctx: RouterContext) -> str | None:
    """Route a single normalized chat event through authorization, budget checks, and the LLM turn loop."""
    if not is_authorized_caller(event, ctx):
        return None

    is_operator = event.sender_id in ctx.cfg.operator_ids
    is_public = event.is_external or (event.sender_id not in ctx.team_ids and not is_operator)

    # Explicit Action Brake approvals (`approve L12` / `confirm C7`) never go through the LLM.
    cmd = _BRAKE_CMD_RE.match((event.text or "").strip())
    if cmd:
        if is_public and not is_operator:
            # A public/external caller would otherwise confirm the draft their own text produced.
            ok, result = False, "drafts requested from public or external callers need an operator."
        else:
            ok, result = engine.apply_pending(
                ctx.mem,
                ctx.registry,
                plan_id=int(cmd.group(2)),
                actor=event.sender_id,
                operators=frozenset(ctx.cfg.operator_ids),
            )
        msg = shield.sanitize_output(
            f"{cmd.group(1).upper()}{cmd.group(2)} {'applied' if ok else 'not applied'}: {result}"[:1500],
            ctx.transport.platform,
        )
        ctx.transport.send_text(event.channel_id, msg, thread_id=event.thread_id)
        return msg

    # Enforce per-day and per-person budget caps (operator exempt from personal cap)
    if ctx.mem.spend_today_usd() >= ctx.cfg.budget.day_usd:
        msg = "Daily budget cap reached. Pausing live responses until reset."
        ctx.transport.send_text(event.channel_id, msg, thread_id=event.thread_id)
        return msg
    if not is_operator and ctx.mem.spend_today_usd(person_id=event.sender_id) >= ctx.cfg.budget.person_day_usd:
        msg = "Your daily usage cap has been reached. Try again tomorrow."
        ctx.transport.send_text(event.channel_id, msg, thread_id=event.thread_id)
        return msg

    turn = engine.TurnState(
        person_id=event.sender_id,
        channel_id=event.channel_id,
        origin="chat",
        is_public_caller=is_public,
        # Text from external/public callers is untrusted from the first token of the turn.
        tainted_external=is_public,
    )
    system_prompt = f"{ctx.agent.persona}\n\n{ctx.agent.contract}"
    # Private communication profile is injected ONLY in that teammate's own DM (never shared channels).
    if event.is_dm:
        profile = onboarding.get_profile(
            ctx.mem.conn,
            person_id=event.sender_id,
            requester_id=event.sender_id,
            is_dm=True,
        )
        if profile is not None:
            system_prompt += "\n\n" + onboarding.format_profile_hint(profile)
    reply = engine.run_turn(
        ctx.adapter,
        system_prompt=system_prompt,
        user_message=shield.mask_pii(event.text),
        turn=turn,
        registry=ctx.registry,
        allowed_tools=ctx.agent.tools,
        policy=ctx.agent.shield,
        mem=ctx.mem,
        max_steps=ctx.cfg.llm.max_tool_steps,
        prefix=ctx.cfg.prefix,
    )
    if turn.pending_labels:
        # Show what is waiting for approval from the store, in code: the model's own description
        # of it may have been written after reading attacker text.
        reply += "\n\n" + "\n".join(_pending_notice(ctx.mem, label, ctx.transport.platform) for label in turn.pending_labels)
    ctx.transport.send_text(event.channel_id, reply, thread_id=event.thread_id)
    ctx.mem.record_interaction(
        channel=event.channel_id,
        person_id=event.sender_id,
        summary=reply[:500],
    )
    return reply
