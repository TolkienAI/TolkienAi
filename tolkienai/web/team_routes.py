"""Team bots routes (team bots slice, service half): the team, who may use each bot, team memory, group threads.

  chat       GET    /api/v1/team                       the people (emails and pending invites: the owner's)
             POST   /api/v1/team/invite/accept         {"code", "email"} link THIS device to the invited person
             GET    /api/v1/bots/<id>/access           who may use this bot (refused if it is not shared with you)
             GET    /api/v1/team/memory                the facts the team shares
             POST   /api/v1/team/memory                {"text", "share": true, "bot"?} share one fact, explicitly
             DELETE /api/v1/team/memory/<id>           the owner prunes any fact; a member, their own
             GET    /api/v1/threads                    the group threads you are in
             POST   /api/v1/threads                    {"title", "members"?, "bots"?}
             GET    /api/v1/threads/<id>               one thread's shared history (members only)
             POST   /api/v1/threads/<id>/messages      {"text"} say something; @bot pulls a bot in, @team routes
  approvals  POST   /api/v1/team/invite                {"email", "name"?} owner only: a one-time invite code
             DELETE /api/v1/team/invites/<id>          owner only: withdraw an invite
             DELETE /api/v1/team/members/<id>          owner only: remove a member (their devices are unpaired)
             PUT    /api/v1/bots/<id>/access           {"mode": owner|team|members, "members": [ids]} owner only
             POST   /api/v1/team/memory/<id>/forget    owner only: remove a fact and block it from ever relearning
             GET    /api/v1/team/memory/forgotten      owner only: the texts currently blocked from relearning
             POST   /api/v1/team/memory/forgotten/allow {"text"} owner only: let a forgotten text be shared again

Every route needs a paired device with the route's capability, and every handler then asks WHO the device is:
a device linked to a member is that member; a device the team does not know was paired by the owner on the
machine running the service, so it is the owner's — unless it is chat-only, in which case it must accept its invite first. A
removed member's device is refused everywhere. Owner-only means the owner PERSON, not just a capability.
"""

from __future__ import annotations

from types import SimpleNamespace

from .. import paths
from ..crew.bots import BotError, can_use, sharing_of
from ..nodes import NodeError
from ..plugins import PluginError, route
from ..team import (OWNER_ID, TeamError, TeamMemory, TeamMemoryError, TeamStore, ThreadError, Threads, home_of)
from ..team.memory import CHAT_FIELDS
from ..team.threads import NOT_SHARED

_CODES = {"unauthorized": "forbidden"}


def _team(app):
    """The team's stores for this app, made once per crew home."""
    home = home_of(app)
    cached = app.__dict__.get("_team_services")
    if cached is None or cached.home != home or cached.crew is not app.crew:
        paths.ensure_private_dir(home / "team")           # owner data: never world-readable, even for its lock files
        people, memory = TeamStore(home), TeamMemory(home)
        cached = SimpleNamespace(home=home, crew=app.crew, people=people, memory=memory,
                                 threads=Threads(home, app.crew, people, memory))
        app.__dict__["_team_services"] = cached
    return cached


def _refuse(exc: Exception):
    code = getattr(exc, "code", "bad_request")
    return PluginError(str(exc), _CODES.get(code, code))


def _guarded(handler):
    def run(app, req, node, match):
        try:
            return handler(app, req, node, match)
        except (TeamError, TeamMemoryError, ThreadError, BotError) as exc:
            raise _refuse(exc) from None
    return run


def _who(app, node) -> dict:
    """The person behind this device, or a plain refusal."""
    kind, person = _team(app).people.identity(node["id"])
    if kind == "removed":
        raise PluginError("This device is no longer part of the team.", "forbidden")
    if kind == "owner" and "approvals" not in (node.get("capabilities") or []):
        raise PluginError("This device is not linked to a team member yet. Accept your invite first: "
                          "POST /api/v1/team/invite/accept", "forbidden")
    return person


def _owner(app, node) -> dict:
    person = _who(app, node)
    if person["role"] != "owner":
        raise PluginError("Only the owner can do that.", "forbidden")
    return person


def _limit(req, default: int = 100) -> int:
    try:
        return max(1, min(int(req.query.get("limit") or default), 500))
    except ValueError:
        return default


# -- the team ------------------------------------------------------------------------

def _team_get(app, req, node, match):
    person = _who(app, node)
    return {"you": person, **_team(app).people.view(owner_view=person["role"] == "owner")}


def _invite(app, req, node, match):
    _owner(app, node)
    body = app._body(req)
    made = _team(app).people.invite(body.get("email"), body.get("name"))
    app._record("team_invite_created", node, invite=made["id"], adds_device=bool(made["adds_device_to"]))
    return {"invite": made,
            "how_to_accept": ("Give the invitee this code (the service sends no email). On a device you paired "
                              "for them — chat-only: `tolkienai pair --name NAME --capabilities chat,status` — "
                              "they send POST /api/v1/team/invite/accept with the code and the email above. "
                              "The code works once and lapses at expires_at.")}


