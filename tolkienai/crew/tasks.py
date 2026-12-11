"""Crew tasks: one unit of work, one bot, one status.

A task is the owner's (or the chief's) words handed to one bot. It is
`queued` until that bot is free, `running` while the bot works it,
`waiting-review` while something the bot asked for sits in the approval queue
waiting for the owner's tap, and ends `done` or `failed`. Plain JSON in
~/.tolkienai/state/tasks.json.

Rules:
* One task at a time per bot. Taking a task (`claim`) happens under the file
  lock, so the service and a terminal can never both work the same task, or two
  tasks of the same bot.
* A task whose worker process is gone is closed as `failed` — never silently
  run again: it may already have done half of something.
* Only a queued task can be reassigned or cancelled.
* The record keeps the result and the chief's report; the conversation itself
  lives in the task's thread (a session, like any other conversation).
"""

from __future__ import annotations

import os
import secrets as _random
import time
from pathlib import Path
from typing import Callable

from .. import paths
from ..reasoning import LEVELS
from ..approvals import _process_start
from ..storage import locked, read_json, write_json

VERSION = 1
QUEUED, RUNNING, WAITING, DONE, FAILED = "queued", "running", "waiting-review", "done", "failed"
NEEDS_REWORK = "needs-rework"
STATUSES = (QUEUED, RUNNING, WAITING, DONE, FAILED, NEEDS_REWORK)
ACTIVE = (RUNNING, WAITING)
OPEN = (QUEUED, RUNNING, WAITING)
CLOSED = (DONE, FAILED, NEEDS_REWORK)   # terminal: the bot's slot is free and a report is owed
MAX_TEXT_CHARS = 32_000
MAX_QUEUED_PER_BOT = 20
_KEEP_CLOSED = 300
_KEEP_PROGRESS = 60


class TaskError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def title_of(text: str, limit: int = 80) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def thread_id(bot_id: str, task_id: str) -> str:
    """The session that holds a task's conversation."""
    return f"crew-{bot_id}-{task_id}"


