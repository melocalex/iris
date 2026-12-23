"""Channel-neutral inbound event router shared by Slack, Discord, Telegram, and OpenBot."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from core import config, engine, onboarding, shield
from core.agent import Agent
from core.memory import Memory
from core.tools.registry import ToolRegistry

from .base import IncomingEvent, TransportAdapter

_BRAKE_CMD_RE = re.compile(r"^(approve|confirm)\s+([LC])(\d+)$", re.I)
# `approve` only applies plans (L<n>) and `confirm` only applies drafts (C<n>): ids share one sequence,
# so the label letter must be checked against the stored kind, never dropped.
_CMD_KIND = {("approve", "L"): "plan", ("confirm", "C"): "draft"}
MAX_HISTORY = 12  # messages of a conversation that the next turn reads
MAX_HISTORY_CHARS = 2_000  # of one message


def _pending_notice(mem: Memory, label: str, platform: str) -> str:
    row = mem.conn.execute("SELECT kind, summary FROM brake_plans WHERE id = ?", (int(label[1:]),)).fetchone()
    if not row:
        return f"{label}: pending approval."
    verb = "approve" if row[0] == "plan" else "confirm"
    return shield.sanitize_output(f"Pending {label} (reply `{verb} {label}` to run it): {row[1]}", platform)


@dataclass
class Conversation:
    """The last messages of one chat. It stays tainted, because an answer can repeat the text of another person."""

    messages: list[dict[str, str]] = field(default_factory=list)
    tainted: bool = False

    def add(self, question: str, answer: str, *, tainted: bool) -> None:
        new = [
            {"role": "user", "content": question[:MAX_HISTORY_CHARS]},
            {"role": "assistant", "content": answer[:MAX_HISTORY_CHARS]},
        ]
        self.messages = [*self.messages, *new][-MAX_HISTORY:]
        self.tainted = self.tainted or tainted


@dataclass
class RouterContext:
    agent: Agent
    cfg: config.AgentConfig
    adapter: engine.ModelAdapter
    transport: TransportAdapter
    registry: ToolRegistry
    mem: Memory
    team_ids: frozenset[str] = frozenset()
    conversation: Conversation | None = None  # without it, a turn reads only the current message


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
        verb, letter, number = cmd.group(1).lower(), cmd.group(2).upper(), cmd.group(3)
        expected_kind = _CMD_KIND.get((verb, letter))
        if expected_kind is None:
            ok, result = False, "use `approve L<n>` for plans and `confirm C<n>` for drafts."
        elif is_public and not is_operator:
            # A public/external caller would otherwise confirm the draft their own text produced.
            ok, result = False, "drafts requested from public or external callers need an operator."
        else:
            ok, result = engine.apply_pending(
                ctx.mem,
                ctx.registry,
                plan_id=int(number),
                expected_kind=expected_kind,
                actor=event.sender_id,
                operators=frozenset(ctx.cfg.operator_ids),
                allowed_tools=ctx.agent.tools,
            )
        msg = shield.sanitize_output(
            f"{letter}{number} {'applied' if ok else 'not applied'}: {result}"[:1500],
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

    talk = ctx.conversation or Conversation()
    question = shield.mask_pii(event.text)
    turn = engine.TurnState(
        person_id=event.sender_id,
        channel_id=event.channel_id,
        origin="chat",
        is_public_caller=is_public,
        # Text from external/public callers is untrusted from the first token of the turn.
        tainted_external=is_public or talk.tainted,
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
        user_message=question,
        turn=turn,
        registry=ctx.registry,
        allowed_tools=ctx.agent.tools,
        policy=ctx.agent.shield,
        mem=ctx.mem,
        max_steps=ctx.cfg.llm.max_tool_steps,
        prefix=ctx.cfg.prefix,
        history=talk.messages,
    )
    ctx.transport.send_text(event.channel_id, reply, thread_id=event.thread_id)
    talk.add(question, reply, tainted=turn.tainted_external)
    # Show what is waiting for approval from the store, in code: the model's own description of it may
    # have been written after reading attacker text. Each notice is its own message, so a long model
    # reply cannot push it past the transport's length cut (Discord ~2000 chars, Telegram ~4000).
    for label in turn.pending_labels:
        notice = _pending_notice(ctx.mem, label, ctx.transport.platform)
        ctx.transport.send_text(event.channel_id, notice, thread_id=event.thread_id)
        reply += "\n\n" + notice
    ctx.mem.record_interaction(
        channel=event.channel_id,
        person_id=event.sender_id,
        summary=reply[:500],
    )
    return reply