def _invite_accept(app, req, node, match):
    body = app._body(req)
    try:
        person = _team(app).people.accept(body.get("code"), body.get("email"), node_id=node["id"],
                                          node_caps=list(node.get("capabilities") or []))
    except TeamError as exc:
        app._record("team_invite_refused", node, why=str(exc)[:120])
        raise
    app._record("team_invite_accepted", node, person=person["id"])
    return {"you": person}


def _invite_withdraw(app, req, node, match):
    _owner(app, node)
    _team(app).people.revoke_invite(match.group(1))
    app._record("team_invite_withdrawn", node, invite=match.group(1))
    return {"withdrawn": match.group(1)}


def _member_remove(app, req, node, match):
    _owner(app, node)
    person, node_ids = _team(app).people.remove(match.group(1))
    unpaired = []
    for node_id in node_ids:
        try:
            app.nodes.revoke(node_id, by=f"node:{node['id']}")
            unpaired.append(node_id)
        except NodeError:
            pass                      # already gone; the team still remembers the device as removed
    lists = app.crew.bots.forget_person(person["id"])
    app._record("team_member_removed", node, person=person["id"], devices_unpaired=len(unpaired),
                access_lists_changed=lists)
    return {"removed": person, "devices_unpaired": len(unpaired)}


# -- who may use a bot -----------------------------------------------------------------

def _access_view(app, bot: dict, person: dict) -> dict:
    share = sharing_of(bot)
    people = {p["id"]: p for p in _team(app).people.people()}
    named = [{"id": m, "name": people[m]["name"]} for m in share["members"] if m in people]
    return {"bot": {"id": bot["id"], "name": bot["name"]}, "mode": share["mode"], "members": named,
            "you_can_use": can_use(bot, person)}


def _usable_bot(app, person: dict, bot_id: str) -> dict:
    bot = app.crew.bots.find(bot_id)
    if bot is None:
        if person["role"] == "owner":
            raise PluginError(f"There is no bot called {bot_id!r}.", "not_found")
        raise PluginError(NOT_SHARED, "forbidden")          # the same words as "not yours": no leak either way
    if not can_use(bot, person):
        raise PluginError(NOT_SHARED, "forbidden")
    return bot


def _access_get(app, req, node, match):
    person = _who(app, node)
    return _access_view(app, _usable_bot(app, person, match.group(1)), person)


def _access_put(app, req, node, match):
    person = _owner(app, node)
    bot = _usable_bot(app, person, match.group(1))
    body = app._body(req)
    mode, members = body.get("mode"), body.get("members") or []
    if not isinstance(members, list):
        raise PluginError("`members` is a list of person ids (GET /api/v1/team lists them).")
    known = {p["id"] for p in _team(app).people.people()} - {OWNER_ID}
    stray = [str(m)[:40] for m in members if m not in known]
    if mode == "members" and stray:
        raise PluginError(f"Not on the team: {', '.join(stray)}. GET /api/v1/team lists the people.")
    if mode == "members" and not members:
        raise PluginError("Name at least one member, or choose `owner` or `team`.")
    changed = app.crew.bots.set_sharing(bot["id"], mode, members)
    app._record("bot_access_changed", node, bot=bot["id"], mode=mode, members=len(sharing_of(changed)["members"]))
    return _access_view(app, changed, person)


# -- team memory -------------------------------------------------------------------------

def _memory_get(app, req, node, match):
    _who(app, node)
    facts = _team(app).memory.list()
    app._record("team_memory_read", node, facts=len(facts))
    return {"facts": facts, "count": len(facts)}


def _memory_add(app, req, node, match):
    person = _who(app, node)
    body = app._body(req)
    stray = [k for k in CHAT_FIELDS if k in body]
    if stray:
        raise PluginError("Team memory takes a fact you write, never a copy of a chat. Remove "
                          f"{', '.join(stray)} and send the fact as `text`.")
    if body.get("share") is not True:
        raise PluginError("Nothing was added. Team memory only holds what you choose to share with the whole "
                          "team: send the fact as `text` with `share: true`.")
    bot_id = None
    if body.get("bot") is not None:                        # a bot the caller is using marks it; they must be allowed it
        bot_id = _usable_bot(app, person, str(body["bot"]))["id"]
    fact = _team(app).memory.add(body.get("text"), person=person, bot=bot_id)
    app._record("team_memory_added", node, fact=fact["id"], by=person["id"], via=fact["via"], chars=len(fact["text"]))
    return {"fact": fact}


