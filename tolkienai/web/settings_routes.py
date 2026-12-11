"""Settings-page routes (Phase 3, items 20 and 21): Backup & Transfer, and the settings the apps use.

  Backup & Transfer (item 20) — the snapshot code of tolkienai/checkpoints.py, as a portable file:
    status     GET  /api/v1/backup                 the snapshots on this server
    approvals  POST /api/v1/backup/export          {"reason"?} -> the file (application/zip, attachment)
               POST /api/v1/backup/upload          {"upload_id"?, "content_base64"} -> add a piece of a file
               POST /api/v1/backup/import          {"upload_id" | "snapshot", "confirm"?} -> what it would do;
                                                   with "confirm": true, a snapshot of now, then the restore
"""

from __future__ import annotations

import base64
import binascii
import re
import secrets as _random
import tempfile
from pathlib import Path

from ..checkpoints import CheckpointError, Snapshots
from ..plugins import PluginError, Raw, route
from ..reasoning import LEVELS

UPLOAD_MAX = 200 * 1024 * 1024
_UPLOAD = re.compile(r"^up-[0-9a-f]{12}$")


def _home(app) -> Path:
    return app.crew.bots.path.parent


def _snapshots(app) -> Snapshots:
    return Snapshots(_home(app))


def _backup_list(app, req, node, match):
    return {"snapshots": _snapshots(app).list(),
            "never_included": ["secrets.env", "sign-ins", "the audit log", "pending approvals", "build jobs"]}


def _export(app, req, node, match):
    reason = str(app._body(req).get("reason") or "export")[:120]
    store = _snapshots(app)
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "backup.zip"
        made = store.create(f"export: {reason}", target=target)
        data = target.read_bytes()
    app._record("backup_exported", node, snapshot=made["id"], files=made["files"], bytes=len(data))
    return Raw(data, "application/zip", {"Content-Disposition": f'attachment; filename="tolkienai-{made["id"]}.zip"',
                                         "Cache-Control": "no-store", "X-Snapshot-Id": made["id"]})


def _uploads(app) -> Path:
    folder = _home(app) / "snapshots" / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _upload(app, req, node, match):
    body = app._body(req)
    upload_id = body.get("upload_id") or f"up-{_random.token_hex(6)}"
    if not isinstance(upload_id, str) or not _UPLOAD.match(upload_id):
        raise PluginError("`upload_id` is the id the first piece's answer gave.")
    try:
        piece = base64.b64decode(str(body.get("content_base64") or ""), validate=True)
    except (binascii.Error, ValueError):
        raise PluginError("`content_base64` is not valid base64.") from None
    if not piece:
        raise PluginError("Send the file in pieces as `content_base64` (each request at most ~190 KB of it).")
    path = _uploads(app) / f"{upload_id}.zip"
    if body.get("upload_id") and not path.exists():
        raise PluginError(f"There is no upload {upload_id}.", "not_found")
    size = path.stat().st_size if path.exists() else 0
    if size + len(piece) > UPLOAD_MAX:
        path.unlink(missing_ok=True)
        raise PluginError("That backup is larger than 200 MB; the upload was dropped.")
    with open(path, "ab") as handle:
        handle.write(piece)
    return {"upload_id": upload_id, "bytes": size + len(piece)}


def _import(app, req, node, match):
    body = app._body(req)
    store = _snapshots(app)
    try:
        if body.get("upload_id"):
            if not isinstance(body["upload_id"], str) or not _UPLOAD.match(body["upload_id"]):
                raise PluginError("`upload_id` is the id the upload gave.")
            path = _uploads(app) / f"{body['upload_id']}.zip"
            if not path.exists():
                raise PluginError(f"There is no upload {body['upload_id']}.", "not_found")
        elif body.get("snapshot"):
            path = store.path_of(str(body["snapshot"]))
        else:
            raise PluginError("Say what to import: an `upload_id` (POST /api/v1/backup/upload) or a `snapshot` id.")
        done = store.restore(path, confirmed=body.get("confirm") is True)
    except CheckpointError as exc:
        raise PluginError(str(exc)) from None
    if done["restored"]:
        app._record("backup_imported", node, snapshot=done["snapshot"], before=done["before"], files=done["files"])
        if body.get("upload_id"):
            path.unlink(missing_ok=True)
        done["note"] = ("Restored. A snapshot of the state before it was taken first (`before`). Restart the service "
                        "for every part to pick it up.")
        if done.get("config_set_aside"):
            done["note"] += (f" Your settings (config.json) were kept as they are: a restore never changes them. The "
                             f"backup's copy is in {done['config_set_aside']} to compare; copy over what you want by "
                             f"hand or in Settings.")
    else:
        done["note"] = "Nothing was changed. Send the same request with \"confirm\": true to restore."
        if done.get("kept"):
            done["note"] += " Your settings (config.json) stay as they are either way; the backup's copy is set aside."
    return {"import": done}


