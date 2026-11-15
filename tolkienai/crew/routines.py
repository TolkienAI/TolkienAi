"""Routines: tasks a bot is given on a schedule (bot-settings slice).

A routine is a bot, the words of a task, and when: every day at a time, on
some days of the week at a time, or every N hours. The crew loop checks for
due routines on each pass and hands each one to its bot exactly as the owner
would — `Crew.assign`, so the bot's access, the approval queue, the token
counter and the audit log all apply. A routine never confirms anything for the
owner: a bot on an abliterated brain cannot be run by a routine.

Times are the service machine's local time. A routine that came due while the
service was stopped runs once when it is back, then keeps its schedule — there
is no catching up on missed runs.

Stored in ~/.tolkienai/routines.json (mode 600): owner data, never in the repo.
"""

from __future__ import annotations

import re
import secrets as _random
import time
import unicodedata
from pathlib import Path

from .. import paths
from ..storage import locked, read_json, write_json

ID = re.compile(r"^r-[0-9a-f]{8}$")
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
KINDS = ("daily", "weekly", "hourly")
MAX_ROUTINES = 50
TEXT_MAX = 4_000
TITLE_MAX = 80
RUNS_KEPT = 10


class RoutineError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def clean_schedule(value: object) -> dict:
    if not isinstance(value, dict):
        raise RoutineError('The schedule is an object, e.g. {"kind": "daily", "at": "08:30"}.')
    kind = value.get("kind")
    if kind not in KINDS:
        raise RoutineError(f"The schedule's kind is one of: {', '.join(KINDS)}.")
    if kind == "hourly":
        hours = value.get("hours")
        if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= 24:
            raise RoutineError("An hourly routine runs every 1 to 24 hours: give `hours`.")
        return {"kind": kind, "hours": hours}
    at = str(value.get("at") or "")
    match = _TIME.match(at)
    if not match:
        raise RoutineError("Give the time as HH:MM on a 24-hour clock, e.g. 08:30.")
    at = f"{int(match.group(1)):02d}:{match.group(2)}"
    if kind == "daily":
        return {"kind": kind, "at": at}
    days = value.get("days")
    if not (isinstance(days, list) and days and all(d in DAYS for d in days)):
        raise RoutineError(f"A weekly routine needs its days: some of {', '.join(DAYS)}.")
    return {"kind": kind, "at": at, "days": [d for d in DAYS if d in days]}


def describe(schedule: dict) -> str:
    if schedule["kind"] == "hourly":
        return "every hour" if schedule["hours"] == 1 else f"every {schedule['hours']} hours"
    if schedule["kind"] == "daily":
        return f"every day at {schedule['at']}"
    days = schedule["days"]
    words = "weekdays" if days == list(DAYS[:5]) else "weekends" if days == list(DAYS[5:]) else \
        ", ".join(d.capitalize() for d in days)
    return f"{words} at {schedule['at']}"


def next_run(schedule: dict, after: float) -> float:
    """The first time strictly after `after` that the schedule names (local time)."""
    if schedule["kind"] == "hourly":
        return after + schedule["hours"] * 3600
    hour, minute = (int(x) for x in schedule["at"].split(":"))
    t = time.localtime(after)
    for offset in range(0, 9):
        when = time.mktime((t.tm_year, t.tm_mon, t.tm_mday + offset, hour, minute, 0, 0, 0, -1))
        if when <= after:
            continue
        if schedule["kind"] == "daily" or DAYS[time.localtime(when).tm_wday] in schedule["days"]:
            return when
    return after + 7 * 86400                     # unreachable for a valid schedule


