"""The routes plugins answer, and the plugin/skill routes themselves (Phase 1).

  chat       GET /api/v1/plugins · GET /api/v1/plugins/<id>
             GET /api/v1/skills[?bot=<id>] · GET /api/v1/skills/<name>
  approvals  POST /api/v1/plugins/<id>/enable · POST /api/v1/plugins/<id>/disable
             POST /api/v1/plugins/git/preview · /git/install · /git/<id>/remove  (Git code plugins)
             POST /api/v1/skills/<name>/install   {"bot": "<id>"}   (imported: + confirm, digest)
             POST /api/v1/skills/import {"repo"} · /api/v1/skills/<name>/permissions {"answers"}

A plugin's own routes are answered only while the plugin is switched on; while
it is off they answer 409 `conflict` saying how to switch it on. Every route
needs a paired device with the route's capability — a plugin cannot add an
unauthenticated route.
"""

from __future__ import annotations

from ..crew.settings import SettingsError
from ..plugins import skillpack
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
    body = app._body(req)
    bot = body.get("bot")
    if not isinstance(bot, str) or not bot.strip():
        raise PluginError("Say which bot gets the skill: {\"bot\": \"<id>\"}.")
    skill, new = SkillLibrary(app.plugins).install(match.group(1), bot.strip(), by=f"node:{node['id']}",
                                                      confirm=body.get("confirm") is True,
                                                      digest=body.get("digest"))
    return {"skill": skill, "bot": bot.strip(), "new": new}


def _skill_import(app, req, node, match):
    body = app._body(req)
    if set(body) != {"repo"} or not isinstance(body.get("repo"), str):
        raise PluginError("Say which pack: {\"repo\": \"owner/repo/folder\"}.")
    try:
        pack = app.pack_importer.download(body["repo"])
    except SettingsError as exc:
        raise PluginError(str(exc), exc.code) from None
    library = SkillLibrary(app.plugins)
    name, manifest, notes = skillpack.add_to_library(app.plugins.host.home / "skills", pack)
    app._record("skill_pack_imported", node, skill=name, source=pack["source"], commit=pack["commit"],
                scan=manifest["scan"]["result"])
    return {"skill": library.get(name), "notes": notes}


def _skill_permissions(app, req, node, match):
    library = SkillLibrary(app.plugins)
    folder = library.folder(match.group(1))
    answers = app._body(req).get("answers")
    skillpack.answer_permissions(folder, answers)
    app._record("skill_permissions_answered", node, skill=folder.name, answers=answers)
    return {"skill": library.get(folder.name)}


def _slash_palette(app, req, node, match):
    from ..slash import registry
    door = app.door_for(node)
    rows = registry(app.plugins).palette(door)
    return {"commands": rows, "count": len(rows), "door": door}


def _slash_run(app, req, node, match):
    """Run one slash command for a conversation. Effects come back for the app to carry out: a new
    `session_id` to switch to, `send` (post it to /api/v1/chat), `prefill`, a `file` to save."""
    from ..sessions import SessionError
    from ..slash import SlashContext, registry
    body = app._body(req)
    text, session = body.get("text"), body.get("session_id")
    if not isinstance(text, str) or not text.strip().startswith("/"):
        raise PluginError("Send the command as `text`, starting with /.")
    if not isinstance(session, str) or not session.strip():
        raise PluginError("Say which conversation: `session_id`.")
    if session.startswith("crew-"):
        raise PluginError("That is a crew bot's thread; slash commands work on your own conversations.")
    door = app.door_for(node)
    try:
        app.agent.sessions.load(session, door=door, domain="private")      # private conversations only
    except SessionError as exc:
        raise PluginError(str(exc)) from None
    state = app.__dict__.setdefault("slash_state", {}).setdefault(session, {})
    ctx = SlashContext(agent=app.agent, session_id=session, door=door, crew=app.crew, plugins=app.plugins,
                       by=f"node:{node['id']}", capabilities=tuple(node.get("capabilities") or ()), state=state)
    reply = registry(app.plugins).run(text, ctx)
    if reply is None:
        raise PluginError(f"There is no command {text.split()[0]!r} here. GET /api/v1/slash lists them.",
                          "not_found")
    app._record("slash_command", node, command=text.split()[0][:40], session=session)
    return {"reply": reply.view(), "session_id": reply.session_id or session}


def _git_preview(app, req, node, match):
    body = app._body(req)
    return {"preview": app.plugins.git.preview(body.get("url"), body.get("ref"))}


def _git_install(app, req, node, match):
    body = app._body(req)
    return app.plugins.git.install(body.get("url"), body.get("ref"), body.get("commit"),
                                   confirm=body.get("confirm") is True, by=f"node:{node['id']}")


def _git_remove(app, req, node, match):
    body = app._body(req)
    return app.plugins.git.remove(match.group(1), confirm=body.get("confirm") is True, by=f"node:{node['id']}")


def _gateway(app, req, node, match):
    from ..gateway import describe
    return describe(app.agent.cfg)


CORE_ROUTES = [
    route("GET", r"/api/v1/gateway", "status", _gateway, "connection modes: local, remote, SSH"),
    route("GET", r"/api/v1/slash", "chat", _slash_palette, "the slash commands this device's door has"),
    route("POST", r"/api/v1/slash", "chat", _slash_run, "run one slash command"),
    route("GET", r"/api/v1/plugins", "chat", _plugins_list, "every plugin with its state"),
    route("POST", r"/api/v1/plugins/git/preview", "approvals", _git_preview,
          "what a Git code plugin would install (nothing is installed)"),
    route("POST", r"/api/v1/plugins/git/install", "approvals", _git_install,
          "install a Git code plugin: confirm + the previewed commit"),
    route("POST", r"/api/v1/plugins/git/([a-z0-9][a-z0-9-]{0,31})/remove", "approvals", _git_remove,
          "remove a Git code plugin"),
    route("GET", r"/api/v1/plugins/([a-z0-9][a-z0-9-]{0,31})", "chat", _plugin_get, "one plugin"),
    route("POST", r"/api/v1/plugins/([a-z0-9][a-z0-9-]{0,31})/(enable|disable)", "approvals", _plugin_switch,
          "switch a plugin on or off"),
    route("GET", r"/api/v1/skills", "chat", _skills_list, "the skill library"),
    route("POST", r"/api/v1/skills/import", "approvals", _skill_import,
          "import a Cline / Claude Code skill pack into the library (nothing is installed or run)"),
    route("POST", r"/api/v1/skills/([a-z0-9][a-z0-9._-]{0,47})/permissions", "approvals", _skill_permissions,
          "fill in the permissions an imported skill's source did not state"),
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
        from .settings_routes import SETTINGS_ROUTES
        from .provider_routes import PROVIDER_ROUTES   # providers slice: LAST in the mount list
        from .router_routes import ROUTER_ROUTES      # decision layer: settings, credits, extraction, rooms
        from .vault_routes import VAULT_ROUTES
        from .team_routes import TEAM_ROUTES
        from .dispatch_routes import DISPATCH_ROUTES
        return [(None, r) for r in CORE_ROUTES + SETTINGS_ROUTES + PROVIDER_ROUTES + ROUTER_ROUTES + VAULT_ROUTES
                + TEAM_ROUTES + DISPATCH_ROUTES] + self.registry.routes()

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

