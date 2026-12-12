"""Per-bot settings and files (bot-settings slice).

Everything a bot keeps beside its card in bots.json lives in one folder per
bot, inside the owner's private data folder:

  ~/.tolkienai/bots/<id>/
    settings.json             look (mascot), permissions (ask first), access, voice & alerts
    avatar.<png|jpg|gif|webp> a picture the owner uploaded, if any
    MEMORY.md                 notes the owner keeps for the bot — added to its prompt on every turn
    memory/topics/<name>.md   longer notes — added to a turn when the message is about them
    memory/logs/<date>.md     what the bot did each day, one line per answered turn — never in a prompt
    memory/changes.json       every change to MEMORY.md and the topic files, oldest first
    memory/history/<id>.json  each changed file before and after, so any change can be undone
    skills/<name>/SKILL.md    know-how the owner installed — added to a turn when the message is about it
    skills/index.json         which skills are on and where each came from

Rules:
* Nothing here reads or writes outside that folder. Every name is checked
  against a strict pattern, every path is resolved and checked again, and a
  symlink is never followed.
* Folders are mode 700 and files 600: owner data, never in the repo.
* A bot cannot write any of it. The owner does (through the API or the
  terminal); the service itself only appends the daily log.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import secrets as _random
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from .. import hostos, paths
from ..storage import StorageError, locked, read_json, write_json

BOT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CHANGE_ID = re.compile(r"^c-[0-9a-f]{8}$")
_REL = re.compile(r"^(MEMORY\.md|topics/[a-z0-9][a-z0-9._-]{0,47}\.md)$")

MEMORY_FILE = "MEMORY.md"
MEMORY_MAX = 20_000          # characters
TOPIC_MAX = 50_000
MAX_TOPICS = 100
SKILL_MAX = 65_536           # bytes of SKILL.md
MAX_SKILLS = 50
IMAGE_MAX = 196_608          # bytes; the app shrinks a picture before it uploads it
CHANGES_KEPT = 300
LOG_TEXT_MAX = 65_536        # bytes of one day's log returned in a listing
LOGS_LISTED = 60
PROMPT_BUDGET = 24_000       # characters of topics and skills added to one turn, after MEMORY.md
_RESERVED_SKILLS = {"import", "index"}

# The avatar builder's choices. Our own set — the app draws each of them itself.
STYLES = ("glyph", "mascot", "image")
SHAPES = ("mascot", "circle", "rounded", "square")
BODIES = ("pebble", "orb", "tile", "drop", "bell", "hex", "kite", "star", "cloud", "leaf")
EXPRESSIONS = ("calm", "happy", "grin", "wink", "curious", "focused", "sleepy", "surprised", "proud", "shy")
FEATURES = ("light", "dark")
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
DOORS = ("app", "web")       # the doors a bot can be reached through; Telegram talks to the chief only
ALERTS = ("approval_needed", "task_done", "task_failed")
# The B2 alerts contract's kinds: the owner's five (owner_settings.ALERTS) plus `message`, the new kind
# for a Room message routed to this bot. Unlike `voice.alerts` above, each of a bot's own switches may be
# None ("follow the owner's default") — resolve_notifications() below works out the live value.
BOT_ALERTS = ("approval_needed", "task_done", "task_failed", "turn_done", "job_done", "message")

_STOP = {"about", "after", "again", "their", "there", "these", "those", "which", "while", "would", "could",
         "should", "where", "being", "other", "every", "using", "used", "with", "from", "into", "that", "this",
         "what", "when", "your", "have", "will", "just", "only", "also", "make", "need", "help", "work",
         "things", "thing", "files", "file"}


class SettingsError(Exception):
    """A setting or a bot file could not be read or changed. `code` is the API's machine code."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _now(epoch: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch if epoch is not None else time.time()))


def _mtime(path: Path) -> str | None:
    try:
        return _now(path.stat().st_mtime)
    except OSError:
        return None


def clean_text(value: object, limit: int, what: str) -> str:
    """Owner text for a file: line breaks and tabs kept, other control characters dropped."""
    if value is not None and not isinstance(value, str):
        raise SettingsError(f"The {what} must be text.")
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    if len(text) > limit:
        raise SettingsError(f"The {what} is too long ({len(text):,} characters; at most {limit:,}).")
    return text


def file_name(raw: object, what: str = "name") -> str:
    """A topic's or a skill's name as it is stored: lower-case letters, digits, dot, dash, underscore."""
    text = unicodedata.normalize("NFKD", str(raw or "")).encode("ascii", "ignore").decode("ascii").strip().lower()
    if text.endswith(".md"):
        text = text[:-3]
    text = re.sub(r"[^a-z0-9._-]+", "-", text).strip("-._")[:48].strip("-._")
    if not NAME.match(text) or ".." in text:
        raise SettingsError(f"That {what} needs at least one letter or digit "
                            "(letters, digits, dot, dash and underscore only).")
    return text


def _lines(text: str | None) -> list[str]:
    return (text or "").splitlines()


def _diff(before: str | None, after: str | None) -> tuple[int, int, str]:
    """Lines added, lines removed, and a short unified diff for 'show what changed'."""
    a, b = _lines(before), _lines(after)
    added = removed = 0
    shown: list[str] = []
    for line in difflib.unified_diff(a, b, lineterm="", n=1):
        if line.startswith(("---", "+++")):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
        if len(shown) < 60:
            shown.append(line[:300])
    return added, removed, "\n".join(shown)[:4000]


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


def _stem(word: str) -> str:
    for end in ("ings", "ing", "ers", "ies", "es", "ed", "er", "s"):
        if word.endswith(end) and len(word) - len(end) >= 4:
            return word[: -len(end)]
    return word