SETTINGS_ROUTES = [
    route("GET", r"/api/v1/backup", "status", _backup_list, "the snapshots on this server"),
    route("POST", r"/api/v1/backup/export", "approvals", _export, "download a backup file"),
    route("POST", r"/api/v1/backup/upload", "approvals", _upload, "upload a backup file, in pieces"),
    route("POST", r"/api/v1/backup/import", "approvals", _import, "see, then restore, a backup"),
]


# -- item 21: the settings the apps use ------------------------------------------------------------
#   status     GET  /api/v1/settings                  every section, and what is the apps' own
#   chat       GET  /api/v1/settings/notifications    · approvals  PUT  (mute, completion sound, alerts)
#   status     GET  /api/v1/settings/safety           · approvals  PUT  (only ever tighter)
#   status     GET  /api/v1/settings/workspace        (read-only: fixed in code)
#   status     GET  /api/v1/settings/web              · approvals  PUT
#   chat       GET  /api/v1/sessions                  · approvals  POST …/{id}/close · POST …/{id}/reopen · DELETE …/{id}

CLIENT_HALF = ["appearance (theme, accent colour)", "keyboard shortcuts", "voice (wake word, speaking voice)",
               "desktop alerts (how they look)", "playing the completion sound"]


def _owner(app):
    from ..owner_settings import OwnerSettings
    return OwnerSettings(_home(app))


def _save(app, req, node, section: str, body: dict | None = None) -> dict:
    from ..owner_settings import SettingsError
    body = app._body(req) if body is None else body
    try:
        saved = _owner(app).save(section, body, agent=app.agent)
    except SettingsError as exc:
        raise PluginError(str(exc)) from None
    app._record("settings_changed", node, section=section, keys=sorted(body))
    return saved


def _settings_all(app, req, node, match):
    return {"settings": _owner(app).all(),
            "sections": ["notifications", "safety", "workspace", "web", "sessions", "gateway", "backup",
                         "backup_model", "decision", "walkthrough", "second_look", "reasoning",
                         "standing_preferences"],
            "client_half": CLIENT_HALF}


def _walkthrough_view(done: bool) -> dict:
    """What the apps read: finished means tools are on (the basic read-only abilities for new bots)."""
    from ..crew.bots import BASIC_ABILITIES
    return {"completed": done, "tools_enabled": done, "default_tools": list(BASIC_ABILITIES) if done else []}


def _walkthrough(app, req, node, match):
    note = ("Before this is true, every bot (the chief included) starts and stays chat-only. Once true, new "
            "bots start with the basic read-only abilities on; it never goes back to false — switch tools "
            "off for one bot in its own settings instead.")
    if req.method.upper() == "PUT":
        body = dict(app._body(req))
        if "tools_enabled" in body:
            # "Finish and turn tools on": one call that finishes the tour and turns tools on. One-way, like completed.
            if not isinstance(body["tools_enabled"], bool):
                raise PluginError("`tools_enabled` is true or false.")
            if body.pop("tools_enabled"):
                body["completed"] = True
            else:
                body.setdefault("completed", False)
        saved = _save(app, req, node, "walkthrough", body)
        done = bool(saved["completed"])
        return {"walkthrough": {**saved, **_walkthrough_view(done)}, **_walkthrough_view(done)}
    done = bool(_owner(app).all()["walkthrough"]["completed"])
    return {"walkthrough": {"completed": done, **_walkthrough_view(done)}, **_walkthrough_view(done), "note": note}


def _second_look(app, req, node, match):
    if req.method.upper() == "PUT":
        return {"second_look": _save(app, req, node, "second_look")}
    return {"second_look": _owner(app).all()["second_look"],
            "note": "\"Second look\" has a second brain check each finished answer before it ships (up to 3 "
                    "checks, 2 fixes) -- off by default, and it multiplies the cost of a turn when it runs. "
                    "A bot's own setting overrides this default for that bot. It never runs in private mode, "
                    "whatever this says. Empty `checker_brain` uses the free-tier default (same brain as the "
                    "backup default)."}


