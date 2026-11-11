"""Safety rails that sit on the path of every turn.

1. The abliterated-brain warning gate. No abliterated brain ships in this
   slice, but the gate is already in the turn path, so one can never be added
   without it:
     * every time an abliterated brain is selected, the full warning is shown
       and a confirming tap is required before it answers anything;
     * while active, a short reminder fires every 15 minutes, every 10 turns
       or every 100k tokens — whichever comes first — with a one-tap offer to
       switch back;
     * if the warning cannot be shown, the brain cannot be used.
   Confirmations live in memory only: a restart means confirming again.

2. The command policy. STRICT is the only policy: a command either matches
   an approved exact form, or it needs the owner's approval. There is no third
   answer, and "off" (the owner's switch) blocks everything.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Protocol


class Door(Protocol):
    """What the gate needs from whichever door the owner is using."""

    name: str

    def confirm(self, text: str) -> bool: ...
    def remind(self, text: str, switch_options: list[str]) -> str | None: ...
    # Optional (Slice 2): show an approval request / its outcome. The approval
    # queue is the record; a door that cannot show a card changes nothing.
    #   def approval_needed(self, request: dict) -> None
    #   def approval_closed(self, request: dict) -> None


class BrainBlocked(Exception):
    """The turn did not run, and why."""


@dataclass
class _Active:
    brain: str
    last_warning_at: float
    turns: int = 0
    tokens: int = 0


class AbliteratedGate:
    def __init__(self, warning_cfg: dict, clock: Callable[[], float] = time.monotonic):
        self.cfg = warning_cfg
        self._clock = clock
        self._active: dict[str, _Active] = {}  # session id -> confirmed abliterated selection

    def before_turn(self, *, session_id: str, brain: str, kind: str, door: Door | None) -> str | None:
        """Call before every turn. Returns a brain name if the owner tapped 'switch back'."""
        if kind != "abliterated":
            # Leaving an abliterated brain ends its confirmation: selecting it again warns again.
            self._active.pop(session_id, None)
            return None
        if door is None or not callable(getattr(door, "confirm", None)) or not callable(getattr(door, "remind", None)):
            raise BrainBlocked("Abliterated brain refused: this door cannot show the required warning.")
        state = self._active.get(session_id)
        if state is None or state.brain != brain:
            self._active.pop(session_id, None)
            if not door.confirm(self.cfg["full_text"]):
                raise BrainBlocked("Abliterated brain not confirmed — nothing was sent.")
            self._active[session_id] = _Active(brain=brain, last_warning_at=self._clock())
            return None
        elapsed = self._clock() - state.last_warning_at
        if (elapsed >= self.cfg["remind_after_minutes"] * 60
                or state.turns >= self.cfg["remind_after_turns"]
                or state.tokens >= self.cfg["remind_after_tokens"]):
            state.last_warning_at, state.turns, state.tokens = self._clock(), 0, 0
            choice = door.remind(self.cfg["short_text"], list(self.cfg.get("switch_back_options", [])))
            if choice:
                self._active.pop(session_id, None)
                return choice
        return None

    def after_turn(self, *, session_id: str, total_tokens: int) -> None:
        state = self._active.get(session_id)
        if state is not None:
            state.turns += 1
            state.tokens += max(0, int(total_tokens))


class CommandPolicy:
    """STRICT. Decides; never runs. The tool gate asks this before any command."""

    def __init__(self, policy_cfg: dict, allowlist=None):
        self.cfg = policy_cfg
        self.name = policy_cfg["command_policy"]
        self.enabled = bool(policy_cfg.get("command_execution_enabled", False))
        self.allowlist = allowlist

    def decide(self, command) -> tuple[str, str]:
        """-> ('allowlisted', form id) | ('approval_required', why) | ('blocked', why)"""
        if isinstance(command, (list, tuple)):
            command = " ".join(str(part) for part in command)
        if not self.enabled:
            return ("blocked", "Command execution is switched off in the settings.")
        form = self.allowlist.match(command) if self.allowlist is not None else None
        if form is not None:
            return ("allowlisted", form.id)
        return ("approval_required", "Not one of the approved exact command forms (STRICT).")
