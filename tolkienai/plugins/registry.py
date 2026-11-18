"""The plugin registry: load, list, switch on, switch off.

Which plugins are on lives in ~/.tolkienai/plugins.json (owner data, mode 600):

    {"version": 1, "plugins": {"<id>": {"enabled": true, "changed_at": "...", "by": "node:n-..."}}}

A plugin missing from that file is at its default (most are off). Local
plugins are re-read from ~/.tolkienai/plugins/ on every listing, so a folder
dropped there shows up without a restart; a folder that is not a valid plugin
is listed under `problems`, never loaded half-way.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

from .. import logs, paths
from ..storage import locked, read_json, write_json
from .base import ID, LocalPlugin, Plugin, PluginError, read_manifest

log = logs.get("plugins")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class PluginHost:
    """What a plugin may reach: the agent (brains, sessions, tool gate, audit, secrets), the crew,
    the owner's data folder. Everything is looked up when used, so a test can swap a part."""

    def __init__(self, agent=None, crew: Callable | object = None, home: Callable[[], Path] | Path | None = None):
        self._agent = agent
        self._crew = crew
        self._home = home
        self.plugins: PluginRegistry | None = None

    @property
    def agent(self):
        return self._agent() if callable(self._agent) else self._agent

    @property
    def crew(self):
        return self._crew() if callable(self._crew) else self._crew

    @property
    def home(self) -> Path:
        if callable(self._home):
            return Path(self._home())
        return Path(self._home) if self._home else paths.home_dir()

    @property
    def secrets(self):
        return self.agent.secrets

    @property
    def audit(self):
        return self.agent.tools.audit

    @property
    def cfg(self) -> dict:
        return self.agent.cfg


def builtin_classes() -> list[type[Plugin]]:
    """Every built-in plugin, in the order the owner sees them. Imported here, not at module
    load, so one plugin's import problem is reported instead of taking the service down."""
    from . import catalog
    return catalog.builtins()


