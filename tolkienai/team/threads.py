"""Group threads: people and bots in one shared conversation, with handoffs between bots.

* A thread has a member list (people), a bot list, and ONE shared history that every member reads. Only
  members can see it: to anyone else it does not exist. A bot can join only if every member may use it.
* An @-mention pulls a bot in: the bot gets a task with the thread's recent messages and the team's shared
  facts attached, and the thread shows "handed to <bot>". `@team` lets the chief route by role match among
  the thread's bots the sender may use.
* A bot may end its answer with `HANDOFF @name: what to do` to pass the work on. Every hop — a mention, a
  routing, a bot-to-bot handoff — is checked again for the person who started it: still a member, bot in
  the thread, bot shared with them. A handoff is never a way around an access list. Hops are capped.
* Bots answer through the crew's own task queue (same worker, brain, tools leash and audit log). The
  thread picks the answers up when it is read or posted to; nothing here runs a tool or a brain itself.
* Private chats are never read here. The thread holds what was said in it, and nothing else.

Plain JSON, one file per thread, in <home>/team/threads/ (mode 600).
"""

from __future__ import annotations

import re
import secrets as _random
import time
import unicodedata
from pathlib import Path

from .. import paths
from ..crew import tasks as T
from ..crew.bots import CHIEF_ID, can_use
from ..crew.chief import CrewError, _words
from ..storage import locked, read_json, write_json
from .memory import TeamMemory
from .people import TeamStore

THREAD_ID = re.compile(r"^th-[0-9a-f]{8}$")
MAX_THREADS = 100
MAX_MESSAGES = 1000
MAX_TEXT = 8000
MAX_HOPS = 2
CONTEXT_MESSAGES = 10
CONTEXT_CHARS = 600
_HANDOFF = re.compile(r"^[ \t]*HANDOFF[ \t]+@([^\s:]{1,40})[ \t]*:[ \t]*(.{1,2000})$", re.M)
NOT_SHARED = "That bot isn't shared with you."          # one answer for "no such bot" and "not yours"
NO_THREAD = "There is no such thread."                  # one answer for "no such thread" and "not in it"


class ThreadError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _text(value: object, limit: int, what: str) -> str:
    text = "".join(c for c in str(value or "").strip() if c in "\n\t" or unicodedata.category(c)[0] != "C")
    if not text.strip():
        raise ThreadError(f"The {what} is empty.")
    if len(text) > limit:
        raise ThreadError(f"The {what} is too long ({len(text)} characters; at most {limit}).")
    return text


class ThreadStore:
    def __init__(self, home: Path):
        self.dir = Path(home) / "team" / "threads"

    def _path(self, thread_id: str) -> Path:
        if not THREAD_ID.match(str(thread_id)):
            raise ThreadError(NO_THREAD, "not_found")
        return self.dir / f"{thread_id}.json"

    def get(self, thread_id: str) -> dict:
        path = self._path(thread_id)
        with locked(path):
            data = read_json(path, None)
        if data is None:
            raise ThreadError(NO_THREAD, "not_found")
        return data

    def all(self) -> list[dict]:
        if not self.dir.exists():
            return []
        out = []
        for path in sorted(self.dir.glob("th-*.json")):
            with locked(path):
                data = read_json(path, None)
            if data:
                out.append(data)
        return out

    def add(self, thread: dict) -> None:
        paths.ensure_private_dir(self.dir)
        path = self._path(thread["id"])
        with locked(path):
            write_json(path, thread)

    def update(self, thread_id: str, change):
        """Run `change(thread)` on the thread under its lock and save it. Returns what `change` returns."""
        path = self._path(thread_id)
        with locked(path):
            data = read_json(path, None)
            if data is None:
                raise ThreadError(NO_THREAD, "not_found")
            result = change(data)
            write_json(path, data)
        return result