class RoutineStore:
    def __init__(self, path: Path | None = None, clock=time.time):
        self.path = Path(path) if path else paths.routines_file()
        self.clock = clock

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if not isinstance(data, dict) or not isinstance(data.get("routines"), list):
            data = {"version": 1, "note": "TolkienAI routines: tasks the crew runs on a schedule.", "routines": []}
        return data

    def _save(self, data: dict) -> None:
        paths.ensure_private_dir(self.path.parent)
        write_json(self.path, data)

    @staticmethod
    def view(routine: dict) -> dict:
        out = {k: routine.get(k) for k in ("id", "bot", "title", "text", "schedule", "enabled", "session_id",
                                           "created_at", "updated_at", "runs", "last_task_id", "last_error")}
        out["when"] = describe(routine["schedule"])
        out["next_run_at"] = _iso(routine.get("next_run_epoch")) if routine.get("enabled") else None
        out["last_run_at"] = _iso(routine.get("last_run_epoch"))
        out["history"] = list(routine.get("history") or [])[-RUNS_KEPT:]
        return out

    def list(self, bot: str | None = None) -> list[dict]:
        with locked(self.path):
            data = self._load()
        return [self.view(r) for r in data["routines"] if bot is None or r.get("bot") == bot]

    def get(self, routine_id: str) -> dict:
        found = next((r for r in self.list() if r["id"] == routine_id), None)
        if found is None:
            raise RoutineError(f"There is no routine {routine_id}.", "not_found")
        return found

    def add(self, *, bot: str, text: object, schedule: object, title: object = "", enabled: bool = True,
            session_id: str | None = None) -> dict:
        if not isinstance(text, str) or not text.strip():
            raise RoutineError("A routine needs its task: what the bot should do each time.")
        body = "".join(ch for ch in text.strip() if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
        if len(body) > TEXT_MAX:
            raise RoutineError(f"The task is too long ({len(body):,} characters; at most {TEXT_MAX:,}).")
        if title is not None and not isinstance(title, str):
            raise RoutineError("`title` must be text.")
        name = " ".join(str(title or "").split())[:TITLE_MAX] or " ".join(body.split())[:60]
        when = clean_schedule(schedule)
        now = self.clock()
        with locked(self.path):
            data = self._load()
            if len(data["routines"]) >= MAX_ROUTINES:
                raise RoutineError(f"There are already {MAX_ROUTINES} routines. Delete one first.", "conflict")
            routine = {"id": "r-" + _random.token_hex(4), "bot": bot, "title": name, "text": body,
                       "schedule": when, "enabled": bool(enabled), "session_id": session_id,
                       "created_at": _iso(now), "updated_at": _iso(now), "next_run_epoch": next_run(when, now),
                       "last_run_epoch": None, "runs": 0, "last_task_id": None, "last_error": None, "history": []}
            data["routines"].append(routine)
            self._save(data)
        return self.view(routine)

    def set_enabled(self, routine_id: str, enabled: bool) -> dict:
        now = self.clock()
        with locked(self.path):
            data = self._load()
            routine = next((r for r in data["routines"] if r["id"] == routine_id), None)
            if routine is None:
                raise RoutineError(f"There is no routine {routine_id}.", "not_found")
            if enabled and not routine["enabled"]:
                routine["next_run_epoch"] = next_run(routine["schedule"], now)   # from now on, no catching up
            routine["enabled"] = bool(enabled)
            routine["updated_at"] = _iso(now)
            self._save(data)
        return self.view(routine)

    def delete(self, routine_id: str) -> dict:
        with locked(self.path):
            data = self._load()
            routine = next((r for r in data["routines"] if r["id"] == routine_id), None)
            if routine is None:
                raise RoutineError(f"There is no routine {routine_id}.", "not_found")
            data["routines"].remove(routine)
            self._save(data)
        return self.view(routine)

    def claim_due(self) -> list[dict]:
        """The routines due now, each moved on to its next run before it is handed out — so a routine
        is never started twice for the same time, even if handing it over then fails."""
        now = self.clock()
        due = []
        with locked(self.path):
            data = self._load()
            for routine in data["routines"]:
                if routine.get("enabled") and (routine.get("next_run_epoch") or 0) <= now:
                    routine["last_run_epoch"] = now
                    routine["next_run_epoch"] = next_run(routine["schedule"], now)
                    routine["runs"] = int(routine.get("runs") or 0) + 1
                    due.append(dict(routine))
            if due:
                self._save(data)
        return due

    def ran(self, routine_id: str, *, task_id: str | None = None, error: str | None = None) -> None:
        with locked(self.path):
            data = self._load()
            routine = next((r for r in data["routines"] if r["id"] == routine_id), None)
            if routine is None:
                return
            routine["last_task_id"] = task_id or routine.get("last_task_id")
            routine["last_error"] = error[:400] if error else None
            history = list(routine.get("history") or [])
            history.append({"at": _iso(self.clock()), "task_id": task_id, "error": error[:400] if error else None})
            routine["history"] = history[-RUNS_KEPT:]
            self._save(data)

    def forget_bot(self, bot: str) -> int:
        with locked(self.path):
            data = self._load()
            keep = [r for r in data["routines"] if r.get("bot") != bot]
            gone = len(data["routines"]) - len(keep)
            if gone:
                data["routines"] = keep
                self._save(data)
        return gone
