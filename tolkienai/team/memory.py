"""Team memory: facts the team wants the bots to know, separate from each person's private memory.

* Writes are explicit and only explicit. A fact goes in because a member (or a bot a member is using)
  wrote it as a fact and said `share: true`. Nothing is ever copied in from a chat — a request that points
  at a conversation is refused — so a private chat cannot leak into it.
* Any member can add a fact and see the list. The owner can prune any entry; a member can remove their own.
* Every read, write and prune is the route's to audit (the store never keeps the text in the log, only ids).

Plain JSON in <home>/team/memory.json (mode 600).
"""

from __future__ import annotations

import secrets as _random
import time
import unicodedata
from pathlib import Path

from .. import paths
from ..storage import locked, read_json, write_json

MAX_FACTS = 300
MAX_FACT_CHARS = 500
# Fields that would mean "copy this from a conversation". Team memory has no such door.
CHAT_FIELDS = ("session", "session_id", "from_session", "from_chat", "thread", "history", "messages", "transcript")


class TeamMemoryError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class TeamMemory:
    def __init__(self, home: Path):
        self.dir = Path(home) / "team"
        self.path = self.dir / "memory.json"

    def _load(self) -> dict:
        data = read_json(self.path, None)
        return data if data is not None else {"version": 1, "facts": []}

    def list(self) -> list[dict]:
        with locked(self.path):
            return [dict(f) for f in self._load()["facts"]]

    def add(self, text: object, *, person: dict, bot: str | None = None) -> dict:
        fact = " ".join(str(text or "").split())
        fact = "".join(c for c in fact if unicodedata.category(c)[0] != "C")
        if len(fact) < 3:
            raise TeamMemoryError("Write the fact itself — at least a few words.")
        if len(fact) > MAX_FACT_CHARS:
            raise TeamMemoryError(f"That fact is too long ({len(fact)} characters; at most {MAX_FACT_CHARS}). "
                                  "Team memory holds short facts, not documents.")
        with locked(self.path):
            data = self._load()
            if any(f["text"].casefold() == fact.casefold() for f in data["facts"]):
                raise TeamMemoryError("The team already has that fact.", "conflict")
            if len(data["facts"]) >= MAX_FACTS:
                raise TeamMemoryError(f"Team memory is full ({MAX_FACTS} facts). The owner can prune it.",
                                      "conflict")
            entry = {"id": "tm-" + _random.token_hex(4), "text": fact, "by": person["id"], "by_name": person["name"],
                     "via": f"bot:{bot}" if bot else "member", "created_at": _now()}
            data["facts"].append(entry)
            paths.ensure_private_dir(self.dir)
            write_json(self.path, data)
        return dict(entry)

    def prune(self, fact_id: str, *, person: dict) -> dict:
        """The owner prunes any fact; a member can take back only their own."""
        with locked(self.path):
            data = self._load()
            entry = next((f for f in data["facts"] if f["id"] == fact_id), None)
            if entry is None:
                raise TeamMemoryError(f"There is no team fact {fact_id!r}.", "not_found")
            if person.get("role") != "owner" and entry["by"] != person["id"]:
                raise TeamMemoryError("Only the owner, or whoever added a fact, can remove it.", "forbidden")
            data["facts"].remove(entry)
            write_json(self.path, data)
        return entry

    def prompt_block(self, limit_chars: int = 1500) -> str:
        """The facts as lines a bot reads alongside its own memory — newest last, cut to fit."""
        lines, used = [], 0
        for fact in reversed(self.list()):
            line = f"- {fact['text']}"
            if used + len(line) > limit_chars:
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(reversed(lines))