def mentions(message: str, name: str, description: str = "") -> bool:
    """Is this message about that topic or skill? The whole name, any name word of five letters or
    more, or (for a described skill) two of its longer description words. Plain word matching,
    decided by the service before the brain is called."""
    said = message.lower()
    plain = re.sub(r"[-_.]+", " ", name).strip()
    if plain and re.search(r"(?<![a-z0-9])" + re.escape(plain) + r"(?![a-z0-9])", said):
        return True
    heard = {_stem(w) for w in _words(said)}
    if any(len(w) >= 5 and _stem(w) in heard for w in _words(plain)):
        return True
    if description:
        long_words = {_stem(w) for w in _words(description) if len(w) >= 6 and w not in _STOP}
        if len(long_words & heard) >= 2:
            return True
    return False


def parse_skill(text: str) -> tuple[str, str]:
    """(name, description) from a SKILL.md: its front matter, else its first heading and line."""
    name = description = ""
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            wrapped: list[str] = []         # a description may be a `>`/`|` block or run onto indented lines
            in_description = False
            for line in text[3:end].splitlines():
                if in_description and (not line.strip() or line[0] in " \t"):
                    wrapped.append(line.strip())
                    continue
                key, _, value = line.partition(":")
                value = value.strip()
                in_description = key.strip().lower() == "description"
                if in_description:
                    wrapped = [] if value in (">", "|", ">-", "|-") else [value]
                elif key.strip().lower() == "name" and value.strip("\"'").strip():
                    name = value.strip("\"'").strip()
            description = " ".join(w for w in wrapped if w).strip("\"'").strip()
            body = text[end + 4:]
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            name = name or stripped.lstrip("#").strip()
            continue
        description = description or stripped
        break
    return name, " ".join(description.split())[:300]


def default_settings() -> dict:
    return {
        "version": 1,
        "look": {"style": "glyph", "shape": "circle", "body": "pebble", "expression": "calm", "features": "light"},
        "image": None,
        "permissions": {"ask_first": []},
        "access": {"doors": {door: True for door in DOORS}, "devices": None},
        "voice": {"read_aloud": False, "voice": "", "alerts": {name: True for name in ALERTS}},
        "notifications": {"mute_interface_sounds": None, "completion_sound": None,
                          "alerts": {name: None for name in BOT_ALERTS}},
    }


def _merged(stored: dict) -> dict:
    """The stored settings over the defaults, known keys only."""
    out = default_settings()
    if not isinstance(stored, dict):
        return out
    look = stored.get("look") or {}
    for key, allowed in (("style", STYLES), ("shape", SHAPES), ("body", BODIES), ("expression", EXPRESSIONS),
                         ("features", FEATURES)):
        if look.get(key) in allowed:
            out["look"][key] = look[key]
    image = stored.get("image")
    if isinstance(image, dict) and image.get("type") in IMAGE_TYPES:
        out["image"] = {k: image.get(k) for k in ("type", "bytes", "updated_at")}
    elif out["look"]["style"] == "image":
        out["look"]["style"] = "mascot"
    ask = (stored.get("permissions") or {}).get("ask_first")
    if isinstance(ask, list):
        out["permissions"]["ask_first"] = [t for t in ask if isinstance(t, str)]
    access = stored.get("access") or {}
    for door in DOORS:
        if isinstance((access.get("doors") or {}).get(door), bool):
            out["access"]["doors"][door] = access["doors"][door]
    devices = access.get("devices")
    if isinstance(devices, list):
        out["access"]["devices"] = [d for d in devices if isinstance(d, str)]
    voice = stored.get("voice") or {}
    if isinstance(voice.get("read_aloud"), bool):
        out["voice"]["read_aloud"] = voice["read_aloud"]
    if isinstance(voice.get("voice"), str):
        out["voice"]["voice"] = voice["voice"][:120]
    for name in ALERTS:
        if isinstance((voice.get("alerts") or {}).get(name), bool):
            out["voice"]["alerts"][name] = voice["alerts"][name]
    notif = stored.get("notifications") or {}
    if notif.get("mute_interface_sounds") is None or isinstance(notif.get("mute_interface_sounds"), bool):
        out["notifications"]["mute_interface_sounds"] = notif.get("mute_interface_sounds")
    if notif.get("completion_sound") is None or isinstance(notif.get("completion_sound"), str):
        out["notifications"]["completion_sound"] = notif.get("completion_sound")
    for name in BOT_ALERTS:
        value = (notif.get("alerts") or {}).get(name)
        if value is None or isinstance(value, bool):
            out["notifications"]["alerts"][name] = value
    return out


# ---------------------------------------------------------------- checking a change

def clean_look(value: object, current: dict, has_image: bool) -> dict:
    if not isinstance(value, dict):
        raise SettingsError('The avatar look is an object, e.g. {"style": "mascot", "body": "drop"}.')
    look = dict(current)
    for key, allowed in (("style", STYLES), ("shape", SHAPES), ("body", BODIES), ("expression", EXPRESSIONS),
                         ("features", FEATURES)):
        if key in value and value[key] is not None:
            if value[key] not in allowed:
                raise SettingsError(f"Unknown avatar {key} {value[key]!r}. Choose from: {', '.join(allowed)}.")
            look[key] = value[key]
    if look["style"] == "image" and not has_image:
        raise SettingsError("There is no uploaded picture to show. Upload one first "
                            "(PUT /api/v1/bots/<id>/avatar).")
    return look


