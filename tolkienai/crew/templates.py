"""Templates: ready-made bots and whole teams, as plain files (templates slice).

A template is one JSON file. Two kinds:

  bot   a single ready-made bot — what it is, its soul, model, tools, what it asks first, who may reach
        it, the skills it ships with and its (paused) routines.
  team  a bundle: several bot templates plus playbooks (a playbook is the chief's routing and steps
        for one job).

Where they live:
  <repo>/templates/bots/*.json, <repo>/templates/teams/*.json   the starter files that ship with TolkienAI
  ~/.tolkienai/templates/<id>.json                              ones the owner imported (a folder, GitHub)

The file format (version 1) — every field but `name` and `soul` is optional:

  {"format": 1, "kind": "bot", "id": "trip-planner", "name": "Roam", "blurb": "one-line role",
   "category": "Everyday", "description": "a short paragraph", "try": "an example prompt",
   "notes": ["…"], "connectors": [],
   "avatar": {"color": "#6fb39f", "glyph": "R", "style": "glyph", "shape": "circle", "body": "pebble",
              "expression": "calm", "features": "light"},
   "soul": "who the bot is, in the owner's words", "model": null, "tools": ["files"],
   "ask_first": ["write_file"], "access": {"doors": {"app": true, "web": true}},
   "skills": [{"name": "packing-list", "text": "# Packing list\\n…"}],
   "routines": [{"title": "…", "text": "…", "schedule": {"kind": "weekly", "at": "09:00", "days": ["mon"]}}]}

  a team has `"kind": "team"`, no soul of its own, `"bots": [<bot templates>]` and
  `"playbooks": [{"title", "summary", "steps": ["…"]}]`.

Loading:
* Nothing is half-made. Every name is checked first (a bot with the name already on the crew refuses the
  whole load), then the bots are made; if anything fails the ones just made are taken away again.
* "First bot ever": nothing needs to exist — the chief is built in, and the first load creates bots.json.
* Routines always arrive PAUSED, whatever the file says: a template never starts something running on a
  schedule that the owner did not switch on.
* A `model` this install does not have falls back to the chief's default brain (and the answer says so).
* Playbooks become the chief's skills, named `play-<title>`: the chief reads one when a message is about it
  (the same plain word matching as every skill). Steps name bots as @id — the id a bot gets from its name.
* Nothing in a template is ever run. It is data; every field is checked before it is used.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path
from typing import Callable

from .. import hostos, logs, paths
from ..storage import StorageError, locked, write_json
from . import bots as B
from . import routines as R
from . import settings as S

log = logs.get("templates")

FORMAT = 1
KINDS = ("bot", "team")
ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
RESERVED_IDS = {"import", "team", "export", "load"}
SOURCES = ("builtin", "imported")
FILE_MAX = 262_144               # bytes of one template file
MAX_FILES = 20                   # files taken in one import
MAX_TEAM_BOTS = 12
MAX_PLAYBOOKS = 20
MAX_STEPS = 30
MAX_SKILLS = 10
MAX_ROUTINES = 5
PLAY_PREFIX = "play-"
_TEXT = {"name": 32, "blurb": 120, "category": 40, "description": 600, "try": 300, "title": 80, "summary": 300,
         "step": 500, "note": 200, "connector": 40}


class TemplateError(Exception):
    """A template could not be read, found or loaded. `code` is the API's machine code."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- checking a template file

def _text(value: object, field: str, what: str, *, required: bool = False) -> str:
    if value is not None and not isinstance(value, str):
        raise TemplateError(f"{what}: `{field}` must be text.")
    text = " ".join(str(value or "").split())
    text = "".join(ch for ch in text if not (ord(ch) < 32 or ord(ch) == 127))
    if required and not text:
        raise TemplateError(f"{what}: `{field}` is required.")
    limit = _TEXT.get(field, 200)
    if len(text) > limit:
        raise TemplateError(f"{what}: `{field}` is too long ({len(text)} characters; at most {limit}).")
    return text


def _list(value: object, field: str, what: str, maximum: int) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise TemplateError(f"{what}: `{field}` must be a list.")
    if len(value) > maximum:
        raise TemplateError(f"{what}: `{field}` has {len(value)} entries; at most {maximum}.")
    return value