class Threads:
    def __init__(self, home: Path, crew, people: TeamStore, memory: TeamMemory):
        self.store = ThreadStore(home)
        self.crew = crew
        self.people = people
        self.memory = memory

    # -- helpers -------------------------------------------------------------
    def _bot(self, ref: str) -> dict | None:
        return self.crew.bots.find(ref)

    def _names(self, thread: dict) -> tuple[list[str], list[str]]:
        people = [self.people.get(p) for p in thread["members"]]
        bots = [self._bot(b) for b in thread["bots"]]
        return [p["name"] for p in people if p], [b["name"] for b in bots if b]

    def _view(self, thread: dict, limit: int | None = None) -> dict:
        people = [p for p in (self.people.get(pid) for pid in thread["members"]) if p]
        bots = [b for b in (self._bot(bid) for bid in thread["bots"]) if b]
        view = {"id": thread["id"], "title": thread["title"], "created_by": thread["created_by"],
                "created_at": thread["created_at"], "updated_at": thread["updated_at"],
                "members": [{"id": p["id"], "name": p["name"], "role": p["role"]} for p in people],
                "bots": [{"id": b["id"], "name": b["name"]} for b in bots],
                "message_count": len(thread["messages"]), "waiting_on": len(thread["pending"])}
        if limit is not None:
            view["messages"] = thread["messages"][-limit:]
        return view

    def _member_thread(self, person: dict, thread_id: str) -> dict:
        thread = self.store.get(thread_id)
        if person["id"] not in thread["members"] or self.people.get(person["id"]) is None:
            raise ThreadError(NO_THREAD, "not_found")
        return thread

    # -- creating and reading ---------------------------------------------------
    def create(self, person: dict, title: object, member_ids: object, bot_refs: object) -> dict:
        title = " ".join(_text(title, 80, "title").split())
        if not isinstance(member_ids or [], list) or not isinstance(bot_refs or [], list):
            raise ThreadError("`members` and `bots` are lists of ids.")
        members = [person["id"]]
        for pid in member_ids or []:
            if not isinstance(pid, str) or self.people.get(pid) is None:
                raise ThreadError(f"{str(pid)[:40]!r} is not on the team.")
            if pid not in members:
                members.append(pid)
        bots: list[str] = []
        for ref in bot_refs or []:
            bot = self._bot(ref) if isinstance(ref, str) else None
            if bot is None or not can_use(bot, person):
                raise ThreadError(NOT_SHARED, "forbidden")
            for pid in members:
                other = self.people.get(pid)
                if not can_use(bot, other):
                    raise ThreadError(f"{bot['name']} isn't shared with {other['name']}, so it can't join this "
                                      "thread. Share it with them first, or leave them out.", "forbidden")
            if bot["id"] not in bots:
                bots.append(bot["id"])
        if len(self.store.all()) >= MAX_THREADS:
            raise ThreadError(f"There are already {MAX_THREADS} threads. Nothing was made.", "conflict")
        now = _now()
        thread = {"id": "th-" + _random.token_hex(4), "title": title, "created_by": person["id"],
                  "created_at": now, "updated_at": now, "members": members, "bots": bots,
                  "messages": [], "pending": []}
        self.store.add(thread)
        return self._view(thread)

    def visible(self, person: dict) -> list[dict]:
        """The threads this person is in, newest activity first."""
        mine = [t for t in self.store.all() if person["id"] in t["members"]]
        return [self._view(t) for t in sorted(mine, key=lambda t: t["updated_at"], reverse=True)]

    def read(self, person: dict, thread_id: str, limit: int = 100) -> dict:
        self._member_thread(person, thread_id)
        self.sync(thread_id)
        return self._view(self.store.get(thread_id), limit)

    # -- saying something ---------------------------------------------------------
    def post(self, person: dict, *, by: str, door: str, thread_id: str, text: object) -> dict:
        text = _text(text, MAX_TEXT, "message")
        thread = self._member_thread(person, thread_id)
        self.sync(thread_id)

        def add(th):
            if len(th["messages"]) >= MAX_MESSAGES:
                raise ThreadError(f"This thread has {MAX_MESSAGES} messages and is full. Start a new one.",
                                  "conflict")
            return self._append(th, "message", {"type": "person", "id": person["id"], "name": person["name"]}, text)

        message = self.store.update(thread_id, add)
        targets, refused = self._targets(thread, person, text)
        handed, tasks = [], []
        for bot, how, why in targets:
            try:
                event, task = self.handoff(thread_id, person, by=by, door=door, bot=bot, job=text, how=how, why=why,
                                           hops=0, source={"type": "person", "id": person["id"],
                                                           "name": person["name"]})
            except ThreadError as exc:
                refused.append({"why": str(exc)})
                continue
            handed.append(event)
            tasks.append({"id": task["id"], "bot": bot["id"], "status": task["status"]})
        return {"message": message, "handoffs": handed, "tasks": tasks, "refused": refused}

    @staticmethod
    def _append(thread: dict, kind: str, author: dict, text: str, **extra) -> dict:
        message = {"id": "m-" + _random.token_hex(4), "at": _now(), "kind": kind, "author": author,
                   "text": text, **extra}
        thread["messages"].append(message)
        thread["updated_at"] = message["at"]
        return message

    def _targets(self, thread: dict, person: dict, text: str) -> tuple[list[tuple[dict, str, str]], list[dict]]:
        """Which bots this message pulls in, and what could not be: [(bot, how, why)], [refused]."""
        bots = [b for b in (self._bot(i) for i in thread["bots"]) if b]
        folded = text.casefold()
        found: list[tuple[dict, str, str]] = []
        for bot in bots:
            for name in {bot["id"], bot["name"].casefold()}:
                if re.search(r"(?<![\w@])@" + re.escape(name) + r"(?![\w-])", folded):
                    found.append((bot, "mention", f"@{bot['name']} was mentioned"))
                    break
        routed = re.search(r"(?<![\w@])@team(?![\w-])", folded) is not None
        known = {n for b in bots for n in (b["id"], b["name"].casefold())} | {"team"}
        refused = []
        for token in dict.fromkeys(re.findall(r"(?<![\w@])@([a-z0-9][\w-]{0,31})", folded)):
            if token in known or any(b["name"].casefold().startswith(token) for b in bots):
                continue
            other = self._bot(token)                  # a crew bot that is not in this thread (else: a person)
            if other is not None:
                refused.append({"why": NOT_SHARED if not can_use(other, person)
                                else f"{other['name']} isn't in this thread."})
        if routed:
            choice = self._route(bots, person, text)
            if choice is None:
                refused.append({"why": "No bot in this thread fits that. Mention one with @name."})
            else:
                found.append(choice)
        out: list[tuple[dict, str, str]] = []
        for bot, how, why in found:
            if not can_use(bot, person):
                refused.append({"why": NOT_SHARED})
            elif all(bot["id"] != o[0]["id"] for o in out):
                out.append((bot, how, why))
        return out, refused

    @staticmethod
    def _route(bots: list[dict], person: dict, text: str) -> tuple[dict, str, str] | None:
        """The chief's role match, among this thread's bots the person may use (the same scoring as the crew's)."""
        wanted = _words(text)
        best, choice, matched = None, None, []
        for index, bot in enumerate(b for b in bots if not b["is_chief"] and can_use(b, person)):
            role = set(wanted) & set(_words(bot["role"]))
            other = (set(wanted) & (set(_words(bot.get("group", ""))) | set(_words(bot["name"])))) - role
            score = 2 * len(role) + len(other)
            if score and (best is None or (score, -index) > best):
                best, choice = (score, -index), bot
                matched = sorted(wanted[s] for s in role | other)
        if choice is None:
            return None
        words = ", ".join(f'"{w}"' for w in matched[:6])
        return choice, "role-match", f"its role (\"{choice['role'] or choice['name']}\") matches {words}"

    # -- handoffs -------------------------------------------------------------------
    def handoff(self, thread_id: str, requester: dict, *, by: str, door: str, bot: dict, job: str, how: str,
                why: str, hops: int, source: dict) -> tuple[dict, dict]:
        """Hand a job to a bot in this thread, with the conversation attached. Returns (the thread event, the task).
        Everything is checked now, for the person who started it — never carried over from an earlier hop."""
        thread = self.store.get(thread_id)
        if requester["id"] not in thread["members"] or self.people.get(requester["id"]) is None:
            raise ThreadError(NO_THREAD, "not_found")
        if bot["id"] not in thread["bots"]:
            raise ThreadError(f"{bot['name']} isn't in this thread.", "forbidden")
        if not can_use(bot, requester):
            raise ThreadError(NOT_SHARED, "forbidden")
        if hops > MAX_HOPS:
            raise ThreadError("Too many handoffs in a row; nothing more was handed on.", "conflict")
        task_text = self._task_text(thread, job, hops)
        try:
            task, _said = self.crew.assign(task_text, bot=bot, by=by, door=door, how=how, why=why)
        except CrewError as exc:
            raise ThreadError(str(exc), exc.code if exc.code in ("forbidden", "conflict") else "bad_request") \
                from None

        def record(th):
            event = self._append(th, "handoff", source, f"handed to {bot['name']}", to={"type": "bot", "id": bot["id"],
                                 "name": bot["name"]}, how=how, why=why, task_id=task["id"], hops=hops)
            th["pending"].append({"task": task["id"], "bot": bot["id"], "by": by, "door": door,
                                  "requested_by": requester["id"], "hops": hops})
            return event

        return self.store.update(thread_id, record), task

    def _task_text(self, thread: dict, job: str, hops: int) -> str:
        people, bots = self._names(thread)
        lines = []
        for m in thread["messages"][-CONTEXT_MESSAGES:]:
            who = m["author"]["name"]
            lines.append(f"{who}: {m['text'][:CONTEXT_CHARS]}")
        parts = [job.strip(), "", "---",
                 f"You are working in the team thread “{thread['title']}” (people: {', '.join(people)}; "
                 f"bots: {', '.join(bots)}). Everyone in the thread can read your answer, so keep anything "
                 "private out of it.", "Recent messages in the thread:", *lines]
        facts = self.memory.prompt_block()
        if facts:
            parts += ["", "Facts the team has shared (team memory):", facts]
        if hops < MAX_HOPS and len(bots) > 1:
            parts += ["", "If another bot in this thread should take the next step, end your answer with one "
                          "line: HANDOFF @name: what it should do."]
        return "\n".join(parts)

    # -- picking up the bots' answers ---------------------------------------------------
    def sync(self, thread_id: str) -> int:
        """Write finished tasks' answers into the thread, once each, and pass on any handoff they ask for."""
        thread = self.store.get(thread_id)
        if not thread["pending"]:
            return 0
        followups: list[tuple[dict, dict, str]] = []

        def collect(th):
            still = []
            for entry in th["pending"]:
                try:
                    task = self.crew.tasks.get(entry["task"])
                except Exception:
                    self._append(th, "system", {"type": "system", "id": "system", "name": "TolkienAI"},
                                 "A task for this thread was lost; its answer will not appear.")
                    continue
                if task["status"] not in T.CLOSED:
                    still.append(entry)
                    continue
                bot = self._bot(entry["bot"]) or {"id": entry["bot"], "name": task.get("bot_name") or entry["bot"]}
                ok = task["status"] == T.DONE
                body = ((task.get("result") or "(no answer text)") if ok
                        else (task.get("rework_reason") or task.get("error") or "It failed."))
                self._append(th, "bot" if ok else "system",
                             {"type": "bot", "id": bot["id"], "name": bot["name"]} if ok
                             else {"type": "system", "id": "system", "name": "TolkienAI"},
                             body[:MAX_TEXT] if ok else f"{bot['name']} could not finish: {body[:500]}",
                             task_id=task["id"])
                if ok:
                    followups.append((entry, task, body))
            th["pending"] = still
            return len(followups)

        done = self.store.update(thread_id, collect)
        for entry, _task, body in followups:
            self._pass_on(thread_id, entry, body)
        return done

    def _pass_on(self, thread_id: str, entry: dict, body: str) -> None:
        match = _HANDOFF.search(body)
        if not match:
            return
        thread = self.store.get(thread_id)
        requester = self.people.get(entry["requested_by"])
        target = next((b for b in (self._bot(i) for i in thread["bots"]) if b and match.group(1).casefold()
                       in (b["id"], b["name"].casefold())), None)
        source = {"type": "bot", "id": entry["bot"], "name": (self._bot(entry["bot"]) or {}).get("name", "bot")}
        try:
            if requester is None or target is None or target["id"] == entry["bot"]:
                raise ThreadError(NOT_SHARED, "forbidden")
            self.handoff(thread_id, requester, by=entry["by"], door=entry["door"], bot=target,
                         job=match.group(2).strip(), how="handoff", why=f"{source['name']} handed it on",
                         hops=entry["hops"] + 1, source=source)
        except ThreadError:
            def say(th):
                self._append(th, "system", {"type": "system", "id": "system", "name": "TolkienAI"},
                             f"{source['name']} suggested a handoff that wasn't allowed, so nothing was handed on.")
            self.store.update(thread_id, say)

