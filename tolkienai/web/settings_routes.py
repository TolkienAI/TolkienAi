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
