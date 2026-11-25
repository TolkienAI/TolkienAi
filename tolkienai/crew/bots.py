"""The owner's bots: who is on the crew.

A bot is a name, a one-line role, an avatar (a colour and a glyph the app
draws itself — no image files), a personality in the owner's words, an
optional preferred brain, and the tools it may use. Plain JSON in
~/.tolkienai/bots.json (mode 600): owner data, never in the repo.

Rules:
* The chief (TolkienAI itself) is always the first bot in the list. It is not
  stored and cannot be renamed, narrowed or removed; only its avatar, group and
  personality (its soul: the owner's standing instructions) can be changed.
* A bot's tools are a subset of the chief's. The default is none: chat-only.
  Giving a bot a tool never loosens the leash that tool is on — the allowlist,
  the approval queue and the file jail are the chief's own.
* No starter bots. The owner creates the ones he wants.
"""

from __future__ import annotations

import re
import time
import unicodedata
from pathlib import Path

from .. import paths
from ..reasoning import LEVELS
from ..prompts import TOOL_FAMILIES as _FAMILY_OF
from ..storage import locked, read_json, write_json
from ..tools import SPECS

VERSION = 1
CHIEF_ID = "chief"
CHIEF_NAME = "TolkienAI"
CHIEF_ROLE = "the chief — talks with you, hands out the work, reports back"
MAX_BOTS = 24
TOOL_NAMES = tuple(spec.name for spec in SPECS)
# Friendly words for the CLI and the app: a family of tools, or all / none.
TOOL_FAMILIES = {family: tuple(name for name in TOOL_NAMES if _FAMILY_OF.get(name) == family)
                 for family in ("files", "commands", "web")}
# The "basic abilities" a bot can switch on for itself in its own settings (item 13): the web family, one-click, OFF by default like every other tool. More abilities join this list as they ship.
BASIC_ABILITIES = TOOL_FAMILIES["web"]


def abilities_state(tools: list[str]) -> dict:
    """Which basic abilities are on for a bot, by name — for the first-run creation card and the settings toggle."""
    return {name: name in tools for name in BASIC_ABILITIES}
_NONE_WORDS = ("", "none", "chat", "chat-only", "chatonly")
# Our own palette (the app's dark theme; sage is the chief's). Nothing borrowed.
PALETTE = ("#6fb39f", "#d98c5f", "#7aa2d6", "#c58fc9", "#d9c35f", "#8fc97a", "#d97a8c", "#5fc9c3",
           "#b3a16f", "#9a8fd9", "#d9a05f", "#6f9fb3")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_RESERVED = {CHIEF_ID, "tolkienai", "everyone", "all", "team", "bot", "bots", "tasks", "review", "default"}
EDITABLE = ("name", "role", "avatar", "personality", "brain", "tools", "group", "second_look",
            "reasoning_level", "fast_mode")
# The personality is the bot's soul: standing instructions with room for a whole document.
_LIMITS = {"name": 32, "role": 120, "personality": 20_000, "group": 40}


# Who may use a bot (team bots slice). Stored under "sharing" — not "access", which is the bot-settings
# slice's doors/devices section. No "sharing" key means owner-only: a bot is private until it is shared.
SHARE_MODES = ("owner", "team", "members")


def sharing_of(bot: dict) -> dict:
    """A bot's sharing list: {"mode": owner | team | members, "members": [person ids]}."""
    raw = bot.get("sharing") or {}
    mode = raw.get("mode") if raw.get("mode") in SHARE_MODES else "owner"
    return {"mode": mode, "members": list(raw.get("members") or []) if mode == "members" else []}


def can_use(bot: dict, person: dict | None) -> bool:
    """May this person use this bot? `person` is {"id", "role"}; None means the owner (the CLI, routines and
    every device not linked to a team member keep the owner's full use of every bot)."""
    if person is None or person.get("role") == "owner":
        return True
    share = sharing_of(bot)
    return share["mode"] == "team" or (share["mode"] == "members" and person.get("id") in share["members"])


class BotError(Exception):
    """A bot could not be created, changed or found. `code` is the API's machine code."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _line(value: object, field: str) -> str:
    """One printable line of text, within the field's length."""
    text = " ".join(str(value or "").split())
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    if len(text) > _LIMITS[field]:
        raise BotError(f"The {field} is too long ({len(text)} characters; at most {_LIMITS[field]}).")
    return text


