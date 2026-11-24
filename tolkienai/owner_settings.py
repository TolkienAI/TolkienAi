"""The owner's settings the apps edit (Hermes-parity Phase 3, item 21): <home>/settings.json.

  notifications   mute interface sounds; the completion-sound preset; which alerts. The service only
                  stores the choice — each app plays (or does not play) the sound itself.
  safety          ONLY EVER TIGHTER than the configuration: switch commands off; shorten the approval
                  deadline (never past the configured one, at most 10 minutes); switch allowlisted forms
                  off (those commands then ask first). Nothing here can add a form, widen a rule, or
                  approve anything by itself — the allowlist only changes through
                  docs/ALLOWLIST-APPROVED.md, and every approval is the owner's own tap.
  web             switch the web-fetch tool off (and back on, to what the configuration allows). The
                  "only pages you linked open without asking" rule is fixed on.

  decision       the decision layer (tolkienai/router): which free model decides, the alternate, the credits
                 floor, and an on/off switch each for model-picking, room-picking and extraction.
  backup_model   the backup brain tried once when the chosen brain fails before it starts: on/off, one
                  provider, one model (config shape `agent.backup`). Validated against the configured brains
                  and the provider catalog; takes effect at once, no restart.

Workspace (the file jail) is read-only here: its place and rules are fixed in code, on purpose.
Appearance, keyboard shortcuts, voice and the accent colour are the apps' own (client half).
"""

from __future__ import annotations

import copy
import unicodedata
from pathlib import Path

from .reasoning import LEVELS
from .storage import locked, read_json, write_json

MAX_STANDING_PREFERENCES_CHARS = 2000
SOUND_PRESETS = ("none", "soft-chime", "three-note", "bell", "pop", "wood-block")
ALERTS = ("approval_needed", "task_done", "task_failed", "turn_done", "job_done")
DEFAULTS = {
    "notifications": {"mute_interface_sounds": False, "completion_sound": "soft-chime",
                      "alerts": {"approval_needed": True, "task_done": True, "task_failed": True, "turn_done": False,
                                 "job_done": True}},
    "safety": {"commands_enabled": True, "approval_timeout_s": None, "forms_off": []},
    "web": {"web_fetch": True},
    # The backup brain (config shape agent.backup). None = "not chosen here": the config's value stands.
    "backup_model": {"enabled": None, "provider": None, "model": None},
    # The decision layer: one free model that picks the model for a task, picks the bot in Auto rooms, and
    # reads messages. Each job has its own switch. `floor_usd`: the router never picks a metered provider
    # whose balance is at or under this.
    "decision": {"model_picking": False, "room_picking": True, "extraction": True,
                 "chooser": "gemini", "alternate": "", "floor_usd": 1.0},
    # Gates a new bot's tool defaults (item #53): false = every new bot starts chat-only (and so does the
    # chief, until this is set), true = a new bot starts with the basic read-only abilities on. One-way —
    # finishing the walkthrough again does not clear it; a bot's tools are then only switched off in its
    # own settings, never by clearing this flag.
    "walkthrough": {"completed": False},
    # "Second look" (item #57): an answer-verification pass, OFF by default. A bot's own setting (None here
    # = follow this default) can turn it on or off for just that bot. `checker_brain` empty = the free-tier
    # default (mirrors backup_model's own default pick). Never runs in private mode, whatever this says.
    "second_look": {"enabled": False, "checker_brain": ""},
    # Reasoning level (item #0): the owner-wide default; a bot, a conversation, or a task can
    # narrow it further still.
    "reasoning": {"default_level": "medium"},
    # Standing preferences (item #4): one preference text the owner sets once, folded into every bot's
    # system prompt on a private door -- the chief and every crew bot alike.
    "standing_preferences": {"text": ""},
}