def clean_ask_first(value: object, tools_on: list[str]) -> list[str]:
    if not (isinstance(value, list) and all(isinstance(t, str) for t in value)):
        raise SettingsError("`ask_first` is a list of tool names.")
    off = sorted(set(value) - set(tools_on))
    if off:
        raise SettingsError(f"{', '.join(off)} {'is' if len(off) == 1 else 'are'} not on for this bot, so "
                            "there is nothing to ask about. Turn the tool on first.")
    return [t for t in tools_on if t in value]


def clean_access(value: object, current: dict) -> dict:
    if not isinstance(value, dict):
        raise SettingsError('Access is an object: {"doors": {"app": true, "web": true}, "devices": null}.')
    unknown = sorted(set(value) - {"doors", "devices"})
    if unknown:
        raise SettingsError(f"Not an access setting: {', '.join(unknown)}. Settings: doors, devices.")
    out = {"doors": dict(current["doors"]), "devices": current["devices"]}
    if "doors" in value:
        doors = value["doors"]
        if not isinstance(doors, dict):
            raise SettingsError('`doors` is an object: {"app": true, "web": false}.')
        for door, on in doors.items():
            if door == "telegram":
                raise SettingsError("The Telegram door talks to the chief only; it cannot hand work to a bot yet, "
                                    "so there is nothing to switch for a bot.")
            if door not in DOORS:
                raise SettingsError(f"Unknown door {door!r}. A bot can be reached through: {', '.join(DOORS)}.")
            if not isinstance(on, bool):
                raise SettingsError(f"`doors.{door}` must be true or false.")
            out["doors"][door] = on
    if "devices" in value:
        devices = value["devices"]
        if devices is not None and not (isinstance(devices, list) and all(isinstance(d, str) for d in devices)):
            raise SettingsError("`devices` is null (every paired device) or a list of device ids.")
        if devices is not None:
            bad = [d for d in devices if not re.match(r"^n-[0-9a-f]{4,32}$", d)]
            if bad:
                raise SettingsError(f"Not a device id: {', '.join(bad[:3])}. Device ids look like n-1a2b3c4d.")
            devices = sorted(set(devices))
        out["devices"] = devices
    return out


def clean_voice(value: object, current: dict) -> dict:
    if not isinstance(value, dict):
        raise SettingsError('Voice is an object: {"read_aloud": false, "voice": "", "alerts": {…}}.')
    unknown = sorted(set(value) - {"read_aloud", "voice", "alerts"})
    if unknown:
        raise SettingsError(f"Not a voice setting: {', '.join(unknown)}. Settings: read_aloud, voice, alerts.")
    out = {"read_aloud": current["read_aloud"], "voice": current["voice"], "alerts": dict(current["alerts"])}
    if "read_aloud" in value:
        if not isinstance(value["read_aloud"], bool):
            raise SettingsError("`read_aloud` must be true or false.")
        out["read_aloud"] = value["read_aloud"]
    if "voice" in value:
        voice = " ".join(str(value["voice"] or "").split())
        if len(voice) > 120 or any(unicodedata.category(ch)[0] == "C" for ch in voice):
            raise SettingsError("The voice is a voice's name, at most 120 characters.")
        out["voice"] = voice
    if "alerts" in value:
        alerts = value["alerts"]
        if not isinstance(alerts, dict):
            raise SettingsError("`alerts` is an object of true / false switches.")
        for name, on in alerts.items():
            if name not in ALERTS:
                raise SettingsError(f"Unknown alert {name!r}. Alerts: {', '.join(ALERTS)}.")
            if not isinstance(on, bool):
                raise SettingsError(f"`alerts.{name}` must be true or false.")
            out["alerts"][name] = on
    return out


def clean_notifications(value: object, current: dict) -> dict:
    """A bot's own override of the B2 alerts contract. Each field may be `null` ("follow the owner's
    default") as well as its real value — that is the whole point of a bot-level override."""
    from ..owner_settings import SOUND_PRESETS
    if not isinstance(value, dict):
        raise SettingsError('Notifications is an object: {"mute_interface_sounds": null, "completion_sound": '
                            'null, "alerts": {…}}.')
    unknown = sorted(set(value) - {"mute_interface_sounds", "completion_sound", "alerts"})
    if unknown:
        raise SettingsError(f"Not a notifications setting: {', '.join(unknown)}. Settings: "
                            "mute_interface_sounds, completion_sound, alerts.")
    out = {"mute_interface_sounds": current.get("mute_interface_sounds"),
           "completion_sound": current.get("completion_sound"), "alerts": dict(current.get("alerts") or {})}
    if "mute_interface_sounds" in value:
        v = value["mute_interface_sounds"]
        if v is not None and not isinstance(v, bool):
            raise SettingsError("`mute_interface_sounds` is true, false, or null to follow the owner's default.")
        out["mute_interface_sounds"] = v
    if "completion_sound" in value:
        v = value["completion_sound"]
        if v is not None and v not in SOUND_PRESETS:
            raise SettingsError(f"`completion_sound` is one of: {', '.join(SOUND_PRESETS)}, or null to follow "
                                "the owner's default.")
        out["completion_sound"] = v
    if "alerts" in value:
        alerts = value["alerts"]
        if not isinstance(alerts, dict):
            raise SettingsError("`alerts` is an object of true/false/null switches.")
        for name, on in alerts.items():
            if name not in BOT_ALERTS:
                raise SettingsError(f"Unknown alert {name!r}. Alerts: {', '.join(BOT_ALERTS)}.")
            if on is not None and not isinstance(on, bool):
                raise SettingsError(f"`alerts.{name}` must be true, false, or null to follow the owner's default.")
            out["alerts"][name] = on
    return out