def _strings(value: object, field: str, what: str, limit_key: str, maximum: int = 12) -> list[str]:
    return [t for t in (_text(v, limit_key, what) for v in _list(value, field, what, maximum)) if t]


def _convert(work: Callable, *args, what: str):
    """Run a checker from the bot / settings / routine code and report its refusal as ours, with context."""
    try:
        return work(*args)
    except (B.BotError, S.SettingsError, R.RoutineError) as exc:
        raise TemplateError(f"{what}: {exc}") from None


def clean_bot(raw: object, where: str = "the template") -> dict:
    """One bot template, checked and normalized (never needs a store or a service)."""
    if not isinstance(raw, dict):
        raise TemplateError(f"{where}: a bot is a JSON object.")
    name = _text(raw.get("name"), "name", where, required=True)
    what = f"{where} (bot {name!r})"
    if not B.slug(name) or B.slug(name) in B._RESERVED or name.casefold() == B.CHIEF_NAME.casefold():
        raise TemplateError(f"{what}: that name is not available to a bot (the chief and the crew's own words are taken).")
    soul = _convert(S.clean_text, raw.get("soul"), B._LIMITS["personality"], "soul", what=what)
    if not soul.strip():
        raise TemplateError(f"{what}: `soul` is required — who the bot is and how it works.")
    tools = _convert(B.parse_tools, raw.get("tools"), what=what)
    avatar_in = raw.get("avatar") if raw.get("avatar") is not None else {}
    if not isinstance(avatar_in, dict):
        raise TemplateError(f'{what}: `avatar` is an object: {{"color": "#rrggbb", "glyph": "R"}}.')
    drawn = _convert(B._avatar, {k: avatar_in.get(k) for k in ("color", "glyph")}, name, B.PALETTE[1], what=what)
    look_in = {k: avatar_in[k] for k in ("style", "shape", "body", "expression", "features") if avatar_in.get(k) is not None}
    look = _convert(S.clean_look, look_in, S.default_settings()["look"], False, what=what)
    ask = _convert(S.clean_ask_first, raw.get("ask_first") if raw.get("ask_first") is not None else [], tools, what=what)
    access_in = raw.get("access") if raw.get("access") is not None else {}
    access = _convert(S.clean_access, access_in, S.default_settings()["access"], what=what)
    model = raw.get("model")
    if model is not None and not isinstance(model, str):
        raise TemplateError(f"{what}: `model` is a brain's name, or null for the chief's default.")
    skills = []
    for item in _list(raw.get("skills"), "skills", what, MAX_SKILLS):
        if not isinstance(item, dict) or set(item) - {"name", "text"}:
            raise TemplateError(f'{what}: a skill is {{"name": "…", "text": "…"}}.')
        skill_name = _convert(S.file_name, item.get("name"), "skill name", what=what)
        text = _convert(S.clean_text, item.get("text"), S.SKILL_MAX, f"skill {skill_name!r}", what=what).strip()
        if not text:
            raise TemplateError(f"{what}: skill {skill_name!r} has no text.")
        skills.append({"name": skill_name, "text": text})
    routines = []
    for item in _list(raw.get("routines"), "routines", what, MAX_ROUTINES):
        if not isinstance(item, dict) or set(item) - {"title", "text", "schedule", "enabled"}:
            raise TemplateError(f'{what}: a routine is {{"title", "text", "schedule"}}.')
        text = _convert(S.clean_text, item.get("text"), R.TEXT_MAX, "routine text", what=what).strip()
        if not text:
            raise TemplateError(f"{what}: a routine needs its task text.")
        routines.append({"title": _text(item.get("title"), "title", what),
                         "text": text, "schedule": _convert(R.clean_schedule, item.get("schedule"), what=what)})
    return {"name": name, "blurb": _text(raw.get("blurb"), "blurb", what), "soul": soul.strip(),
            "avatar": dict(drawn, **look), "model": (model or "").strip() or None, "tools": tools,
            "ask_first": ask, "access": {"doors": access["doors"], "devices": None}, "skills": skills,
            "routines": routines,
            "category": _text(raw.get("category"), "category", what), "description": _text(raw.get("description"), "description", what),
            "try": _text(raw.get("try"), "try", what), "notes": _strings(raw.get("notes"), "notes", what, "note"),
            "connectors": _strings(raw.get("connectors"), "connectors", what, "connector")}


