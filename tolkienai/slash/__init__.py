"""Slash commands (Hermes-parity Phase 3): one set of commands, every door.

A command is a name, its aliases, its usage line and a function. It never talks
to a screen or a socket: it gets a SlashContext (the agent, the crew, the
plugins, which conversation, which door) and returns a Reply — words to show,
plus effects a door carries out if it can:

  session_id    switch to this conversation (/new, /clear, /rewind fork, /branch --here)
  send          send this text as the next message (/retry, /queue when idle)
  prefill       put this text in the input box for editing (/undo, /rewind)
  clear_screen  /clear          redraw   /redraw
  file          (name, bytes, content type) to save or download (/save)
  data          structured results for API clients

The terminal (`tolkienai test-chat`) carries out every effect. The API returns
them (POST /api/v1/slash) for the apps to carry out. Telegram and Discord carry
out the ones they can (the session commands). A command whose `capability` is
"approvals" (it changes the owner's things) needs that capability on a device;
the terminal on the service machine is the owner.

Commands come from this package (the core groups) and from switched-on plugins.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from typing import Any, Callable


GROUPS = ("session", "ui", "prompt", "checkpoints", "builder", "background", "handoff", "context", "learning")


class SlashError(Exception):
    """A plain-words refusal from a command."""


@dataclass
class Reply:
    text: str = ""
    session_id: str | None = None
    send: str | None = None
    prefill: str | None = None
    clear_screen: bool = False
    redraw: bool = False
    file: tuple[str, bytes, str] | None = None
    data: dict = field(default_factory=dict)

    def view(self) -> dict:
        out: dict[str, Any] = {"text": self.text}
        for key in ("session_id", "send", "prefill"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        if self.clear_screen:
            out["clear_screen"] = True
        if self.redraw:
            out["redraw"] = True
        if self.file is not None:
            import base64
            out["file"] = {"name": self.file[0], "content_type": self.file[2], "bytes": len(self.file[1]),
                           "content_base64": base64.b64encode(self.file[1]).decode()}
        if self.data:
            out["data"] = self.data
        return out


@dataclass
class SlashContext:
    agent: Any
    session_id: str
    door: str = "cli"                      # cli | web | app | telegram | discord
    crew: Any = None
    plugins: Any = None                    # the plugin registry, if the door has one
    by: str = "owner"                      # who: "owner" (terminal) or "node:<id>"
    capabilities: tuple = ("chat", "approvals", "status")
    brain: str | None = None
    state: dict = field(default_factory=dict)   # the door's own per-conversation state (queues, tabs)

    @property
    def sessions(self):
        return self.agent.sessions

    @property
    def home(self):
        """The owner's data folder (where checkpoints and snapshots live)."""
        if self.crew is not None:
            return self.crew.bots.path.parent
        from .. import paths
        return paths.home_dir()

    @property
    def workspace(self):
        return self.agent.tools.workspace.root


@dataclass
class Command:
    name: str
    usage: str
    summary: str
    run: Callable[[SlashContext, list[str]], Reply]
    aliases: tuple = ()
    group: str = "session"
    capability: str = "chat"
    doors: tuple = ("cli", "web", "app", "telegram", "discord")

    def view(self) -> dict:
        return {"name": f"/{self.name}", "aliases": [f"/{a}" for a in self.aliases], "usage": self.usage,
                "summary": self.summary, "group": self.group, "capability": self.capability,
                "doors": list(self.doors)}


def split_args(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


class Registry:
    def __init__(self, commands: list[Command]):
        self.commands = list(commands)
        self._by_name: dict[str, Command] = {}
        for cmd in self.commands:
            for name in (cmd.name, *cmd.aliases):
                self._by_name.setdefault(name, cmd)

    def find(self, name: str) -> Command | None:
        return self._by_name.get(name.lstrip("/").split("@")[0].lower())

    def palette(self, door: str | None = None) -> list[dict]:
        rows = []
        for cmd in self.commands:
            if door and door not in cmd.doors:
                continue
            rows.append(cmd.view())
        return rows

    def run(self, text: str, ctx: SlashContext) -> Reply | None:
        """None: not a command this registry knows (the door may handle it, or send it as chat)."""
        text = (text or "").strip()
        if not text.startswith("/"):
            return None
        word, _, rest = text.partition(" ")
        cmd = self.find(word)
        if cmd is None:
            return None
        if ctx.door not in cmd.doors:
            return Reply(f"/{cmd.name} is not available here.")
        if cmd.capability not in ctx.capabilities:
            return Reply(f"/{cmd.name} needs a device with the {cmd.capability!r} capability.")
        try:
            return cmd.run(ctx, split_args(rest.strip()))
        except SlashError as exc:
            return Reply(str(exc))


def registry(plugins=None) -> Registry:
    """Every core command group, then what switched-on plugins add."""
    import importlib
    commands: list[Command] = []
    for group in GROUPS:
        try:
            module = importlib.import_module(f"{__name__}.{group}")
        except ModuleNotFoundError as exc:
            if exc.name == f"{__name__}.{group}":
                continue                         # a group not built in this install
            raise
        commands.extend(module.COMMANDS)
    if plugins is not None:
        commands.extend(plugins.commands())
    return Registry(commands)
