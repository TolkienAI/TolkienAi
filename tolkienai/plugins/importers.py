"""Agent Importers: move a bot here from another app (Hermes-parity Phase 2, item 1).

The flow the owner decided:

  1. TolkienAI gives the owner a message to send to the bot in the other app
     (GET /api/v1/import/prompt).
  2. That bot writes down its own setup, in the shape the message asks for.
  3. The owner pastes the reply back (or uploads it as a file); TolkienAI shows
     what it would create (POST /api/v1/import/preview), then creates the bot
     when the owner says yes (POST /api/v1/import).

What carries over: name, role, personality (its soul), standing notes (into its
MEMORY.md), skills. What never carries over by itself: tools. An imported bot
starts chat-only whatever the other app let it do; the report lists the tools it
asked for so the owner can grant them in the bot's settings. Another app's text
can never widen what a bot here may do.

Two shapes are read — the section form the prompt asks for:

    ### NAME
    Wren
    ### ROLE
    drafts blog posts
    ### PERSONALITY
    Dry wit. Short sentences.
    ### MEMORY
    The owner's blog is about home servers.
    ### SKILL: headline-ideas
    Five headline options, each under 60 characters.
    ### TOOLS
    web, files

— or a JSON object with the same keys (`skills` a list of {"name", "text"}).
"""

from __future__ import annotations

import base64
import binascii
import json
import re

from ..crew.bots import BotError
from ..crew.settings import SKILL_MAX, SettingsError, file_name
from .base import Plugin, PluginError, route

MAX_IMPORT_CHARS = 120_000
MAX_SKILLS_IMPORTED = 20
FIELDS = ("name", "role", "personality", "memory", "tools")
_SECTION = re.compile(r"^#{2,4}\s*(NAME|ROLE|PERSONALITY|SOUL|MEMORY|NOTES|TOOLS|SKILL\s*:\s*(.+?))\s*#*\s*$",
                      re.I | re.M)
_TOOL_WORDS = {"web": "web", "browse": "web", "browser": "web", "search": "web", "internet": "web",
               "file": "files", "files": "files", "filesystem": "files", "documents": "files",
               "shell": "commands", "terminal": "commands", "command": "commands", "commands": "commands",
               "code": "commands", "exec": "commands"}

PROMPT = """I am moving you to TolkienAI, my own assistant that runs on my own computer. Please write down \
your own setup so I can recreate you there. Reply with ONLY the sections below, in this exact shape, \
filled in with your real setup. Leave out any section you do not have. Do not include passwords, API keys, \
tokens or anything secret.

### NAME
(your name, one line)
### ROLE
(what you do for me, one line)
### PERSONALITY
(how you talk and behave: your standing instructions, in your own words)
### MEMORY
(the facts about me and my work you keep in mind, one per line)
### SKILL: short-skill-name
(one section like this per skill or routine you know: what it is and exactly how you do it)
### TOOLS
(the tools you use, comma-separated: for example web, files, commands)
"""


def _clean(text: str, limit: int) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return "".join(ch for ch in text if ch in "\n\t" or ch.isprintable())[:limit]


def _line(text: str, limit: int = 120) -> str:
    return " ".join(str(text or "").split())[:limit]