def clean_playbook(raw: object, where: str) -> dict:
    if not isinstance(raw, dict):
        raise TemplateError(f"{where}: a playbook is a JSON object.")
    title = _text(raw.get("title"), "title", where, required=True)
    what = f"{where} (playbook {title!r})"
    steps = [s for s in (_text(v, "step", what) for v in _list(raw.get("steps"), "steps", what, MAX_STEPS)) if s]
    if not steps:
        raise TemplateError(f"{what}: a playbook needs its steps.")
    return {"title": title, "summary": _text(raw.get("summary"), "summary", what), "steps": steps}


def clean_template(raw: object, fallback_name: str = "") -> dict:
    """A whole template file's content, checked and normalized. Raises TemplateError in plain words."""
    where = fallback_name or "the template"
    if not isinstance(raw, dict):
        raise TemplateError(f"{where}: a template is a JSON object.")
    if raw.get("format", FORMAT) != FORMAT:
        raise TemplateError(f"{where}: this service reads template format {FORMAT}, not {raw.get('format')!r}.")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise TemplateError(f'{where}: `kind` is "bot" or "team".')
    name = _text(raw.get("name"), "name", where, required=True)
    tid = str(raw.get("id") or "").strip() or B.slug(name)
    if not ID.match(tid) or tid in RESERVED_IDS:
        raise TemplateError(f"{where}: the id {tid!r} cannot be used (lower-case letters, digits and dashes, "
                            f"not one of: {', '.join(sorted(RESERVED_IDS))}).")
    if kind == "bot":
        one = clean_bot(raw, where)
        return dict(one, format=FORMAT, kind="bot", id=tid)
    what = f"{where} (team {name!r})"
    members = _list(raw.get("bots"), "bots", what, MAX_TEAM_BOTS)
    if not members:
        raise TemplateError(f"{what}: a team needs `bots`: a list of bot templates.")
    bots = [clean_bot(m, what) for m in members]
    seen: set[str] = set()
    for bot in bots:
        if B.slug(bot["name"]) in seen:
            raise TemplateError(f"{what}: two bots would both be called {bot['name']!r}.")
        seen.add(B.slug(bot["name"]))
    playbooks = [clean_playbook(p, what) for p in _list(raw.get("playbooks"), "playbooks", what, MAX_PLAYBOOKS)]
    titles = [S.file_name(PLAY_PREFIX + p["title"]) for p in playbooks]
    if len(set(titles)) != len(titles):
        raise TemplateError(f"{what}: two playbooks have the same title.")
    return {"format": FORMAT, "kind": "team", "id": tid, "name": name,
            "blurb": _text(raw.get("blurb"), "blurb", what),
            "category": _text(raw.get("category"), "category", what),
            "description": _text(raw.get("description"), "description", what),
            "try": _text(raw.get("try"), "try", what),
            "notes": _strings(raw.get("notes"), "notes", what, "note"),
            "connectors": _strings(raw.get("connectors"), "connectors", what, "connector"),
            "avatar": {}, "bots": bots, "playbooks": playbooks}


def parse_text(text: str, name: str) -> dict:
    """Template text → a checked template. JSON only: this service carries no YAML reader."""
    if len(text.encode("utf-8")) > FILE_MAX:
        raise TemplateError(f"{name}: larger than a template can be ({FILE_MAX:,} bytes).")
    if name.lower().endswith((".yaml", ".yml")):
        raise TemplateError(f"{name}: YAML templates are not read by this service yet — save it as .json.")
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise TemplateError(f"{name}: not valid JSON ({str(exc)[:80]}).") from None
    return clean_template(raw, name)


# ---------------------------------------------------------------- how a template shows

def _bot_notes(bot: dict) -> list[str]:
    notes = list(bot["notes"])
    count = len(bot["routines"])
    if count:
        notes.append("Includes a paused routine" if count == 1 else f"Includes {count} paused routines")
    notes.append("Chat only: uses no tools" if not bot["tools"] else f"Can use: {B.tools_words(bot['tools'])}")
    return notes