def _reasoning(app, req, node, match):
    if req.method.upper() == "PUT":
        return {"reasoning": _save(app, req, node, "reasoning")}
    return {"reasoning": _owner(app).all()["reasoning"],
            "note": f"How hard a brain thinks before it answers, owner-wide default. Levels: "
                    f"{', '.join(LEVELS)}. A bot's own `reasoning_level`, a conversation's override, or a "
                    f"task's own level each narrow this further, in that order."}


def _standing_preferences(app, req, node, match):
    if req.method.upper() == "PUT":
        return {"standing_preferences": _save(app, req, node, "standing_preferences")}
    return {"standing_preferences": _owner(app).all()["standing_preferences"],
            "note": "One preference text the owner sets once, folded into every bot's system prompt on a "
                    "private door — the chief and every crew bot alike. Never shown on a public door."}


def _since(text) -> int:
    try:
        value = int(str(text))
    except (TypeError, ValueError):
        return 0
    return value if value >= 0 else 0


def _alerts(app, req, node, match):
    """B2 contract: a cursor poll over the audit log (item lin-contracts-dec11, piece 1). Android long-polls
    this instead of holding a socket. Read-only, `chat` capability."""
    from ..alerts import poll
    from ..crew.settings import resolve_notifications
    since = _since(req.query.get("since"))
    bot_filter = req.query.get("bot") or None
    owner_prefs = _owner(app).all()["notifications"]
    bot_ids = [bot_filter] if bot_filter else [b["id"] for b in app.crew.bots.list()]
    allowed = {}
    for bot_id in bot_ids:
        try:
            bot_prefs = app.crew.files.settings(bot_id)["notifications"]
        except Exception:
            continue
        resolved = resolve_notifications(bot_prefs, owner_prefs)
        allowed[bot_id] = {name for name, on in resolved["alerts"].items() if on}
    result = poll(app.agent.tools.audit, since=since, bot=bot_filter, allowed=allowed)
    return {"ok": True, **result}


def _notifications(app, req, node, match):
    from ..owner_settings import ALERTS, SOUND_PRESETS
    if req.method.upper() == "PUT":
        return {"notifications": _save(app, req, node, "notifications")}
    return {"notifications": _owner(app).all()["notifications"], "sound_presets": list(SOUND_PRESETS),
            "alerts": list(ALERTS), "note": "The service stores the choice; each app plays the sound itself."}


def _safety_view(app) -> dict:
    from ..owner_settings import allowlist_rows
    agent, gate = app.agent, app.agent.tools
    policy = agent.cfg["policy"]
    bots = {}
    for bot in app.crew.bots.list():
        if bot["is_chief"]:
            continue
        try:
            asks = app.crew.files.settings(bot["id"])["permissions"]["ask_first"]
        except Exception:
            asks = []
        bots[bot["id"]] = {"tools": bot["tools"], "ask_first": asks}
    return {"policy": policy["command_policy"], "unknown_commands": "always ask you first",
            "auto_approve": "never: every approval is your own tap; no answer in time is no",
            "commands": {"enabled": gate.commands_enabled,
                         "config_allows": bool(policy.get("command_execution_enabled"))},
            "approval_timeout_s": int(gate.approval_timeout_s),
            "approval_timeout_max_s": int(min(float(policy.get("command_approval_timeout_s", 600)), 600)),
            "allowlist": {"version": gate.allowlist.version, "problem": gate.allowlist.problem,
                          "forms": allowlist_rows(agent),
                          "note": "Forms come only from docs/ALLOWLIST-APPROVED.md. Here they can be switched off "
                                  "(they then ask first) and back on, never added."},
            "bots": bots, "saved": _owner(app).all()["safety"]}


def _safety(app, req, node, match):
    if req.method.upper() == "PUT":
        _save(app, req, node, "safety")
    return {"safety": _safety_view(app)}


def _workspace(app, req, node, match):
    gate = app.agent.tools
    files = (app.agent.cfg.get("tools") or {}).get("files") or {}
    return {"workspace": {"root": str(gate.workspace.root), "fixed": True,
                          "why": "The file jail's place is fixed in code on purpose: no setting can move or widen it.",
                          "rules": ["the agent lists, reads and writes files only inside this folder",
                                    "it cannot delete or move anything",
                                    "links (symlinks) are never followed out of it",
                                    f"reads up to {int(files.get('max_read_bytes', 262144)):,} bytes, writes up to "
                                    f"{int(files.get('max_write_bytes', 1048576)):,} bytes per file",
                                    "a checkpoint is taken before the first write of each turn (/rollback)"]}}


