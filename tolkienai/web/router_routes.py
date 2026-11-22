"""Decision-layer routes: settings, the credits table, extraction, and rooms.

  approvals  GET|PUT  /api/v1/settings/decision      which free model decides, the alternate, the credits floor,
                                                     and one on/off switch each for model-picking, room-picking
                                                     and extraction
             GET      /api/v1/credits                balances and where each came from (OWNER ONLY: a device needs
                                                     the approvals capability; nothing here is in any other view)
             PUT      /api/v1/credits/<provider>     {"balance_usd"?: 10, "clear"?: true,
                                                      "input_per_mtok_usd"?, "output_per_mtok_usd"?}
             POST     /api/v1/credits/refresh        read the live balances now (providers with a verified endpoint)
             POST     /api/v1/extract/tasks          {"text"|"messages", "create"?: true} tasks read out of a message;
                                                     with create, the sure ones become tasks
  chat       POST     /api/v1/extract                {"text"|"messages", "kinds"?} what the free model read out
             GET      /api/v1/rooms · GET /api/v1/rooms/<id>
             POST     /api/v1/rooms/<id>/messages    {"text"} who answers (named, /task, Auto pick, or the lead)
  approvals  POST     /api/v1/rooms {"name","members","mode"?} · PUT /api/v1/rooms/<id> · DELETE /api/v1/rooms/<id>
"""

from __future__ import annotations

from ..brains.providers import ProviderRegistry
from ..crew.chief import CrewError
from ..crew.tasks import TaskError
from ..plugins import PluginError, route
from ..router import CreditsError, CreditsTable, RoomError, Router
from ..router.extract import KINDS, MAX_MESSAGES

_ID = r"([a-z0-9][a-z0-9_-]{0,31})"


def _view_settings(app) -> dict:
    from .settings_routes import _owner
    layer = app.agent.decision
    brain, why = layer.chooser()
    return {"saved": _owner(app).all()["decision"], "in_force": layer.settings(),
            "chooser_ready": brain is not None, "chooser": brain.name if brain else None,
            "chooser_model": brain.model if brain else None, "why_not": why,
            "rule": "One free model decides and reads. It must have a confirmed free price in the config; this "
                    "layer never makes a paid call. With no usable free model the router turns itself off, the "
                    "room's lead (the Chief) answers, and nothing is extracted.",
            "alternate_note": "Cloudflare Workers AI's free tier is the designed alternate; it is not wired yet "
                              "(it needs an account id, an API token and a confirmed model name)."}


def _settings(app, req, node, match):
    from .settings_routes import _save
    if req.method.upper() == "PUT":
        _save(app, req, node, "decision")
    return {"decision": _view_settings(app)}


def _credits_view(app) -> dict:
    cfg, table = app.agent.cfg, CreditsTable()
    snapshot = app.agent.ledger.snapshot()
    rows = []
    for entry in ProviderRegistry(cfg, app.agent.secrets).list():
        v = table.view(entry["id"], kind=entry["kind"], cfg=cfg, snapshot=snapshot)
        rows.append({**v, "label": entry["label"], "state": entry["status"]})
    return {"credits": rows, "floor_usd": app.agent.decision.settings()["floor_usd"],
            "sources": {"live": "read from the provider's own balance API",
                        "entered": "what you typed, less what TolkienAI has spent since (at most this much is left)",
                        "subscription": "flat-rate: no dollar balance, $0 marginal cost",
                        "none": "unknown: never treated as $0"},
            "limit": "Tracked spend only knows what TolkienAI spent, not what you spent in Claude Code, on a "
                     "website, or in another app. An entered balance is a ceiling, not the whole truth."}


def _credits(app, req, node, match):
    return _credits_view(app)


def _credits_set(app, req, node, match):
    pid, body, table = match.group(1), app._body(req), CreditsTable()
    if pid not in ProviderRegistry(app.agent.cfg, app.agent.secrets).ids():
        raise PluginError(f"There is no provider called {pid!r}.", "not_found")
    unknown = set(body) - {"balance_usd", "clear", "input_per_mtok_usd", "output_per_mtok_usd"}
    if unknown or not body:
        raise PluginError("Send balance_usd, clear, or both input_per_mtok_usd and output_per_mtok_usd.")
    try:
        if body.get("clear") is True:
            table.clear_entered(pid)
        if "balance_usd" in body:
            table.set_entered(pid, body["balance_usd"])
        if "input_per_mtok_usd" in body or "output_per_mtok_usd" in body:
            table.set_pricing(pid, body.get("input_per_mtok_usd"), body.get("output_per_mtok_usd"))
    except CreditsError as exc:
        raise PluginError(str(exc)) from None
    app._record("credits_changed", node, provider=pid, keys=sorted(body))     # the amounts stay out of the log
    return _credits_view(app)


