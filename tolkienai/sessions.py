"""Durable conversations.

A session id is the stable identity of a conversation. It is separate from
any connection, turn or approval: reopening a chat restores its history and
nothing else — never a permission.
"""

from __future__ import annotations

import re
import secrets as _random
import time
import unicodedata
from pathlib import Path

from . import paths
from .storage import locked, read_json, write_json

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

MAX_NOTES = 100
MAX_NOTE_CHARS = 500


def notes_block(items: list[dict], limit_chars: int = 1500) -> str:
    """Conversation notes as lines a bot reads alongside everything else -- newest last, cut to fit.
    Same shape as team memory's own `prompt_block`, scoped to one conversation instead of the whole team."""
    lines, used = [], 0
    for note in reversed(items):
        line = f"- {note['text']}"
        if used + len(line) > limit_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(reversed(lines))


class SessionError(Exception):
    pass


class SessionNotFound(SessionError):
    """There is no such conversation (the id itself is fine)."""


def valid_id(session_id) -> bool:
    return isinstance(session_id, str) and bool(_ID.match(session_id))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _snippet(text: str, needle: str, radius: int = 60) -> str:
    """A short window of the text around its first match with needle, so a hit reads in context."""
    at = text.lower().find(needle)
    if at < 0:
        return " ".join(text.split())[:2 * radius]
    start, end = max(0, at - radius), min(len(text), at + len(needle) + radius)
    out = " ".join(text[start:end].split())
    return ("…" if start > 0 else "") + out + ("…" if end < len(text) else "")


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

    # -- 0.6.0 feature set: the session commands (/new /history /title /undo /rewind /retry /save /fork) ----------
    def exists(self, session_id: str) -> bool:
        return self._path(session_id).exists()

    def get(self, session_id: str) -> dict:
        """A stored conversation, whatever its door. SessionError if there is none."""
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None)
        if data is None:
            raise SessionError(f"There is no conversation {session_id!r}.")
        return data

    def list(self, *, domain: str | None = "private", door: str | None = None,
             include_closed: bool = True) -> list[dict]:
        """Every stored conversation, newest first: id, title, door, counts, a preview.
        `closed` / `closed_at` say whether it was closed (kept, but not open); `include_closed=False`
        leaves closed ones out."""
        out = []
        if not self.dir.is_dir():
            return out
        for path in self.dir.glob("*.json"):
            if not _ID.match(path.stem):
                continue
            try:
                data = read_json(path, None) or {}
            except Exception:
                continue
            if (domain and data.get("domain") != domain) or (door and data.get("door") != door):
                continue
            if data.get("closed") and not include_closed:
                continue
            msgs = data.get("messages") or []
            firsts = [m.get("text", "") for m in msgs if m.get("role") == "user"]
            out.append({"id": path.stem, "title": data.get("title") or "", "door": data.get("door"),
                        "domain": data.get("domain"), "created_at": data.get("created_at"),
                        "updated_at": data.get("updated_at"), "messages": len(msgs),
                        "user_turns": len(firsts), "closed": bool(data.get("closed")),
                        "closed_at": data.get("closed_at") if data.get("closed") else None,
                        "forked_from": data.get("forked_from"),
                        "preview": " ".join((firsts[0] if firsts else "").split())[:100]})
        return sorted(out, key=lambda s: s["updated_at"] or "", reverse=True)

    def search(self, query: str, *, domain: str | None = "private", prefix: str | None = None,
               limit: int = 20) -> list[dict]:
        """Item #5: a plain-text search across every stored conversation (or, for a member, only the
        ones under their own prefix). One hit per matching message, newest first, with enough of the
        conversation around it to recognise -- never the whole thing."""
        needle = (query or "").strip().lower()
        hits: list[dict] = []
        if not needle or not self.dir.is_dir():
            return hits
        for path in self.dir.glob("*.json"):
            if not _ID.match(path.stem):
                continue
            if prefix and not path.stem.startswith(prefix):
                continue
            try:
                data = read_json(path, None) or {}
            except Exception:
                continue
            if domain and data.get("domain") != domain:
                continue
            for message in data.get("messages") or []:
                text = message.get("text") or ""
                if needle not in text.lower():
                    continue
                hits.append({"session_id": path.stem, "title": data.get("title") or "",
                            "role": message.get("role"), "at": message.get("at"),
                            "bot": message.get("bot"),
                            "snippet": _snippet(text, needle)})
        hits.sort(key=lambda h: h["at"] or "", reverse=True)
        return hits[:limit]

    def _change(self, session_id: str, fn, *, create: dict | None = None):
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None)
            if data is None:
                if create is None:
                    raise SessionError(f"There is no conversation {session_id!r}.")
                data = {"id": session_id, "created_at": _now(), "messages": [], **create}
            result = fn(data)
            data["updated_at"] = _now()
            write_json(path, data)
            return result

    # -- thread lifecycle: close (kept) / reopen / delete (gone) ---------------------------------------------
    def _missing(self, session_id: str) -> SessionNotFound:
        return SessionNotFound(f"There is no conversation {session_id!r}.")

    def close(self, session_id: str) -> bool:
        """Take a conversation out of the open list. Its history stays in its file, flagged `closed` with
        `closed_at`. `updated_at` is left alone (closing is not activity). True if it was open, False if it
        was already closed (a no-op). SessionNotFound if there is none; SessionError for a bad id."""
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None)
            if data is None:
                raise self._missing(session_id)
            if data.get("closed"):
                return False
            data["closed"] = True
            data["closed_at"] = _now()
            write_json(path, data)
            return True

    def reopen(self, session_id: str) -> bool:
        """Put a closed conversation back in the open list. True if it was closed, False if already open."""
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None)
            if data is None:
                raise self._missing(session_id)
            if not data.get("closed"):
                return False
            data.pop("closed", None)
            data.pop("closed_at", None)
            write_json(path, data)
            return True

    def delete(self, session_id: str) -> dict:
        """Remove a conversation for good: the file and its lock file. No backup, no tombstone, no undo.
        Returns metadata only ({domain, door, messages}) for the caller's audit record — never content."""
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None)
            if data is None:
                raise self._missing(session_id)
            meta = {"domain": data.get("domain"), "door": data.get("door"),
                    "messages": len(data.get("messages") or [])}
            path.unlink()
            # Any stray temp file from an interrupted write would hold the history too.
            for stray in self.dir.glob(f"{session_id}.json.*.tmp"):
                stray.unlink(missing_ok=True)
            path.with_name(path.name + ".lock").unlink(missing_ok=True)
            attachments_dir = self.dir / f"{session_id}.attachments"       # item #55: cascade with the session
            if attachments_dir.is_dir():
                import shutil
                shutil.rmtree(attachments_dir, ignore_errors=True)
        return meta

    def set_title(self, session_id: str, title: str, *, door: str = "", domain: str = "private") -> str:
        clean = " ".join(str(title or "").split())[:80]
        return self._change(session_id, lambda d: d.__setitem__("title", clean) or clean,
                            create={"door": door, "domain": domain})

    def set_flag(self, session_id: str, key: str, value) -> None:
        self._change(session_id, lambda d: d.__setitem__(key, value))

    # -- per-conversation notes (item #2): facts for this chat only, never the bot's long-term memory --------
    def notes(self, session_id: str) -> list[dict]:
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None) or {}
        return [dict(n) for n in (data.get("notes") or [])]

    def notes_prompt_block(self, session_id: str, limit_chars: int = 1500) -> str:
        path = self._path(session_id)
        with locked(path):
            data = read_json(path, None) or {}
        return notes_block(data.get("notes") or [], limit_chars)

    def add_note(self, session_id: str, text: object, *, person: dict | None = None) -> dict:
        note = " ".join(str(text or "").split())
        note = "".join(c for c in note if unicodedata.category(c)[0] != "C")
        if len(note) < 3:
            raise SessionError("Write the note itself — at least a few words.")
        if len(note) > MAX_NOTE_CHARS:
            raise SessionError(f"That note is too long ({len(note)} characters; at most {MAX_NOTE_CHARS}). "
                               "Conversation notes hold short facts, not documents.")

        def go(d):
            existing = d.setdefault("notes", [])
            if any(n["text"].casefold() == note.casefold() for n in existing):
                raise SessionError("This conversation already has that note.")
            if len(existing) >= MAX_NOTES:
                raise SessionError(f"This conversation's notes are full ({MAX_NOTES}). Prune one first.")
            entry = {"id": "cn-" + _random.token_hex(4), "text": note,
                     "by": person["id"] if person else "owner", "by_name": person["name"] if person else "",
                     "created_at": _now()}
            existing.append(entry)
            return entry
        return self._change(session_id, go)

    def prune_note(self, session_id: str, note_id: str, *, person: dict | None = None) -> dict:
        """The owner prunes any note in their own conversation; a non-owner participant only their own."""
        def go(d):
            existing = d.get("notes") or []
            entry = next((n for n in existing if n["id"] == note_id), None)
            if entry is None:
                raise SessionError(f"There is no note {note_id!r} in this conversation.")
            if person is not None and person.get("role") != "owner" and entry["by"] != person["id"]:
                raise SessionError("Only the owner, or whoever added a note, can remove it.")
            existing.remove(entry)
            return entry
        return self._change(session_id, go)

    def user_turns(self, session_id: str) -> list[tuple[int, str]]:
        """(message index, text) of each owner message, oldest first."""
        data = self.get(session_id)
        return [(i, m.get("text", "")) for i, m in enumerate(data["messages"]) if m.get("role") == "user"]

    def truncate(self, session_id: str, before_index: int) -> list[dict]:
        """Drop every message from `before_index` on. Returns what was dropped (kept nowhere else)."""
        def cut(d):
            gone = d["messages"][before_index:]
            d["messages"] = d["messages"][:before_index]
            # Kept in the file, not shown: a rewind can always be looked up (or put back by hand).
            d.setdefault("rewinds", []).append({"at": _now(), "dropped": len(gone), "messages": gone[:200]})
            d["rewinds"] = d["rewinds"][-20:]
            return gone
        return self._change(session_id, cut)

    def compress(self, session_id: str, *, upto: int, summary: str, expected: int, note: dict) -> int:
        """Replace messages [0, upto) with one summary message (/compress). Refused if the conversation
        changed since it was read (`expected` messages). The replaced messages stay in the file, under
        "compressions". Returns how many messages there are now."""
        def go(d):
            if len(d["messages"]) != expected:
                raise SessionError("The conversation changed while it was being compressed; nothing was changed. "
                                   "Try again.")
            old = d["messages"][:upto]
            d["messages"] = [{"role": "user", "kind": "summary", "at": _now(),
                              "text": "(A summary of the earlier part of this conversation, made with /compress.)\n\n"
                                      + summary}] + d["messages"][upto:]
            d.setdefault("compressions", []).append({**note, "at": _now(), "replaced": len(old), "messages": old[:400]})
            d["compressions"] = d["compressions"][-10:]
            return len(d["messages"])
        return self._change(session_id, go)

    def fork(self, session_id: str, new_id: str, *, upto_index: int | None = None, title: str = "",
             door: str | None = None) -> dict:
        """A new conversation holding this one's messages up to (not including) `upto_index`."""
        source = self.get(session_id)
        if self.exists(new_id):
            raise SessionError(f"There is already a conversation {new_id!r}.")
        msgs = source["messages"][: upto_index if upto_index is not None else len(source["messages"])]
        copy = {"id": new_id, "door": door or source.get("door"), "domain": source.get("domain", "private"),
                "created_at": _now(), "updated_at": _now(), "messages": [dict(m) for m in msgs],
                "title": title or (f"{source.get('title')} (branch)" if source.get("title") else ""),
                "forked_from": {"session": session_id, "messages": len(msgs)}}
        path = self._path(new_id)
        with locked(path):
            write_json(path, copy)
        return copy


def new_session_id(prefix: str, name: str = "", clock=time.time) -> str:
    """A fresh, valid session id: <prefix>-<name or time>-<random>."""
    import secrets as _random
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", name.strip())[:24].strip("-.") if name else \
        time.strftime("%Y%m%d-%H%M%S", time.localtime(clock()))
    prefix = re.sub(r"[^A-Za-z0-9_.-]+", "-", prefix)[:16].strip("-.") or "s"
    return f"{prefix}-{stem}-{_random.token_hex(2)}"[:64]