def _web(app, req, node, match):
    if req.method.upper() == "PUT":
        _save(app, req, node, "web")
    cfg = (app.agent.cfg.get("tools") or {}).get("web_fetch") or {}
    return {"web": {"web_fetch": "web_fetch" not in app.agent.tools.switched_off, "owner_linked_only": True,
                    "rule": "pages you linked in the conversation open without asking; any other address asks you",
                    "methods": "GET only (the browser plugin's form submissions always ask you)",
                    "private_addresses": "never (this machine, the home network, the tailnet)",
                    "timeout_s": cfg.get("timeout_s"), "max_bytes": cfg.get("max_bytes"),
                    "max_redirects": cfg.get("max_redirects"),
                    "browser_plugin": app.plugins.enabled("browser"),
                    "covers": "switching web access off switches the browser tool off too"}}


def _backup_model_view(app) -> dict:
    """The backup brain: what is chosen, what is in force, and what can be picked (never a made-up list)."""
    from ..brains.providers import BACKUP_DEFAULT, backup_models, backup_provider_ids, resolve_backup
    agent = app.agent
    in_force = resolve_backup(agent.cfg)
    states = {e["id"]: e for e in _providers(app)}
    options = []
    for pid in backup_provider_ids(agent.cfg):
        if ((agent.cfg.get("brains") or {}).get(pid) or {}).get("kind") == "abliterated":
            continue
        entry = states.get(pid) or {}
        options.append({"id": pid, "label": entry.get("label", pid), "status": entry.get("status", "Not set up"),
                        "detail": entry.get("detail", ""), "models": backup_models(agent.cfg, pid)})
    return {"enabled": in_force["enabled"], "provider": in_force["provider"], "model": in_force["model"],
            "picked": in_force["picked"], "default": BACKUP_DEFAULT,
            "rule": "If the brain you chose fails before it starts (not signed in, no key or credits, cannot "
                    "connect, times out with nothing said), the backup is tried once. A failure partway "
                    "through an answer is never retried. If the backup fails too, you are told both.",
            "saved": _owner(app).all()["backup_model"], "providers": options}


def _providers(app) -> list[dict]:
    from ..brains.providers import ProviderRegistry
    return ProviderRegistry(app.agent.cfg, lambda: type(app.agent.secrets)(app.agent.secrets.path)).list()


def _backup_model(app, req, node, match):
    if req.method.upper() == "PUT":
        _save(app, req, node, "backup_model")
    return {"backup_model": _backup_model_view(app)}


_SESSION_ID = r"([^/]{1,200})"


def _sessions_list(app, req, node, match):
    """One list for the apps: open conversations by default, `?include_closed=1` adds closed ones.
    `?domain=` private (default) | public | all; `?door=` narrows to one door."""
    domain = req.query.get("domain") or "private"
    if domain not in ("private", "public", "all"):
        raise PluginError("`domain` is private, public or all.")
    items = app.agent.sessions.list(domain=None if domain == "all" else domain,
                                    include_closed=req.query.get("include_closed") in ("1", "true"))
    if req.query.get("door"):
        items = [s for s in items if s["door"] == req.query["door"]]
    from .app import _MEMBER_SESSION                  # team bots privacy: each person sees their own chats only
    member = app._member_of(node)
    if member is not None:
        prefix = member["id"] + "."
        items = [dict(s, id=s["id"][len(prefix):]) for s in items if s["id"].startswith(prefix)]
    else:
        items = [s for s in items if not _MEMBER_SESSION.match(s["id"])]
    return {"sessions": [s for s in items if not s["id"].startswith("crew-")][:500]}


def _session_reasoning(app, req, node, match):
    """This conversation's own reasoning-level override (item #0, layer 3): `null` follows the bot's own
    setting, or failing that the owner's global default. PUT with an empty body just reads it back."""
    session_id = _session_target(app, match.group(1))
    if req.method.upper() == "PUT":
        body = app._body(req)
        unknown = sorted(set(body) - {"level", "fast_mode"})
        if unknown:
            raise PluginError(f"Not a reasoning setting: {', '.join(unknown)}. Settings: level, fast_mode.")
        if "level" in body:
            level = body["level"]
            if level is not None and level not in LEVELS:
                raise PluginError(f"`level` is one of: {', '.join(LEVELS)}, or null to follow the bot/owner "
                                  "default.")
            _session_op(app, session_id, lambda: app.agent.sessions.set_flag(session_id, "reasoning_level", level))
        if "fast_mode" in body:
            fast = body["fast_mode"]
            if fast is not None and not isinstance(fast, bool):
                raise PluginError("`fast_mode` is true, false, or null.")
            _session_op(app, session_id, lambda: app.agent.sessions.set_flag(session_id, "fast_mode", fast))
    data = _session_op(app, session_id, lambda: app.agent.sessions.get(session_id))
    return {"session": session_id, "reasoning_level": data.get("reasoning_level"),
            "fast_mode": data.get("fast_mode")}