def resolve_notifications(bot_section: dict, owner_section: dict) -> dict:
    """The live view of a bot's B2 alert prefs: every field the bot left `null` falls back to the
    owner-wide default (owner_settings.DEFAULTS["notifications"]). `message` has no owner-wide
    equivalent (it is new in this contract) — left unset, it defaults to on."""
    owner_alerts = owner_section.get("alerts") or {}
    mute = bot_section.get("mute_interface_sounds")
    sound = bot_section.get("completion_sound")
    alerts = bot_section.get("alerts") or {}
    resolved = {name: (alerts.get(name) if alerts.get(name) is not None else owner_alerts.get(name, True))
                for name in BOT_ALERTS}
    return {"mute_interface_sounds": mute if mute is not None else owner_section.get("mute_interface_sounds", False),
            "completion_sound": sound if sound is not None else owner_section.get("completion_sound", "soft-chime"),
            "alerts": resolved}


def sniff_image(data: bytes) -> str | None:
    """The picture's type from its first bytes — never from what the sender claims."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


# ---------------------------------------------------------------- the files

class BotFiles:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else paths.bot_data_dir()

    # -- paths: one bot's folder, nothing outside it ---------------------------
    def _path(self, bot_id: str, *parts: str) -> Path:
        if not BOT_ID.match(str(bot_id or "")):
            raise SettingsError("There is no such bot.", "not_found")
        for part in parts:
            if not part or part in (".", "..") or "/" in part or "\\" in part or "\x00" in part:
                raise SettingsError("That name cannot be used here.", "forbidden")
        path = self.root.joinpath(bot_id, *parts)
        real_root = os.path.realpath(self.root)
        if os.path.commonpath([real_root, os.path.realpath(path)]) != real_root:
            raise SettingsError("That would reach outside this bot's own folder; nothing was done.", "forbidden")
        here = self.root
        for part in (bot_id, *parts):
            here = here / part
            if hostos.is_link(here):
                raise SettingsError(f"{part} is a link; links are never followed in a bot's folder.", "forbidden")
        return path

    def _folder(self, bot_id: str, *parts: str) -> Path:
        """Make a bot's folder (and the ones under it) private, one level at a time."""
        paths.ensure_private_dir(self.root)
        done: list[str] = []
        for part in (bot_id, *parts):
            done.append(part)
            here = self._path(done[0], *done[1:])
            paths.ensure_private_dir(here)
        return self._path(bot_id, *parts)

    def _read(self, path: Path, limit: int | None = None) -> str | None:
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | hostos.O_BINARY)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise SettingsError(f"{path.name} could not be read ({exc.strerror}).", "internal_error") from None
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(limit + 1 if limit else -1)
        return data.decode("utf-8", errors="replace")

    def _write(self, path: Path, data: bytes) -> None:
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            hostos.restrict_to_owner(tmp, directory=False)
            hostos.replace_file(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def has_folder(self, bot_id: str) -> bool:
        return self._path(bot_id).is_dir()

    # -- settings.json ----------------------------------------------------------
    def settings(self, bot_id: str) -> dict:
        # Written whole and replaced atomically, so a read needs no lock.
        return _merged(read_json(self._path(bot_id, "settings.json"), {}))

    def save_settings(self, bot_id: str, changes: dict | Callable[[dict], dict]) -> dict:
        """Store some sections of a bot's settings. `changes` may be a function of the settings as they are
        (read under the lock), so two saves at once each build on the other instead of overwriting it.
        Returns the settings as they are now."""
        self._folder(bot_id)
        path = self._path(bot_id, "settings.json")
        with locked(path):
            current = _merged(read_json(path, {}))
            for section, value in (changes(current) if callable(changes) else changes).items():
                current[section] = value
            current["updated_at"] = _now()
            write_json(path, current)
        return _merged(current)

    # -- the uploaded picture -------------------------------------------------
    def save_image(self, bot_id: str, data: bytes) -> dict:
        kind = sniff_image(data)
        if kind is None:
            raise SettingsError("That is not a PNG, JPEG, GIF or WebP picture.")
        if len(data) > IMAGE_MAX:
            raise SettingsError(f"The picture is too large ({len(data):,} bytes; at most {IMAGE_MAX:,}). "
                                "Use a smaller one; the app shrinks pictures before it sends them.")
        self._folder(bot_id)
        for other in IMAGE_TYPES.values():
            stale = self._path(bot_id, "avatar" + other)
            if other != IMAGE_TYPES[kind] and stale.exists():
                stale.unlink()
        self._write(self._path(bot_id, "avatar" + IMAGE_TYPES[kind]), data)
        settings = self.settings(bot_id)
        look = dict(settings["look"], style="image")
        return self.save_settings(bot_id, {"image": {"type": kind, "bytes": len(data), "updated_at": _now()},
                                           "look": look})

    def image(self, bot_id: str) -> tuple[bytes, str] | None:
        info = self.settings(bot_id)["image"]
        if not info:
            return None
        path = self._path(bot_id, "avatar" + IMAGE_TYPES[info["type"]])
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | hostos.O_BINARY)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(IMAGE_MAX + 1)
        return (data, info["type"]) if sniff_image(data) == info["type"] else None

    def delete_image(self, bot_id: str) -> dict:
        for ext in IMAGE_TYPES.values():
            path = self._path(bot_id, "avatar" + ext)
            if path.exists():
                path.unlink()
        settings = self.settings(bot_id)
        look = dict(settings["look"])
        if look["style"] == "image":
            look["style"] = "mascot"
        return self.save_settings(bot_id, {"image": None, "look": look})

    # -- MEMORY.md and the topic files, with every change recorded --------------
    def _file_for(self, bot_id: str, rel: str) -> Path:
        if not _REL.match(rel):
            raise SettingsError("Not a memory file.", "forbidden")
        if rel == MEMORY_FILE:
            return self._path(bot_id, MEMORY_FILE)
        return self._path(bot_id, "memory", "topics", rel.split("/", 1)[1])

    def memory(self, bot_id: str) -> dict:
        path = self._path(bot_id, MEMORY_FILE)
        text = self._read(path) or ""
        return {"file": MEMORY_FILE, "text": text, "chars": len(text), "max_chars": MEMORY_MAX,
                "updated_at": _mtime(path)}

    def save_memory(self, bot_id: str, text: object, *, by: str, by_name: str = "") -> dict | None:
        return self._save(bot_id, MEMORY_FILE, clean_text(text, MEMORY_MAX, "MEMORY.md text"), by=by,
                          by_name=by_name)

    def topics(self, bot_id: str) -> list[dict]:
        folder = self._path(bot_id, "memory", "topics")
        if not folder.is_dir():
            return []
        out = []
        for entry in sorted(folder.iterdir(), key=lambda p: p.name):
            if entry.suffix == ".md" and NAME.match(entry.stem) and entry.is_file() and not hostos.is_link(entry):
                st = entry.stat()
                out.append({"name": entry.stem, "file": f"topics/{entry.name}", "bytes": st.st_size,
                            "updated_at": _now(st.st_mtime)})
        return out

    def topic(self, bot_id: str, name: str) -> dict:
        name = file_name(name, "topic name")
        path = self._path(bot_id, "memory", "topics", name + ".md")
        text = self._read(path)
        if text is None:
            raise SettingsError(f"There is no topic file called {name!r}.", "not_found")
        return {"name": name, "file": f"topics/{name}.md", "text": text, "chars": len(text),
                "max_chars": TOPIC_MAX, "updated_at": _mtime(path)}

    def save_topic(self, bot_id: str, name: object, text: object, *, by: str, by_name: str = "",
                   create_only: bool = False) -> tuple[str, dict | None]:
        name = file_name(name, "topic name")
        body = clean_text(text, TOPIC_MAX, "topic text")
        path = self._path(bot_id, "memory", "topics", name + ".md")
        if not path.exists():
            if len(self.topics(bot_id)) >= MAX_TOPICS:
                raise SettingsError(f"This bot already has {MAX_TOPICS} topic files. Delete one first.", "conflict")
        elif create_only:
            raise SettingsError(f"There is already a topic file called {name!r}.", "conflict")
        return name, self._save(bot_id, f"topics/{name}.md", body, by=by, by_name=by_name)

    def delete_topic(self, bot_id: str, name: str, *, by: str, by_name: str = "") -> dict:
        name = file_name(name, "topic name")
        if not self._path(bot_id, "memory", "topics", name + ".md").exists():
            raise SettingsError(f"There is no topic file called {name!r}.", "not_found")
        change = self._save(bot_id, f"topics/{name}.md", None, by=by, by_name=by_name)
        assert change is not None
        return change

    def _save(self, bot_id: str, rel: str, after: str | None, *, by: str, by_name: str = "",
              undo_of: str | None = None) -> dict | None:
        """Write (or, with None, delete) one memory file and record the change. None if nothing changed."""
        self._folder(bot_id, "memory")
        if rel != MEMORY_FILE:
            self._folder(bot_id, "memory", "topics")
        log_path = self._path(bot_id, "memory", "changes.json")
        with locked(log_path):
            path = self._file_for(bot_id, rel)
            before = self._read(path)
            if rel == MEMORY_FILE and after is not None and before is None and after == "":
                return None                            # an empty memory that never existed: nothing to record
            if before == after:
                return None
            if after is None:
                path.unlink()
            else:
                self._write(path, after.encode("utf-8"))
            return self._record(bot_id, rel, before, after, by=by, by_name=by_name, undo_of=undo_of)

    def _record(self, bot_id: str, rel: str, before: str | None, after: str | None, *, by: str, by_name: str,
                undo_of: str | None) -> dict:
        """Called with the change log locked."""
        log_path = self._path(bot_id, "memory", "changes.json")
        data = read_json(log_path, None) or {"version": 1, "changes": []}
        added, removed, diff = _diff(before, after)
        action = ("undone" if undo_of else "created" if before is None else "deleted" if after is None
                  else "edited")
        label = "MEMORY.md" if rel == MEMORY_FILE else f"topic {rel.split('/', 1)[1][:-3]}"
        change = {"id": "c-" + _random.token_hex(4), "at": _now(), "epoch": time.time(), "file": rel,
                  "action": action, "by": by, "by_name": by_name[:80], "added": added, "removed": removed,
                  "diff": diff, "undo_of": undo_of, "undone_by": None,
                  "summary": (f"put {label} back as it was before {undo_of}" if undo_of else f"{action} {label}")}
        history = self._folder(bot_id, "memory", "history")
        self._write(history / f"{change['id']}.json",
                    json.dumps({"file": rel, "before": before, "after": after}, ensure_ascii=False).encode("utf-8"))
        if undo_of:
            for old in data["changes"]:
                if old["id"] == undo_of:
                    old["undone_by"] = change["id"]
        data["changes"].append(change)
        dropped, data["changes"] = data["changes"][:-CHANGES_KEPT], data["changes"][-CHANGES_KEPT:]
        write_json(log_path, data)
        for old in dropped:
            try:
                (history / f"{old['id']}.json").unlink()
            except OSError:
                pass
        return change

    def changes(self, bot_id: str, limit: int = 100) -> list[dict]:
        path = self._path(bot_id, "memory", "changes.json")
        if not path.exists():
            return []
        with locked(path):
            data = read_json(path, None) or {"changes": []}
        return list(reversed(data["changes"]))[:limit]

    def undo(self, bot_id: str, change_id: str, *, by: str, by_name: str = "", force: bool = False) -> dict:
        """Put the file back exactly as it was before that change. The undo is itself a change.
        If the file was changed again since, undoing would also throw those later changes away:
        that is refused unless `force` says the owner was told and agreed."""
        if not CHANGE_ID.match(change_id or ""):
            raise SettingsError("There is no such change.", "not_found")
        log_path = self._path(bot_id, "memory", "changes.json")
        with locked(log_path):
            data = read_json(log_path, None) or {"changes": []}
        change = next((c for c in data["changes"] if c["id"] == change_id), None)
        if change is None:
            raise SettingsError(f"There is no change {change_id} (only the last {CHANGES_KEPT} are kept).",
                                "not_found")
        snap_path = self._path(bot_id, "memory", "history", f"{change_id}.json")
        raw = self._read(snap_path)
        if raw is None:
            raise SettingsError(f"The record of what {change_id} changed is missing, so it cannot be undone.",
                                "conflict")
        try:
            snap = json.loads(raw)
        except ValueError:
            raise SettingsError(f"The record of what {change_id} changed is damaged; nothing was done.",
                                "conflict") from None
        rel = snap.get("file")
        if rel != change["file"] or not _REL.match(str(rel or "")):
            raise SettingsError(f"The record of {change_id} does not match its file; nothing was done.", "conflict")
        before = snap.get("before")
        if before is not None and not isinstance(before, str):
            raise SettingsError(f"The record of {change_id} is damaged; nothing was done.", "conflict")
        if not force and self._read(self._file_for(bot_id, rel)) != snap.get("after"):
            later = [c["id"] for c in data["changes"] if c["file"] == rel and c.get("epoch", 0) > change.get("epoch", 0)]
            raise SettingsError(f"{rel} has changed since {change_id} ({', '.join(later) or 'by hand'}). Undoing it would "
                                "also throw those later changes away. Undo the later ones first, or confirm "
                                '({"force": true}).', "conflict")
        done = self._save(bot_id, rel, before, by=by, by_name=by_name, undo_of=change_id)
        if done is None:
            raise SettingsError(f"{rel} is already as it was before {change_id}; nothing to undo.", "conflict")
        return done

    # -- daily logs: written by the service, read by the owner -------------------
    def append_log(self, bot_id: str, line: str, when: float | None = None) -> None:
        when = time.time() if when is None else when
        folder = self._folder(bot_id, "memory", "logs")
        path = folder / (time.strftime("%Y-%m-%d", time.localtime(when)) + ".md")
        text = " ".join(str(line).split())[:600]
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | hostos.O_BINARY
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"- {time.strftime('%H:%M', time.localtime(when))} · {text}\n")

    def logs(self, bot_id: str, limit: int = LOGS_LISTED) -> list[dict]:
        folder = self._path(bot_id, "memory", "logs")
        if not folder.is_dir():
            return []
        out = []
        for entry in sorted(folder.iterdir(), key=lambda p: p.name, reverse=True):
            if len(out) >= limit:
                break
            if entry.suffix != ".md" or not DATE.match(entry.stem) or hostos.is_link(entry) or not entry.is_file():
                continue
            text = self._read(entry, LOG_TEXT_MAX) or ""
            st = entry.stat()
            out.append({"date": entry.stem, "bytes": st.st_size, "updated_at": _now(st.st_mtime),
                        "lines": text.count("\n"), "text": text[:LOG_TEXT_MAX],
                        "truncated": st.st_size > LOG_TEXT_MAX})
        return out

    # -- skills ------------------------------------------------------------------
    def _skill_index(self, bot_id: str) -> dict:
        data = read_json(self._path(bot_id, "skills", "index.json"), None)
        if not isinstance(data, dict) or not isinstance(data.get("skills"), dict):
            return {"version": 1, "skills": {}}
        return data

    def skills(self, bot_id: str) -> list[dict]:
        if not self._path(bot_id, "skills").is_dir():
            return []
        index = self._skill_index(bot_id)["skills"]
        out = []
        for name in sorted(index):
            if not NAME.match(name):
                continue
            path = self._path(bot_id, "skills", name, "SKILL.md")
            if not path.is_file():
                continue
            meta = index[name]
            out.append({"name": name, "description": meta.get("description", ""), "source": meta.get("source", ""),
                        "enabled": bool(meta.get("enabled", True)), "added_at": meta.get("added_at"),
                        "updated_at": meta.get("updated_at"), "bytes": path.stat().st_size})
        return out

    def skill(self, bot_id: str, name: str) -> dict:
        name = file_name(name, "skill name")
        found = next((s for s in self.skills(bot_id) if s["name"] == name), None)
        if found is None:
            raise SettingsError(f"There is no skill called {name!r}.", "not_found")
        return dict(found, text=self._read(self._path(bot_id, "skills", name, "SKILL.md"), SKILL_MAX) or "")

    def add_skill(self, bot_id: str, name: str, text: str, *, source: str) -> tuple[dict, bool]:
        """Install (or replace) one skill. Returns (the skill, whether it was new)."""
        # A skill is a folder beside skills/index.json: no dots, so no name can ever be that file.
        name = file_name(file_name(name, "skill name").replace(".", "-"), "skill name")
        if name in _RESERVED_SKILLS:
            name = f"{name}-skill"
        data = text.encode("utf-8")
        if len(data) > SKILL_MAX:
            raise SettingsError(f"The skill {name!r} is too large ({len(data):,} bytes; at most {SKILL_MAX:,}).")
        _, description = parse_skill(text)
        self._folder(bot_id, "skills")
        index_path = self._path(bot_id, "skills", "index.json")
        with locked(index_path):
            index = self._skill_index(bot_id)
            new = name not in index["skills"]
            if new and len(index["skills"]) >= MAX_SKILLS:
                raise SettingsError(f"This bot already has {MAX_SKILLS} skills. Delete one first.", "conflict")
            self._write(self._folder(bot_id, "skills", name) / "SKILL.md", data)
            entry = index["skills"].get(name) or {"enabled": True, "added_at": _now()}
            entry.update(description=description, source=source[:300], updated_at=_now())
            index["skills"][name] = entry
            write_json(index_path, index)
        return next(s for s in self.skills(bot_id) if s["name"] == name), new

    def set_skill(self, bot_id: str, name: str, enabled: bool) -> dict:
        name = file_name(name, "skill name")
        index_path = self._path(bot_id, "skills", "index.json")
        if not index_path.parent.is_dir():
            raise SettingsError(f"There is no skill called {name!r}.", "not_found")
        with locked(index_path):
            index = self._skill_index(bot_id)
            if name not in index["skills"]:
                raise SettingsError(f"There is no skill called {name!r}.", "not_found")
            index["skills"][name]["enabled"] = bool(enabled)
            index["skills"][name]["updated_at"] = _now()
            write_json(index_path, index)
        return next(s for s in self.skills(bot_id) if s["name"] == name)

    def delete_skill(self, bot_id: str, name: str) -> dict:
        name = file_name(name, "skill name")
        index_path = self._path(bot_id, "skills", "index.json")
        if not index_path.parent.is_dir():
            raise SettingsError(f"There is no skill called {name!r}.", "not_found")
        with locked(index_path):
            index = self._skill_index(bot_id)
            if name not in index["skills"]:
                raise SettingsError(f"There is no skill called {name!r}.", "not_found")
            gone = dict(index["skills"].pop(name), name=name)
            folder = self._path(bot_id, "skills", name)
            if folder.is_dir():
                for entry in folder.iterdir():
                    if entry.is_file() or hostos.is_link(entry):
                        entry.unlink()
                folder.rmdir()
            write_json(index_path, index)
        return gone

    # -- what a turn sees ---------------------------------------------------------
    def prompt_context(self, bot_id: str, message: str) -> dict:
        """MEMORY.md always; the topic files and skills this message is about, within a budget;
        the names of the rest, so the bot knows they exist. Daily logs never."""
        out = {"memory": "", "topics": [], "topics_loaded": [], "skills": [], "skills_loaded": [], "cut": []}
        if not self.has_folder(bot_id):
            return out
        # Limits are characters; a UTF-8 character is at most 4 bytes, so read that much and cut by characters.
        # Each part stands alone: a damaged skills folder never takes MEMORY.md (or the soul) out of a turn.
        try:
            out["memory"] = (self._read(self._path(bot_id, MEMORY_FILE), MEMORY_MAX * 4) or "")[:MEMORY_MAX].strip()
        except (SettingsError, StorageError, OSError) as exc:
            out["cut"].append(f"MEMORY.md (unreadable: {exc})")
        budget = PROMPT_BUDGET
        try:
            for topic in self.topics(bot_id):
                out["topics"].append(topic["name"])
                if mentions(message, topic["name"]):
                    text = (self._read(self._path(bot_id, "memory", "topics", topic["name"] + ".md"), TOPIC_MAX * 4)
                            or "")[:TOPIC_MAX].strip()
                    if text and len(text) <= budget:
                        out["topics_loaded"].append((topic["name"], text))
                        budget -= len(text)
                    elif text:
                        out["cut"].append(f"topic {topic['name']}")
        except (SettingsError, StorageError, OSError) as exc:
            out["cut"].append(f"topic files (unreadable: {exc})")
        try:
            for skill in self.skills(bot_id):
                if not skill["enabled"]:
                    continue
                out["skills"].append((skill["name"], skill["description"], skill["source"]))
                if mentions(message, skill["name"], skill["description"]):
                    text = (self._read(self._path(bot_id, "skills", skill["name"], "SKILL.md"), SKILL_MAX)
                            or "").strip()
                    if text and len(text) <= budget:
                        out["skills_loaded"].append((skill["name"], text, skill["source"]))
                        budget -= len(text)
                    elif text:
                        out["cut"].append(f"skill {skill['name']}")
        except (SettingsError, StorageError, OSError) as exc:
            out["cut"].append(f"skills (unreadable: {exc})")
        return out

    def retire(self, bot_id: str) -> str | None:
        """A removed bot's folder is set aside, not deleted (owner data), so a new bot that gets the same id
        starts clean. Returns where it went, or None if there was nothing."""
        here = self._path(bot_id)
        if not here.is_dir():
            return None
        aside = self.root / f".removed-{bot_id}-{time.strftime('%Y%m%d-%H%M%S')}"
        os.rename(here, aside)
        return str(aside)


