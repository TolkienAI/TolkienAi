"""Provider routes — the status API the Settings → AI pages are built on.

  status  GET  /api/v1/providers                 every provider with Ready / Not set up / Error + the plain reason;
                                                 `pickable` lists the ones a bot's brain picker may offer
          GET  /api/v1/providers/<id>            one provider
          POST /api/v1/providers/check           "Check again" for every provider
          POST /api/v1/providers/<id>/check      ... for one provider (a free ping; spends no tokens)
          GET  /api/v1/providers/resolve?bot=<id>  which brain that bot runs on now, and the warning if it is
                                                 not the one it picked (last-good rule: never a silent switch)

No key is ever returned: entries carry the key's NAME in secrets.env, never its value.
"""

from __future__ import annotations

import re

from ..brains.providers import ProviderRegistry
from ..plugins import PluginError, route

_ID = r"([a-z0-9][a-z0-9_-]{0,31})"


def _registry(app) -> ProviderRegistry:
    return ProviderRegistry(app.agent.cfg, lambda: type(app.agent.secrets)(app.agent.secrets.path))


def _publish(app, reg: ProviderRegistry) -> list[str]:
    """Make newly Ready providers usable by the running service and pickable by bots — no restart."""
    added = reg.sync_brains(app.agent.brains)
    names = getattr(app.crew.bots, "brains", None)
    if isinstance(names, list):
        names.extend(n for n in added if n not in names)
    return added


def _list(app, req, node, match):
    reg = _registry(app)
    entries = reg.list()
    return {"providers": entries, "count": len(entries), "pickable": [e["id"] for e in entries if e["state"] == "ready"]}


def _get(app, req, node, match):
    entry = _registry(app).get(match.group(1))
    if entry is None:
        raise PluginError(f"There is no provider called {match.group(1)!r}.", "not_found")
    return {"provider": entry}


def _check_all(app, req, node, match):
    reg = _registry(app)
    entries = reg.check_all()
    added = _publish(app, reg)
    return {"providers": entries, "count": len(entries), "now_available": added,
            "pickable": [e["id"] for e in entries if e["state"] == "ready"]}


def _check_one(app, req, node, match):
    reg = _registry(app)
    entry = reg.check(match.group(1))
    if entry is None:
        raise PluginError(f"There is no provider called {match.group(1)!r}.", "not_found")
    return {"provider": entry, "now_available": _publish(app, reg)}


def _resolve(app, req, node, match):
    bot_id = req.query.get("bot") or ""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", bot_id):
        raise PluginError("Say which bot: ?bot=<id>.")
    bot = app.crew.bots.get(bot_id)
    return {"resolution": _registry(app).resolve(bot["id"], bot.get("brain"), app.agent.default_brain)}


PROVIDER_ROUTES = [
    route("GET", r"/api/v1/providers", "status", _list, "every brain provider with its status"),
    route("POST", r"/api/v1/providers/check", "status", _check_all, "Check again: ping every provider"),
    route("GET", r"/api/v1/providers/resolve", "status", _resolve, "the brain a bot runs on now, with any warning"),
    route("GET", r"/api/v1/providers/" + _ID, "status", _get, "one provider"),
    route("POST", r"/api/v1/providers/" + _ID + r"/check", "status", _check_one, "Check again: ping one provider"),
]