def card(tpl: dict, source: str) -> dict:
    """The list entry (and the head of the full view)."""
    team = tpl["kind"] == "team"
    members = tpl["bots"] if team else [tpl]
    routines = sum(len(m["routines"]) for m in members)
    notes = list(tpl["notes"]) if team else _bot_notes(tpl)
    if team:
        notes.append(f"{len(members)} bots, {len(tpl['playbooks'])} playbooks")
        if routines:
            notes.append(f"Includes {routines} paused routine{'s' if routines != 1 else ''}")
    first = members[0]["avatar"] if not tpl["avatar"] else tpl["avatar"]
    return {"id": tpl["id"], "kind": tpl["kind"], "name": tpl["name"], "blurb": tpl["blurb"],
            "category": tpl["category"], "description": tpl["description"], "try": tpl["try"], "notes": notes,
            "avatar": {"color": first.get("color", B.PALETTE[0]), "glyph": first.get("glyph", tpl["name"][:1].upper())},
            "bots": len(members), "playbooks": len(tpl["playbooks"]) if team else 0,
            "connectors": list(tpl["connectors"]), "source": source}


def detail(tpl: dict, source: str) -> dict:
    members = tpl["bots"] if tpl["kind"] == "team" else [tpl]
    return dict(card(tpl, source),
                members=[{"name": m["name"], "blurb": m["blurb"], "tools": B.tools_words(m["tools"]),
                          "model": m["model"] or "default", "skills": [s["name"] for s in m["skills"]],
                          "routines": [r["title"] or r["text"][:60] for r in m["routines"]]} for m in members],
                playbooks=[dict(p) for p in tpl.get("playbooks", [])])


def playbook_text(title: str, summary: str, steps: list[str], team: str) -> str:
    """The chief's skill for one playbook. It reads back with `playbook_from_skill`."""
    body = "\n".join(f"{n}. {step}" for n, step in enumerate(steps, 1))
    summary_line = summary or title
    return (f"---\nname: {PLAY_PREFIX}{B.slug(title)}\ndescription: {title}. {summary_line}\n---\n"
            f"# {title}\n\n{summary_line}\n\n"
            f"A playbook from {team}. When the owner asks for this, say which bot you are handing each step to, "
            f"hand them over in order (the owner can see each task), and report back once at the end.\n\n"
            f"## Steps\n{body}\n")


def playbook_from_skill(text: str) -> dict | None:
    """The reverse of `playbook_text`; None for a skill that is not shaped like one."""
    heading = re.search(r"^# (.+)$", text, re.M)
    steps = re.findall(r"^\d+\.\s+(.+)$", text.split("## Steps", 1)[-1], re.M) if "## Steps" in text else []
    if not heading or not steps:
        return None
    _, description = S.parse_skill(text)
    title = heading.group(1).strip()
    summary = description[len(title) + 2:] if description.startswith(title + ". ") else description
    return {"title": title, "summary": "" if summary == title else summary, "steps": steps}


# ---------------------------------------------------------------- the store

