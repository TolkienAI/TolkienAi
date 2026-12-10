"""The chief's side of the crew: pick a bot, hand the task over, report back.

Routing — the chief always says which bot got the task, and why:
  * explicit: the owner named the bot ("ask Wren to draft the post", "@wren …",
    an assignment from the app or `tolkienai task assign --bot wren …`);
  * role match: the owner named no one, so the chief compares the words of the
    task with each bot's role and picks the closest. It is a plain word match —
    no brain is asked, so routing costs no tokens and gives the same answer
    every time. If no role fits, the chief keeps the task and says so.

Working — a bot's task is one `Agent.turn` taken as that bot: its prompt, only
its tools, its own bucket in the token counter. Everything else is the chief's
own path, unchanged: the STRICT allowlist, the approval queue (the task shows
`waiting-review` while it waits for the owner), the sandbox, the audit log.
One task at a time per bot; the rest wait in the order they were given.

Reporting — when a task ends, the chief writes the report: who did it, the
result (or exactly why it failed), and what it cost. The report is kept on the
task, written into the conversation that asked, and handed to whichever door
is listening. Writing it calls no brain: the bot's words are passed on as they
are, never paraphrased.

Settings (bot-settings slice) — each bot's own files (settings.py): its soul,
MEMORY.md, topic notes and skills reach its turns through `Agent.standing`;
each answered turn adds a line to its daily log through `Agent.after_turn`;
its Access settings are checked when work is handed to it; its "ask me first"
tools go with its turn to the gate; and its routines (routines.py) are handed
out by the crew loop like any other task.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Callable, NamedTuple

from .. import logs
from ..agent import BotContext
from ..audit import AuditError
from ..brains import BrainError
from ..safety import BrainBlocked
from ..sessions import SessionError, new_session_id
from ..storage import StorageError
from ..usage import bot_buckets, zero_bucket
from . import tasks as T
from .bots import (CHIEF_ID, CHIEF_NAME, TOOL_NAMES, BotStore, can_use, parse_tools, tools_words,
                   abilities_state)
from ..router import RoomStore, extract as extract_messages, route_message
from .routines import RoutineError, RoutineStore
from .settings import BotFiles, SettingsError, default_settings
from .tasks import TaskError, TaskStore

log = logs.get("crew")

DOOR = "crew"                       # the door a bot's turn is taken through (config: doors.crew)
REPORT_KIND = "crew_report"
MAX_CONSULT_CHARS = 4000            # a consult is a question, not a task brief

_STOP = frozenset("""
a an and are as at be been but by can could did do does for from get give had has have her him his how
into its just let like make may more most much need needs not now off one our out over own please put
some such than that the their them then there these they this those through too under use using very
want wants was were what when where which who why will with would you your about after all also any
stuff thing things work works task tasks job jobs bot bots help helps
""".split())
_WORD = re.compile(r"[a-z0-9]+")
_ASK = re.compile(r"^(?:please\s+|pls\s+)?(?:ask|tell|have|get)\s+@?", re.I)
_DELEGATE = re.compile(r"^(?:/task\s+|(?:assign|delegate)(?:\s+this)?\s*:\s*)(.+)$", re.I | re.S)


class CrewError(Exception):
    """The crew could not do what was asked. `code` is the API's machine code."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


class WarningNeeded(CrewError):
    """The bot's brain is an abliterated one: the owner must see the warning and
    confirm before the task is even queued. Nothing was sent anywhere."""

    def __init__(self, message: str, warning: str):
        super().__init__(message, "brain_blocked")
        self.warning = warning


class Routed(NamedTuple):
    bot: dict
    text: str       # the task itself, without the "ask Wren to" in front
    how: str        # explicit | role-match
    why: str        # the chief's words on why this bot


def _stem(word: str) -> str:
    for tail in ("ing", "ers", "er", "ed", "es", "s"):
        if word.endswith(tail) and len(word) - len(tail) >= 3:
            return word[: -len(tail)]
    return word


def _words(text: str) -> dict[str, str]:
    """The words of a text that carry meaning: {stem: the word as written}."""
    out: dict[str, str] = {}
    for word in _WORD.findall(str(text).lower()):
        if (len(word) >= 3 or word.isdigit()) and word not in _STOP:
            out.setdefault(_stem(word), word)
    return out


_DONE_CONDITION_LINE = re.compile(r"^DONE-CONDITION:\s*(PASS|FAIL)\b\s*(?:[—:-]\s*(.*))?$", re.IGNORECASE)


def _self_attestation(answer: str) -> tuple[bool, str | None]:
    """Read the bot's own `DONE-CONDITION: PASS|FAIL — reason` line, bottom-up (its last line is
    the attestation; anything after it would be a mistake, not a second verdict). No line, or a
    FAIL, counts as not passed — never a silent pass on a missing self-check."""
    for line in reversed(str(answer or "").strip().splitlines()):
        match = _DONE_CONDITION_LINE.match(line.strip())
        if match:
            verdict, reason = match.group(1).upper(), (match.group(2) or "").strip()
            if verdict == "PASS":
                return True, None
            return False, reason or "the bot marked its own answer FAIL against the done-condition"
        if line.strip():
            break         # the last non-empty line wasn't the attestation — stop, don't search further back
    return False, "the answer had no DONE-CONDITION line to check"


class CrewDoor:
    """The door a bot's turn is taken through. It has no screen of its own, so:
    an abliterated brain's warning must have been confirmed when the task was
    assigned (else the turn is refused, as on any door that cannot show it), and
    an approval request is surfaced by moving the task to `waiting-review` —
    the queue itself is what every real door shows."""

    name = DOOR

    def __init__(self, crew: "Crew", task: dict):
        self.crew, self.task_id = crew, task["id"]
        self.confirmed = bool(task.get("warning_confirmed"))

    def confirm(self, text: str) -> bool:
        return self.confirmed

    def remind(self, text: str, switch_options: list[str]) -> str | None:
        self.crew._progress(self.task_id, text)      # never switches brain on its own
        return None

    def approval_needed(self, request: dict) -> None:
        task = self.crew.tasks.waiting(self.task_id, request["id"], str(request.get("action", ""))[:200])
        self.crew._emit("waiting-review", task, f"needs your yes/no ({request['id']}): {request.get('action')}")

    def approval_closed(self, request: dict) -> None:
        word = {"running": "approved — running it once", "denied": "denied — nothing ran",
                "expired": "no answer in time, which counts as no — nothing ran"}.get(
                    request["status"], f"{request['status']} — nothing ran")
        task = self.crew.tasks.resumed(self.task_id, request["id"], word)
        self.crew._emit("progress", task, f"{request['id']}: {word}")