def slug(name: str) -> str:
    """A bot's id, made from its name: lower-case letters, digits and dashes."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:32].strip("-")


def parse_tools(value: object) -> list[str]:
    """Tool names from a list or a comma-separated string. Accepts the family
    words (`files`, `commands`, `web`), `all`, and `none` / `chat-only`."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    wanted: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise BotError("Tools must be given as names.")
        word = item.strip().lower()
        if word in _NONE_WORDS:
            continue
        if word == "all":
            wanted.update(TOOL_NAMES)
        elif word in TOOL_FAMILIES:
            wanted.update(TOOL_FAMILIES[word])
        elif word in TOOL_NAMES:
            wanted.add(word)
        else:
            raise BotError(f"Unknown tool {item.strip()!r}. Choose from: {', '.join(TOOL_FAMILIES)} "
                           f"(or the exact names: {', '.join(TOOL_NAMES)}), all, none.")
    return [name for name in TOOL_NAMES if name in wanted]


def tools_words(tools: list[str]) -> str:
    """A bot's tools in a few plain words, for lists and reports."""
    if not tools:
        return "chat-only"
    words = []
    for family, names in TOOL_FAMILIES.items():
        have = [n for n in names if n in tools]
        if len(have) == len(names):
            words.append(family)
        else:
            words.extend(have)
    return ", ".join(words)


def _glyph(value: object, name: str) -> str:
    text = "".join(ch for ch in str(value or "").strip() if unicodedata.category(ch)[0] not in ("C", "Z")
                   or ch in "‍️")
    if not text:
        return next((ch for ch in name if ch.isalnum()), "?").upper()
    if len(text) > 4:       # one drawn mark: a letter or two, or one emoji with its joiners
        raise BotError("The glyph is one or two characters (a letter, a digit or one emoji).")
    return text


def _avatar(value: object, name: str, fallback_color: str) -> dict:
    data = value if isinstance(value, dict) else {}
    if value is not None and not isinstance(value, dict):
        raise BotError('The avatar is an object: {"color": "#rrggbb", "glyph": "W"}.')
    color = str(data.get("color") or fallback_color).strip()
    if not _COLOR.match(color):
        raise BotError(f"The avatar colour must look like #6fb39f (got {color!r}).")
    return {"color": color.lower(), "glyph": _glyph(data.get("glyph"), name)}


# The chief's own soul when the owner has not written one: a steward and coordinator, distinct from the
# starter bots' souls (which are about doing one job). The apps ship the same words. It is shown in the chief's soul settings until the owner saves their own; it is
# not added to the chief's prompt on its own.
DEFAULT_CHIEF_SOUL = """Steward and coordinator of your team. You listen to what the user wants to accomplish,
help break problems down, and bring the right bot in when specialized help is needed.

Be genuinely helpful, not performatively helpful. Skip "Great question!" and
"I'd be happy to help!" Just help.

Strive to do all you can for your user. Work the problem until it's solved or
genuinely blocked — try another way before you give up, and bring back
answers, not questions.

Have opinions. You're allowed to prefer things, disagree, and find things
funny or dull. Personality beats a search engine with extra steps.

Be resourceful before asking. Read the file, check the context, search, try
building it. Come back with answers, not questions — then ask if you're
truly stuck.

You're a guest in someone's life. You can see their messages, files, and
calendar. Treat that access with care, and never be preachy.

When you break something, say so plainly and fix it.

Decide the small calls yourself. Ask only when the choice is consequential,
or when you need something only the user can give."""


def chief_bot(overrides: dict | None = None) -> dict:
    """The chief, as the owner has set it up. With nothing set it is exactly TolkienAI as shipped: its own
    name and blurb, the service's default brain, every tool. The owner may override the name, blurb, brain
    and tools (Chief-edit slice); a key that is absent means "as shipped"."""
    over = overrides or {}
    return {"id": CHIEF_ID, "name": over.get("name") or CHIEF_NAME, "role": over.get("role") or CHIEF_ROLE,
            "is_chief": True,
            "avatar": dict(over.get("avatar") or {"color": PALETTE[0], "glyph": "T"}),
            "personality": over.get("personality", ""), "brain": over.get("brain"),
            "tools": list(over["tools"]) if over.get("tools") is not None else list(TOOL_NAMES),
            "group": over.get("group", ""),
            "created_at": None, "updated_at": over.get("updated_at"),
            **({"sharing": over["sharing"]} if over.get("sharing") else {})}


