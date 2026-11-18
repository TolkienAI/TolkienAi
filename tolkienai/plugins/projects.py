"""Projects: group conversations and work by project (Hermes-parity Phase 2, item 5).

A project is a name, a line on what it is, and the things that belong to it:

  session    a conversation (its session id)
  thread     a crew bot's thread (crew-<bot>-…)
  task       one crew task (t-…)
  job        a scheduled job (j-…)
  artifact   a file the agent made (f-…)

An item belongs to at most one project: assigning it to another moves it, and
the answer says where from. Assigning checks the item exists. Deleting a project
removes the grouping only — the conversations, tasks and files are untouched.

Stored in ~/.tolkienai/projects.json (owner data).
"""

from __future__ import annotations

import re
import secrets as _random
import time

from .. import paths
from ..sessions import SessionError
from ..storage import locked, read_json, write_json
from .base import Plugin, PluginError, route

ITEM_TYPES = ("session", "thread", "task", "job", "artifact")
MAX_PROJECTS = 100
MAX_ITEMS = 1000
_REF = {"session": re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"),
        "thread": re.compile(r"^crew-[a-z0-9-]{1,80}$"),
        "task": re.compile(r"^t-[0-9a-f]{8}$"),
        "job": re.compile(r"^j-[0-9a-f]{8}$"),
        "artifact": re.compile(r"^f-[0-9a-f]{8}$")}


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def _name(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PluginError("A project needs a `name`.")
    return " ".join(value.split())[:60]


def _about(value: object) -> str:
    if value is not None and not isinstance(value, str):
        raise PluginError("`description` must be text.")
    return " ".join(str(value or "").split())[:300]


class Projects(Plugin):
    id = "projects"
    name = "Projects"
    category = "workspace"
    summary = "Group conversations, crew tasks, jobs and files by project."
    description = (__doc__ or "").strip()

    @property
    def file(self):
        return self.host.home / "projects.json"

    def _load(self) -> dict:
        data = read_json(self.file, None)
        if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
            data = {"version": 1, "note": "TolkienAI projects.", "projects": []}
        return data

    def _save(self, data: dict) -> None:
        paths.ensure_private_dir(self.file.parent)
        write_json(self.file, data)

    def _find(self, data: dict, project_id: str) -> dict:
        found = next((p for p in data["projects"] if p["id"] == project_id), None)
        if found is None:
            raise PluginError(f"There is no project {project_id}.", "not_found")
        return found

    @staticmethod
    def view(p: dict) -> dict:
        counts = {t: sum(1 for i in p["items"] if i["type"] == t) for t in ITEM_TYPES}
        return {k: p.get(k) for k in ("id", "name", "description", "archived", "created_at", "updated_at")} | {
            "counts": counts, "items_total": len(p["items"])}

    # -- the items --------------------------------------------------------------
    def _check_item(self, kind: str, ref: str) -> dict:
        """The item exists; returns a short description of it."""
        if kind not in ITEM_TYPES:
            raise PluginError(f"`type` is one of: {', '.join(ITEM_TYPES)}.")
        if not isinstance(ref, str) or not _REF[kind].match(ref):
            raise PluginError(f"That is not a {kind} id.")
        host, crew = self.host, self.host.crew
        if kind == "session":
            path = host.agent.sessions._path(ref)
            if not path.exists():
                raise PluginError(f"There is no conversation {ref!r}.", "not_found")
            data = read_json(path, {}) or {}
            title = data.get("title") or next((m.get("text", "")[:60] for m in data.get("messages") or []
                                               if m.get("role") == "user"), "")
            return {"title": title, "updated_at": data.get("updated_at")}
        if kind in ("thread", "task"):
            tasks = crew.tasks.list()
            mine = [t for t in tasks if (t["thread"] if kind == "thread" else t["id"]) == ref]
            if not mine:
                raise PluginError(f"There is no crew {kind} {ref!r}.", "not_found")
            last = mine[-1]
            return {"title": mine[0]["title"], "bot": last["bot"], "status": last["status"],
                    "updated_at": last["updated_at"]}
        plugin = host.plugins.builtin("scheduled-jobs" if kind == "job" else "artifacts")
        if plugin is None:
            raise PluginError(f"There is no {kind} store in this service.", "not_found")
        if kind == "job":
            job = plugin.store.get(ref)
            return {"title": job["title"], "state": job["state"], "updated_at": job["updated_at"]}
        art = plugin.store.view(plugin.store.raw(ref))
        return {"title": art["name"], "kind": art["kind"], "updated_at": art["updated_at"]}

    def detail(self, project_id: str) -> dict:
        with locked(self.file):
            p = dict(self._find(self._load(), project_id))
        items = []
        for item in p["items"]:
            try:
                about, present = self._check_item(item["type"], item["ref"]), True
            except (PluginError, SessionError):
                about, present = {}, False
            items.append({**item, "present": present, **about})
        return self.view(p) | {"items": items}

    def which(self, kind: str, ref: str) -> dict | None:
        with locked(self.file):
            data = self._load()
        for p in data["projects"]:
            if any(i["type"] == kind and i["ref"] == ref for i in p["items"]):
                return self.view(p)
        return None

    # -- changes ------------------------------------------------------------------
    def create(self, body: dict, *, by: str) -> dict:
        now = time.time()
        project = {"id": "p-" + _random.token_hex(4), "name": _name(body.get("name")),
                   "description": _about(body.get("description")), "archived": False, "created_at": _iso(now),
                   "updated_at": _iso(now), "created_by": by, "items": []}
        with locked(self.file):
            data = self._load()
            if len(data["projects"]) >= MAX_PROJECTS:
                raise PluginError(f"There are already {MAX_PROJECTS} projects.", "conflict")
            if any(p["name"].casefold() == project["name"].casefold() for p in data["projects"]):
                raise PluginError(f"There is already a project called {project['name']!r}.", "conflict")
            data["projects"].append(project)
            self._save(data)
        self.host.audit.write("project_created", project=project["id"], name=project["name"], decided_by=by)
        return self.view(project)

    def update(self, project_id: str, body: dict, *, by: str) -> dict:
        unknown = set(body) - {"name", "description", "archived"}
        if unknown:
            raise PluginError(f"A project has a name, a description and archived — not {', '.join(sorted(unknown))}.")
        with locked(self.file):
            data = self._load()
            p = self._find(data, project_id)
            if "name" in body:
                name = _name(body["name"])
                if any(o is not p and o["name"].casefold() == name.casefold() for o in data["projects"]):
                    raise PluginError(f"There is already a project called {name!r}.", "conflict")
                p["name"] = name
            if "description" in body:
                p["description"] = _about(body["description"])
            if "archived" in body:
                if not isinstance(body["archived"], bool):
                    raise PluginError("`archived` is true or false.")
                p["archived"] = body["archived"]
            p["updated_at"] = _iso(time.time())
            self._save(data)
        self.host.audit.write("project_changed", project=project_id, changed=sorted(body), decided_by=by)
        return self.view(p)

    def delete(self, project_id: str, *, by: str) -> dict:
        with locked(self.file):
            data = self._load()
            p = self._find(data, project_id)
            data["projects"].remove(p)
            self._save(data)
        self.host.audit.write("project_deleted", project=project_id, items=len(p["items"]), decided_by=by)
        return self.view(p)

    def assign(self, project_id: str, kind: str, ref: str, *, by: str) -> dict:
        about = self._check_item(kind, ref)
        moved_from = None
        with locked(self.file):
            data = self._load()
            target = self._find(data, project_id)
            for p in data["projects"]:
                before = len(p["items"])
                p["items"] = [i for i in p["items"] if not (i["type"] == kind and i["ref"] == ref)]
                if len(p["items"]) != before and p is not target:
                    moved_from = {"id": p["id"], "name": p["name"]}
            if len(target["items"]) >= MAX_ITEMS:
                raise PluginError(f"A project holds at most {MAX_ITEMS} items.", "conflict")
            target["items"].append({"type": kind, "ref": ref, "added_at": _iso(time.time()), "by": by})
            target["updated_at"] = _iso(time.time())
            self._save(data)
        self.host.audit.write("project_item_added", project=project_id, type=kind, ref=ref, decided_by=by,
                              moved_from=(moved_from or {}).get("id"))
        return {"project": self.view(target), "item": {"type": kind, "ref": ref, **about}, "moved_from": moved_from}

    def unassign(self, project_id: str, kind: str, ref: str, *, by: str) -> dict:
        with locked(self.file):
            data = self._load()
            p = self._find(data, project_id)
            keep = [i for i in p["items"] if not (i["type"] == kind and i["ref"] == ref)]
            if len(keep) == len(p["items"]):
                raise PluginError(f"That {kind} is not in this project.", "not_found")
            p["items"] = keep
            p["updated_at"] = _iso(time.time())
            self._save(data)
        self.host.audit.write("project_item_removed", project=project_id, type=kind, ref=ref, decided_by=by)
        return self.view(p)

    def routes(self):
        pid = r"(p-[0-9a-f]{8})"
        return [route("GET", r"/api/v1/projects", "chat", _list, "every project"),
                route("POST", r"/api/v1/projects", "approvals", _create, "make a project"),
                route("GET", rf"/api/v1/projects/{pid}", "chat", _get, "one project with its items"),
                route("PUT", rf"/api/v1/projects/{pid}", "approvals", _put, "rename / describe / archive"),
                route("DELETE", rf"/api/v1/projects/{pid}", "approvals", _delete, "delete the grouping"),
                route("POST", rf"/api/v1/projects/{pid}/items", "approvals", _assign, "put an item in"),
                route("POST", rf"/api/v1/projects/{pid}/items/remove", "approvals", _unassign, "take an item out")]


def _p(app) -> Projects:
    return app.plugins.get(Projects.id)


def _list(app, req, node, match):
    plugin = _p(app)
    kind, ref = req.query.get("type"), req.query.get("ref")
    if kind or ref:                           # which project holds this item?
        return {"project": plugin.which(str(kind), str(ref))}
    with locked(plugin.file):
        data = plugin._load()
    shown = [plugin.view(p) for p in data["projects"] if req.query.get("archived") == "1" or not p["archived"]]
    return {"projects": shown, "item_types": list(ITEM_TYPES)}


def _create(app, req, node, match):
    return {"project": _p(app).create(app._body(req), by=f"node:{node['id']}")}


def _get(app, req, node, match):
    return {"project": _p(app).detail(match.group(1))}


def _put(app, req, node, match):
    return {"project": _p(app).update(match.group(1), app._body(req), by=f"node:{node['id']}")}


def _delete(app, req, node, match):
    gone = _p(app).delete(match.group(1), by=f"node:{node['id']}")
    return {"deleted": gone["id"], "note": "Only the grouping was removed; its conversations, tasks and files stay."}


def _item(app, req):
    body = app._body(req)
    return str(body.get("type") or ""), body.get("ref")


def _assign(app, req, node, match):
    kind, ref = _item(app, req)
    return _p(app).assign(match.group(1), kind, ref, by=f"node:{node['id']}")


def _unassign(app, req, node, match):
    kind, ref = _item(app, req)
    return {"project": _p(app).unassign(match.group(1), kind, ref, by=f"node:{node['id']}")}
