"""The owner's custom /commands (bot-settings slice).

A command is a short name for something the owner asks often: a name, one line
on what it does, and the prompt it stands for. Typing `/name some words` in an
app's composer sends the prompt with `{input}` replaced by `some words`. The
apps do the expanding; the service only keeps the list, in
~/.tolkienai/commands.json (mode 600): owner data, never in the repo.

A command is only words. It cannot run anything a typed message could not:
whatever it expands to goes through the same turn, the same tools gate and the
same approvals as any other message.
"""

from __future__ import annotations

import re
import time
import unicodedata
from pathlib import Path

from . import paths
from .storage import locked, read_json, write_json

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_COMMANDS = 100
DESCRIPTION_MAX = 120
PROMPT_MAX = 8_000
# Words the doors already use (Telegram's commands, the chief's /task) — a custom command cannot shadow them.
RESERVED = {"brain", "usage", "help", "start", "stop", "pair", "unpair", "task", "assign", "delegate", "new",
            "settings", "status", "approve", "deny", "cancel"}


class CommandError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def clean_name(raw: object) -> str:
    name = str(raw or "").strip().lstrip("/").strip().lower()
    if not NAME.match(name):
        raise CommandError("A command's name is one word: lower-case letters, digits, dash or underscore, "
                           "at most 32 (it is typed as /name).")
    if name in RESERVED:
        raise CommandError(f"/{name} is already used by TolkienAI itself. Pick another name.")
    return name


def expand(prompt: str, typed: str) -> str:
    """What `/name typed words` sends: the prompt with {input} replaced (or the words added after it)."""
    typed = typed.strip()
    if "{input}" in prompt:
        return prompt.replace("{input}", typed)
    return prompt + ("\n\n" + typed if typed else "")


class CustomCommands:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.commands_file()

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if not isinstance(data, dict) or not isinstance(data.get("commands"), list):
            data = {"version": 1, "note": "TolkienAI custom /commands. Type /name in a chat to use one.",
                    "commands": []}
        return data

    def list(self) -> list[dict]:
        with locked(self.path):
            data = self._load()
        return sorted((dict(c) for c in data["commands"] if NAME.match(str(c.get("name", "")))),
                      key=lambda c: c["name"])

    def save(self, name: object, description: object, prompt: object) -> tuple[dict, bool]:
        """Create a command, or replace the one with that name. Returns (the command, whether it is new)."""
        name = clean_name(name)
        if not isinstance(description, (str, type(None))) or not isinstance(prompt, (str, type(None))):
            raise CommandError("`description` and `prompt` must be text.")
        line = " ".join(str(description or "").split())
        line = "".join(ch for ch in line if unicodedata.category(ch)[0] != "C")
        if len(line) > DESCRIPTION_MAX:
            raise CommandError(f"The description is one line, at most {DESCRIPTION_MAX} characters.")
        body = str(prompt or "").replace("\r\n", "\n").strip()
        body = "".join(ch for ch in body if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
        if not body:
            raise CommandError("A command needs a prompt: what the bot should do. Use {input} for the words "
                               "typed after the name.")
        if len(body) > PROMPT_MAX:
            raise CommandError(f"The prompt is too long ({len(body):,} characters; at most {PROMPT_MAX:,}).")
        with locked(self.path):
            data = self._load()
            existing = next((c for c in data["commands"] if c.get("name") == name), None)
            if existing is None and len(data["commands"]) >= MAX_COMMANDS:
                raise CommandError(f"There are already {MAX_COMMANDS} commands. Delete one first.", "conflict")
            now = _now()
            command = {"name": name, "description": line, "prompt": body,
                       "created_at": existing.get("created_at", now) if existing else now, "updated_at": now}
            data["commands"] = [c for c in data["commands"] if c.get("name") != name] + [command]
            paths.ensure_private_dir(self.path.parent)
            write_json(self.path, data)
        return command, existing is None

    def delete(self, name: object) -> dict:
        name = str(name or "").strip().lstrip("/").lower()
        with locked(self.path):
            data = self._load()
            found = next((c for c in data["commands"] if c.get("name") == name), None)
            if found is None:
                raise CommandError(f"There is no command /{name}.", "not_found")
            data["commands"] = [c for c in data["commands"] if c.get("name") != name]
            write_json(self.path, data)
        return found