def _credits_refresh(app, req, node, match):
    router = Router(app.agent)
    router.refresh_balances()
    return _credits_view(app)


def _source(app, req):
    body = app._body(req)
    if isinstance(body.get("messages"), list):
        return body["messages"][-MAX_MESSAGES:], body
    if isinstance(body.get("text"), str) and body["text"].strip():
        return body["text"], body
    raise PluginError("Send `text`, or `messages` as a list of {id, text}.")


def _extract(app, req, node, match):
    from ..router import extract
    source, body = _source(app, req)
    kinds = body.get("kinds") or list(KINDS)
    if not isinstance(kinds, list):
        raise PluginError(f"`kinds` is a list of: {', '.join(KINDS)}.")
    return extract(app.agent.decision, source, kinds=tuple(kinds))


def _extract_tasks(app, req, node, match):
    source, body = _source(app, req)
    result = app.crew.tasks_from_message(source, create=body.get("create") is True, by=f"node:{node['id']}",
                                         door=app.door_for(node))
    result["created"] = [{**c, "task": app._task_view(c["task"])} for c in result["created"]]
    if result["created"]:
        app._record("tasks_extracted", node, created=len(result["created"]))
    return result


def _room_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (RoomError, CrewError, TaskError) as exc:
        raise PluginError(str(exc), getattr(exc, "code", "bad_request")) from None


def _known(app) -> set[str]:
    return {b["id"] for b in app.crew.bots.list()}


def _rooms(app, req, node, match):
    if req.method.upper() == "POST":
        body = app._body(req)
        room = _room_call(app.crew.rooms.add, name=body.get("name"), members=body.get("members", []),
                          mode=body.get("mode", "manual"), known=_known(app))
        app._record("room_created", node, room=room["id"], mode=room["mode"])
        return {"room": room}
    return {"rooms": app.crew.rooms.list()}


def _room(app, req, node, match):
    rid, method = match.group(1), req.method.upper()
    if method == "PUT":
        room = _room_call(app.crew.rooms.edit, rid, app._body(req), known=_known(app))
        app._record("room_changed", node, room=rid, keys=sorted(app._body(req)))
        return {"room": room}
    if method == "DELETE":
        room = _room_call(app.crew.rooms.remove, rid)
        app._record("room_removed", node, room=rid)
        return {"removed": room["id"]}
    return {"room": _room_call(app.crew.rooms.get, rid)}


def _room_message(app, req, node, match):
    out = _room_call(app.crew.room_message, match.group(1), app._body(req).get("text"),
                     by=f"node:{node['id']}", door=app.door_for(node))
    if out.get("task"):
        out["task"] = app._task_view(out["task"])
    return out


ROUTER_ROUTES = [
    route("GET", r"/api/v1/settings/decision", "approvals", _settings, "the decision layer's settings"),
    route("PUT", r"/api/v1/settings/decision", "approvals", _settings, "change the decision layer's settings"),
    route("GET", r"/api/v1/credits", "approvals", _credits, "balances and their sources (owner only)"),
    route("POST", r"/api/v1/credits/refresh", "approvals", _credits_refresh, "read live balances now"),
    route("PUT", r"/api/v1/credits/" + _ID, "approvals", _credits_set, "enter a balance or a confirmed price"),
    route("POST", r"/api/v1/extract", "chat", _extract, "read tasks, dates, decisions, addresses out of messages"),
    route("POST", r"/api/v1/extract/tasks", "approvals", _extract_tasks, "tasks read from a message; create them"),
    route("GET", r"/api/v1/rooms", "chat", _rooms, "your rooms"),
    route("POST", r"/api/v1/rooms", "approvals", _rooms, "make a room"),
    route("GET", r"/api/v1/rooms/" + _ID, "chat", _room, "one room"),
    route("PUT", r"/api/v1/rooms/" + _ID, "approvals", _room, "rename a room, change members or mode"),
    route("DELETE", r"/api/v1/rooms/" + _ID, "approvals", _room, "remove a room"),
    route("POST", r"/api/v1/rooms/" + _ID + r"/messages", "chat", _room_message, "who answers a room message"),
]
