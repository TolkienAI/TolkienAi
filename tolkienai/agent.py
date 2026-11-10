"""The agent core.

Every door (test chat now; Telegram, web, watch later) calls `Agent.turn`.
One path for every turn: safety gate -> brain -> session history -> token
counter -> log. Doors and brains are adapters on either side of it.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Callable

from . import logs
from .brains import Brain, BrainError, Completed, Delta, Message, Usage, build_brains
from .config import load_config
from .prompts import system_prompt
from .safety import AbliteratedGate, BrainBlocked, CommandPolicy, Door
from .secrets import Secrets
from .sessions import SessionStore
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


class Agent:
    def __init__(self, cfg: dict | None = None, secrets: Secrets | None = None,
                 ledger: UsageLedger | None = None, sessions: SessionStore | None = None,
                 brains: dict[str, Brain] | None = None):
        self.cfg = cfg or load_config()
        self.secrets = secrets or Secrets()
        self.brains = brains if brains is not None else build_brains(self.cfg, self.secrets)
        self.ledger = ledger or UsageLedger()
        self.sessions = sessions or SessionStore()
        self.gate = AbliteratedGate(self.cfg["abliterated_warning"])
        self.policy = CommandPolicy(self.cfg["policy"])
        self.system = system_prompt(self.cfg["owner"]["name"])

    @property
    def default_brain(self) -> str:
        return self.cfg["agent"]["default_brain"]

    def brain(self, name: str) -> Brain:
        if name not in self.brains:
            raise BrainError(f"Unknown or disabled brain {name!r}. Available: {', '.join(self.brains) or 'none'}")
        return self.brains[name]

    def turn(self, *, session_id: str, text: str, brain: str | None = None, door: Door | None = None,
             door_name: str = "test_chat", on_delta: Callable[[str], None] | None = None,
             turn_id: str | None = None) -> TurnResult:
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

        started = time.monotonic()
        final: Completed | None = None
        try:
            for event in chosen.send(history, self.system):
                if isinstance(event, Delta):
                    if on_delta:
                        on_delta(event.text)
                elif isinstance(event, Completed):
                    final = event
            if final is None:
                raise BrainError("The brain ended the turn without a final answer.")
        except BrainError as exc:
            log.warning("turn_failed", extra={"session": session_id, "turn_id": turn_id, "brain": chosen.name,
                                              "door": door_name, "error": str(exc)[:300],
                                              "seconds": round(time.monotonic() - started, 2)})
            raise

        self.sessions.append_turn(session, turn_id=turn_id, brain=chosen.name, user_text=text,
                                  reply_text=final.text, status=final.status)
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
            "seconds": round(time.monotonic() - started, 2)})
        return TurnResult(turn_id=turn_id, brain=chosen.name, model=final.model, text=final.text,
                          status=final.status, note=final.note, counter=counter, switched_to=switched_to)

    def status(self) -> dict:
        """Readiness of each brain, checked without spending tokens."""
        out = {}
        for name, b in self.brains.items():
            st = b.status()
            out[name] = {"label": b.label, "kind": b.kind, "model": b.model, "state": st.state,
                         "detail": st.detail, "owner_action": st.owner_action}
        return out