def _memory_prune(app, req, node, match):
    person = _who(app, node)
    fact = _team(app).memory.prune(match.group(1), person=person)
    app._record("team_memory_pruned", node, fact=fact["id"], by=person["id"], author=fact["by"])
    return {"pruned": fact["id"]}


def _memory_forget(app, req, node, match):
    person = _owner(app, node)
    fact = _team(app).memory.forget(match.group(1), person=person)
    app._record("team_memory_forgotten", node, fact=fact["id"], by=person["id"], author=fact["by"])
    return {"forgotten": fact["id"]}


def _memory_forgotten_list(app, req, node, match):
    _owner(app, node)
    blocked = _team(app).memory.forgotten()
    app._record("team_memory_forgotten_read", node, blocked=len(blocked))
    return {"forgotten": blocked, "count": len(blocked)}


def _memory_allow(app, req, node, match):
    person = _owner(app, node)
    body = app._body(req)
    entry = _team(app).memory.allow(body.get("text"), person=person)
    app._record("team_memory_allowed", node, by=person["id"], chars=len(entry["text"]))
    return {"allowed": entry["key"]}


# -- group threads ----------------------------------------------------------------------------

def _threads_list(app, req, node, match):
    person = _who(app, node)
    threads = _team(app).threads.visible(person)
    return {"threads": threads, "count": len(threads)}


def _threads_create(app, req, node, match):
    person = _who(app, node)
    body = app._body(req)
    thread = _team(app).threads.create(person, body.get("title"), body.get("members"), body.get("bots"))
    app._record("thread_created", node, thread=thread["id"], members=len(thread["members"]), bots=len(thread["bots"]))
    return {"thread": thread}


def _thread_get(app, req, node, match):
    person = _who(app, node)
    return {"thread": _team(app).threads.read(person, match.group(1), _limit(req))}


def _thread_post(app, req, node, match):
    person = _who(app, node)
    result = _team(app).threads.post(person, by=f"node:{node['id']}", door=app.door_for(node),
                                     thread_id=match.group(1), text=app._body(req).get("text"))
    app._record("thread_message", node, thread=match.group(1), by=person["id"],
                handoffs=[h["to"]["id"] for h in result["handoffs"]], refused=len(result["refused"]))
    return result


TEAM_ROUTES = [
    route("GET", r"/api/v1/team", "chat", _guarded(_team_get), "the people on the team"),
    route("POST", r"/api/v1/team/invite", "approvals", _guarded(_invite), "invite someone (owner)"),
    route("POST", r"/api/v1/team/invite/accept", "chat", _guarded(_invite_accept), "accept an invite on this device"),
    route("DELETE", r"/api/v1/team/invites/(i-[0-9a-f]{8})", "approvals", _guarded(_invite_withdraw),
          "withdraw an invite (owner)"),
    route("DELETE", r"/api/v1/team/members/(p-[0-9a-f]{8})", "approvals", _guarded(_member_remove),
          "remove a member (owner)"),
    route("GET", r"/api/v1/bots/([a-z0-9][a-z0-9-]{0,31})/access", "chat", _guarded(_access_get),
          "who may use this bot"),
    route("PUT", r"/api/v1/bots/([a-z0-9][a-z0-9-]{0,31})/access", "approvals", _guarded(_access_put),
          "choose who may use this bot (owner)"),
    route("GET", r"/api/v1/team/memory", "chat", _guarded(_memory_get), "the team's shared facts"),
    route("POST", r"/api/v1/team/memory", "chat", _guarded(_memory_add), "share one fact with the team"),
    route("DELETE", r"/api/v1/team/memory/(tm-[0-9a-f]{8})", "chat", _guarded(_memory_prune), "remove a team fact"),
    route("POST", r"/api/v1/team/memory/(tm-[0-9a-f]{8})/forget", "approvals", _guarded(_memory_forget),
          "forget a team fact for good (owner)"),
    route("GET", r"/api/v1/team/memory/forgotten", "approvals", _guarded(_memory_forgotten_list),
          "texts blocked from being relearned (owner)"),
    route("POST", r"/api/v1/team/memory/forgotten/allow", "approvals", _guarded(_memory_allow),
          "let a forgotten text be shared again (owner)"),
    route("GET", r"/api/v1/threads", "chat", _guarded(_threads_list), "your group threads"),
    route("POST", r"/api/v1/threads", "chat", _guarded(_threads_create), "start a group thread"),
    route("GET", r"/api/v1/threads/(th-[0-9a-f]{8})", "chat", _guarded(_thread_get), "one group thread"),
    route("POST", r"/api/v1/threads/(th-[0-9a-f]{8})/messages", "chat", _guarded(_thread_post),
          "say something in a group thread"),
]