def parse(text: str) -> dict:
    """The other bot's reply -> {"name", "role", "personality", "memory", "skills": [{"name","text"}],
    "tools_asked": [...], "warnings": [...]}. Raises PluginError when nothing usable is in it."""
    if not isinstance(text, str) or not text.strip():
        raise PluginError("Nothing to import: paste the other bot's reply.")
    if len(text) > MAX_IMPORT_CHARS:
        raise PluginError(f"That is too long to import ({len(text):,} characters; at most {MAX_IMPORT_CHARS:,}).")
    raw = text.strip()
    fence = re.match(r"^```[a-z]*\n(.*)\n```$", raw, re.S)
    if fence:
        raw = fence.group(1).strip()
    data: dict = {"skills": []}
    warnings: list[str] = []
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError:
            raise PluginError("That looks like JSON but does not parse. Paste the reply exactly as the bot wrote "
                              "it, or ask it again with the import message.") from None
        if not isinstance(obj, dict):
            raise PluginError("The JSON must be an object with name, role, personality, memory, skills, tools.")
        for key in ("name", "role", "personality", "memory"):
            if obj.get(key) is not None:
                data[key] = obj[key] if isinstance(obj[key], str) else "\n".join(map(str, obj[key])) \
                    if isinstance(obj[key], list) else str(obj[key])
        tools = obj.get("tools")
        data["tools"] = ", ".join(map(str, tools)) if isinstance(tools, list) else str(tools or "")
        for skill in obj.get("skills") or []:
            if isinstance(skill, dict) and skill.get("name"):
                data["skills"].append({"name": str(skill["name"]),
                                       "text": str(skill.get("text") or skill.get("description") or "")})
            else:
                warnings.append("A skill without a name was skipped.")
    else:
        found = list(_SECTION.finditer(raw))
        if not found:
            raise PluginError("No setup sections were found. The reply should start with lines like "
                              "\"### NAME\" — send the other bot the import message again.")
        if raw[: found[0].start()].strip():
            warnings.append("Text before the first section was left out.")
        for i, match in enumerate(found):
            body = raw[match.end(): found[i + 1].start() if i + 1 < len(found) else len(raw)].strip()
            key = match.group(1).upper()
            if key.startswith("SKILL"):
                data["skills"].append({"name": match.group(2), "text": body})
            else:
                key = {"SOUL": "PERSONALITY", "NOTES": "MEMORY"}.get(key, key).lower()
                if key in data and data[key]:
                    warnings.append(f"The {key} section appeared twice; both were kept.")
                    body = data[key] + "\n" + body
                data[key] = body
    name = _line(data.get("name"), 40)
    if not name:
        raise PluginError("The reply has no NAME, so there is no bot to create. Add a name or ask again.")
    asked = sorted({_TOOL_WORDS[w] for w in re.findall(r"[a-z]+", str(data.get("tools") or "").lower())
                    if w in _TOOL_WORDS})
    skills, seen = [], set()
    for skill in data["skills"][:MAX_SKILLS_IMPORTED]:
        try:
            sname = file_name(skill["name"].replace(".", "-"), "skill name")
        except SettingsError:
            warnings.append(f"The skill {skill['name'][:40]!r} has no usable name and was skipped.")
            continue
        body = _clean(skill["text"], SKILL_MAX - 200)
        if not body:
            warnings.append(f"The skill {sname!r} was empty and was skipped.")
            continue
        if sname in seen:
            warnings.append(f"The skill {sname!r} appeared twice; the first was kept.")
            continue
        seen.add(sname)
        skills.append({"name": sname, "text": body})
    if len(data["skills"]) > MAX_SKILLS_IMPORTED:
        warnings.append(f"Only the first {MAX_SKILLS_IMPORTED} skills are imported.")
    if re.search(r"(sk-[A-Za-z0-9]{12,}|api[_ -]?key\s*[:=]|password\s*[:=]|token\s*[:=])", text, re.I):
        warnings.append("The reply seems to contain a key, token or password. It was not stored anywhere as a "
                        "secret; check the bot's memory and skills after importing and delete it.")
    return {"name": name, "role": _line(data.get("role"), 120), "personality": _clean(data.get("personality") or "",
                                                                                     4000),
            "memory": _clean(data.get("memory") or "", 20_000), "skills": skills, "tools_asked": asked,
            "warnings": warnings}


def _text_from(body: dict) -> str:
    if isinstance(body.get("text"), str):
        return body["text"]
    file = body.get("file")
    if isinstance(file, dict) and isinstance(file.get("content_base64"), str):
        try:
            data = base64.b64decode(file["content_base64"], validate=True)
        except (binascii.Error, ValueError):
            raise PluginError("`file.content_base64` is not valid base64.") from None
        if len(data) > MAX_IMPORT_CHARS * 4:
            raise PluginError("That file is too large to import.")
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise PluginError("The file is not text (UTF-8). Export the bot's reply as a .txt or .md file.") \
                from None
    raise PluginError("Send the other bot's reply as `text`, or a file as "
                      "{\"file\": {\"name\": \"…\", \"content_base64\": \"…\"}}.")


