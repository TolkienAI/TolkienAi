"""What a plugin is (Hermes-parity Phase 1).

A plugin is one feature the owner can switch on and off: its own routes in the
API, its own slash commands, its own background loop and its own skills. It is
never a way around the rules — every route still needs a paired device with the
right capability, every change is audit-logged, and a tool call still goes
through the one tool gate (allowlist, approvals, sandbox).

Two kinds:

  built-in   Python code shipped in this repo (tolkienai/plugins/*). Reviewed
             like the rest of the service. Off until the owner switches it on,
             unless it says otherwise.
  local      a folder the owner drops in ~/.tolkienai/plugins/<id>/ with a
             plugin.json and, optionally, skills/<name>/SKILL.md. DATA ONLY:
             a local plugin can never carry code, so loading one runs nothing.
  git        code the owner installed from a Git URL, with an explicit
             confirm (plugins/gitcode.py). It can only add tools, and its code
             runs only through the tool gate: audited, asking the owner every
             time, in the sandbox, pinned to the commit and file hashes.

A plugin that needs a key reads it from ~/.tolkienai/secrets.env. Without the
key it reports "not configured" — it never errors the service.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
CATEGORIES = ("crew", "automation", "workspace", "doors", "media", "tools", "integration", "skills")
TIERS = ("built-in", "local", "git")
STATES = ("ready", "not_configured", "error")


class PluginError(Exception):
    """A plain-words refusal. `code` is one of the API's error codes."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Route:
    """One API route a plugin answers. `handler(app, request, node, match)` returns a dict
    (sent as {"ok": true, ...}) or a Raw. `capability` is the device capability it needs."""
    method: str
    pattern: re.Pattern
    capability: str
    handler: Callable[..., Any]
    summary: str = ""


@dataclass
class Raw:
    """A non-JSON answer (an artifact's bytes, an exported file)."""
    body: bytes
    content_type: str
    headers: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Status:
    state: str            # ready | not_configured | error
    detail: str = ""


def route(method: str, pattern: str, capability: str, handler: Callable[..., Any], summary: str = "") -> Route:
    return Route(method.upper(), re.compile("^" + pattern + "$"), capability, handler, summary)


class Plugin:
    """Base class for built-in plugins. Subclasses set the class attributes and override what they use."""
    id = ""
    name = ""
    version = "1.0.0"
    category = "tools"
    summary = ""                       # one line for the card
    description = ""                   # the longer text on the plugin's page
    tier = "built-in"
    default_enabled = False
    needs_secrets: tuple[str, ...] = ()   # names in secrets.env; missing -> not_configured

    def __init__(self, host):
        self.host = host

    # -- what the owner sees ------------------------------------------------
    def status(self) -> Status:
        missing = [name for name in self.needs_secrets if not self.host.secrets.has(name)]
        if missing:
            return Status("not_configured", f"Not configured: put {', '.join(missing)} in "
                                            "~/.tolkienai/secrets.env (mode 600), then restart the service.")
        return Status("ready")

    # -- what it adds ---------------------------------------------------------
    def routes(self) -> list[Route]:
        return []

    def commands(self) -> list:
        """Slash commands (tolkienai.slash.Command) this plugin adds to chat."""
        return []

    def skills_dir(self) -> Path | None:
        return None

    def loop(self, stop, is_on: Callable[[], bool]) -> None:
        """A background loop, run by the service in its own thread. `is_on()` says whether the owner
        still has the plugin switched on; the loop must check it every pass. Default: none."""
        return None

    has_loop = False

    @property
    def enabled(self) -> bool:
        return self.host.plugins.enabled(self.id)

    def require_on(self) -> None:
        if not self.enabled:
            raise PluginError(f"The {self.name} plugin is switched off. Switch it on: "
                              f"POST /api/v1/plugins/{self.id}/enable", "conflict")


class LocalPlugin(Plugin):
    """A data-only plugin from ~/.tolkienai/plugins/<id>/plugin.json. It carries skills, nothing else."""
    tier = "local"

    def __init__(self, host, folder: Path, manifest: dict):
        super().__init__(host)
        self.folder = folder
        self.id = manifest["id"]
        self.name = manifest["name"]
        self.version = manifest.get("version") or "1.0.0"
        self.category = manifest.get("category") or "skills"
        self.summary = manifest.get("summary") or ""
        self.description = manifest.get("description") or self.summary
        self.default_enabled = bool(manifest.get("default_enabled", False))
        self.author = manifest.get("author") or "you"

    def skills_dir(self) -> Path | None:
        path = self.folder / "skills"
        return path if path.is_dir() else None


def read_manifest(folder: Path, taken: set[str]) -> dict:
    """A local plugin's plugin.json, checked. Raises PluginError with the reason it was not loaded."""
    import json
    path = folder / "plugin.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PluginError(f"{folder.name}: no plugin.json") from None
    except (OSError, ValueError) as exc:
        raise PluginError(f"{folder.name}: plugin.json is not readable JSON ({exc.__class__.__name__})") from None
    if not isinstance(data, dict):
        raise PluginError(f"{folder.name}: plugin.json must be a JSON object")
    pid = str(data.get("id") or "")
    if not ID.match(pid) or pid != folder.name:
        raise PluginError(f"{folder.name}: `id` must match the folder name (lower-case letters, digits, dash)")
    if pid in taken:
        raise PluginError(f"{folder.name}: the id {pid!r} is already a built-in plugin's")
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        raise PluginError(f"{folder.name}: `name` is required")
    for key in ("module", "code", "entry", "main", "script", "command"):
        if key in data:
            raise PluginError(f"{folder.name}: local plugins carry data only — `{key}` is not allowed")
    category = data.get("category") or "skills"
    if category not in CATEGORIES:
        raise PluginError(f"{folder.name}: `category` must be one of {', '.join(CATEGORIES)}")
    for key in ("version", "summary", "description", "author"):
        if key in data and not isinstance(data[key], str):
            raise PluginError(f"{folder.name}: `{key}` must be text")
    data["name"] = " ".join(data["name"].split())[:60]
    data["category"] = category
    return data