class TemplateStore:
    def __init__(self, builtin_dir: Path | None = None, user_dir: Path | None = None):
        self.builtin_dir = Path(builtin_dir) if builtin_dir else paths.REPO_ROOT / "templates"
        self.user_dir = Path(user_dir) if user_dir else paths.home_dir() / "templates"

    def _read_dir(self, folder: Path, source: str) -> list[tuple[dict, str]]:
        out = []
        if not folder.is_dir():
            return out
        for path in sorted(p for p in folder.rglob("*.json") if p.is_file() and not hostos.is_link(p)):
            try:
                out.append((parse_text(path.read_text(encoding="utf-8"), path.name), source))
            except (TemplateError, OSError, UnicodeDecodeError) as exc:
                log.warning("template_skipped", extra={"file": str(path), "error": str(exc)[:200]})
        return out

    def all(self) -> list[tuple[dict, str]]:
        """(template, source) for every template. The starters first (bots, then teams), then imported ones."""
        found: dict[str, tuple[dict, str]] = {}
        for tpl, source in self._read_dir(self.builtin_dir, "builtin") + self._read_dir(self.user_dir, "imported"):
            found.setdefault(tpl["id"], (tpl, source))        # a starter's id cannot be taken over by an import
        order = lambda item: (item[1] != "builtin", item[0]["kind"] != "bot", item[0]["name"].casefold())
        return sorted(found.values(), key=order)

    def list(self) -> list[dict]:
        return [card(tpl, source) for tpl, source in self.all()]

    def find(self, tid: str) -> tuple[dict, str]:
        for tpl, source in self.all():
            if tpl["id"] == tid:
                return tpl, source
        raise TemplateError(f"There is no template {str(tid)[:60]!r}.", "not_found")

    # -- importing --------------------------------------------------------
    def save_imported(self, tpl: dict) -> dict:
        """Keep an imported template under an id of its own (never a starter's, never one already kept)."""
        taken = {t["id"] for t, _ in self.all()}
        base, tid, n = tpl["id"], tpl["id"], 1
        while tid in taken:
            n += 1
            tid = f"{base[:44]}-{n}"
        tpl = dict(tpl, id=tid)
        paths.ensure_private_dir(self.user_dir)
        path = self.user_dir / f"{tid}.json"
        with locked(path):
            write_json(path, self.as_file(tpl))
        return tpl

    def import_texts(self, files: list[tuple[str, str]]) -> tuple[list[dict], list[dict]]:
        """→ (imported templates, [{path, error}] for the files that were not). Nothing is run."""
        imported, skipped = [], []
        for name, text in files[:MAX_FILES]:
            base = str(name).rsplit("/", 1)[-1]
            if not base.lower().endswith((".json", ".yaml", ".yml")):
                continue                                      # a folder holds other files too: not an error
            try:
                imported.append(self.save_imported(parse_text(text, str(name)[:120])))
            except TemplateError as exc:
                skipped.append({"path": str(name)[:120], "error": str(exc)})
            except (OSError, StorageError) as exc:
                raise TemplateError(f"Could not keep {name}: {str(exc)[:200]}", "internal_error") from None
        for name, _ in files[MAX_FILES:]:
            skipped.append({"path": str(name)[:120], "error": f"only the first {MAX_FILES} files are taken"})
        return imported, skipped

    # -- exporting --------------------------------------------------------
    @staticmethod
    def as_file(tpl: dict) -> dict:
        """A template as the file the owner shares: the keys in a readable order, nothing derived."""
        head = ["format", "kind", "id", "name", "blurb", "category", "description", "try", "notes", "connectors", "avatar"]
        out = {k: tpl[k] for k in head if k in tpl}
        if tpl["kind"] == "bot":
            out.update({k: tpl[k] for k in ("soul", "model", "tools", "ask_first", "access", "skills", "routines")})
            out["access"] = {"doors": tpl["access"]["doors"]}
        else:
            out["bots"] = [{k: v for k, v in TemplateStore.as_file(dict(b, kind="bot")).items()
                            if k not in ("format", "kind", "id")} for b in tpl["bots"]]
            out["playbooks"] = tpl["playbooks"]
        return out

    @staticmethod
    def file_bytes(tpl: dict) -> bytes:
        return (json.dumps(TemplateStore.as_file(tpl), indent=2, ensure_ascii=False) + "\n").encode("utf-8")


# ---------------------------------------------------------------- importing from GitHub