class Crew:
    def __init__(self, agent, bots: BotStore | None = None, tasks: TaskStore | None = None,
                 files: BotFiles | None = None, routines: RoutineStore | None = None):
        self.agent = agent
        self.cfg = agent.cfg.get("crew") or {}
        self.bots = bots or BotStore(brains=list(agent.brains))
        self.tasks = tasks or TaskStore()
        # Beside bots.json: ~/.tolkienai/bots/<id>/ and ~/.tolkienai/routines.json in the service.
        self.files = files or BotFiles(self.bots.path.parent / "bots")
        # Wired to the router's cooldown state so a `limit_reset` routine waits for the real reset
        # instead of firing on its first check; an injected `routines` keeps whatever it was built with.
        self.routines = routines or RoutineStore(self.bots.path.parent / "routines.json", clock=self.tasks.now,
                                                 limit_active=self._limit_active)
        self.rooms = RoomStore(self.bots.path.parent / "rooms.json")      # group chats: Auto or manual, led by the chief
        self.audit = agent.tools.audit
        self.listeners: list[Callable[[str, dict, str], None]] = []   # (event, task, text)
        self._wake = threading.Event()
        # The crew owns each bot's files, so it is what tells every turn — any door's — about them.
        agent.standing = self.standing
        agent.after_turn = self.after_turn
        agent.chief_prefs = self.chief_prefs         # what the owner set for the chief: brain, tools, ask-first

    # ------------------------------------------------------- a bot's own files
    def standing(self, bot_id: str | None, text: str, narrowed: bool) -> tuple[str, dict]:
        """(soul, notes and skills) for one turn. A bot's soul is already in its own prompt (its
        personality); the chief's is added here, to every door's turns."""
        ident = bot_id or CHIEF_ID
        chief = {} if narrowed else (self.bots.find(CHIEF_ID) or {})
        soul = chief.get("personality", "")
        if chief and chief.get("name") and chief["name"] != CHIEF_NAME:
            # The owner renamed the chief: it answers to that name (TolkienAI stays the app's name).
            named = f"The owner calls you {chief['name']}."
            soul = named + "\n\n" + soul if soul else named
        try:
            context = self.files.prompt_context(ident, text)
        except (SettingsError, StorageError, OSError) as exc:     # notes that cannot be read never cost the soul
            log.warning("notes_unreadable", extra={"bot": ident, "error": str(exc)[:300]})
            context = {}
        return soul, context

    def chief_prefs(self) -> dict:
        """What the owner chose for the chief, read fresh each turn: `brain` (None = the service's default),
        `tools` (None = every tool, no narrowing) and `ask_first` (tools whose every use is put to the owner)."""
        chief = self.bots.find(CHIEF_ID) or {}
        listed = chief.get("tools")
        tools = frozenset(TOOL_NAMES if listed is None else listed)      # [] is chat-only, not "all"
        narrowed = None if tools == frozenset(TOOL_NAMES) else tools
        try:
            ask = frozenset(self.files.settings(CHIEF_ID)["permissions"]["ask_first"])
        except (SettingsError, StorageError, OSError) as exc:      # unreadable settings never stop the chief
            log.warning("chief_settings_unreadable", extra={"error": str(exc)[:300]})
            ask = frozenset()
        return {"brain": chief.get("brain"), "tools": narrowed, "ask_first": ask & tools}

    def after_turn(self, bot_id: str | None, record: dict) -> None:
        """One line in the bot's daily log for each answered turn: what was asked, how it ended, what it cost."""
        if record.get("private"):
            what = f"private Q&A ({record.get('door')}) — not kept"
        else:
            words = " ".join(str(record.get("text") or "").split())
            asked = f"“{words[:120]}{'…' if len(words) > 120 else ''}”"
            what = (f"task {record['task_id']} — {asked}" if record.get("task_id")
                    else f"chat ({record.get('door')}) — {asked}")
        line = f"{what} → {record.get('status')} · {record.get('brain')} · {int(record.get('total_tokens') or 0):,} tok"
        tools = record.get("tools") or []
        if tools:
            line += " · tools: " + ", ".join(tools[:6])
        self.files.append_log(bot_id or CHIEF_ID, line)

    def _accepts(self, bot: dict, door: str, by: str) -> bool:
        try:
            self.check_access(bot, door, by)
            return True
        except CrewError:
            return False

    def check_access(self, bot: dict, door: str, by: str) -> None:
        """Who may give a bot work: the team's sharing list first (is this device's person allowed to use the
        bot at all?), then the bot's Access settings — which doors may hand it work, and which paired devices."""
        self._check_sharing(bot, by)
        if bot["is_chief"]:
            return
        try:
            access = self.files.settings(bot["id"])["access"]
        except (SettingsError, StorageError) as exc:
            raise CrewError(f"{bot['name']}'s settings could not be read, so nothing was queued: {exc}",
                            "conflict") from None
        if door in access["doors"] and not access["doors"][door]:
            raise CrewError(f"{bot['name']} does not take work through the {door} door (its Access settings). "
                            "Nothing was queued.", "forbidden")
        devices = access["devices"]
        if devices is not None and by.startswith("node:") and by[5:] not in devices:
            raise CrewError(f"This device is not one of the devices allowed to give {bot['name']} work "
                            "(its Access settings). Nothing was queued.", "forbidden")

    def _check_sharing(self, bot: dict, by: str) -> None:
        """Team bots: a paired device linked to a team member may use only the bots shared with that member.
        Anything else — the CLI, routines, the owner's devices, devices the team does not know — is the owner's."""
        if not by.startswith("node:"):
            return
        from ..team.people import TeamStore          # imported here: the team package imports the crew
        store = TeamStore(self.bots.path.parent)
        if not store.exists():
            return
        kind, person = store.identity(by[5:])
        if kind == "removed" or not can_use(bot, person):
            raise CrewError("That bot isn't shared with you. Nothing was queued.", "forbidden")

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    @property
    def owner(self) -> str:
        return self.agent.cfg["owner"]["name"]

    # ------------------------------------------------------------------ bots
    def add_bot(self, *, by: str, **fields) -> dict:
        if "tools" not in fields:
            # #53: a new bot's tool default is gated on the owner's first-run walkthrough -- chat-only
            # until it is marked done, then the basic read-only abilities (the web family) turn on. Giving
            # `tools` explicitly (API, CLI, a test) always wins over this default.
            from ..owner_settings import OwnerSettings
            from .bots import BASIC_ABILITIES
            done = OwnerSettings(self.bots.path.parent).all()["walkthrough"]["completed"]
            fields["tools"] = list(BASIC_ABILITIES) if done else []
        bot = self.bots.add(**fields)
        try:
            self.audit.write("bot_created", bot=bot["id"], name=bot["name"], role=bot["role"],
                             brain=bot["brain"] or "default", tools=bot["tools"], decided_by=by)
        except AuditError:
            self.bots.remove(bot["id"])               # nothing changes unlogged
            raise
        log.info("bot_created", extra={"bot": bot["id"], "by": by})
        return bot

    def edit_bot(self, ref: str, changes: dict, *, by: str) -> tuple[dict, list[str]]:
        before = self.bots.get(ref)
        bot, changed = self.bots.edit(ref, changes)
        if changed:
            try:
                self.audit.write("bot_edited", bot=bot["id"], name=bot["name"], changed=changed,
                                 brain=bot["brain"] or "default", tools=bot["tools"],
                                 tools_before=before["tools"] if "tools" in changed else None, decided_by=by)
            except AuditError:
                # Nothing changes unlogged — least of all which tools a bot may use.
                self.bots.edit(bot["id"], {key: before[key] for key in changed})
                raise
            log.info("bot_edited", extra={"bot": bot["id"], "changed": changed, "by": by})
        return bot, changed

    def remove_bot(self, ref: str, *, by: str) -> dict:
        bot = self.bots.get(ref)
        open_tasks = self.tasks.list(bot=bot["id"], statuses=T.OPEN)
        if open_tasks and not bot["is_chief"]:
            raise CrewError(f"{bot['name']} still has {len(open_tasks)} task(s) queued or running. Let them "
                            "finish, or cancel / reassign the queued ones first (tolkienai task list).", "conflict")
        self.audit.write("bot_removed", bot=bot["id"], name=bot["name"], decided_by=by)
        removed = self.bots.remove(ref)
        # Its own files are set aside and its routines dropped, so a new bot with the same name starts clean.
        try:
            aside = self.files.retire(removed["id"])
            dropped = self.routines.forget_bot(removed["id"])
            if aside or dropped:
                self.audit.write("bot_files_retired", bot=removed["id"], moved_to=aside, routines_dropped=dropped,
                                 decided_by=by)
        except (OSError, SettingsError, StorageError, AuditError) as exc:
            log.error("bot_files_not_retired", extra={"bot": removed["id"], "error": str(exc)[:300]})
        log.info("bot_removed", extra={"bot": removed["id"], "by": by})
        return removed

    def brain_for(self, bot: dict):
        """The brain a bot's task will run on: its own preference, else the chief's default."""
        name = bot.get("brain") or self.agent.default_brain
        if name not in self.agent.brains:
            raise CrewError(f"{bot['name']} prefers the {name!r} brain, which is not available here "
                            f"(available: {', '.join(self.agent.brains) or 'none'}). Change its brain "
                            f"(tolkienai bot edit {bot['id']} --brain default) or switch that brain on.", "conflict")
        return self.agent.brains[name]

    def _limit_active(self, brain: str | None) -> bool:
        """For a `limit_reset` routine: is the limit it is waiting on still active? `brain=None` is the
        engine's own limit (the chief's default brain); a named brain checks that provider. Reads the
        router's cooldown state (a query only -- this never changes which brain gets picked)."""
        pid = brain or self.agent.default_brain
        return self.agent.router.limited(pid) is not None

    # ------------------------------------------------- rooms and extraction (the decision layer)
    def room_message(self, room_id: str, text: str, *, by: str = "owner", door: str = "cli") -> dict:
        """A message in a room. Says who answers, and why. A bot that is picked (named, /task, or Auto) gets the
        message as a task, like any other hand-over; when the lead answers, nothing is queued: the door runs its
        normal chief turn. Never fails because the decision model is down: the lead answers."""
        room = self.rooms.get(room_id)
        text = str(text or "").strip()
        if not text:
            raise CrewError("Nothing to say: the message is empty.")
        decision = route_message(room, text, self, self.agent.decision)
        out = {"room": room["id"], "mode": room["mode"], "answered_by": decision["bot"],
               "name": decision["name"], "how": decision["how"], "why": decision["why"], "task": None}
        if decision["how"] != "lead":
            how = "explicit" if decision["how"] == "mention" else "role-match"
            task, said = self.assign(decision["text"], bot=decision["bot"], by=by, door=door, how=how,
                                     why=f"in room {room['name']}: {decision['why']}")
            out.update(task=task, said=said)
        try:
            self.audit.write("room_message_routed", room=room["id"], mode=room["mode"], answered_by=decision["bot"],
                             how=decision["how"], why=decision["why"], decided_by=by, text_chars=len(text))
        except AuditError as exc:
            log.error("room_audit_unavailable", extra={"error": str(exc)[:200]})
        return out

    def tasks_from_message(self, source, *, create: bool = False, by: str = "owner", door: str = "cli",
                           min_confidence: float = 0.6) -> dict:
        """Extraction's first consumer: pull the tasks (and the dates that go with them) out of a message or a
        conversation. By default it only SHOWS what it found. With `create`, each task read with at least
        `min_confidence` becomes a real task, routed by the chief like any other; anything less sure stays a
        suggestion. Nothing is created when the decision model is off."""
        found = extract_messages(self.agent.decision, source, kinds=("task", "date"))
        out = {"ok": found["ok"], "items": found["items"], "created": [], "skipped": [], "note": found["note"]}
        if not (create and found["ok"]):
            return out
        for item in found["items"]:
            if item["kind"] != "task":
                continue
            if item["confidence"] < min_confidence:
                out["skipped"].append({"value": item["value"], "why": f"not sure enough ({item['confidence']})"})
                continue
            try:
                task, said = self.assign(item["value"], by=by, door=door)
            except (CrewError, TaskError, BrainError, AuditError) as exc:
                out["skipped"].append({"value": item["value"], "why": str(exc)[:200]})
                continue
            out["created"].append({"task": task, "said": said, "from": item["source"]})
        return out

    # --------------------------------------------------------------- routing
    def pick(self, text: str, door: str = "", by: str = "") -> tuple[dict, str]:
        """Role match: the bot whose role shares the most words with the task.
        Returns (bot, the chief's words on why). No fit -> the chief itself.
        A bot whose Access settings would refuse this door or device is not picked."""
        roster = [b for b in self.bots.list() if b["is_chief"] or self._accepts(b, door, by)]
        wanted = _words(text)
        load = {b["id"]: 0 for b in roster}
        for task in self.tasks.list(statuses=T.OPEN):
            if task["bot"] in load:
                load[task["bot"]] += 1
        best: tuple[int, int, int] | None = None
        choice, matched = None, []
        for index, bot in enumerate(roster[1:]):
            role_stems = set(wanted) & set(_words(bot["role"]))
            other_stems = (set(wanted) & (set(_words(bot.get("group", ""))) | set(_words(bot["name"])))) - role_stems
            role_hits = sorted(wanted[stem] for stem in role_stems)
            other_hits = sorted(wanted[stem] for stem in other_stems)
            score = 2 * len(role_hits) + len(other_hits)    # the role counts double; name and group break ties
            if score and (best is None or (score, -load[bot["id"]], -index) > best):
                best, choice, matched = (score, -load[bot["id"]], -index), bot, role_hits + other_hits
        if choice is None:
            return roster[0], "no bot's role matches this task, so I am keeping it myself"
        words = ", ".join(f'"{w}"' for w in matched[:6])
        return choice, f"its role (\"{choice['role'] or choice['name']}\") matches {words}"

    def parse(self, text: str) -> Routed | None:
        """Is this chat message handing work to the crew? None means it is just
        a message for the chief. Recognised, and nothing else:
          ask|tell|have|get <bot> [to] …     @<bot> …     <bot>: …   <bot>, …
          /task …      assign: …      delegate: …        (the chief picks by role)"""
        message = str(text or "").strip()
        if not message or not self.enabled:
            return None
        delegated = _DELEGATE.match(message)
        if delegated and delegated.group(1).strip():
            bot, why = self.pick(delegated.group(1))
            return Routed(bot, delegated.group(1).strip(), "role-match", why)
        bots = [b for b in self.bots.list() if not b["is_chief"]]
        if not bots:
            return None
        names = sorted({(n.casefold(), b["id"]) for b in bots for n in (b["name"], b["id"])},
                       key=lambda pair: -len(pair[0]))
        by_id = {b["id"]: b for b in bots}
        asked = _ASK.match(message)
        at = message.startswith("@")
        rest = message[asked.end():] if asked else message.lstrip("@")
        folded = rest.casefold()
        for name, bot_id in names:
            if not folded.startswith(name):
                continue
            tail = rest[len(name):]
            if tail[:1].isalnum() or tail[:1] in "_-'’":
                continue                              # "Wrenfield", "Wren's" — not the bot
            if not (asked or at) and tail[:1] not in (",", ":"):
                continue                              # a bare name only counts as "Wren, …" / "Wren: …"
            job = re.sub(r"^[\s,:]*(?:to\s+)?", "", tail, count=1, flags=re.I).strip()
            if not job:
                return None
            return Routed(by_id[bot_id], job, "explicit", "you named it")
        return None

    # ------------------------------------------------------------ assignment
    def assign(self, text: str, *, bot: str | dict | None = None, by: str = "owner", door: str = "cli",
               origin_session: str | None = None, thread: str | None = None, confirm_warning: bool = False,
               how: str | None = None, why: str | None = None, reasoning_level: str | None = None,
               fast_mode: bool | None = None, done_condition: str | None = None) -> tuple[dict, str]:
        """Queue a task for one bot. Returns (the task, what the chief says about it).
        `bot=None` lets the chief pick by role match."""
        if not self.enabled:
            raise CrewError("The crew is switched off in the settings (crew.enabled).", "conflict")
        if bot is None:
            record, why = self.pick(text, door, by)
            how = "role-match"
        else:
            record = bot if isinstance(bot, dict) else self.bots.get(bot)
            how, why = how or "explicit", why or "you named it"
        self.check_access(record, door, by)
        brain = self.brain_for(record)
        delegation = self._delegation(text, record, brain)
        if delegation and delegation.get("text"):
            text = delegation.pop("text")         # an explicit "#route" tag is not part of the task
        if brain.kind == "abliterated" and not confirm_warning:
            warning = self.agent.cfg["abliterated_warning"]["full_text"]
            raise WarningNeeded(f"{record['name']} runs on an abliterated brain ({brain.name}) — not confirmed, "
                                "so nothing was queued or sent.", warning)
        if thread:
            mine = [t for t in self.tasks.list(bot=record["id"]) if t["thread"] == thread]
            if not mine:
                raise CrewError(f"{record['name']} has no thread {thread!r}.", "not_found")
        task = self.tasks.add(bot=record, text=text, by=by, how=how, routing=why, door=door,
                              origin_session=origin_session, thread=thread,
                              warning_confirmed=brain.kind == "abliterated" and bool(confirm_warning),
                              delegation=delegation, reasoning_level=reasoning_level, fast_mode=fast_mode,
                              done_condition=done_condition)
        try:
            self.audit.write("task_assigned", task_id=task["id"], bot=record["id"], title=task["title"],
                             how=how, why=why, decided_by=by, door=door, session=task["thread"],
                             brain=brain.name, text_chars=len(task["text"]))
        except AuditError:
            self.tasks.cancel(task["id"], by="the system (the audit log could not be written)")
            raise
        log.info("task_assigned", extra={"task": task["id"], "bot": record["id"], "how": how, "door": door})
        self._wake.set()
        return task, self._statement(task, record, brain)

    # ------------------------------------------------------------- consult-only (item #1)
    def consult(self, bot_ref: str, question: str, *, by: str = "owner", door: str = "cli") -> dict:
        """Ask a teammate for advice and get its answer back, with nothing queued: no task, no
        assignment, no `waiting` state. The exchange is not written into any conversation and is
        never reported -- it is a read, not work handed over. A bot on an abliterated brain is not
        consulted this way (its warning needs a real task to confirm against); and the answer runs
        with no tools, so a consult can never itself trigger an approval and block on it."""
        if not self.enabled:
            raise CrewError("The crew is switched off in the settings (crew.enabled).", "conflict")
        question = str(question or "").strip()
        if not question:
            raise CrewError("Nothing to ask: the question is empty.")
        if len(question) > MAX_CONSULT_CHARS:
            raise CrewError(f"That question is longer than {MAX_CONSULT_CHARS:,} characters. A consult is "
                            "a quick question, not a task brief.", "bad_request")
        bot = self.bots.get(bot_ref)
        self.check_access(bot, door, by)
        brain = self.brain_for(bot)
        if brain.kind == "abliterated":
            raise CrewError(f"{bot['name']} runs on an abliterated brain; that needs a real task so the "
                            "warning can be shown and confirmed, not a consult.", "conflict")
        ask_first = frozenset() if bot["is_chief"] else \
            frozenset(self.files.settings(bot["id"])["permissions"]["ask_first"]) & frozenset(bot["tools"])
        context = BotContext(id=bot["id"], name=bot["name"], role=bot["role"], personality=bot["personality"],
                             tools=frozenset(bot["tools"]), is_chief=bot["is_chief"], ask_first=ask_first)
        session_id = new_session_id("consult", bot["id"])
        self.audit.write("consult_asked", bot=bot["id"], asked_by=by, door=door, chars=len(question))
        try:
            result = self.agent.turn(session_id=session_id, text=question, brain=brain.name, door=None,
                                     door_name=DOOR, turn_id=f"consult-{session_id}", bot=context, no_tools=True)
        finally:
            try:
                self.agent.sessions.delete(session_id)   # a consult leaves no conversation behind
            except SessionError:
                pass
        try:
            self.audit.write("consult_answered", bot=bot["id"], asked_by=by, door=door,
                             chars=len(result.text or ""))
        except AuditError:
            pass
        log.info("consult", extra={"bot": bot["id"], "by": by})
        return {"bot": bot["id"], "name": bot["name"], "question": question, "answer": result.text}

    def handoff(self, routed: Routed, *, session_id: str, door: str, by: str = "owner",
                confirm_warning: bool = False) -> tuple[dict, str]:
        """A chat message that hands work to a bot (see `parse`): queue the task,
        and write the exchange — the owner's words and the chief's answer naming
        the bot — into that conversation, where the report will follow it."""
        session = self.agent.sessions.load(session_id, door=door, domain="private")
        task, said = self.assign(routed.text, bot=routed.bot, by=by, door=door, origin_session=session_id,
                                 confirm_warning=confirm_warning, how=routed.how, why=routed.why)
        original = routed.text if routed.how == "role-match" else f"@{routed.bot['name']} {routed.text}"
        self.agent.sessions.append_turn(session, turn_id=f"handoff-{task['id']}", brain=CHIEF_ID,
                                        user_text=original, reply_text=said, status="complete")
        return task, said

    def _delegation(self, text: str, bot: dict, brain) -> dict | None:
        """Advanced Delegation (a plugin): the model route and/or profile the chief picks for this task.
        None when the plugin is off or nothing applies — then routing is the plain word-match above.
        A bot on an abliterated brain is never re-routed: its warning stays the owner's to confirm."""
        planner = getattr(self.agent, "delegation", None)
        if planner is None or brain.kind == "abliterated":
            return None
        try:
            return planner(text, bot)
        except Exception as exc:                  # a bad routing table never stops a task being queued
            log.error("delegation_failed", extra={"bot": bot["id"], "error": str(exc)[:300]})
            return None

    def _statement(self, task: dict, bot: dict, brain) -> str:
        """What the chief says when it hands a task over. It always names the bot."""
        if bot["is_chief"]:
            said = (f"I am keeping this one myself — {task['routing']}." if task["how"] == "role-match"
                    else "I am taking this one myself.")
        elif task["how"] == "role-match":
            said = f"I picked {bot['name']} for this: {task['routing']}."
        else:
            said = f"Handing this to {bot['name']}."
        plan = task.get("delegation") or {}
        if plan.get("route"):
            said += f" Model route: {plan['route']} (the {plan['brain']} brain) — {plan.get('route_why', '')}.".replace(
                " — .", ".")
        if plan.get("profile"):
            said += f" Profile: {plan['profile']} — {plan.get('profile_why', '')}.".replace(" — .", ".")
        said += f" Task {task['id']}."
        ahead = [t for t in self.tasks.list(bot=bot["id"], statuses=T.OPEN) if t["id"] != task["id"]]
        if ahead:
            said += f" {bot['name']} has {len(ahead)} task(s) ahead of it, and works one at a time."
        pricing = brain.pricing or {}
        if pricing.get("input_per_mtok_usd") or pricing.get("output_per_mtok_usd"):
            said += f" Note: the {brain.name} brain is metered — this task costs money; the counter tracks it."
        return said + " I will report back when it is done."

    def reassign(self, task_id: str, bot_ref: str, *, by: str) -> tuple[dict, str]:
        bot = self.bots.get(bot_ref)
        before = self.tasks.get(task_id)
        brain = self.brain_for(bot)
        if brain.kind == "abliterated":
            raise CrewError(f"{bot['name']} runs on an abliterated brain; assign the task to it directly so the "
                            "warning can be shown and confirmed.", "conflict")
        task = self.tasks.reassign(task_id, bot, routing="you moved it")
        self.audit.write("task_reassigned", task_id=task_id, bot=bot["id"], from_bot=before["bot"],
                         title=task["title"], decided_by=by)
        self._wake.set()
        return task, f"Moved task {task_id} from {before['bot_name']} to {bot['name']}. I will report back."

    def cancel(self, task_id: str, *, by: str) -> dict:
        task = self.tasks.cancel(task_id)
        self.audit.write("task_cancelled", task_id=task_id, bot=task["bot"], title=task["title"], decided_by=by)
        self.report(task)
        return self.tasks.get(task_id)

    def rework(self, task_id: str, *, by: str) -> tuple[dict, str]:
        """Send a `needs-rework` task back for another try, for the same bot, with its earlier
        answer carried along as context."""
        before = self.tasks.get(task_id)
        bot = self.bots.find(before["bot"])
        if bot is None:
            raise CrewError(f"The bot {before['bot_name']} was removed before this could be reopened.")
        task = self.tasks.reopen(task_id, bot)
        self.audit.write("task_reopened", task_id=task["id"], bot=bot["id"], from_task=task_id,
                         title=task["title"], decided_by=by)
        self._wake.set()
        return task, f"Reopened task {task_id} as {task['id']} for {bot['name']}. I will report back."

    # --------------------------------------------------------------- working
    def _emit(self, event: str, task: dict, text: str) -> None:
        for listener in list(self.listeners):
            try:
                listener(event, task, text)
            except Exception:
                pass      # a door that cannot show progress changes nothing about the task

    def _progress(self, task_id: str, note: str) -> None:
        try:
            self._emit("progress", self.tasks.progress(task_id, note), note)
        except (TaskError, StorageError):
            pass

    def work(self, task: dict) -> dict:
        """Work one claimed task to its end, then report it. Never raises for a
        task that merely failed: the failure is the task's result."""
        task_id = task["id"]
        started = time.monotonic()
        status, fields = T.FAILED, {}
        try:
            bot = self.bots.find(task["bot"])
            if bot is None:
                raise CrewError(f"The bot {task['bot_name']} was removed before this task started.")
            brain = self.brain_for(bot)
            pinned = bool(bot.get("brain"))        # a bot with a preferred brain keeps it; only an unpinned task is routed
            plan = task.get("delegation") or {}
            if plan.get("brain") and plan["brain"] != brain.name:
                routed = self.agent.brains.get(plan["brain"])
                if routed is not None and routed.kind != "abliterated":
                    brain = routed
                    pinned = True
                else:                             # never a silent switch: say so, and stay on the bot's brain
                    self._progress(task_id, f"the {plan.get('route')} route's brain ({plan['brain']}) is not "
                                            f"available, so this runs on {bot['name']}'s own brain ({brain.name})")
            self.audit.write("task_started", task_id=task_id, bot=bot["id"], title=task["title"],
                             brain=brain.name, session=task["thread"], route=plan.get("route"),
                             profile=plan.get("profile"))
            self._emit("started", task, f"{bot['name']} started on the {brain.name} brain")
            ask_first = frozenset() if bot["is_chief"] else \
                frozenset(self.files.settings(bot["id"])["permissions"]["ask_first"]) & frozenset(bot["tools"])
            tools, personality = frozenset(bot["tools"]), bot["personality"]
            if plan.get("profile") and not bot["is_chief"]:
                # A profile only ever narrows: its tools are the ones the bot has AND the profile allows.
                if plan.get("tools") is not None:
                    tools = tools & frozenset(plan["tools"])
                if plan.get("instructions"):
                    lead = personality + "\n\n" if personality else ""
                    personality = lead + (f"For this task you work as the {plan['profile']} profile: "
                                          f"{plan['instructions']}")
            task_reasoning = task.get("reasoning_level") or bot.get("reasoning_level")
            task_fast = (task.get("fast_mode") if task.get("fast_mode") is not None
                        else bot.get("fast_mode"))
            context = BotContext(id=bot["id"], name=bot["name"], role=bot["role"], personality=personality,
                                 tools=tools, task_id=task_id, is_chief=bot["is_chief"],
                                 ask_first=ask_first & tools, second_look=bot.get("second_look"),
                                 reasoning_level=task_reasoning, fast_mode=task_fast)
            done_condition = task.get("done_condition")
            turn_text = task["text"]
            if done_condition:
                turn_text += (f"\n\nBefore you finish, check your own work against this done-condition: "
                             f"{done_condition}\nEnd your answer with exactly one line, with nothing after "
                             "it: `DONE-CONDITION: PASS` if you fully satisfied it, or "
                             "`DONE-CONDITION: FAIL — <short reason>` if you did not.")
            result = self.agent.turn(
                session_id=task["thread"], text=turn_text, brain=brain.name if pinned else None,
                door=CrewDoor(self, task),
                door_name=DOOR, turn_id=f"task-{task_id}", bot=context,
                on_tool=lambda used: self._progress(task_id, f"{used['tool']}: {used['status']} — {used['action']}"))
            status = T.DONE
            fields = {"result": result.text, "brain": result.brain, "model": result.model,
                      "turn_id": result.turn_id, "tools_used": result.tools_used,
                      "total_tokens": result.counter["turn"]["total_tokens"],
                      "usage_known": result.counter["turn"]["usage_known"], "route": result.route_note,
                      "est_cost_usd": result.counter["turn"]["est_cost_usd"],
                      "note": "; ".join(n for n in (result.note, "" if result.status == "complete" else
                                                    "the answer is incomplete") if n)}
            if done_condition:
                passed, reason = _self_attestation(result.text)
                if not passed:
                    status = T.NEEDS_REWORK
                    fields["rework_reason"] = reason
        except (CrewError, BrainBlocked, BrainError, SessionError, StorageError, AuditError, SettingsError) as exc:
            fields = {"error": str(exc)[:600] or exc.__class__.__name__}
            action = getattr(exc, "owner_action", "")
            if action:
                fields["error"] += f" What to do: {action}"
        except Exception as exc:              # a bug must end the task, not the worker or the service
            log.error("task_crashed", extra={"task": task_id, "error": f"{exc.__class__.__name__}: {exc}"[:300]})
            fields = {"error": f"The task stopped on an internal error ({exc.__class__.__name__}); see the log."}
        except BaseException:                 # Ctrl-C in a terminal: close the task, then let it through
            self._finish(task_id, T.FAILED, {"error": "Interrupted before it finished."}, started)
            raise
        return self._finish(task_id, status, fields, started)

    def _finish(self, task_id: str, status: str, fields: dict, started: float) -> dict:
        task = self.tasks.finish(task_id, status, **fields)
        try:
            self.audit.write("task_finished", task_id=task_id, bot=task["bot"], title=task["title"],
                             status=task["status"], error=task.get("error"), brain=task.get("brain"),
                             total_tokens=task.get("total_tokens"), tool_calls=len(task.get("tools_used") or []),
                             seconds=round(time.monotonic() - started, 2))
        except AuditError as exc:
            log.error("audit_unavailable", extra={"task": task_id, "error": str(exc)[:300]})
        log.info("task_finished", extra={"task": task_id, "bot": task["bot"], "status": task["status"],
                                         "seconds": round(time.monotonic() - started, 2)})
        self.report(task)
        return self.tasks.get(task_id)

    # -------------------------------------------------------------- reporting
    def report_text(self, task: dict) -> str:
        """The chief's report on a finished task, in plain words."""
        bot = self.bots.find(task["bot"]) or {"name": task["bot_name"], "role": "", "tools": [],
                                              "id": task["bot"], "is_chief": False}
        who = "I" if bot.get("is_chief") else bot["name"]
        role = f" ({bot['role']})" if bot.get("role") and not bot.get("is_chief") else ""
        what = f"task {task['id']} — “{task['title']}”"
        if task["status"] == T.DONE:
            lines = [f"{who}{role} finished {what}:", "", task.get("result") or "(no answer text)"]
        elif task["status"] == T.NEEDS_REWORK:
            lines = [f"{who}{role} answered {what}, but it didn't meet the done-condition "
                     f"({task.get('done_condition') or ''}):", "",
                     task.get("rework_reason") or "No reason given.", "", "Its answer:",
                     task.get("result") or "(no answer text)"]
        else:
            lines = [f"{who}{role} could not finish {what}:", "", task.get("error") or "It failed.",
                     "Nothing more ran."]
        if task.get("note"):
            lines += ["", f"[note] {task['note']}"]
        used = task.get("tools_used") or []
        if used:
            lines.append("")
        for item in used:
            lines.append(f"[tool] {item['status']:8} {item['action']}")
        if not bot.get("is_chief"):
            barred = sorted({u["tool"] for u in used if u["status"] == "refused" and u["tool"] not in bot["tools"]})
            if barred:
                wider = tools_words(parse_tools(list(bot["tools"]) + barred))
                lines += ["", f"{bot['name']} asked for {', '.join(barred)}, which it is not allowed to use "
                              f"(its tools: {tools_words(bot['tools'])}) — so nothing ran. If you want it to: "
                              f"tolkienai bot edit {bot['id']} --tools {wider}   — or give the task to me."]
        if task.get("brain"):
            tokens = (f"{task['total_tokens']:,} tokens" if task.get("usage_known", True)
                      else "tokens not reported by the brain")
            cost = f" · est. cost ${task['est_cost_usd']:.2f}" if task.get("est_cost_usd") else ""
            lines += ["", f"[{bot['name']} · {task['brain']} · {tokens}{cost}]"]
        return "\n".join(lines)

    def report(self, task: dict) -> bool:
        """Deliver the chief's report on a closed task — once, however often it is called."""
        if task["status"] not in T.CLOSED:
            return False
        text = self.report_text(task)
        if not self.tasks.mark_reported(task["id"], text):
            return False
        task = self.tasks.get(task["id"])
        try:
            self.audit.write("task_reported", task_id=task["id"], bot=task["bot"], status=task["status"],
                             door=task.get("door"), session=task.get("origin_session"))
        except AuditError as exc:
            log.error("audit_unavailable", extra={"task": task["id"], "error": str(exc)[:300]})
        if task.get("origin_session"):
            try:    # into the conversation that asked, so the door that asked shows it
                self.agent.sessions.append_note(
                    task["origin_session"], door=task.get("door") or DOOR, domain="private", text=text,
                    kind=REPORT_KIND, task_id=task["id"], bot=task["bot"], brain=task.get("brain"),
                    note_id=f"report-{task['id']}")
            except (SessionError, StorageError) as exc:
                log.error("report_not_written", extra={"task": task["id"], "error": str(exc)[:300]})
        self._emit("report", task, text)
        return True

    # ----------------------------------------------------------- the workers
    def run(self, task_id: str, *, poll_s: float = 0.25, timeout_s: float | None = None) -> dict:
        """Work a task to its end from this thread (a terminal with no service
        behind it). If the bot has earlier tasks, they are worked first, in
        order; if another process holds the task, wait for it instead."""
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while True:
            task = self.tasks.get(task_id)
            if task["status"] in T.CLOSED:
                self.report(task)             # in case its worker died before reporting
                return self.tasks.get(task_id)
            claimed = self.tasks.claim(bot_id=task["bot"]) if task["status"] == T.QUEUED else None
            if claimed:
                self.work(claimed)
                continue
            if deadline is not None and time.monotonic() >= deadline:
                return task
            time.sleep(poll_s)

    def running_here(self) -> int:
        return sum(1 for t in self.tasks.list(statuses=T.ACTIVE) if (t.get("runner") or {}).get("pid") == os.getpid())

    def tick(self) -> int:
        """One pass of the service's crew loop: close tasks whose worker died,
        deliver reports that are owed, and start each free bot's next task.
        Returns how many tasks it started."""
        self.fire_routines()
        self.tasks.sweep()
        for task in self.tasks.unreported():
            if self.tasks.now() - float(task.get("updated_epoch") or 0) >= 5:   # its own worker reports first
                self.report(task)
        limit = max(1, int(self.cfg.get("max_tasks_running", 2)))
        started = 0
        while self.enabled and self.running_here() < limit:
            task = self.tasks.claim()
            if task is None:
                break
            threading.Thread(target=self.work, args=(task,), daemon=True, name=f"crew-{task['bot']}").start()
            started += 1
        return started

    def fire_routines(self) -> int:
        """Hand each due routine's task to its bot, exactly as the owner would. Returns how many were handed out."""
        try:
            due = self.routines.claim_due()
        except (RoutineError, StorageError) as exc:
            log.error("routines_unreadable", extra={"error": str(exc)[:300]})
            return 0
        handed = 0
        for routine in due:
            try:
                bot = self.bots.get(routine["bot"])
                task, _ = self.assign(routine["text"], bot=bot, by=f"routine:{routine['id']}", door="routine",
                                      origin_session=routine.get("session_id") or None,
                                      how="routine", why=f"routine {routine['id']} ({routine['title']})")
                self.routines.ran(routine["id"], task_id=task["id"])
                handed += 1
            except WarningNeeded:
                self.routines.ran(routine["id"], error="Its bot runs on an abliterated brain, which needs your "
                                                       "confirmation every time; a routine cannot give it. Nothing ran.")
            except (CrewError, TaskError, StorageError, AuditError, SessionError) as exc:
                self.routines.ran(routine["id"], error=f"Not handed out: {exc}")
            except Exception as exc:        # a bad routine never stops the loop
                log.error("routine_failed", extra={"routine": routine["id"], "error": str(exc)[:300]})
                self.routines.ran(routine["id"], error=f"Not handed out: {exc.__class__.__name__}")
        return handed

    def serve(self, stop: threading.Event) -> None:
        """The service's crew loop. A failure in one pass never ends the loop."""
        poll = max(0.2, float(self.cfg.get("poll_s", 2)))
        while not stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                log.error("crew_tick_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})
            self._wake.wait(poll)
            self._wake.clear()

    # ----------------------------------------------------------------- views
    def roster(self) -> list[dict]:
        """Every bot as a card: who it is, what it is doing, what it has cost."""
        tasks = self.tasks.list()
        snap = self.agent.ledger.snapshot()
        since = bot_buckets(snap["since_reset"], CHIEF_ID)
        ever = bot_buckets(snap["all_time"], CHIEF_ID)
        cards = []
        for bot in self.bots.list():
            mine = [t for t in tasks if t["bot"] == bot["id"]]
            states = {t["status"] for t in mine}
            status = (T.WAITING if T.WAITING in states else "working" if T.RUNNING in states
                      else T.QUEUED if T.QUEUED in states else "idle")
            latest = max(mine, key=lambda t: t.get("updated_epoch") or 0, default=None)
            preview = None
            if latest is not None:
                last_note = (latest.get("progress") or [{}])[-1].get("note", "")
                words = latest.get("result") or latest.get("error") or last_note
                preview = {"at": latest["updated_at"], "task_id": latest["id"], "status": latest["status"],
                           "preview": T.title_of(f"{latest['title']} — {words}" if words else latest["title"], 140)}
            brain = bot.get("brain") or self.agent.default_brain
            cards.append({
                "id": bot["id"], "name": bot["name"], "role": bot["role"], "avatar": bot["avatar"],
                "look": self.look(bot["id"]),
                "group": bot.get("group", ""), "is_chief": bot["is_chief"], "status": status,
                "brain": bot.get("brain"), "brain_effective": brain,
                "brain_kind": getattr(self.agent.brains.get(brain), "kind", None),
                "tools": bot["tools"], "abilities": abilities_state(bot["tools"]),
                "personality": bot.get("personality", ""),
                "created_at": bot.get("created_at"), "updated_at": bot.get("updated_at"),
                "last_activity": preview,
                "thread_count": len({t["thread"] for t in mine}),
                "tasks": {s: sum(1 for t in mine if t["status"] == s) for s in T.STATUSES},
                "first_run": not mine and not bot["is_chief"],
                "usage": {"since_reset": since.get(bot["id"], zero_bucket()),
                          "all_time": ever.get(bot["id"], zero_bucket())},
            })
        return cards

    def look(self, bot_id: str) -> dict:
        """How the apps draw this bot (bot-settings slice): the mascot look, and whether a picture is uploaded."""
        try:
            settings = self.files.settings(bot_id)
        except (SettingsError, StorageError):
            settings = default_settings()
        image = settings["image"]
        return dict(settings["look"], image=bool(image), image_updated_at=(image or {}).get("updated_at"))

    def card(self, ref: str) -> dict:
        bot = self.bots.get(ref)
        return next(c for c in self.roster() if c["id"] == bot["id"])

    def review(self) -> list[dict]:
        """Everything waiting for the owner's yes/no, across the whole crew."""
        bots = {b["id"]: b for b in self.bots.list()}
        tasks = {t["id"]: t for t in self.tasks.list()}
        out = []
        for request in self.agent.tools.approvals.list():
            meta = request.get("meta") or {}
            bot = bots.get(meta.get("bot") or CHIEF_ID) or {"id": meta.get("bot"), "name": meta.get("bot"),
                                                            "avatar": None, "is_chief": False}
            task = tasks.get(meta.get("task_id") or "")
            item = {k: v for k, v in request.items() if k not in ("requester", "meta", "detached")}
            if meta.get("job_id"):
                item["job_id"] = meta["job_id"]
            item["bot"] = {"id": bot["id"], "name": bot["name"], "avatar": bot.get("avatar"),
                           "is_chief": bool(bot.get("is_chief"))}
            item["task"] = {"id": task["id"], "title": task["title"], "status": task["status"]} if task else None
            out.append(item)
        return out