class SettingsError(Exception):
    pass


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (over or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        elif key in out:
            out[key] = copy.deepcopy(value)
    return out


class OwnerSettings:
    def __init__(self, home: Path):
        self.path = Path(home) / "settings.json"

    def all(self) -> dict:
        return _merge(DEFAULTS, read_json(self.path, None) or {})

    def save(self, section: str, changes: dict, *, agent) -> dict:
        if section not in DEFAULTS:
            raise SettingsError(f"There is no {section!r} settings section.")
        if not isinstance(changes, dict) or not changes:
            raise SettingsError("Send the settings to change, as an object.")
        unknown = set(changes) - set(DEFAULTS[section])
        if unknown:
            raise SettingsError(f"Not a {section} setting: {', '.join(sorted(unknown))}. "
                                f"Settings: {', '.join(DEFAULTS[section])}.")
        clean = getattr(self, f"_check_{section}")(changes, agent)
        with locked(self.path):
            data = read_json(self.path, None) or {}
            data[section] = _merge(_merge(DEFAULTS[section], data.get(section) or {}), clean)
            write_json(self.path, data)
        apply(self.all(), agent)
        return self.all()[section]

    # -- checks: what each section accepts ------------------------------------------
    @staticmethod
    def _check_reasoning(changes: dict, agent) -> dict:
        if "default_level" in changes and changes["default_level"] not in LEVELS:
            raise SettingsError(f"`default_level` is one of: {', '.join(LEVELS)}.")
        return changes

    @staticmethod
    def _check_second_look(changes: dict, agent) -> dict:
        if "enabled" in changes and not isinstance(changes["enabled"], bool):
            raise SettingsError("`enabled` is true or false.")
        if "checker_brain" in changes:
            v = changes["checker_brain"]
            if v not in (None, "") and v not in agent.brains:
                raise SettingsError(f"Unknown brain {v!r}. Available: " + (", ".join(agent.brains) or "none"))
        return changes

    @staticmethod
    def _check_standing_preferences(changes: dict, agent) -> dict:
        if "text" in changes:
            text = changes["text"]
            if not isinstance(text, str):
                raise SettingsError("`text` is a string.")
            text = "".join(c for c in text if unicodedata.category(c)[0] != "C" or c in "\n\t")
            if len(text) > MAX_STANDING_PREFERENCES_CHARS:
                raise SettingsError(f"That's too long ({len(text)} characters; at most "
                                    f"{MAX_STANDING_PREFERENCES_CHARS}). Standing preferences are a few lines, "
                                    "not a document.")
            changes["text"] = text
        return changes

    @staticmethod
    def _check_walkthrough(changes: dict, agent) -> dict:
        if "completed" in changes:
            if not isinstance(changes["completed"], bool):
                raise SettingsError("`completed` is true or false.")
            if changes["completed"] is False:
                raise SettingsError("`completed` only goes one way: once the walkthrough is done it stays "
                                    "done. Turn tools off for a bot in its own settings instead.")
        return changes

    @staticmethod
    def _check_notifications(changes: dict, agent) -> dict:
        if "mute_interface_sounds" in changes and not isinstance(changes["mute_interface_sounds"], bool):
            raise SettingsError("`mute_interface_sounds` is true or false.")
        if "completion_sound" in changes and changes["completion_sound"] not in SOUND_PRESETS:
            raise SettingsError(f"`completion_sound` is one of: {', '.join(SOUND_PRESETS)}.")
        alerts = changes.get("alerts")
        if alerts is not None and not (isinstance(alerts, dict) and set(alerts) <= set(ALERTS)
                                       and all(isinstance(v, bool) for v in alerts.values())):
            raise SettingsError(f"`alerts` is an object of true/false for: {', '.join(ALERTS)}.")
        return changes

    @staticmethod
    def _check_safety(changes: dict, agent) -> dict:
        policy = agent.cfg["policy"]
        if "commands_enabled" in changes:
            if not isinstance(changes["commands_enabled"], bool):
                raise SettingsError("`commands_enabled` is true or false.")
            if changes["commands_enabled"] and not policy.get("command_execution_enabled"):
                raise SettingsError("Commands are switched off in the configuration itself; this page can only "
                                    "switch them off, not on past it.")
        if "approval_timeout_s" in changes and changes["approval_timeout_s"] is not None:
            value, ceiling = changes["approval_timeout_s"], int(policy.get("command_approval_timeout_s", 600))
            if not isinstance(value, int) or isinstance(value, bool) or not 30 <= value <= ceiling:
                raise SettingsError(f"`approval_timeout_s` is from 30 to {ceiling} seconds (it can only be made "
                                    "shorter than the configured deadline), or null for the configured one.")
        if "forms_off" in changes:
            known = {f["id"] for f in allowlist_rows(agent)}
            off = changes["forms_off"]
            if not (isinstance(off, list) and all(isinstance(i, str) for i in off)):
                raise SettingsError("`forms_off` is a list of allowlisted form ids (e.g. \"L01\").")
            if set(off) - known:
                raise SettingsError(f"Not an allowlisted form: {', '.join(sorted(set(off) - known))}. Forms can only "
                                    "be switched off here — new ones come only from docs/ALLOWLIST-APPROVED.md.")
        return changes

    def _check_backup_model(self, changes: dict, agent) -> dict:
        from .config import ConfigError, validate_backup
        base = copy.deepcopy(getattr(agent, "backup_base", None) or {})
        current = {k: v for k, v in self.all()["backup_model"].items() if v is not None}
        wanted = {**base, **current}
        clean = dict(changes)
        if "provider" in changes and changes["provider"] != wanted.get("provider") and "model" not in changes:
            clean["model"] = ""                         # a model belongs to its provider: a new provider starts on its own
        for key, value in clean.items():
            if value is not None:
                wanted[key] = value
        if "enabled" in clean and clean["enabled"] is not None and not isinstance(clean["enabled"], bool):
            raise SettingsError("`enabled` is true or false.")
        try:
            validate_backup({"agent": {"backup": wanted}, "brains": agent.cfg.get("brains") or {}})
        except ConfigError as exc:
            raise SettingsError(str(exc)) from None
        return clean

    @staticmethod
    def _check_decision(changes: dict, agent) -> dict:
        from .router.decision import is_confirmed_free
        for key in ("model_picking", "room_picking", "extraction"):
            if key in changes and not isinstance(changes[key], bool):
                raise SettingsError(f"`{key}` is true or false.")
        if "floor_usd" in changes:
            v = changes["floor_usd"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 10000:
                raise SettingsError("`floor_usd` is a dollar amount from 0 to 10000.")
        for key in ("chooser", "alternate"):
            if key not in changes:
                continue
            pid = changes[key]
            if key == "alternate" and pid in ("", None):
                changes[key] = ""
                continue
            if not isinstance(pid, str) or pid not in (agent.cfg.get("brains") or {}):
                raise SettingsError(f"`{key}` is one of the configured brains: "
                                    f"{', '.join(agent.cfg.get('brains') or {})}.")
            if not is_confirmed_free(agent.cfg, pid):
                raise SettingsError(f"{pid} has no confirmed free price in the config, so it cannot make "
                                    "decisions: this layer never makes a paid call. Set its `pricing` to 0.0 "
                                    "only if its provider really gives it to you free.")
        return changes

    @staticmethod
    def _check_web(changes: dict, agent) -> dict:
        if "web_fetch" in changes and not isinstance(changes["web_fetch"], bool):
            raise SettingsError("`web_fetch` is true or false.")
        return changes


def allowlist_rows(agent) -> list[dict]:
    allowlist = agent.tools.allowlist
    usable = {f.id: f for f in allowlist.forms}
    rows = [{"id": f.id, "command": f.command, "purpose": f.purpose, "net": f.net, "usable": True,
             "on": f.id not in allowlist.switched_off} for f in allowlist.forms]
    rows += [{"id": fid, "command": None, "purpose": "", "net": None, "usable": False, "on": False, "why": why}
             for fid, why in allowlist.unusable.items() if fid not in usable]
    return rows


def apply(settings: dict, agent) -> None:
    """Put the owner's settings into the running gate. Always the narrower of the config and the choice."""
    apply_backup(settings, agent)
    apply_second_look(settings, agent)
    apply_reasoning(settings, agent)
    apply_standing_preferences(settings, agent)
    gate, policy = agent.tools, agent.cfg["policy"]
    safety = settings["safety"]
    on = bool(policy.get("command_execution_enabled")) and bool(safety["commands_enabled"])
    gate.commands_enabled = on
    agent.policy.enabled = on
    ceiling = min(float(policy.get("command_approval_timeout_s", 600)), 600.0)
    chosen = safety.get("approval_timeout_s")
    gate.approval_timeout_s = min(ceiling, float(chosen)) if chosen else ceiling
    gate.allowlist.switched_off = set(safety.get("forms_off") or [])
    if settings["web"]["web_fetch"]:
        gate.switched_off -= {"web_fetch", "web_search", "browser"}          # the web switch covers every way out
    else:
        gate.switched_off |= {"web_fetch", "web_search", "browser"}


def apply_backup(settings: dict, agent) -> None:
    """Lay the owner's backup choice over the configured one (agent.backup), live. Unset (None) keeps the config's."""
    chosen = {k: v for k, v in (settings.get("backup_model") or {}).items() if v is not None}
    live = copy.deepcopy(getattr(agent, "backup_base", None) or {})
    live.update(chosen)
    agent.cfg.setdefault("agent", {})["backup"] = live


def apply_second_look(settings: dict, agent) -> None:
    """Lay the owner's Second look default over live agent state (agent.cfg["agent"]["second_look"]), so
    Agent.turn() reads the current choice without a restart."""
    agent.cfg.setdefault("agent", {})["second_look"] = dict(settings.get("second_look")
                                                             or {"enabled": False, "checker_brain": ""})


def apply_reasoning(settings: dict, agent) -> None:
    """Lay the owner's reasoning-level default over live agent state (agent.cfg["agent"]["reasoning"]), so
    Agent.turn() reads the current choice without a restart."""
    agent.cfg.setdefault("agent", {})["reasoning"] = dict(settings.get("reasoning")
                                                          or {"default_level": "medium"})


def apply_standing_preferences(settings: dict, agent) -> None:
    """Lay the owner's standing preferences over live agent state
    (agent.cfg["agent"]["standing_preferences"]), so Agent.turn() reads the current text without a restart."""
    agent.cfg.setdefault("agent", {})["standing_preferences"] = (settings.get("standing_preferences")
                                                                  or {"text": ""}).get("text", "")