# ---------------------------------------------------------------- importing skills from GitHub

_HOSTS = {"api.github.com", "raw.githubusercontent.com"}
_OWNER_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_SEGMENT = re.compile(r"^[A-Za-z0-9._ -]{1,100}$")
MAX_IMPORT = 20


def parse_repo(spec: object) -> tuple[str, str, str, str]:
    """owner/repo[/path], or a github.com address (…/tree/<ref>/<path> too). → (owner, repo, ref, path)."""
    text = str(spec or "").strip()
    if not text:
        raise SettingsError("Say which repository: owner/repo, or its https://github.com/… address.")
    ref = ""
    if text.lower().startswith(("http://", "https://")):
        url = urllib.parse.urlsplit(text)
        if url.scheme != "https" or url.hostname not in ("github.com", "www.github.com"):
            raise SettingsError("Only https://github.com/… addresses can be imported.")
        parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
        if len(parts) >= 4 and parts[2] in ("tree", "blob"):
            ref, rest = parts[3], parts[4:]
            parts = parts[:2] + rest
    else:
        parts = [p for p in text.split("/") if p]
    if len(parts) < 2:
        raise SettingsError("Say which repository: owner/repo, or its https://github.com/… address.")
    owner, repo, rest = parts[0], parts[1].removesuffix(".git"), parts[2:]
    if rest and rest[-1].lower() == "skill.md":
        rest = rest[:-1]
    if not _OWNER_REPO.match(owner) or not _REPO.match(repo) or repo in (".", "..") or \
            not all(_SEGMENT.match(p) and p not in (".", "..") for p in rest):
        raise SettingsError("That does not look like a GitHub repository (owner/repo).")
    if ref and not re.match(r"^[A-Za-z0-9._/-]{1,100}$", ref):
        raise SettingsError("That branch or tag name cannot be used.")
    return owner, repo, ref, "/".join(rest)


