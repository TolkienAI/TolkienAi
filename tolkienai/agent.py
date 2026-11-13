"""The agent core.

Every door (test chat, web, app, Telegram; watch later) calls `Agent.turn`.
One path for every turn: safety gate -> brain (-> tool gate -> brain ...) ->
session history -> token counter -> log. Doors and brains are adapters on
either side of it. The brain can only ask for a tool; `ToolGate.execute` is the
single place a tool call is checked, approved, run and audited.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from . import logs
from .brains import Brain, BrainError, Completed, Delta, Message, ToolResult, Usage, build_brains
from .config import load_config
from .prompts import system_prompt
from .safety import AbliteratedGate, BrainBlocked, CommandPolicy, Door
from .secrets import Secrets
from .sessions import SessionStore
from .tools import ToolContext, ToolGate
from .usage import UsageLedger

log = logs.get("agent")


@dataclass
class TurnResult:
    turn_id: str
    brain: str
    model: str
    text: str
    status: str
    note: str
    counter: dict  # the usage view: this turn, session totals, brain since reset
    switched_to: str | None = None
    tools_used: list[dict] = field(default_factory=list)  # what was asked of the tool gate, and how it ended


def _add_usage(total: Usage, calls: int, new: Usage) -> Usage:
    """Sum the usage of several brain calls inside one turn, so the counter sees all of it."""
    details = dict(total.details)
    for key, value in new.details.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            details[key] = details.get(key, 0) + value
    details["brain_calls"] = calls
    if not new.known:
        details["brain_calls_usage_unknown"] = details.get("brain_calls_usage_unknown", 0) + 1
    return Usage(input_tokens=total.input_tokens + (new.input_tokens if new.known else 0),
                 output_tokens=total.output_tokens + (new.output_tokens if new.known else 0),
                 total_tokens=total.total_tokens + (new.total_tokens if new.known else 0),
                 known=total.known or new.known, details=details)


class Agent:
    def __init__(self, cfg: dict | None = None, secrets: Secrets | None = None,
                 ledger: UsageLedger | None = None, sessions: SessionStore | None = None,
                 brains: dict[str, Brain] | None = None, tools: ToolGate | None = None):
        self.cfg = cfg or load_config()
        self.secrets = secrets or Secrets()
        self.brains = brains if brains is not None else build_brains(self.cfg, self.secrets)
        self.ledger = ledger or UsageLedger()
        self.sessions = sessions or SessionStore()
        self.gate = AbliteratedGate(self.cfg["abliterated_warning"])
        self.tools = tools if tools is not None else ToolGate(self.cfg, redact=self.secrets.redact)
        self.policy = CommandPolicy(self.cfg["policy"], self.tools.allowlist)
        self.system = system_prompt(self.cfg["owner"]["name"])
        self.system_with_tools = system_prompt(self.cfg["owner"]["name"], tools=True)

    @property
    def default_brain(self) -> str:
        return self.cfg["agent"]["default_brain"]

    def brain(self, name: str) -> Brain:
        if name not in self.brains:
            raise BrainError(f"Unknown or disabled brain {name!r}. Available: {', '.join(self.brains) or 'none'}")
        return self.brains[name]

    def turn(self, *, session_id: str, text: str, brain: str | None = None, door: Door | None = None,
             door_name: str = "test_chat", on_delta: Callable[[str], None] | None = None,
             turn_id: str | None = None, approval_timeout_s: float | None = None) -> TurnResult:
        door_cfg = (self.cfg.get("doors") or {}).get(door_name) or {}
        if not door_cfg.get("enabled"):
            raise BrainBlocked(f"The {door_name!r} door is not enabled.")
        chosen = self.brain(brain or self.default_brain)

        switched_to = None
        switch = self.gate.before_turn(session_id=session_id, brain=chosen.name, kind=chosen.kind, door=door)
        if switch:
            chosen = self.brain(switch)
            switched_to = chosen.name
            self.gate.before_turn(session_id=session_id, brain=chosen.name, kind=chosen.kind, door=door)

        session = self.sessions.load(session_id, door=door_name, domain=door_cfg.get("domain", "private"))
        turn_id = turn_id or uuid.uuid4().hex
        limit = int(self.cfg["agent"].get("max_history_messages", 40))
        history = [Message(m["role"], m["text"]) for m in session["messages"][-limit:] if m.get("text")]
        history.append(Message("user", text))

        # Tools are offered only on a private door that allows them, to a brain that can call them.
        specs = self.tools.specs() if (door_cfg.get("tools") and door_cfg.get("domain") == "private"
                                       and chosen.supports_tools) else []
        system = self.system_with_tools if specs else self.system
        owner_texts = [m["text"] for m in session["messages"] if m.get("role") == "user" and m.get("text")]
        owner_texts.append(text)
        max_rounds = int((self.cfg.get("tools") or {}).get("max_rounds_per_turn", 6))

        started = time.monotonic()
        usage, calls, model = Usage(), 0, chosen.model
        said: list[str] = []
        notes: list[str] = []
        tools_used: list[dict] = []
        status = "complete"
        rounds = 0
        try:
            while True:
                final: Completed | None = None
                stream = chosen.send(history, system, tools=specs) if specs else chosen.send(history, system)
                for event in stream:
                    if isinstance(event, Delta):
                        if on_delta:
                            on_delta(event.text)
                    elif isinstance(event, Completed):
                        final = event
                if final is None:
                    raise BrainError("The brain ended the turn without a final answer.")
                calls += 1
                usage = _add_usage(usage, calls, final.usage)
                model = final.model or model
                if final.text:
                    said.append(final.text)
                if final.note and final.note not in notes:
                    notes.append(final.note)
                if final.status != "complete":
                    status = final.status
                if not final.tool_calls or not specs:
                    break
                if rounds > max_rounds:  # it was told the budget was spent and asked again anyway
                    status = "incomplete"
                    notes.append(f"stopped: the tool budget for one turn ({max_rounds} rounds) was used up")
                    break
                rounds += 1
                ctx = ToolContext(session_id=session_id, turn_id=turn_id, door_name=door_name, brain=chosen.name,
                                  door=door, owner_texts=owner_texts, approval_timeout_s=approval_timeout_s,
                                  budget_left=rounds <= max_rounds)
                results: list[ToolResult] = []
                for call in final.tool_calls:
                    result = self.tools.execute(call, ctx)  # the only path to a tool
                    results.append(result)
                    tools_used.append({"tool": call.name, "status": result.status,
                                       "action": self.tools.action_text(call.name, call.args)[:300]})
                if on_delta and final.text:
                    on_delta("\n")
                history.append(Message("assistant", final.text, tool_calls=final.tool_calls, raw=final.raw))
                history.append(Message("tool", tool_results=results))
        except BaseException as exc:
            if calls:  # tokens already spent in this turn are counted even though it failed
                self.ledger.record(session_id=session_id, turn_id=turn_id, brain=chosen.name, model=model,
                                   usage=usage, pricing=chosen.pricing)
            log.warning("turn_failed", extra={"session": session_id, "turn_id": turn_id, "brain": chosen.name,
                                              "door": door_name, "error": str(exc)[:300] or exc.__class__.__name__,
                                              "brain_calls": calls, "tool_calls": len(tools_used),
                                              "seconds": round(time.monotonic() - started, 2)})
            raise

        reply = "\n".join(said)
        if not reply:
            reply = "(The brain gave no answer text.)"
            status = "incomplete"
        final = Completed(text=reply, usage=usage, model=model, status=status, note="; ".join(notes))

        self.sessions.append_turn(session, turn_id=turn_id, brain=chosen.name, user_text=text,
                                  reply_text=final.text, status=final.status, tools=tools_used)
        counter = self.ledger.record(session_id=session_id, turn_id=turn_id, brain=chosen.name,
                                     model=final.model, usage=final.usage, pricing=chosen.pricing)
        self.gate.after_turn(session_id=session_id, total_tokens=counter["turn"]["total_tokens"])
        log.info("turn_complete", extra={
            "session": session_id, "turn_id": turn_id, "brain": chosen.name, "model": final.model,
            "door": door_name, "status": final.status, "note": final.note,
            "usage_known": counter["turn"]["usage_known"],
            "input_tokens": counter["turn"]["input_tokens"], "output_tokens": counter["turn"]["output_tokens"],
            "total_tokens": counter["turn"]["total_tokens"], "est_cost_usd": counter["turn"]["est_cost_usd"],
            "session_total_tokens": counter["session"]["total_tokens"],
            "brain_calls": calls, "tool_calls": len(tools_used),
            "seconds": round(time.monotonic() - started, 2)})
        return TurnResult(turn_id=turn_id, brain=chosen.name, model=final.model, text=final.text,
                          status=final.status, note=final.note, counter=counter, switched_to=switched_to,
                          tools_used=tools_used)

    def status(self) -> dict:
        """Readiness of each brain, checked without spending tokens."""
        out = {}
        for name, b in self.brains.items():
            st = b.status()
            out[name] = {"label": b.label, "kind": b.kind, "model": b.model, "state": st.state,
                         "detail": st.detail, "owner_action": st.owner_action}
        return out