class PluginRegistry:
    def __init__(self, host: PluginHost, builtins: list[type[Plugin]] | None = None, load_git: bool = True):
        self.host = host
        host.plugins = self
        self._builtins: dict[str, Plugin] = {}
        self.problems: list[str] = []
        classes = builtin_classes() if builtins is None else builtins
        for cls in classes:
            try:
                plugin = cls(host)
                if not ID.match(plugin.id) or plugin.id in self._builtins:
                    raise PluginError(f"bad or repeated plugin id {plugin.id!r}")
                self._builtins[plugin.id] = plugin
            except Exception as exc:                 # one broken plugin never stops the others
                self.problems.append(f"{getattr(cls, 'id', cls.__name__)}: {exc}")
                log.error("plugin_load_failed", extra={"plugin": getattr(cls, "id", "?"), "error": str(exc)[:300]})
        self._local_cache: tuple[float, dict[str, LocalPlugin], list[str]] = (0.0, {}, [])
        self._lock = threading.Lock()
        # Code plugins the owner installed from Git (plugins/gitcode.py): tools only, through the tool gate.
        from .gitcode import GitPlugins
        self.git = GitPlugins(self)
        self._git: dict[str, Plugin] = {}
        self._load_git = load_git
        self._git_seen = None
        try:
            installed = sorted(self.git.records()) if load_git else []
        except Exception as exc:                     # an unreadable record never stops the service
            installed = []
            self.problems.append(f"code plugins: {exc}")
        self._git_seen = self._git_stamp()
        for plugin_id in installed:
            if plugin_id in self._builtins:
                self.problems.append(f"{plugin_id}: a Git code plugin with a built-in plugin's id is not loaded")
                continue
            try:
                self.reload_git(plugin_id)
            except Exception as exc:                 # one bad record never stops the others
                self.problems.append(f"{plugin_id}: the code plugin record is unreadable ({exc.__class__.__name__})")
                log.error("code_plugin_unreadable", extra={"plugin": plugin_id, "error": str(exc)[:300]})

    # -- where things are -------------------------------------------------------
    @property
    def state_file(self) -> Path:
        return self.host.home / "plugins.json"

    @property
    def local_dir(self) -> Path:
        return self.host.home / "plugins"

    # -- loading ------------------------------------------------------------------
    def _locals(self) -> tuple[dict[str, LocalPlugin], list[str]]:
        at, found, problems = self._local_cache
        if time.monotonic() - at < 2:
            return found, problems
        found, problems = {}, []
        folder = self.local_dir
        if folder.is_dir():
            for sub in sorted(folder.iterdir()):
                if not sub.is_dir() or sub.name.startswith("."):
                    continue
                try:
                    manifest = read_manifest(sub, set(self._builtins) | set(self._git))
                    found[manifest["id"]] = LocalPlugin(self.host, sub, manifest)
                except PluginError as exc:
                    problems.append(str(exc))
        self._local_cache = (time.monotonic(), found, problems)
        return found, problems

    def all(self) -> list[Plugin]:
        found, _ = self._locals()
        self.sync_git()
        return list(self._builtins.values()) + list(found.values()) + list(self._git.values())

    def get(self, plugin_id: str) -> Plugin:
        self.sync_git()
        plugin = (self._builtins.get(plugin_id) or self._git.get(plugin_id)
                  or self._locals()[0].get(plugin_id))
        if plugin is None:
            raise PluginError(f"There is no plugin {plugin_id!r}.", "not_found")
        return plugin

    def builtin(self, plugin_id: str) -> Plugin | None:
        return self._builtins.get(plugin_id)

    # -- Git code plugins -------------------------------------------------------------
    def _git_stamp(self):
        try:
            st = self.git.record_file.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def sync_git(self) -> None:
        """Pick up installs and removals made by another process (the terminal) without a restart."""
        if not self._load_git:
            return
        stamp = self._git_stamp()
        if stamp == self._git_seen:
            return
        self._git_seen = stamp
        try:
            records = self.git.records()
        except Exception:
            return
        for plugin_id in list(self._git):
            if plugin_id not in records:
                self.drop_git(plugin_id)
        for plugin_id, rec in records.items():
            loaded = self._git.get(plugin_id)
            if plugin_id in self._builtins or (loaded is not None and loaded.record.get("commit") == rec.get("commit")):
                continue
            try:
                self.reload_git(plugin_id)
            except Exception as exc:
                log.error("code_plugin_unreadable", extra={"plugin": plugin_id, "error": str(exc)[:300]})

    def force_off(self, plugin_id: str, *, by: str, forget: bool = False) -> None:
        """A Git plugin installs switched off (and a removed one leaves no switch behind), whatever
        plugins.json said for that id before."""
        with self._lock, locked(self.state_file):
            data = self._state()
            if forget:
                data["plugins"].pop(plugin_id, None)
            else:
                data["plugins"][plugin_id] = {"enabled": False, "changed_at": _now(), "by": by}
            paths.ensure_private_dir(self.state_file.parent)
            write_json(self.state_file, data)

    def taken_ids(self) -> set[str]:
        self.sync_git()
        return set(self._builtins) | set(self._git) | set(self.git.records()) | set(self._locals()[0])

    def reload_git(self, plugin_id: str) -> Plugin:
        from .gitcode import GitCodePlugin
        self.drop_git(plugin_id)
        record = self.git.records()[plugin_id]
        plugin = GitCodePlugin(self.host, self.git, plugin_id, record)
        self._git[plugin_id] = plugin
        return plugin

    def drop_git(self, plugin_id: str) -> None:
        """Forget a Git plugin: its tools are no longer offered or run, and it is switched off."""
        old = self._git.pop(plugin_id, None)
        if old is None:
            return
        gate = getattr(self.host.agent, "tools", None) if self.host.agent is not None else None
        for name in getattr(old, "registered", []):
            if gate is not None and hasattr(gate, "unregister"):
                gate.unregister(name)

    # -- on / off -------------------------------------------------------------------
    def _state(self) -> dict:
        data = read_json(self.state_file, None)
        if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
            data = {"version": 1, "note": "TolkienAI plugins: which are switched on.", "plugins": {}}
        return data

    def enabled(self, plugin_id: str) -> bool:
        try:
            plugin = self.get(plugin_id)
        except PluginError:
            return False
        entry = self._state()["plugins"].get(plugin_id)
        return bool(entry["enabled"]) if isinstance(entry, dict) and "enabled" in entry else plugin.default_enabled

    def set_enabled(self, plugin_id: str, on: bool, *, by: str) -> dict:
        plugin = self.get(plugin_id)
        with self._lock, locked(self.state_file):
            data = self._state()
            before = self.enabled(plugin_id)
            data["plugins"][plugin_id] = {"enabled": bool(on), "changed_at": _now(), "by": by}
            paths.ensure_private_dir(self.state_file.parent)
            write_json(self.state_file, data)
        self.host.audit.write("plugin_enabled" if on else "plugin_disabled", plugin=plugin_id, decided_by=by,
                              was_enabled=before)
        log.info("plugin_switched", extra={"plugin": plugin_id, "enabled": bool(on), "by": by})
        return self.view(plugin)

    # -- views ----------------------------------------------------------------------
    def view(self, plugin: Plugin, detail: bool = False) -> dict:
        try:
            st = plugin.status()
            state, why = st.state, st.detail
        except Exception as exc:                     # a status check never errors the listing
            state, why = "error", f"The status check failed ({exc.__class__.__name__})."
        out = {"id": plugin.id, "name": plugin.name, "version": plugin.version, "category": plugin.category,
               "tier": plugin.tier, "author": getattr(plugin, "author", "TolkienAI"), "summary": plugin.summary,
               "enabled": self.enabled(plugin.id), "default_enabled": plugin.default_enabled,
               "state": state, "detail": why, "needs_secrets": list(plugin.needs_secrets),
               "secrets_present": [n for n in plugin.needs_secrets if self.host.secrets.has(n)]}
        if detail:
            out["description"] = plugin.description or plugin.summary
            out["routes"] = [f"{r.method} {r.pattern.pattern.strip('^$')}" for r in plugin.routes()]
            out["commands"] = [c.name for c in plugin.commands()]
            out["has_loop"] = plugin.has_loop
        if plugin.tier == "git":
            out.update(plugin.view_extra())
        return out

    def listing(self) -> dict:
        _, problems = self._locals()
        plugins = [self.view(p) for p in self.all()]
        categories = sorted({p["category"] for p in plugins})
        return {"plugins": plugins, "categories": categories, "problems": self.problems + problems,
                "counts": {"total": len(plugins), "enabled": sum(1 for p in plugins if p["enabled"]),
                           "skills": len(self.host_skills().list()) if self.host.crew is not None else 0}}

    def host_skills(self):
        from .skills import SkillLibrary
        return SkillLibrary(self)

    # -- what enabled plugins add -----------------------------------------------------
    def routes(self) -> list[tuple[Plugin, object]]:
        out = []
        for plugin in self._builtins.values():
            try:
                out.extend((plugin, r) for r in plugin.routes())
            except Exception as exc:
                log.error("plugin_routes_failed", extra={"plugin": plugin.id, "error": str(exc)[:300]})
        return out

    def commands(self, only_enabled: bool = True) -> list:
        out = []
        for plugin in self._builtins.values():
            if only_enabled and not self.enabled(plugin.id):
                continue
            try:
                out.extend(plugin.commands())
            except Exception as exc:
                log.error("plugin_commands_failed", extra={"plugin": plugin.id, "error": str(exc)[:300]})
        return out

    def start_loops(self, stop: threading.Event) -> list[str]:
        """Start each built-in plugin's background loop. A loop runs whether the plugin is on or off
        and checks `is_on()` itself, so switching a plugin on or off needs no restart."""
        started = []
        for plugin in self._builtins.values():
            if not plugin.has_loop:
                continue

            def run(p=plugin):
                try:
                    p.loop(stop, lambda: self.enabled(p.id))
                except Exception as exc:             # a plugin's loop never takes the service down
                    log.error("plugin_loop_crashed", extra={"plugin": p.id, "error": f"{exc.__class__.__name__}: "
                                                                                       f"{str(exc)[:300]}"})

            threading.Thread(target=run, daemon=True, name=f"plugin-{plugin.id}").start()
            started.append(plugin.id)
        return started