class TaskStore:
    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else paths.tasks_file()
        self._clock = clock

    def now(self) -> float:
        return self._clock()

    # -- storage ---------------------------------------------------------
    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": VERSION, "note": "TolkienAI crew tasks. See: tolkienai task list", "tasks": []}
        return data

    def _save(self, data: dict) -> None:
        closed = [t for t in data["tasks"] if t["status"] in CLOSED]
        if len(closed) > _KEEP_CLOSED:        # the threads and the audit log keep the history
            drop = {t["id"] for t in closed[:-_KEEP_CLOSED]}
            data["tasks"] = [t for t in data["tasks"] if t["id"] not in drop]
        write_json(self.path, data)

    @staticmethod
    def _find(data: dict, task_id: str) -> dict:
        for task in data["tasks"]:
            if task["id"] == task_id:
                return task
        raise TaskError(f"No task with id {task_id!r}.", "not_found")

    def _note(self, task: dict, note: str) -> None:
        now = self._clock()
        task.setdefault("progress", []).append({"at": _iso(now), "note": note[:300]})
        del task["progress"][:-_KEEP_PROGRESS]
        task["updated_at"], task["updated_epoch"] = _iso(now), now

    def _sweep(self, data: dict) -> list[dict]:
        """Close tasks whose worker is gone. Called under the lock."""
        lost = []
        for task in data["tasks"]:
            if task["status"] in ACTIVE:
                who = task.get("runner") or {}
                if _process_start(int(who.get("pid", -1))) != who.get("start"):
                    self._close(task, FAILED, error="The process working this task stopped before it finished. "
                                                    "It will not be run again on its own — assign it again if "
                                                    "you still want it.")
                    lost.append(dict(task))
        return lost

    def _close(self, task: dict, status: str, **fields) -> None:
        now = self._clock()
        task.update(fields)
        task.update(status=status, finished_at=_iso(now), approval_id=None)
        if status == DONE:
            note = "finished"
        elif status == NEEDS_REWORK:
            note = f"needs rework: {str(task.get('rework_reason') or '')[:200]}"
        else:
            note = f"failed: {str(task.get('error') or '')[:200]}"
        self._note(task, note)

    # -- making and reading ------------------------------------------------
    def add(self, *, bot: dict, text: str, by: str = "owner", how: str = "explicit", routing: str = "",
            door: str = "", origin_session: str | None = None, thread: str | None = None,
            warning_confirmed: bool = False, delegation: dict | None = None,
            reasoning_level: str | None = None, fast_mode: bool | None = None,
            done_condition: str | None = None, reopened_from: str | None = None) -> dict:
        text = str(text or "").strip()
        if not text:
            raise TaskError("Nothing to do: the task is empty.")
        if len(text) > MAX_TEXT_CHARS:
            raise TaskError(f"That task is longer than {MAX_TEXT_CHARS:,} characters.")
        done_condition = str(done_condition).strip() if done_condition else None
        if done_condition and len(done_condition) > 2_000:
            raise TaskError("The done-condition is longer than 2,000 characters.")
        if reasoning_level is not None and reasoning_level not in LEVELS:
            raise TaskError(f"`reasoning_level` is one of: {', '.join(LEVELS)}, or null.")
        if fast_mode is not None and not isinstance(fast_mode, bool):
            raise TaskError("`fast_mode` is true, false, or null.")
        now = self._clock()
        task_id = "t-" + _random.token_hex(4)
        task = {
            "id": task_id, "status": QUEUED,
            "bot": bot["id"], "bot_name": bot["name"],
            "title": title_of(text), "text": text,
            "owner": "chief" if how == "role-match" else "owner",   # whose task it is: the chief chose the bot
                                                                    # and answers for it, or the owner named it
            "by": by,                         # the door / device the words came through
            "how": how, "routing": routing,   # explicit | role-match, and the chief's words on why this bot
            "door": door, "origin_session": origin_session,
            "thread": thread or thread_id(bot["id"], task_id),
            "created_at": _iso(now), "created_epoch": now, "updated_at": _iso(now), "updated_epoch": now,
            "started_at": None, "finished_at": None,
            "runner": None, "approval_id": None, "approvals": [],
            "progress": [{"at": _iso(now), "note": f"queued for {bot['name']}"}],
            "result": None, "error": None, "brain": None, "model": None, "turn_id": None,
            "tools_used": [], "total_tokens": None,
            "report": None, "reported_at": None, "seen_at": None,
            "warning_confirmed": bool(warning_confirmed),
            # Reasoning level (item #0, layer 4): this task's own override; None = the bot's own
            # setting, or the owner's global default below that. Same for fast_mode.
            "reasoning_level": reasoning_level, "fast_mode": fast_mode,
            "done_condition": done_condition, "rework_reason": None,
            "reopened_from": reopened_from, "reopened_as": None,
        }
        if delegation:                        # Advanced Delegation: the model route / profile the chief chose
            task["delegation"] = dict(delegation)
        with locked(self.path):
            data = self._load()
            waiting = sum(1 for t in data["tasks"] if t["bot"] == bot["id"] and t["status"] == QUEUED)
            if waiting >= MAX_QUEUED_PER_BOT:
                raise TaskError(f"{bot['name']} already has {waiting} tasks waiting. Let some finish, cancel "
                                "some, or give this one to another bot.", "conflict")
            data["tasks"].append(task)
            self._save(data)
        return dict(task)

    def get(self, task_id: str) -> dict:
        with locked(self.path):
            return dict(self._find(self._load(), task_id))

    def list(self, *, bot: str | None = None, statuses: tuple[str, ...] | None = None) -> list[dict]:
        with locked(self.path):
            data = self._load()
        return [dict(t) for t in data["tasks"]
                if (bot is None or t["bot"] == bot) and (statuses is None or t["status"] in statuses)]

    # -- the working side --------------------------------------------------
    def sweep(self) -> list[dict]:
        """Close tasks whose worker process is gone; returns them (now `failed`)."""
        with locked(self.path):
            data = self._load()
            lost = self._sweep(data)
            if lost:
                self._save(data)
        return lost

    def claim(self, *, task_id: str | None = None, bot_id: str | None = None,
              skip_bots: tuple[str, ...] = ()) -> dict | None:
        """Take the oldest queued task whose bot is free, and mark it running —
        or None if there is nothing this caller may take right now."""
        with locked(self.path):
            data = self._load()
            changed = bool(self._sweep(data))
            busy = {t["bot"] for t in data["tasks"] if t["status"] in ACTIVE}
            taken = None
            for task in data["tasks"]:
                if task["status"] != QUEUED or task["bot"] in busy or task["bot"] in skip_bots:
                    if task["status"] == QUEUED:
                        busy.add(task["bot"])       # a bot's tasks run in the order they were given
                    continue
                if (task_id and task["id"] != task_id) or (bot_id and task["bot"] != bot_id):
                    busy.add(task["bot"])
                    continue
                now = self._clock()
                task.update(status=RUNNING, started_at=_iso(now),
                            runner={"pid": os.getpid(), "start": _process_start(os.getpid())})
                self._note(task, f"{task['bot_name']} started")
                taken, changed = dict(task), True
                break
            if changed:
                self._save(data)
        return taken

    def progress(self, task_id: str, note: str, **fields) -> dict:
        with locked(self.path):
            data = self._load()
            task = self._find(data, task_id)
            task.update(fields)
            self._note(task, note)
            self._save(data)
            return dict(task)

    def waiting(self, task_id: str, approval_id: str, action: str) -> dict:
        """The bot asked for something that needs the owner's yes: the task waits."""
        with locked(self.path):
            data = self._load()
            task = self._find(data, task_id)
            if task["status"] in ACTIVE:
                task.update(status=WAITING, approval_id=approval_id)
                task.setdefault("approvals", []).append(approval_id)
                self._note(task, f"waiting for your yes/no ({approval_id}): {action}")
                self._save(data)
            return dict(task)

    def resumed(self, task_id: str, approval_id: str, outcome: str) -> dict:
        with locked(self.path):
            data = self._load()
            task = self._find(data, task_id)
            if task["status"] == WAITING:
                task.update(status=RUNNING, approval_id=None)
                self._note(task, f"{approval_id}: {outcome}")
                self._save(data)
            return dict(task)

    def finish(self, task_id: str, status: str, **fields) -> dict:
        if status not in (DONE, FAILED, NEEDS_REWORK):
            raise TaskError("A task ends as done, failed, or needs-rework.")
        with locked(self.path):
            data = self._load()
            task = self._find(data, task_id)
            if task["status"] in ACTIVE:
                self._close(task, status, **fields)
                self._save(data)
            return dict(task)

    def mark_reported(self, task_id: str, report: str) -> bool:
        """Record the chief's report. True only for the first caller — a report is delivered once."""
        with locked(self.path):
            data = self._load()
            task = self._find(data, task_id)
            if task.get("reported_at") or task["status"] not in CLOSED:
                return False
            task.update(report=report, reported_at=_iso(self._clock()))
            self._save(data)
            return True

    def unreported(self) -> list[dict]:
        return [t for t in self.list(statuses=CLOSED) if not t.get("reported_at")]

    def mark_seen(self, task_id: str) -> dict:
        """The owner read this task's detail or history. Idempotent — only the first call sets `seen_at`,
        which is what the Inbox contract's `to_review` (finished, not yet opened) keys off."""
        with locked(self.path):
            data = self._load()
            task = self._find(data, task_id)
            if not task.get("seen_at"):
                task["seen_at"] = _iso(self._clock())
                self._save(data)
            return dict(task)

    # -- the owner's side ----------------------------------------------------
    def reassign(self, task_id: str, bot: dict, routing: str = "") -> dict:
        with locked(self.path):
            data = self._load()
            self._sweep(data)
            task = self._find(data, task_id)
            if task["status"] != QUEUED:
                raise TaskError(f"Task {task_id} is {task['status']} — only a queued task can be given to "
                                "another bot.", "conflict")
            if task["bot"] == bot["id"]:
                raise TaskError(f"Task {task_id} is already {bot['name']}'s.", "conflict")
            waiting = sum(1 for t in data["tasks"] if t["bot"] == bot["id"] and t["status"] == QUEUED)
            if waiting >= MAX_QUEUED_PER_BOT:
                raise TaskError(f"{bot['name']} already has {waiting} tasks waiting.", "conflict")
            previous = task["bot_name"]
            task.update(bot=bot["id"], bot_name=bot["name"], how="explicit", routing=routing, owner="owner",
                        thread=thread_id(bot["id"], task["id"]))
            self._note(task, f"reassigned from {previous} to {bot['name']}")
            self._save(data)
            return dict(task)

    def cancel(self, task_id: str, by: str = "the owner") -> dict:
        with locked(self.path):
            data = self._load()
            self._sweep(data)
            task = self._find(data, task_id)
            if task["status"] != QUEUED:
                raise TaskError(f"Task {task_id} is {task['status']} — only a queued task can be cancelled.",
                                "conflict")
            self._close(task, FAILED, error=f"Cancelled by {by} before it started. Nothing ran.")
            self._save(data)
            return dict(task)

    def reopen(self, task_id: str, bot: dict) -> dict:
        """Respawn a `needs-rework` task as a fresh one for the same bot, carrying the prior
        result (or rework reason) along as context. The old task stays closed, marked with
        which new task replaced it; only a `needs-rework` task can be reopened."""
        with locked(self.path):
            data = self._load()
            task = self._find(data, task_id)
            if task["status"] != NEEDS_REWORK:
                raise TaskError(f"Task {task_id} is {task['status']} — only a needs-rework task can be "
                                "reopened.", "conflict")
            if task.get("reopened_as"):
                raise TaskError(f"Task {task_id} was already reopened as {task['reopened_as']}.", "conflict")
            context = (f"{task['text']}\n\n"
                      f"(This is a rework of task {task_id}. Its earlier answer did not meet the "
                      f"done-condition — {task.get('rework_reason') or 'no reason given'}. Its earlier "
                      f"answer was:\n{task.get('result') or '(no answer text)'}\nTry again, taking the "
                      "done-condition into account.)")
            now = self._clock()
            new_id = "t-" + _random.token_hex(4)
            fresh = {
                "id": new_id, "status": QUEUED,
                "bot": bot["id"], "bot_name": bot["name"],
                "title": title_of(context), "text": context,
                "owner": task["owner"], "by": task["by"], "how": task["how"], "routing": task["routing"],
                "door": task["door"], "origin_session": task.get("origin_session"),
                "thread": thread_id(bot["id"], new_id),
                "created_at": _iso(now), "created_epoch": now, "updated_at": _iso(now), "updated_epoch": now,
                "started_at": None, "finished_at": None,
                "runner": None, "approval_id": None, "approvals": [],
                "progress": [{"at": _iso(now), "note": f"queued for {bot['name']} (rework of {task_id})"}],
                "result": None, "error": None, "brain": None, "model": None, "turn_id": None,
                "tools_used": [], "total_tokens": None,
                "report": None, "reported_at": None, "seen_at": None,
                "warning_confirmed": task.get("warning_confirmed", False),
                "reasoning_level": task.get("reasoning_level"), "fast_mode": task.get("fast_mode"),
                "done_condition": task.get("done_condition"), "rework_reason": None,
                "reopened_from": task_id, "reopened_as": None,
            }
            data["tasks"].append(fresh)
            task["reopened_as"] = new_id
            self._note(task, f"reopened as {new_id}")
            self._save(data)
            return dict(fresh)

