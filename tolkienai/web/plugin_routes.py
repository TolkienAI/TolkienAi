"""The routes plugins answer, and the plugin/skill routes themselves (Hermes-parity Phase 1).

  chat       GET /api/v1/plugins · GET /api/v1/plugins/<id>
             GET /api/v1/skills[?bot=<id>] · GET /api/v1/skills/<name>
  approvals  POST /api/v1/plugins/<id>/enable · POST /api/v1/plugins/<id>/disable
             POST /api/v1/skills/<name>/install   {"bot": "<id>"}

A plugin's own routes are answered only while the plugin is switched on; while
it is off they answer 409 `conflict` saying how to switch it on. Every route
needs a paired device with the route's capability — a plugin cannot add an
unauthenticated route.
"""

from __future__ import annotations

from ..plugins import PluginError, PluginHost, PluginRegistry, Raw, SkillLibrary, route


def _plugins_list(app, req, node, match):
    return app.plugins.listing()


def _plugin_get(app, req, node, match):
    return {"plugin": app.plugins.view(app.plugins.get(match.group(1)), detail=True)}


def _plugin_switch(app, req, node, match):
    plugin_id, on = match.group(1), match.group(2) == "enable"
    app.plugins.get(plugin_id)
    return {"plugin": app.plugins.set_enabled(plugin_id, on, by=f"node:{node['id']}")}


def _skills_list(app, req, node, match):
    bot = req.query.get("bot") or None
    if bot:
        app.crew.bots.get(bot)
    skills = SkillLibrary(app.plugins).list(bot=bot)
    return {"skills": skills, "count": len(skills)}


def _skill_get(app, req, node, match):
    return {"skill": SkillLibrary(app.plugins).get(match.group(1))}


def _skill_install(app, req, node, match):
    bot = app._body(req).get("bot")
    if not isinstance(bot, str) or not bot.strip():
        raise PluginError("Say which bot gets the skill: {\"bot\": \"<id>\"}.")
    skill, new = SkillLibrary(app.plugins).install(match.group(1), bot.strip(), by=f"node:{node['id']}")
    return {"skill": skill, "bot": bot.strip(), "new": new}


CORE_ROUTES = [
    route("GET", r"/api/v1/plugins", "chat", _plugins_list, "every plugin with its state"),
    route("GET", r"/api/v1/plugins/([a-z0-9][a-z0-9-]{0,31})", "chat", _plugin_get, "one plugin"),
    route("POST", r"/api/v1/plugins/([a-z0-9][a-z0-9-]{0,31})/(enable|disable)", "approvals", _plugin_switch,
          "switch a plugin on or off"),
    route("GET", r"/api/v1/skills", "chat", _skills_list, "the skill library"),
    route("GET", r"/api/v1/skills/([a-z0-9][a-z0-9._-]{0,47})", "chat", _skill_get, "one library skill"),
    route("POST", r"/api/v1/skills/([a-z0-9][a-z0-9._-]{0,47})/install", "approvals", _skill_install,
          "copy a library skill into a bot"),
]


class PluginRouter:
    """Built by the WebApp. `dispatch` answers a request or returns None (not one of ours)."""

    def __init__(self, app, builtins=None):
        self.app = app
        host = PluginHost(agent=lambda: app.agent, crew=lambda: app.crew,
                          home=lambda: app.crew.bots.path.parent)
        self.registry = PluginRegistry(host, builtins=builtins)

    def _table(self):
        return [(None, r) for r in CORE_ROUTES] + self.registry.routes()

    def knows(self, path: str) -> bool:
        return any(r.pattern.match(path) for _, r in self._table())

    def dispatch(self, req, method: str, path: str):
        from .app import ApiError, Response, _json
        for plugin, r in self._table():
            match = r.pattern.match(path)
            if not match or r.method != method:
                continue
            node = self.app._node(req, r.capability)
            if plugin is not None and not self.registry.enabled(plugin.id):
                raise ApiError(409, "conflict", f"The {plugin.name} plugin is switched off. Switch it on: "
                                                f"POST /api/v1/plugins/{plugin.id}/enable")
            try:
                result = self.app._call(r.handler, self.app, req, node, match)
            except PluginError as exc:
                status = {"not_found": 404, "conflict": 409, "forbidden": 403, "rate_limited": 429,
                          "internal_error": 500, "brain_error": 502, "brain_blocked": 503}.get(exc.code, 400)
                raise ApiError(status, exc.code if status != 400 else "bad_request", str(exc)) from None
            if isinstance(result, Raw):
                return Response(200, result.body, result.content_type, dict(result.headers))
            if isinstance(result, Response):
                return result
            return _json(200, {"ok": True, **(result or {})})
        return None