class _OnlyGitHub(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).hostname not in _HOSTS or not newurl.startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "redirect away from GitHub refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def https_get(url: str, max_bytes: int = 1_048_576, timeout: float = 20.0) -> bytes | None:
    """GET one GitHub address. None on 404; SettingsError on anything else that went wrong."""
    if urllib.parse.urlsplit(url).hostname not in _HOSTS or not url.startswith("https://"):
        raise SettingsError("Skills are only fetched from GitHub.")
    opener = urllib.request.build_opener(_OnlyGitHub())
    request = urllib.request.Request(url, headers={"User-Agent": "TolkienAI-skill-import",
                                                   "Accept": "application/vnd.github+json"})
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        if exc.code in (403, 429):
            raise SettingsError("GitHub refused the request just now (its limit for unsigned requests is about "
                                "60 an hour). Try again later.", "conflict") from None
        raise SettingsError(f"GitHub answered {exc.code}; nothing was imported.", "conflict") from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise SettingsError(f"Could not reach GitHub ({reason}); nothing was imported.", "conflict") from None
    if len(data) > max_bytes:
        raise SettingsError("GitHub sent more than a skill can be; nothing was imported.")
    return data


class SkillImporter:
    """Finds SKILL.md files in a GitHub repository: at the path given, or one folder down (also inside a
    `skills/` folder). Only the SKILL.md text is taken — nothing in the repository is ever run."""

    def __init__(self, fetch: Callable[[str], bytes | None] | None = None):
        self.fetch = fetch or (lambda url: https_get(url))

    def _listing(self, owner: str, repo: str, ref: str, path: str) -> list | dict | None:
        url = f"https://api.github.com/repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}"
        if ref:
            url += "?ref=" + urllib.parse.quote(ref, safe="")
        raw = self.fetch(url)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise SettingsError("GitHub sent an answer this service cannot read; nothing was imported.",
                                "conflict") from None

    def _raw(self, owner: str, repo: str, ref: str, path: str) -> str | None:
        url = (f"https://raw.githubusercontent.com/{owner}/{repo}/{urllib.parse.quote(ref or 'HEAD', safe='')}/"
               f"{urllib.parse.quote(path)}")
        data = self.fetch(url)
        if data is None:
            return None
        if len(data) > SKILL_MAX:
            raise SettingsError(f"{path} is too large to be a skill ({len(data):,} bytes; at most {SKILL_MAX:,}).")
        return data.decode("utf-8", errors="replace")

    def find(self, spec: object) -> tuple[str, list[tuple[str, str, str]]]:
        """→ (the repository as written back, [(name, SKILL.md text, source), …])."""
        owner, repo, ref, path = parse_repo(spec)
        where = f"{owner}/{repo}" + (f"/{path}" if path else "")
        listing = self._listing(owner, repo, ref, path)
        if listing is None:
            raise SettingsError(f"GitHub has no public repository or folder {where}.", "not_found")
        found: list[tuple[str, str, str]] = []

        def take(folder: str, fallback_name: str) -> None:
            text = self._raw(owner, repo, ref, (folder + "/" if folder else "") + "SKILL.md")
            if text is not None:
                name, _ = parse_skill(text)
                found.append((name or fallback_name, text, f"github:{owner}/{repo}" + (f"/{folder}" if folder else "")))

        entries = listing if isinstance(listing, list) else [listing]
        names = {e.get("name"): e for e in entries if isinstance(e, dict)}
        if "SKILL.md" in names and names["SKILL.md"].get("type") == "file":
            take(path, path.rsplit("/", 1)[-1] if path else repo)
        else:
            folders = [e for e in entries if isinstance(e, dict) and e.get("type") == "dir"]
            inner = next((e for e in folders if str(e.get("name")).lower() == "skills"), None)
            if inner is not None:
                deeper = self._listing(owner, repo, ref, str(inner.get("path") or ""))
                if isinstance(deeper, list):
                    folders = [e for e in deeper if isinstance(e, dict) and e.get("type") == "dir"] + \
                              [e for e in folders if e is not inner]
            for entry in folders[:MAX_IMPORT * 2]:
                if len(found) >= MAX_IMPORT:
                    break
                folder = str(entry.get("path") or "")
                if folder and all(_SEGMENT.match(p) for p in folder.split("/")):
                    take(folder, str(entry.get("name") or "skill"))
        if not found:
            raise SettingsError(f"No SKILL.md was found in {where} (looked at the top and one folder down, "
                                "including a skills/ folder).", "not_found")
        return where, found
