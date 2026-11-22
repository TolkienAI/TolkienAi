"""The skill library: skills as data files the service loads (Hermes-parity Phase 1).

A skill is a folder with a SKILL.md (front matter `name:` / `description:`,
then the know-how in markdown) — the same format a bot's own skills already
use (tolkienai/crew/settings.py). The library is where skills come from before
a bot has them. Sources, highest first (a name is listed once, from the first
source that has it):

  owner      ~/.tolkienai/skills/<name>/SKILL.md     the owner's own
  plugin     <local plugin>/skills/<name>/SKILL.md   from a switched-on local plugin
  library    <repo>/skills/<name>/SKILL.md           shipped with TolkienAI

Installing a library skill into a bot copies its text into that bot's skills
folder (the bot-settings slice's store), where it joins a turn only when the
message is about it. A skill is text; it never adds a tool or a permission.
"""

from __future__ import annotations

from pathlib import Path

from .. import hostos, paths
from ..crew.settings import SKILL_MAX, SettingsError, file_name, parse_skill
from .base import PluginError

LIBRARY_DIR = paths.REPO_ROOT / "skills"


def _read(path: Path) -> str | None:
    try:
        if hostos.is_link(path) or path.stat().st_size > SKILL_MAX:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


class SkillLibrary:
    def __init__(self, registry, library_dir: Path | None = None):
        self.registry = registry
        self.host = registry.host
        self.library_dir = Path(library_dir) if library_dir else LIBRARY_DIR

    def _sources(self) -> list[tuple[str, Path, bool]]:
        """(origin, folder, usable) in priority order."""
        out = [("owner", self.host.home / "skills", True)]
        for plugin in self.registry.all():
            folder = plugin.skills_dir()
            if folder is not None:
                out.append((f"plugin:{plugin.id}", folder, self.registry.enabled(plugin.id)))
        out.append(("library", self.library_dir, True))
        return out

    def _installed(self) -> dict[str, list[str]]:
        """skill name -> the bots that have it installed."""
        crew = self.host.crew
        found: dict[str, list[str]] = {}
        if crew is None:
            return found
        for bot in crew.bots.list():
            try:
                for skill in crew.files.skills(bot["id"]):
                    found.setdefault(skill["name"], []).append(bot["id"])
            except (SettingsError, OSError):
                continue
        return found

    def list(self, *, bot: str | None = None) -> list[dict]:
        installed = self._installed()
        seen: dict[str, dict] = {}
        for origin, folder, usable in self._sources():
            if not folder.is_dir():
                continue
            for sub in sorted(folder.iterdir()):
                if not sub.is_dir():
                    continue
                try:
                    name = file_name(sub.name, "skill name")
                except SettingsError:
                    continue
                text = _read(sub / "SKILL.md")
                if text is None:
                    continue
                if name in seen:
                    seen[name].setdefault("shadows", []).append(origin)
                    continue
                title, description = parse_skill(text)
                seen[name] = {"name": name, "title": title or name, "description": description, "origin": origin,
                              "available": usable, "bytes": len(text.encode("utf-8")),
                              "installed_in": installed.get(name, [])}
        out = sorted(seen.values(), key=lambda s: s["name"])
        if bot:
            out = [dict(s, installed=bot in s["installed_in"]) for s in out]
        return out

    def get(self, name: str) -> dict:
        try:
            name = file_name(name, "skill name")
        except SettingsError as exc:
            raise PluginError(str(exc)) from None
        found = next((s for s in self.list() if s["name"] == name), None)
        if found is None:
            raise PluginError(f"There is no skill called {name!r} in the library.", "not_found")
        for origin, folder, _ in self._sources():
            if origin == found["origin"]:
                return dict(found, text=_read(folder / name / "SKILL.md") or "")
        raise PluginError(f"There is no skill called {name!r} in the library.", "not_found")

    def install(self, name: str, bot_id: str, *, by: str) -> tuple[dict, bool]:
        skill = self.get(name)
        if not skill["available"]:
            raise PluginError(f"The skill {name!r} comes from the {skill['origin'][7:]} plugin, which is switched "
                              "off. Switch the plugin on first.", "conflict")
        crew = self.host.crew
        bot = crew.bots.get(bot_id)
        installed, new = crew.files.add_skill(bot["id"], skill["name"], skill["text"],
                                              source=f"library:{skill['origin']}")
        self.host.audit.write("skill_installed", bot=bot["id"], skill=installed["name"], origin=skill["origin"],
                              decided_by=by, new=new)
        return installed, new
