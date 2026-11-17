"""The handoff inbox (Hermes-parity Phase 3, item 15): carry a conversation over to a messaging door.

/handoff and /branch can be typed anywhere — the terminal is even a different process from the
service — so they do not reach into a door. They leave a note in <home>/state/handoffs.json:
"the telegram door: continue conversation X". The door picks it up on its next pass (Telegram's
approval watcher runs every second; Discord on each poll), switches the owner's chat to that
conversation and tells the owner where they are. Only the owner's own chat is ever switched; a
note older than an hour is dropped unread.
"""

from __future__ import annotations

import time
from pathlib import Path

from .storage import locked, read_json, write_json

DOORS = ("telegram", "discord")
TTL_S = 3600


class HandoffInbox:
    def __init__(self, path: Path, clock=time.time):
        self.path = Path(path)
        self.clock = clock

    def put(self, door: str, session_id: str, *, title: str = "", last: str = "", by: str = "") -> dict:
        entry = {"session_id": session_id, "title": title[:80], "last": " ".join(last.split())[:200], "by": by,
                 "at": self.clock()}
        with locked(self.path):
            data = read_json(self.path, None) or {}
            data[door] = entry
            write_json(self.path, data)
        return entry

    def take(self, door: str) -> dict | None:
        if not self.path.exists():
            return None
        with locked(self.path):
            data = read_json(self.path, None) or {}
            entry = data.pop(door, None)
            if entry is not None:
                write_json(self.path, data)
        if entry is None or self.clock() - float(entry.get("at") or 0) > TTL_S:
            return None
        return entry


def arrival_text(entry: dict) -> str:
    title = f"“{entry['title']}”" if entry.get("title") else f"conversation {entry['session_id']}"
    text = f"Continuing {title} here."
    if entry.get("last"):
        text += f"\nWhere it left off: {entry['last']}"
    return text