class TemplateImporter:
    """Finds template .json files in a GitHub repository: at the path given, or in a `templates/` folder
    (and one folder down). Only file text is read — nothing in the repository is ever run."""

    def __init__(self, fetch: Callable[[str], bytes | None] | None = None):
        self.fetch = fetch or (lambda url: S.https_get(url))

    def _listing(self, owner: str, repo: str, ref: str, path: str) -> list | None:
        url = f"https://api.github.com/repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}"
        if ref:
            url += "?ref=" + urllib.parse.quote(ref, safe="")
        raw = self.fetch(url)
        if raw is None:
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TemplateError("GitHub sent an answer this service cannot read; nothing was imported.",
                                "conflict") from None
        return data if isinstance(data, list) else [data]

    def find(self, spec: object) -> tuple[str, list[tuple[str, str]]]:
        """→ (the repository as written back, [(file path, text), …])."""
        try:
            owner, repo, ref, path = S.parse_repo(spec)
        except S.SettingsError as exc:
            raise TemplateError(str(exc)) from None
        where = f"{owner}/{repo}" + (f"/{path}" if path else "")
        try:
            entries = self._listing(owner, repo, ref, path)
            if entries is None:
                raise TemplateError(f"GitHub has no public repository or folder {where}.", "not_found")
            files = [e for e in entries if isinstance(e, dict) and e.get("type") == "file"
                     and str(e.get("name", "")).lower().endswith((".json", ".yaml", ".yml"))]
            folders = [e for e in entries if isinstance(e, dict) and e.get("type") == "dir"]
            if not files:
                inner = next((e for e in folders if str(e.get("name")).lower() == "templates"), None)
                if inner is not None:
                    deeper = self._listing(owner, repo, ref, str(inner.get("path") or "")) or []
                    files = [e for e in deeper if isinstance(e, dict) and e.get("type") == "file"
                             and str(e.get("name", "")).lower().endswith((".json", ".yaml", ".yml"))]
                    for sub in [e for e in deeper if isinstance(e, dict) and e.get("type") == "dir"][:4]:
                        more = self._listing(owner, repo, ref, str(sub.get("path") or "")) or []
                        files += [e for e in more if isinstance(e, dict) and e.get("type") == "file"
                                  and str(e.get("name", "")).lower().endswith((".json", ".yaml", ".yml"))]
            found = []
            for entry in files[:MAX_FILES]:
                file_path = str(entry.get("path") or entry.get("name") or "")
                if not all(re.match(r"^[A-Za-z0-9._ -]{1,100}$", p) and p not in (".", "..") for p in file_path.split("/")):
                    continue
                url = (f"https://raw.githubusercontent.com/{owner}/{repo}/{urllib.parse.quote(ref or 'HEAD', safe='')}/"
                       f"{urllib.parse.quote(file_path)}")
                data = self.fetch(url)
                if data is not None and len(data) <= FILE_MAX:
                    found.append((file_path, data.decode("utf-8", errors="replace")))
        except S.SettingsError as exc:
            raise TemplateError(str(exc), exc.code) from None
        if not found:
            raise TemplateError(f"No template files (.json) were found in {where} (looked at the top and in a "
                                "templates/ folder).", "not_found")
        return where, found


# ---------------------------------------------------------------- loading

def load(crew, tpl: dict, *, by: str) -> dict:
    """Make the bot (or the whole team) from a checked template. All or nothing.
    → {"kind", "created": [bot ids], "playbooks": [skill names], "warnings": [...]}"""
    team = tpl["kind"] == "team"
    members = tpl["bots"] if team else [tpl]
    existing = crew.bots.list()
    # 1. Everything that could refuse, before anything is made.
    room = B.MAX_BOTS - (len(existing) - 1)
    if len(members) > room:
        raise TemplateError(f"The crew has room for {max(room, 0)} more bot(s) and {tpl['name']!r} needs "
                            f"{len(members)}. Remove some first.", "conflict")
    for member in members:
        for bot in existing:
            if B.slug(member["name"]) == bot["id"] or member["name"].casefold() == bot["name"].casefold():
                raise TemplateError(f"There is already a bot called {bot['name']!r}, so {tpl['name']!r} was not "
                                    "loaded. Rename or remove that bot first.", "conflict")
    warnings: list[str] = []
    brains = crew.bots.brains
    created: list[str] = []
    added_skills: list[tuple[str, str, str | None]] = []       # (bot, skill name, the text it replaced)
    group = tpl["name"] if team else ""
    try:
        for member in members:
            brain = member["model"]
            if brain and brains is not None and brain not in brains:
                warnings.append(f"{member['name']} prefers the {brain!r} brain, which this install does not have; "
                                "it uses the default brain.")
                brain = None
            bot = crew.add_bot(by=by, name=member["name"], role=member["blurb"], avatar={
                "color": member["avatar"]["color"], "glyph": member["avatar"]["glyph"]},
                personality=member["soul"], brain=brain, tools=member["tools"], group=group)
            created.append(bot["id"])
            look = {k: member["avatar"][k] for k in ("style", "shape", "body", "expression", "features")
                    if k in member["avatar"]}
            crew.files.save_settings(bot["id"], lambda cur, m=member, lk=look: {
                "look": dict(cur["look"], **lk),
                "permissions": {"ask_first": list(m["ask_first"])},
                "access": {"doors": dict(m["access"]["doors"]), "devices": None}})
            for skill in member["skills"]:
                crew.files.add_skill(bot["id"], skill["name"], skill["text"], source=f"template:{tpl['id']}")
            for routine in member["routines"]:
                crew.routines.add(bot=bot["id"], text=routine["text"], title=routine["title"],
                                  schedule=routine["schedule"], enabled=False)
        for play in (tpl.get("playbooks") or []):
            name = S.file_name(PLAY_PREFIX + play["title"], "playbook name")
            try:
                before = crew.files.skill(B.CHIEF_ID, name)["text"] if crew.files.has_folder(B.CHIEF_ID) else None
            except S.SettingsError:
                before = None
            crew.files.add_skill(B.CHIEF_ID, name, playbook_text(play["title"], play["summary"], play["steps"],
                                                               tpl["name"]), source=f"template:{tpl['id']}")
            added_skills.append((B.CHIEF_ID, name, before))
    except Exception:
        for bot_id, name, before in reversed(added_skills):    # undo: playbooks first, then the bots
            try:
                if before is None:
                    crew.files.delete_skill(bot_id, name)
                else:
                    crew.files.add_skill(bot_id, name, before, source="restored")
            except Exception:                                  # best effort: say so in the log, keep unwinding
                log.error("template_undo_failed", extra={"skill": name})
        for bot_id in reversed(created):
            try:
                crew.remove_bot(bot_id, by=by)
            except Exception:
                log.error("template_undo_failed", extra={"bot": bot_id})
        raise
    return {"kind": tpl["kind"], "created": created, "playbooks": [n for _, n, _ in added_skills],
            "warnings": warnings}