def _notes_get(app, req, node, match):
    """This conversation's own notes (item #2) — facts for this chat only, never the bot's long-term memory."""
    session_id = _session_target(app, match.group(1))
    items = _session_op(app, session_id, lambda: app.agent.sessions.notes(session_id))
    return {"notes": items, "count": len(items)}


def _notes_add(app, req, node, match):
    from ..team.memory import CHAT_FIELDS
    from .team_routes import _who
    session_id = _session_target(app, match.group(1))
    person = _who(app, node)
    body = app._body(req)
    stray = [k for k in CHAT_FIELDS if k in body]
    if stray:
        raise PluginError("A conversation note is a fact you write, never a copy of a chat. Remove "
                          f"{', '.join(stray)} and send the note as `text`.")
    note = _session_op(app, session_id,
                       lambda: app.agent.sessions.add_note(session_id, body.get("text"), person=person))
    app._record("session_note_added", node, session=session_id, note=note["id"], chars=len(note["text"]))
    return {"note": note}


def _notes_prune(app, req, node, match):
    from .team_routes import _who
    session_id = _session_target(app, match.group(1))
    person = _who(app, node)
    note = _session_op(app, session_id,
                       lambda: app.agent.sessions.prune_note(session_id, match.group(2), person=person))
    app._record("session_note_pruned", node, session=session_id, note=note["id"], by=person["id"])
    return {"pruned": note["id"]}


def _session_target(app, session_id: str) -> str:
    from ..sessions import valid_id
    if not valid_id(session_id):
        raise PluginError("Conversation names use letters, digits, dot, dash and underscore only.")
    if session_id.startswith("crew-"):
        raise PluginError("That is a crew bot's thread; it belongs to the bot, not to the conversation list.")
    return session_id


def _refuse_if_running(app, session_id: str) -> None:
    # Called with app._turns held: a chat that starts after this point waits for us to finish.
    if session_id in app._in_flight:
        raise PluginError("A turn is running in this conversation. Wait for its answer, then try again.",
                          "conflict")


def _clear_session_state(app, session_id: str) -> int:
    """What waits on a conversation that is ending: approvals, a steer, queued prompts."""
    from ..slash import SlashContext
    from ..slash.prompt import PromptQueue
    queue = app.agent.tools.approvals
    abandoned = 0
    for pending in queue.list():
        if pending.get("session") == session_id:
            queue.abandon(pending["id"], "the owner closed the conversation")
            abandoned += 1
    app.agent.take_steer(session_id)
    PromptQueue(SlashContext(agent=app.agent, session_id=session_id)).change(lambda items: items.clear())
    return abandoned


def _session_op(app, session_id: str, op):
    from ..sessions import SessionError, SessionNotFound
    try:
        return op()
    except SessionNotFound as exc:
        raise PluginError(str(exc), "not_found") from None
    except SessionError as exc:
        raise PluginError(str(exc)) from None


def _session_close(app, req, node, match):
    """Close: out of the open list, history KEPT (flagged `closed_at`), waiting approvals abandoned,
    queues emptied. Closing a closed conversation is a no-op success."""
    session_id = _session_target(app, match.group(1))
    with app._turns:
        _refuse_if_running(app, session_id)
        changed = _session_op(app, session_id, lambda: app.agent.sessions.close(session_id))
        if not changed:
            return {"closed": session_id, "already_closed": True, "approvals_abandoned": 0,
                    "note": "Already closed; nothing changed."}
        abandoned = _clear_session_state(app, session_id)
    app._record("session_closed", node, session=session_id, approvals_abandoned=abandoned)
    return {"closed": session_id, "already_closed": False, "approvals_abandoned": abandoned,
            "note": "Closed and kept: its history stays readable; it is no longer listed. "
                    f"POST /api/v1/sessions/{session_id}/reopen puts it back."}


