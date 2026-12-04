"""Team memory: facts the team wants the bots to know, separate from each person's private memory.

* Writes are explicit and only explicit. A fact goes in because a member (or a bot a member is using)
  wrote it as a fact and said `share: true`. Nothing is ever copied in from a chat — a request that points
  at a conversation is refused — so a private chat cannot leak into it.
* Any member can add a fact and see the list. The owner can prune any entry; a member can remove their own.
* The owner can also forget a fact for good: it is removed and its exact text is blocked from ever being
  added again (by anyone), until the owner allows it back. A plain prune does not block relearning — only
  `forget` does, because it is the stronger, owner-only claim ("never again"), not just "not right now".
* Every read, write, prune, forget and allow is the route's to audit (the store never keeps the text in the log,
  only ids, and for forget/allow only a character count).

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
MAX_FORGOTTEN = 1000
# Fields that would mean "copy this from a conversation". Team memory has no such door.
CHAT_FIELDS = ("session", "session_id", "from_session", "from_chat", "thread", "history", "messages", "transcript")


class TeamMemoryError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _key(text: object) -> str:
    return " ".join(str(text or "").split()).casefold()


class TeamMemory:
    def __init__(self, home: Path):
        self.dir = Path(home) / "team"
        self.path = self.dir / "memory.json"

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": 1, "facts": []}
        data.setdefault("forgotten", [])
        return data

    def list(self) -> list[dict]:
        with locked(self.path):
            return [dict(f) for f in self._load()["facts"]]

    def forgotten(self) -> list[dict]:
        """The texts the owner forgot for good — never the full fact history, just the block list."""
        with locked(self.path):
            return [dict(b) for b in self._load()["forgotten"]]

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
            key = fact.casefold()
            if any(b["key"] == key for b in data["forgotten"]):
                raise TeamMemoryError("The owner deliberately forgot that fact; it will not be relearned. "
                                      "The owner can allow it back first.", "forbidden")
            if any(f["text"].casefold() == key for f in data["facts"]):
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
        """The owner prunes any fact; a member can take back only their own. Does not block relearning —
        use `forget` for that."""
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

    def forget(self, fact_id: str, *, person: dict) -> dict:
        """Owner only: remove a fact and block its exact text from ever being added again."""
        if person.get("role") != "owner":
            raise TeamMemoryError("Only the owner can forget a fact for good.", "forbidden")
        with locked(self.path):
            data = self._load()
            entry = next((f for f in data["facts"] if f["id"] == fact_id), None)
            if entry is None:
                raise TeamMemoryError(f"There is no team fact {fact_id!r}.", "not_found")
            key = entry["text"].casefold()
            if not any(b["key"] == key for b in data["forgotten"]):
                if len(data["forgotten"]) >= MAX_FORGOTTEN:
                    raise TeamMemoryError(f"The forgotten list is full ({MAX_FORGOTTEN} entries).", "conflict")
                data["forgotten"].append({"key": key, "text": entry["text"], "by": person["id"],
                                          "by_name": person["name"], "at": _now()})
            data["facts"].remove(entry)
            write_json(self.path, data)
        return entry

    def allow(self, text: object, *, person: dict) -> dict:
        """Owner only: reverse a forget, so that exact text can be shared again."""
        if person.get("role") != "owner":
            raise TeamMemoryError("Only the owner can allow a forgotten fact back.", "forbidden")
        key = _key(text)
        with locked(self.path):
            data = self._load()
            entry = next((b for b in data["forgotten"] if b["key"] == key), None)
            if entry is None:
                raise TeamMemoryError("That text is not on the forgotten list.", "not_found")
            data["forgotten"].remove(entry)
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