# ---------------------------------------------------------------- exporting what the owner built

def _slug_id(name: str, taken: set[str]) -> str:
    base = B.slug(name) or "template"
    tid, n = base, 1
    while tid in taken or tid in RESERVED_IDS:
        n += 1
        tid = f"{base[:44]}-{n}"
    return tid


def bot_template_from(crew, bot: dict) -> dict:
    """A built bot as a bot template: its card, soul, tools, permissions, access, skills and routines.
    Its memory, logs, picture and history are the owner's and stay behind."""
    if bot["is_chief"]:
        raise TemplateError("The chief is TolkienAI itself, so it is not shared as a bot. Share the bots you made, "
                            "or the whole team.")
    files = crew.files
    st = files.settings(bot["id"])
    skills = []
    if files.has_folder(bot["id"]):
        for item in files.skills(bot["id"]):
            if item["enabled"]:
                skills.append({"name": item["name"], "text": files.skill(bot["id"], item["name"])["text"]})
    routines = [{"title": r["title"], "text": r["text"], "schedule": r["schedule"]}
                for r in crew.routines.list(bot["id"])]
    look = {k: v for k, v in st["look"].items() if not (k == "style" and v == "image")}
    avatar = dict(bot["avatar"], **look)
    raw = {"format": FORMAT, "kind": "bot", "name": bot["name"], "blurb": bot["role"], "avatar": avatar,
           "soul": bot["personality"] or f"{bot['name']}: {bot['role'] or 'a bot on the crew'}.",
           "model": bot["brain"], "tools": list(bot["tools"]),
           "ask_first": [t for t in st["permissions"]["ask_first"] if t in bot["tools"]],
           "access": {"doors": st["access"]["doors"]}, "skills": skills, "routines": routines,
           "description": f"{bot['name']}, shared from a TolkienAI crew."}
    return clean_template(dict(raw, id=_slug_id(bot["name"], set())))


def team_template_from(crew, name: str = "My crew") -> dict:
    """The whole current crew (every bot but the chief) plus the chief's playbooks, as a team template."""
    members = [b for b in crew.bots.list() if not b["is_chief"]]
    if not members:
        raise TemplateError("There are no bots on the crew yet, so there is no team to share. Add a bot first.",
                            "not_found")
    bots = []
    for bot in members:
        one = bot_template_from(crew, bot)
        bots.append({k: v for k, v in TemplateStore.as_file(one).items() if k not in ("format", "kind", "id")})
    playbooks = []
    files = crew.files
    if files.has_folder(B.CHIEF_ID):
        for item in files.skills(B.CHIEF_ID):
            if item["enabled"] and item["name"].startswith(PLAY_PREFIX):
                parsed = playbook_from_skill(files.skill(B.CHIEF_ID, item["name"])["text"])
                if parsed:
                    playbooks.append(parsed)
    raw = {"format": FORMAT, "kind": "team", "id": B.slug(name) or "my-crew", "name": name,
           "blurb": f"{len(bots)} bots and {len(playbooks)} playbooks, shared from a TolkienAI crew.",
           "bots": bots, "playbooks": playbooks}
    return clean_template(raw)