def _session_reopen(app, req, node, match):
    session_id = _session_target(app, match.group(1))
    changed = _session_op(app, session_id, lambda: app.agent.sessions.reopen(session_id))
    if changed:
        app._record("session_reopened", node, session=session_id)
    return {"reopened": session_id, "already_open": not changed,
            "note": "Back in the open list." if changed else "It was not closed; nothing changed."}


def _session_delete(app, req, node, match):
    """Delete: the history is GONE (file + lock file removed). No undo. The audit log keeps the id, the
    time and who asked — never the content."""
    session_id = _session_target(app, match.group(1))
    with app._turns:
        _refuse_if_running(app, session_id)
        meta = _session_op(app, session_id, lambda: app.agent.sessions.delete(session_id))
        _clear_session_state(app, session_id)
    app._record("session_deleted", node, session=session_id, domain=meta["domain"], door=meta["door"],
                messages=meta["messages"])
    return {"deleted": session_id, "note": "Deleted for good. There is no undo."}


SETTINGS_ROUTES += [
    route("GET", r"/api/v1/settings", "status", _settings_all, "every settings section"),
    route("GET", r"/api/v1/settings/notifications", "chat", _notifications, "sounds and alerts"),
    route("GET", r"/api/v1/alerts", "chat", _alerts, "poll for alerts since a cursor (Android background)"),
    route("PUT", r"/api/v1/settings/notifications", "approvals", _notifications, "change sounds and alerts"),
    route("GET", r"/api/v1/settings/safety", "status", _safety, "approval rules and the allowlist"),
    route("PUT", r"/api/v1/settings/safety", "approvals", _safety, "tighten (never widen)"),
    route("GET", r"/api/v1/settings/workspace", "status", _workspace, "the file jail (read-only)"),
    route("GET", r"/api/v1/settings/web", "status", _web, "web access policy"),
    route("PUT", r"/api/v1/settings/web", "approvals", _web, "switch web fetch off or on"),
    route("GET", r"/api/v1/settings/backup-model", "status", _backup_model, "the backup brain (failover once)"),
    route("PUT", r"/api/v1/settings/backup-model", "approvals", _backup_model, "turn the backup on/off, pick its provider and model"),
    route("GET", r"/api/v1/settings/walkthrough", "status", _walkthrough, "has the first-run walkthrough finished"),
    route("PUT", r"/api/v1/settings/walkthrough", "approvals", _walkthrough, "mark the walkthrough finished (one-way)"),
    route("GET", r"/api/v1/settings/second-look", "status", _second_look, "the owner's Second look default"),
    route("PUT", r"/api/v1/settings/second-look", "approvals", _second_look, "change the owner's Second look default"),
    route("GET", r"/api/v1/settings/reasoning", "status", _reasoning, "the owner's reasoning-level default"),
    route("PUT", r"/api/v1/settings/reasoning", "approvals", _reasoning, "change the owner's reasoning-level default"),
    route("GET", r"/api/v1/settings/standing-preferences", "status", _standing_preferences,
          "the owner's standing preferences for every bot"),
    route("PUT", r"/api/v1/settings/standing-preferences", "approvals", _standing_preferences,
          "change the owner's standing preferences for every bot"),
    route("GET", r"/api/v1/sessions", "chat", _sessions_list, "your conversations"),
    route("POST", r"/api/v1/sessions/" + _SESSION_ID + r"/close", "approvals", _session_close,
          "close a conversation (kept)"),
    route("POST", r"/api/v1/sessions/" + _SESSION_ID + r"/reopen", "approvals", _session_reopen,
          "reopen a closed conversation"),
    route("DELETE", r"/api/v1/sessions/" + _SESSION_ID, "approvals", _session_delete,
          "delete a conversation for good"),
    route("GET", r"/api/v1/sessions/" + _SESSION_ID + r"/reasoning", "chat", _session_reasoning,
          "this conversation's own reasoning-level override"),
    route("PUT", r"/api/v1/sessions/" + _SESSION_ID + r"/reasoning", "approvals", _session_reasoning,
          "set this conversation's reasoning-level override"),
    route("GET", r"/api/v1/sessions/" + _SESSION_ID + r"/notes", "chat", _notes_get,
          "this conversation's own notes"),
    route("POST", r"/api/v1/sessions/" + _SESSION_ID + r"/notes", "chat", _notes_add,
          "add a note for this conversation only"),
    route("DELETE", r"/api/v1/sessions/" + _SESSION_ID + r"/notes/(cn-[0-9a-f]{8})", "chat", _notes_prune,
          "remove a note from this conversation"),
]
