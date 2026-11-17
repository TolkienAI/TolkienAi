"""Advanced Delegation: model routes and profile routes for the crew (Hermes-parity Phase 2, item 2).

The chief's plain word-match routing (which bot gets a task) stays the default
and is not changed. On top of it, the owner can switch on two extra modes:

  model routes    the owner names routes — e.g. fast, deep, local — each one a
                  brain. For each task the chief picks a route: an explicit
                  "#deep" at the start of the task, else the route whose `when`
                  words the task mentions, else the default route (if any).
                  The task runs on that route's brain.
  profile routes  the owner names profiles — e.g. reviewer, researcher — each
                  with standing instructions and, optionally, a narrower tool
                  set. The chief picks one the same way ("#reviewer", `when`
                  words) and the bot works the task under it.

Picking costs no tokens: it is word matching, decided before any brain is
asked. What it can never do: route to an abliterated brain (its warning is the
owner's to confirm, task by task), re-route a bot that runs on one, or give a
bot a tool it does not already have — a profile's tools are intersected with
the bot's. If a route's brain is gone when the task starts, the task stays on
the bot's own brain and says so in its progress; it never switches silently.

Settings: ~/.tolkienai/delegation.json (owner data).
"""

from __future__ import annotations

import re

from ..crew.bots import TOOL_NAMES
from ..crew.chief import _words
from ..storage import locked, read_json, write_json
from .. import paths
from .base import Plugin, PluginError, route

NAME = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
MAX_ROUTES = 12
MAX_WHEN = 20
INSTRUCTIONS_MAX = 2000
_TAG = re.compile(r"^\s*#([a-z][a-z0-9-]{0,23})\b[\s:,-]*", re.I)


def default_settings() -> dict:
    return {"model_routes": {"enabled": False, "default": None, "routes": {}},
            "profile_routes": {"enabled": False, "profiles": {}}}


def _when(value, where: str) -> list[str]:
    if value is None:
        return []
    if not (isinstance(value, list) and all(isinstance(w, str) for w in value)):
        raise PluginError(f"{where}.when must be a list of words.")
    words = [" ".join(w.lower().split())[:40] for w in value if w.strip()]
    if len(words) > MAX_WHEN:
        raise PluginError(f"{where}.when takes at most {MAX_WHEN} words.")
    return words


def validate(body: dict, brains: dict) -> dict:
    """The owner's settings, checked. Raises PluginError naming the first problem."""
    if not isinstance(body, dict):
        raise PluginError("Settings must be a JSON object.")
    unknown = set(body) - {"model_routes", "profile_routes"}
    if unknown:
        raise PluginError(f"Unknown settings: {', '.join(sorted(unknown))}. Use model_routes and profile_routes.")
    out = default_settings()
    mr = body.get("model_routes") or {}
    if not isinstance(mr, dict):
        raise PluginError("model_routes must be an object.")
    routes = mr.get("routes") or {}
    if not isinstance(routes, dict) or len(routes) > MAX_ROUTES:
        raise PluginError(f"model_routes.routes must be an object of at most {MAX_ROUTES} routes.")
    for name, r in routes.items():
        if not NAME.match(name):
            raise PluginError(f"Route name {name!r}: lower-case letters, digits and dashes, starting with a letter.")
        if not isinstance(r, dict) or not isinstance(r.get("brain"), str):
            raise PluginError(f"Route {name!r} needs a `brain`.")
        brain = brains.get(r["brain"])
        if brain is None:
            raise PluginError(f"Route {name!r}: there is no {r['brain']!r} brain here "
                              f"(available: {', '.join(brains) or 'none'}).")
        if brain.kind == "abliterated":
            raise PluginError(f"Route {name!r}: an abliterated brain cannot be a route — its warning must be "
                              "confirmed task by task.")
        label = r.get("label", "")
        if not isinstance(label, str):
            raise PluginError(f"Route {name!r}: `label` must be text.")
        out["model_routes"]["routes"][name] = {"brain": r["brain"], "label": " ".join(label.split())[:60],
                                               "when": _when(r.get("when"), f"routes.{name}")}
    default = mr.get("default")
    if default is not None and default not in out["model_routes"]["routes"]:
        raise PluginError("model_routes.default must name one of the routes, or be null.")
    out["model_routes"]["default"] = default
    out["model_routes"]["enabled"] = mr.get("enabled") is True
    if out["model_routes"]["enabled"] and not out["model_routes"]["routes"]:
        raise PluginError("Model routes are switched on but none is defined.")

    pr = body.get("profile_routes") or {}
    if not isinstance(pr, dict):
        raise PluginError("profile_routes must be an object.")
    profiles = pr.get("profiles") or {}
    if not isinstance(profiles, dict) or len(profiles) > MAX_ROUTES:
        raise PluginError(f"profile_routes.profiles must be an object of at most {MAX_ROUTES} profiles.")
    for name, p in profiles.items():
        if not NAME.match(name):
            raise PluginError(f"Profile name {name!r}: lower-case letters, digits and dashes, starting with a "
                              "letter.")
        if name in out["model_routes"]["routes"]:
            raise PluginError(f"{name!r} is both a route and a profile; give them different names.")
        if not isinstance(p, dict):
            raise PluginError(f"Profile {name!r} must be an object.")
        text = p.get("instructions", "")
        if not isinstance(text, str) or len(text) > INSTRUCTIONS_MAX:
            raise PluginError(f"Profile {name!r}: `instructions` must be text of at most {INSTRUCTIONS_MAX} "
                              "characters.")
        tools = p.get("tools")
        if tools is not None:
            if not (isinstance(tools, list) and all(t in TOOL_NAMES for t in tools)):
                raise PluginError(f"Profile {name!r}: `tools` is a list from {', '.join(TOOL_NAMES)} "
                                  "(or leave it out to keep the bot's own).")
            tools = [t for t in TOOL_NAMES if t in tools]
        via = p.get("route")
        if via is not None and via not in out["model_routes"]["routes"]:
            raise PluginError(f"Profile {name!r}: `route` must name a model route.")
        out["profile_routes"]["profiles"][name] = {"instructions": text.strip(), "tools": tools, "route": via,
                                                   "when": _when(p.get("when"), f"profiles.{name}")}
    out["profile_routes"]["enabled"] = pr.get("enabled") is True
    if out["profile_routes"]["enabled"] and not out["profile_routes"]["profiles"]:
        raise PluginError("Profile routes are switched on but no profile is defined.")
    return out