class Importers(Plugin):
    id = "agent-importers"
    name = "Agent Importers"
    category = "crew"
    summary = "Move a bot here from another app: it writes down its own setup, you paste it back."
    description = (__doc__ or "").strip()

    def plan(self, parsed: dict, rename: str | None = None) -> dict:
        crew = self.host.crew
        name = _line(rename, 40) if rename else parsed["name"]
        clash = any(b["name"].casefold() == name.casefold() or b["id"] == name.casefold()
                    for b in crew.bots.list())
        return {"bot": {"name": name, "role": parsed["role"], "personality": parsed["personality"],
                        "tools": []},
                "memory_lines": len([ln for ln in parsed["memory"].splitlines() if ln.strip()]),
                "skills": [{"name": s["name"], "bytes": len(s["text"].encode())} for s in parsed["skills"]],
                "tools_asked": parsed["tools_asked"],
                "tools_note": ("Not granted: an imported bot starts chat-only. Grant tools in its settings if you "
                               "want it to have them.") if parsed["tools_asked"] else "",
                "name_taken": clash, "warnings": parsed["warnings"]}

    def create(self, parsed: dict, *, by: str, source: str, rename: str | None = None) -> dict:
        crew = self.host.crew
        plan = self.plan(parsed, rename)
        if plan["name_taken"]:
            raise PluginError(f"There is already a bot called {plan['bot']['name']!r}. Import it under another "
                              "name: add {\"name\": \"…\"}.", "conflict")
        bot = crew.add_bot(by=by, name=plan["bot"]["name"], role=parsed["role"], personality=parsed["personality"],
                           tools=[])
        created = {"bot": bot["id"], "skills": [], "memory": False}
        problems = []
        if parsed["memory"]:
            try:
                crew.files.save_memory(bot["id"], parsed["memory"] + "\n", by=by, by_name="import")
                created["memory"] = True
            except SettingsError as exc:
                problems.append(f"Memory not saved: {exc}")
        for skill in parsed["skills"]:
            try:
                crew.files.add_skill(bot["id"], skill["name"], skill["text"], source=f"import:{source}")
                created["skills"].append(skill["name"])
            except SettingsError as exc:
                problems.append(f"Skill {skill['name']!r} not saved: {exc}")
        self.host.audit.write("bot_imported", bot=bot["id"], source=source, decided_by=by,
                              skills=created["skills"], memory=created["memory"], tools_asked=parsed["tools_asked"],
                              tools_granted=[])
        return {"created": created, "plan": plan, "problems": problems, "warnings": parsed["warnings"]}

    def routes(self):
        return [route("GET", r"/api/v1/import/prompt", "chat", _prompt, "the message to send the other bot"),
                route("POST", r"/api/v1/import/preview", "chat", _preview, "what an import would create"),
                route("POST", r"/api/v1/import", "approvals", _import, "create the bot")]


def _source(body: dict) -> str:
    return _line(body.get("from") or "another app", 40)


def _prompt(app, req, node, match):
    return {"prompt": PROMPT, "steps": [
        "Send this message to the bot in the other app.",
        "Copy its whole reply.",
        "Paste it here (or upload it as a .txt / .md file) and check what will be created.",
        "Say yes to create the bot."]}


def _preview(app, req, node, match):
    body = app._body(req)
    plugin = app.plugins.get(Importers.id)
    return {"preview": plugin.plan(parse(_text_from(body)), body.get("name") or None), "from": _source(body)}


def _import(app, req, node, match):
    body = app._body(req)
    if body.get("confirm") is not True:
        raise PluginError("Nothing was created: check the preview first, then send the same request with "
                          "\"confirm\": true.")
    plugin = app.plugins.get(Importers.id)
    try:
        return plugin.create(parse(_text_from(body)), by=f"node:{node['id']}", source=_source(body),
                             rename=body.get("name") or None)
    except BotError as exc:
        raise PluginError(str(exc), exc.code if exc.code in ("conflict", "not_found") else "bad_request") from None
