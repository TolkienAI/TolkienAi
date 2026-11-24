"""The Brain interface: send a conversation, get a streamed reply plus usage.

A brain is a plug, not a foundation. Doors, sessions, the token counter and
the safety gate never know which brain is behind this interface.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator, Literal


@dataclass
class ToolSpec:
    """A tool the brain may ask for. `parameters` is a small JSON-schema object."""
    name: str
    description: str
    parameters: dict


@dataclass
class ToolCall:
    """The brain asking for a tool. Asking is not doing: the tool gate decides."""
    id: str
    name: str
    args: dict
    provider_id: str | None = None  # the provider's own call id, echoed back if it sent one


@dataclass
class ToolResult:
    """What the tool gate hands back to the brain for one ToolCall."""
    call_id: str
    name: str
    status: str  # ok | refused | denied | expired | error | blocked
    content: dict
    provider_id: str | None = None


@dataclass
class Message:
    """One conversation entry. 'tool' messages carry tool results back to the brain.
    `raw` is the provider's own form of an assistant message, replayed verbatim
    within a turn (Gemini needs its thought signatures returned untouched)."""
    role: Literal["user", "assistant", "tool"]
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    raw: Any = None


@dataclass
class Usage:
    """Token usage as reported by the provider. `known=False` means it did not
    report any — the counter records 'unknown' rather than a made-up number."""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    known: bool = False
    details: dict = field(default_factory=dict)


@dataclass
class Delta:
    """A piece of the reply as it streams."""
    text: str


@dataclass
class Completed:
    """The end of one brain call: final text, usage, and the model that answered.
    If `tool_calls` is not empty the brain is waiting on tools, not finished."""
    text: str
    usage: Usage
    model: str
    status: Literal["complete", "incomplete"] = "complete"
    note: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None


@dataclass
class BrainStatus:
    """Honest readiness, checked without spending tokens.
    ready            — configured and signed in (not proof the next call succeeds)
    sign_in_required — the owner needs to do a one-time sign-in / add a key
    unavailable      — something is missing or broken on this machine
    disabled         — switched off in config
    """
    state: Literal["ready", "sign_in_required", "unavailable", "disabled"]
    detail: str = ""
    owner_action: str = ""


class BrainError(Exception):
    """A brain call failed. `owner_action` says what, if anything, the owner can do.

    `before_output` is the brain's honest report of WHEN it failed: True only if it failed before it
    produced anything (auth error, no credits, not signed in, key missing, could not connect, timed out
    with nothing said). The agent loop retries on the backup brain only then; the default is False, so a
    brain that does not say is never retried (a retry after partial work would waste it and double-spend)."""

    before_output = False

    def __init__(self, message: str, owner_action: str = "", before_output: bool | None = None):
        super().__init__(message)
        self.owner_action = owner_action
        if before_output is not None:
            self.before_output = before_output


class BrainNotReady(BrainError):
    """The brain cannot be used until the owner acts (sign-in, key, install). Always before any output."""

    before_output = True


class Brain:
    name: str = ""
    label: str = ""
    kind: Literal["standard", "abliterated"] = "standard"
    supports_tools: bool = False  # brains that cannot call tools are never offered any

    def __init__(self, name: str, cfg: dict):
        self.name = name
        self.cfg = cfg
        self.label = cfg.get("label", name)
        self.kind = cfg.get("kind", "standard")
        self.pricing = cfg.get("pricing") or {}

    @property
    def model(self) -> str:
        return self.cfg.get("model") or "default"

    def status(self) -> BrainStatus:
        raise NotImplementedError

    def send(self, messages: list[Message], system: str, tools: list["ToolSpec"] | None = None, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        """Yield Delta events as text arrives, then exactly one Completed.
        Brains with `supports_tools` also accept `tools=[ToolSpec, ...]`.
        `reasoning` (item #0): off/low/medium/high/max -- mapped to this brain's own effort/thinking-budget
        parameter where one exists; otherwise ignored here (Agent.turn() still gates the turn centrally).
        `fast` always means "answer quickly", overriding whatever `reasoning` says."""
        raise NotImplementedError