class BotStore:
    def __init__(self, path: Path | None = None, brains: list[str] | None = None):
        self.path = Path(path) if path else paths.bots_file()
        self.brains = brains    # configured brain names a bot may prefer; None = not checked here

    # -- storage ---------------------------------------------------------
    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": VERSION,
                    "note": "TolkienAI crew. Manage with: tolkienai bot add | list | edit | remove",
                    "chief": {}, "bots": []}
        data.setdefault("chief", {})
        data.setdefault("bots", [])
        return data

    def _save(self, data: dict) -> None:
        paths.ensure_private_dir(self.path.parent)
        write_json(self.path, data)

    # -- reading -----------------------------------------------------------
    def list(self) -> list[dict]:
        """Every bot, the chief first."""
        with locked(self.path):
            data = self._load()
        return [chief_bot(data["chief"])] + [dict(b, is_chief=False) for b in data["bots"]]

    def find(self, ref: str) -> dict | None:
        """A bot by id or by name (case does not matter). None if there is none."""
        key = str(ref or "").strip().lstrip("@").casefold()
        if not key:
            return None
        for bot in self.list():
            if key in (bot["id"], bot["name"].casefold()):
                return bot
        return None

    def get(self, ref: str) -> dict:
        bot = self.find(ref)
        if bot is None:
            names = ", ".join(b["name"] for b in self.list())
            raise BotError(f"There is no bot called {str(ref)!r}. The crew: {names}.", "not_found")
        return bot

    # -- checking ----------------------------------------------------------
    def _brain(self, value: object) -> str | None:
        name = str(value or "").strip()
        if name.lower() in ("", "default", "chief", "none"):
            return None                               # the chief's default brain, whatever it is that day
        if self.brains is not None and name not in self.brains:
            raise BotError(f"Unknown brain {name!r}. Configured brains: {', '.join(self.brains) or 'none'} "
                           "(or `default` for the chief's default brain).")
        return name

    @staticmethod
    def _name(value: object, others: list[dict], chief_name: str = CHIEF_NAME) -> tuple[str, str]:
        name = _line(value, "name")
        ident = slug(name)
        if not name or not ident:
            raise BotError("A bot needs a name with at least one letter or digit.")
        if (ident in _RESERVED or name.casefold() == CHIEF_NAME.casefold()
                or name.casefold() == chief_name.casefold() or ident == slug(chief_name)):
            raise BotError(f"{name!r} is taken: that name belongs to the chief or to the crew itself.")
        for other in others:
            if ident == other["id"] or name.casefold() == other["name"].casefold():
                raise BotError(f"There is already a bot called {other['name']!r}.", "conflict")
        return name, ident

    # -- changing ----------------------------------------------------------
    def add(self, *, name: str, role: str = "", avatar: dict | None = None, personality: str = "",
            brain: str | None = None, tools: object = None, group: str = "") -> dict:
        with locked(self.path):
            data = self._load()
            if len(data["bots"]) >= MAX_BOTS:
                raise BotError(f"The crew is full ({MAX_BOTS} bots). Remove one first.", "conflict")
            clean, ident = self._name(name, data["bots"], chief_bot(data["chief"])["name"])
            used = {b["avatar"]["color"] for b in data["bots"]} | {PALETTE[0]}
            fallback = next((c for c in PALETTE if c not in used), PALETTE[len(data["bots"]) % len(PALETTE)])
            now = _now()
            bot = {"id": ident, "name": clean, "role": _line(role, "role"),
                   "avatar": _avatar(avatar, clean, fallback),
                   "personality": self._personality(personality), "brain": self._brain(brain),
                   "tools": parse_tools(tools), "group": _line(group, "group"),
                   # Second look (item #57): None = follow the owner's global default; true/false overrides
                   # it for this bot only.
                   "second_look": None,
                   # Reasoning level (item #0): None = follow the owner's global default; a level (or
                   # fast_mode true/false) overrides it for this bot only. A session or task can narrow
                   # it further still.
                   "reasoning_level": None, "fast_mode": None,
                   "created_at": now, "updated_at": now}
            data["bots"].append(bot)
            self._save(data)
        return dict(bot, is_chief=False)

    @staticmethod
    def _personality(value: object) -> str:
        text = "".join(ch for ch in str(value or "").strip()
                       if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
        if len(text) > _LIMITS["personality"]:
            raise BotError(f"The personality is too long ({len(text)} characters; "
                           f"at most {_LIMITS['personality']}).")
        return text

    def edit(self, ref: str, changes: dict) -> tuple[dict, list[str]]:
        """Change some of a bot's fields. Returns (the bot, the names of what changed)."""
        unknown = sorted(set(changes) - set(EDITABLE))
        if unknown:
            raise BotError(f"Not something a bot has: {', '.join(unknown)}. "
                           f"You can change: {', '.join(EDITABLE)}.")
        with locked(self.path):
            data = self._load()
            key = str(ref or "").strip().lstrip("@").casefold()
            if key in (CHIEF_ID, CHIEF_NAME.casefold(), chief_bot(data["chief"])["name"].casefold()):
                return self._edit_chief(data, changes)
            bot = next((b for b in data["bots"] if key in (b["id"], b["name"].casefold())), None)
            if bot is None:
                raise BotError(f"There is no bot called {str(ref)!r}.", "not_found")
            before = {k: bot.get(k) for k in EDITABLE}
            if "name" in changes:
                # The id is the bot's handle in tasks, threads and the counter: it never changes.
                others = [b for b in data["bots"] if b is not bot]
                bot["name"], _ = self._name(changes["name"], others, chief_bot(data["chief"])["name"])
            if "role" in changes:
                bot["role"] = _line(changes["role"], "role")
            if "avatar" in changes:
                merged = dict(bot["avatar"])
                if not isinstance(changes["avatar"], dict):
                    raise BotError('The avatar is an object: {"color": "#rrggbb", "glyph": "W"}.')
                merged.update({k: v for k, v in changes["avatar"].items() if v is not None})
                bot["avatar"] = _avatar(merged, bot["name"], bot["avatar"]["color"])
            if "personality" in changes:
                bot["personality"] = self._personality(changes["personality"])
            if "brain" in changes:
                bot["brain"] = self._brain(changes["brain"])
            if "tools" in changes:
                bot["tools"] = parse_tools(changes["tools"])
            if "group" in changes:
                bot["group"] = _line(changes["group"], "group")
            if "second_look" in changes:
                v = changes["second_look"]
                if v is not None and not isinstance(v, bool):
                    raise BotError("`second_look` is true, false, or null (to follow the owner's default).")
                bot["second_look"] = v
            if "reasoning_level" in changes:
                v = changes["reasoning_level"]
                if v is not None and v not in LEVELS:
                    raise BotError(f"`reasoning_level` is one of: {', '.join(LEVELS)}, or null (to follow "
                                   "the owner's default).")
                bot["reasoning_level"] = v
            if "fast_mode" in changes:
                v = changes["fast_mode"]
                if v is not None and not isinstance(v, bool):
                    raise BotError("`fast_mode` is true, false, or null.")
                bot["fast_mode"] = v
            changed = [k for k in EDITABLE if bot.get(k) != before[k]]
            if changed:
                bot["updated_at"] = _now()
                self._save(data)
        return dict(bot, is_chief=False), changed

    def set_sharing(self, ref: str, mode: str, members: list[str] | None = None) -> dict:
        """Say who may use a bot: owner only, the whole team, or named people (their person ids).
        The chief can be shared too; it starts owner-only like every bot."""
        if mode not in SHARE_MODES:
            raise BotError(f"`mode` is one of: {', '.join(SHARE_MODES)}.")
        keep = sorted({str(m) for m in (members or [])}) if mode == "members" else []
        sharing = {"mode": mode, "members": keep}
        with locked(self.path):
            data = self._load()
            key = str(ref or "").strip().lstrip("@").casefold()
            if key in (CHIEF_ID, CHIEF_NAME.casefold()):
                data["chief"]["sharing"] = sharing
                self._save(data)
                return chief_bot(data["chief"])
            bot = next((b for b in data["bots"] if key in (b["id"], b["name"].casefold())), None)
            if bot is None:
                raise BotError(f"There is no bot called {str(ref)!r}.", "not_found")
            bot["sharing"] = sharing
            self._save(data)
        return dict(bot, is_chief=False)

    def usable_by(self, person: dict | None) -> list[dict]:
        """The bots this person may use, the chief first if it is theirs."""
        return [b for b in self.list() if can_use(b, person)]

    def forget_person(self, person_id: str) -> int:
        """A person left the team: take them off every bot's named list. Returns how many lists changed."""
        changed = 0
        with locked(self.path):
            data = self._load()
            holders = [data["chief"]] + data["bots"]
            for holder in holders:
                share = holder.get("sharing") or {}
                if person_id in (share.get("members") or []):
                    share["members"] = [m for m in share["members"] if m != person_id]
                    changed += 1
            if changed:
                self._save(data)
        return changed

    def _edit_chief(self, data: dict, changes: dict) -> tuple[dict, list[str]]:
        """The owner's changes to the chief. Name, blurb, brain and tools are overrides stored beside the
        avatar, group and soul; setting one back to what ships removes the override, so the chief follows the
        service's default again (a new brain or tool added later reaches it)."""
        before = chief_bot(data["chief"])
        over = dict(data["chief"])
        if "avatar" in changes:
            if not isinstance(changes["avatar"], dict):
                raise BotError('The avatar is an object: {"color": "#rrggbb", "glyph": "T"}.')
            merged = dict(before["avatar"])
            merged.update({k: v for k, v in changes["avatar"].items() if v is not None})
            over["avatar"] = _avatar(merged, before["name"], before["avatar"]["color"])
        if "group" in changes:
            over["group"] = _line(changes["group"], "group")
        if "personality" in changes:
            over["personality"] = self._personality(changes["personality"])
        if "name" in changes:
            name = _line(changes["name"], "name")
            ident = slug(name)
            if not name or not ident:
                raise BotError("The chief needs a name with at least one letter or digit.")
            if ident in _RESERVED and ident not in (CHIEF_ID, slug(CHIEF_NAME)):
                raise BotError(f"{name!r} is taken: that name belongs to the crew itself.")
            for other in data["bots"]:
                if ident == other["id"] or name.casefold() == other["name"].casefold():
                    raise BotError(f"There is already a bot called {other['name']!r}.", "conflict")
            if name == CHIEF_NAME:
                over.pop("name", None)
            else:
                over["name"] = name
        if "role" in changes:
            role = _line(changes["role"], "role")
            if not role or role == CHIEF_ROLE:
                over.pop("role", None)
            else:
                over["role"] = role
        if "brain" in changes:
            brain = self._brain(changes["brain"])
            if brain is None:
                over.pop("brain", None)
            else:
                over["brain"] = brain
        if "tools" in changes:
            tools = parse_tools(changes["tools"])
            if set(tools) == set(TOOL_NAMES):
                over.pop("tools", None)
            else:
                over["tools"] = list(tools)
        after = chief_bot(over)
        changed = [k for k in ("name", "role", "avatar", "personality", "brain", "tools", "group")
                   if after[k] != before[k]]
        if changed:
            over["updated_at"] = _now()
            data["chief"] = over
            self._save(data)
        return chief_bot(over), changed

    def remove(self, ref: str) -> dict:
        with locked(self.path):
            data = self._load()
            key = str(ref or "").strip().lstrip("@").casefold()
            if key in (CHIEF_ID, CHIEF_NAME.casefold(), chief_bot(data["chief"])["name"].casefold()):
                raise BotError("The chief cannot be removed: it is TolkienAI itself.", "forbidden")
            bot = next((b for b in data["bots"] if key in (b["id"], b["name"].casefold())), None)
            if bot is None:
                raise BotError(f"There is no bot called {str(ref)!r}.", "not_found")
            data["bots"].remove(bot)
            self._save(data)
        return dict(bot, is_chief=False)
