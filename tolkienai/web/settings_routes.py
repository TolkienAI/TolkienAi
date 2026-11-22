"""Settings-page routes (Hermes-parity Phase 3, items 20 and 21): Backup & Transfer, and the settings the apps use.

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
    else:
        done["note"] = "Nothing was changed. Send the same request with \"confirm\": true to restore."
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
#   chat       GET  /api/v1/sessions                  · approvals  POST /api/v1/sessions/{id}/close

CLIENT_HALF = ["appearance (theme, accent colour)", "keyboard shortcuts", "voice (wake word, speaking voice)",
               "desktop alerts (how they look)", "playing the completion sound"]


def _owner(app):
    from ..owner_settings import OwnerSettings
    return OwnerSettings(_home(app))


def _save(app, req, node, section: str) -> dict:
    from ..owner_settings import SettingsError
    body = app._body(req)
    try:
        saved = _owner(app).save(section, body, agent=app.agent)
    except SettingsError as exc:
        raise PluginError(str(exc)) from None
    app._record("settings_changed", node, section=section, keys=sorted(body))
    return saved


def _settings_all(app, req, node, match):
    return {"settings": _owner(app).all(),
            "sections": ["notifications", "safety", "workspace", "web", "sessions", "gateway", "backup",
                         "backup_model", "decision"],
            "client_half": CLIENT_HALF}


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


def _sessions_list(app, req, node, match):
    items = app.agent.sessions.list(domain="private")
    if req.query.get("include_closed") not in ("1", "true"):
        items = [s for s in items if not s["closed"]]
    if req.query.get("door"):
        items = [s for s in items if s["door"] == req.query["door"]]
    return {"sessions": [s for s in items if not s["id"].startswith("crew-")][:500]}


def _session_close(app, req, node, match):
    """End a conversation: closed (kept, never deleted), its waiting approvals abandoned, its queues emptied."""
    from ..sessions import SessionError
    from ..slash import SlashContext
    from ..slash.prompt import PromptQueue
    session_id = match.group(1)
    try:
        app.agent.sessions.get(session_id)
    except SessionError as exc:
        raise PluginError(str(exc), "not_found") from None
    app.agent.sessions.set_flag(session_id, "closed", True)
    queue = app.agent.tools.approvals
    abandoned = 0
    for pending in queue.list():
        if pending.get("session") == session_id:
            queue.abandon(pending["id"], "the owner closed the conversation")
            abandoned += 1
    app.agent.take_steer(session_id)
    PromptQueue(SlashContext(agent=app.agent, session_id=session_id)).change(lambda items: items.clear())
    app._record("session_closed", node, session=session_id, approvals_abandoned=abandoned)
    return {"closed": session_id, "approvals_abandoned": abandoned,
            "note": "Closed and kept: its history stays readable; it is no longer listed."}


SETTINGS_ROUTES += [
    route("GET", r"/api/v1/settings", "status", _settings_all, "every settings section"),
    route("GET", r"/api/v1/settings/notifications", "chat", _notifications, "sounds and alerts"),
    route("PUT", r"/api/v1/settings/notifications", "approvals", _notifications, "change sounds and alerts"),
    route("GET", r"/api/v1/settings/safety", "status", _safety, "approval rules and the allowlist"),
    route("PUT", r"/api/v1/settings/safety", "approvals", _safety, "tighten (never widen)"),
    route("GET", r"/api/v1/settings/workspace", "status", _workspace, "the file jail (read-only)"),
    route("GET", r"/api/v1/settings/web", "status", _web, "web access policy"),
    route("PUT", r"/api/v1/settings/web", "approvals", _web, "switch web fetch off or on"),
    route("GET", r"/api/v1/settings/backup-model", "status", _backup_model, "the backup brain (failover once)"),
    route("PUT", r"/api/v1/settings/backup-model", "approvals", _backup_model, "turn the backup on/off, pick its provider and model"),
    route("GET", r"/api/v1/sessions", "chat", _sessions_list, "your conversations"),
    route("POST", r"/api/v1/sessions/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})/close", "approvals", _session_close,
          "close a conversation"),
]