def _match(text: str, table: dict) -> tuple[str | None, str]:
    """The entry whose `when` words the text mentions most (ties: the first defined)."""
    said = _words(text)
    best, why, score = None, "", 0
    for name, entry in table.items():
        hits = [w for w in entry.get("when") or [] if set(_words(w)) and set(_words(w)) <= set(said)]
        if len(hits) > score:
            best, score = name, len(hits)
            why = "the task mentions " + ", ".join(f'"{h}"' for h in hits[:4])
    return best, why


def plan(settings: dict, text: str, bot: dict) -> dict | None:
    """What the chief picks for one task. None = nothing applies (plain word-match only)."""
    mr, pr = settings["model_routes"], settings["profile_routes"]
    if not mr["enabled"] and not pr["enabled"]:
        return None
    out: dict = {}
    tag = _TAG.match(text)
    if tag:
        name = tag.group(1).lower()
        if mr["enabled"] and name in mr["routes"]:
            out.update(route=name, route_why="you named it")
        elif pr["enabled"] and name in pr["profiles"] and not bot.get("is_chief"):
            out.update(profile=name, profile_why="you named it")
        if out:
            out["text"] = text[tag.end():].strip() or text
    body = out.get("text", text)
    if pr["enabled"] and "profile" not in out and not bot.get("is_chief"):
        name, why = _match(body, pr["profiles"])
        if name:
            out.update(profile=name, profile_why=why)
    if "profile" in out:
        prof = pr["profiles"][out["profile"]]
        out.update(instructions=prof["instructions"], tools=prof["tools"])
        if prof.get("route") and mr["enabled"] and "route" not in out:
            out.update(route=prof["route"], route_why=f"the {out['profile']} profile uses it")
    if mr["enabled"] and "route" not in out:
        name, why = _match(body, mr["routes"])
        if name:
            out.update(route=name, route_why=why)
        elif mr["default"]:
            out.update(route=mr["default"], route_why="the default route")
    if "route" in out:
        out["brain"] = mr["routes"][out["route"]]["brain"]
    return out or None


class Delegation(Plugin):
    id = "advanced-delegation"
    name = "Advanced Delegation"
    category = "crew"
    summary = ("Model routes (fast / deep / local brains per task) and profile routes (a bot works under a "
               "named profile), on top of the chief's word-match routing.")
    description = (__doc__ or "").strip()

    @property
    def file(self):
        return self.host.home / "delegation.json"

    def settings(self) -> dict:
        data = read_json(self.file, None)
        return data if isinstance(data, dict) and "model_routes" in data else default_settings()

    def save(self, body: dict, *, by: str) -> dict:
        clean = validate(body, self.host.agent.brains)
        with locked(self.file):
            paths.ensure_private_dir(self.file.parent)
            write_json(self.file, clean)
        self.host.audit.write("delegation_saved", decided_by=by,
                              model_routes=clean["model_routes"]["enabled"],
                              routes=sorted(clean["model_routes"]["routes"]),
                              profile_routes=clean["profile_routes"]["enabled"],
                              profiles=sorted(clean["profile_routes"]["profiles"]))
        return clean

    def planner(self, text: str, bot: dict) -> dict | None:
        """Called by the crew for every task (see Crew._delegation). Off plugin -> None."""
        if not self.enabled:
            return None
        return plan(self.settings(), text, bot)

    def routes(self):
        return [route("GET", r"/api/v1/delegation", "chat", _get, "the routing settings"),
                route("PUT", r"/api/v1/delegation", "approvals", _put, "save the routing settings"),
                route("POST", r"/api/v1/delegation/preview", "chat", _preview, "what the chief would pick")]


def _plugin(app) -> Delegation:
    return app.plugins.get(Delegation.id)


def _brains(app) -> list[dict]:
    return [{"name": n, "label": b.label, "kind": b.kind, "routable": b.kind != "abliterated"}
            for n, b in app.agent.brains.items()]


def _get(app, req, node, match):
    return {"settings": _plugin(app).settings(), "brains": _brains(app), "tools": list(TOOL_NAMES),
            "default_routing": "word-match (the chief picks the bot whose role matches the task)"}


def _put(app, req, node, match):
    return {"settings": _plugin(app).save(app._body(req), by=f"node:{node['id']}")}


def _preview(app, req, node, match):
    body = app._body(req)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise PluginError("Give the task's `text` to preview.")
    if body.get("bot"):
        bot = app.crew.bots.get(str(body["bot"]))
        how = "you named it"
    else:
        bot, how = app.crew.pick(text)
    return {"bot": bot["id"], "bot_why": how, "plan": plan(_plugin(app).settings(), text, bot)}
