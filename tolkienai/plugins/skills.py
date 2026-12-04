"""The skill library: skills as data files the service loads (Phase 1).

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

An owner skill imported from a pack also has a license, a permission list and a scan (skillpack.py).
Installing one takes the same call, which first answers with the list; the owner then confirms it.
"""

from __future__ import annotations

from pathlib import Path

from .. import hostos, paths
from ..crew.settings import SKILL_MAX, SettingsError, file_name, parse_skill
from . import skillpack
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
                seen[name] = {"imported": (sub / skillpack.MANIFEST).exists(), "name": name, "title": title or name, "description": description, "origin": origin,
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
                out = dict(found, text=_read(folder / name / "SKILL.md") or "")
                manifest = skillpack.read_pack_manifest(folder / name)
                if manifest is not None:
                    out.update(source=manifest.get("source"), commit=manifest.get("commit"),
                               license=manifest["license"], permissions=skillpack.permission_rows(manifest),
                               needs_answers=skillpack.unanswered(manifest), scan=manifest["scan"],
                               other_tools=manifest.get("other_tools") or [], review=manifest.get("review"),
                               files=sorted(manifest["files"]), digest=skillpack.digest(manifest))
                return out
        raise PluginError(f"There is no skill called {name!r} in the library.", "not_found")

    def folder(self, name: str) -> Path:
        origin = self.get(name)["origin"]
        return next(f for o, f, _ in self._sources() if o == origin) / file_name(name, "skill name")

    def _reviewed(self, name: str, confirm: bool, digest: object) -> str | None:
        """For an imported skill: refuse until the scan passes, the list is complete and the owner has
        confirmed that list. -> the SKILL.md text that was verified; None for a native skill."""
        folder = self.folder(name)
        manifest = skillpack.read_pack_manifest(folder)
        if manifest is None:
            return None
        text = skillpack.verify_files(folder, manifest)
        if manifest["scan"].get("result") not in ("clean", "warnings"):
            found = "; ".join(f"{f['file']}: {f['what']}" for f in manifest["scan"].get("findings", [])
                              if f["severity"] == "block")
            raise PluginError(f"The security scan blocked {name!r}: {found}", "forbidden")
        words = skillpack.permission_words(manifest)
        missing = skillpack.unanswered(manifest)
        if missing:
            raise PluginError(f"{name!r} cannot be installed yet. The source does not state: {', '.join(missing)}. "
                              f"Answer them with POST /api/v1/skills/{name}/permissions. Permissions: {words}.",
                              "conflict")
        if confirm is not True or digest != skillpack.digest(manifest):
            raise PluginError(f"Check what {name!r} says it does, then send \"confirm\": true and \"digest\": "
                              f"\"{skillpack.digest(manifest)}\". License: {manifest['license']['id']}. "
                              f"Security scan: {manifest['scan']['result']}, "
                              f"{len(manifest['scan'].get('findings', []))} finding(s). Permissions: {words}.",
                              "conflict")
        return text

    def install(self, name: str, bot_id: str, *, by: str, confirm: bool = False,
                digest: object = None) -> tuple[dict, bool]:
        skill = self.get(name)
        if not skill["available"]:
            raise PluginError(f"The skill {name!r} comes from the {skill['origin'][7:]} plugin, which is switched "
                              "off. Switch the plugin on first.", "conflict")
        verified = self._reviewed(skill["name"], confirm, digest)
        crew = self.host.crew
        bot = crew.bots.get(bot_id)
        installed, new = crew.files.add_skill(bot["id"], skill["name"], skill["text"] if verified is None else verified,
                                              source=f"library:{skill['origin']}")
        self.host.audit.write("skill_installed", bot=bot["id"], skill=installed["name"], origin=skill["origin"],
                              decided_by=by, new=new)
        return installed, new
