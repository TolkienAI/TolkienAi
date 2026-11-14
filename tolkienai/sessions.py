"""Durable conversations.

A session id is the stable identity of a conversation. It is separate from
any connection, turn or approval: reopening a chat restores its history and
nothing else — never a permission.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import paths
from .storage import locked, read_json, write_json

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class SessionError(Exception):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class SessionStore:
    def __init__(self, directory: Path | None = None):
        self.dir = Path(directory) if directory else paths.sessions_dir()

    def _path(self, session_id: str) -> Path:
        if not _ID.match(session_id):
            raise SessionError("session names use letters, digits, dot, dash and underscore only")
        return self.dir / f"{session_id}.json"

    def load(self, session_id: str, *, door: str, domain: str) -> dict:
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None)
        if data is None:
            return {"id": session_id, "door": door, "domain": domain,
                    "created_at": _now(), "updated_at": _now(), "messages": []}
        if data.get("domain") != domain:
            # Private and public conversations never share history.
            raise SessionError(f"session {session_id!r} belongs to the {data.get('domain')!r} domain")
        return data

    def append_turn(self, session: dict, *, turn_id: str, brain: str, user_text: str,
                    reply_text: str, status: str, tools: list[dict] | None = None) -> None:
        path = self._path(session["id"])
        with locked(path):
            current = read_json(path, None) or session
            if any(m.get("turn_id") == turn_id for m in current["messages"]):
                return
            at = _now()
            current["messages"].append({"role": "user", "text": user_text, "at": at, "turn_id": turn_id})
            reply = {"role": "assistant", "text": reply_text, "at": at,
                     "turn_id": turn_id, "brain": brain, "status": status}
            if tools:  # which tools were asked for and how each ended — never their output
                reply["tools"] = tools
            current["messages"].append(reply)
            current["updated_at"] = at
            write_json(path, current)
        session.clear()
        session.update(current)

    def append_note(self, session_id: str, *, door: str, domain: str, text: str, **meta) -> dict:
        """Add one assistant message that answers no owner message — the chief
        reporting a bot's result into the conversation that asked for it.
        `note_id` makes it safe to deliver twice: the second time changes nothing."""
        path = self._path(session_id)
        with locked(path):
            current = read_json(path, None)
            if current is None:
                current = {"id": session_id, "door": door, "domain": domain,
                           "created_at": _now(), "updated_at": _now(), "messages": []}
            if current.get("domain") != domain:
                raise SessionError(f"session {session_id!r} belongs to the {current.get('domain')!r} domain")
            note_id = meta.get("note_id")
            if note_id and any(m.get("note_id") == note_id for m in current["messages"]):
                return current
            at = _now()
            message = {"role": "assistant", "text": text, "at": at, "status": "complete"}
            message.update({k: v for k, v in meta.items() if v is not None})
            current["messages"].append(message)
            current["updated_at"] = at
            write_json(path, current)
            return current
