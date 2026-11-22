"""Artifacts: the files the agent makes, with where they came from (Hermes-parity Phase 2, item 4).

While this plugin is on, every file the agent (or a bot) writes with the
write_file tool is noted here: its name, its kind (code, document, image,
audio, data, other), its size and hash, and which turn made it — session, turn
id, door, brain, bot and task. Overwriting a file adds a version line; the
record keeps the latest. Other plugins record what they make the same way
(generated music, browser snapshots).

The files themselves stay where they are, in the workspace jail. Fetching one
reads it from there, refusing anything that is not a regular file inside the
workspace (no symlinks, no `..`). Forgetting an artifact removes the record
only — the agent cannot delete files, and neither can this API.

Records: ~/.tolkienai/artifacts.json (owner data).
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets as _random
import stat
import time
from pathlib import Path, PurePosixPath

from .. import hostos, paths
from ..storage import locked, read_json, write_json
from .base import Plugin, PluginError, Raw, route

ID = re.compile(r"^f-[0-9a-f]{8}$")
MAX_RECORDS = 2000
VERSIONS_KEPT = 20
FETCH_MAX_BYTES = 25 * 1024 * 1024
KINDS = {
    "code": {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt", ".cs", ".go", ".rs", ".c", ".h", ".cpp", ".hpp",
             ".rb", ".php", ".sh", ".ps1", ".sql", ".swift", ".lua", ".css", ".html", ".htm", ".xml", ".toml",
             ".ini", ".cfg"},
    "document": {".md", ".txt", ".rst", ".pdf", ".docx", ".odt", ".rtf", ".tex"},
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"},
    "audio": {".mp3", ".wav", ".ogg", ".flac", ".m4a"},
    "data": {".json", ".csv", ".tsv", ".yaml", ".yml", ".jsonl", ".xlsx"},
}
# Served with their own type; everything else goes out as plain text or bytes, as an attachment,
# so nothing the agent wrote can ever run as a page.
_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
          ".webp": "image/webp", ".bmp": "image/bmp", ".mp3": "audio/mpeg", ".wav": "audio/wav",
          ".ogg": "audio/ogg", ".flac": "audio/flac", ".m4a": "audio/mp4", ".pdf": "application/pdf"}


def kind_of(name: str) -> str:
    ext = PurePosixPath(name).suffix.lower()
    return next((k for k, exts in KINDS.items() if ext in exts), "other")


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def safe_relative(path: str) -> str:
    parts = [p for p in str(path).replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or str(path).startswith(("/", "\\")) or ":" in parts[0]:
        raise PluginError("That is not a path inside the workspace.")
    return "/".join(parts)


def read_jailed(root: Path, relative: str, limit: int = FETCH_MAX_BYTES) -> bytes:
    """A regular file inside `root`, never through a symlink. Portable (no dir_fd)."""
    rel = safe_relative(relative)
    root = Path(os.path.abspath(root))
    here = root
    for part in rel.split("/"):
        here = here / part
        if not os.path.lexists(here):                    # (is_link() says False for a missing path)
            raise PluginError("That file is no longer in the workspace.", "not_found")
        if hostos.is_link(here):                         # a symlink — or, on Windows, a junction
            raise PluginError("That file is reached through a link; it is not served.", "forbidden")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(here, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PluginError("That is not a regular file.", "forbidden")
        if info.st_size > limit:
            raise PluginError(f"That file is too large to fetch here ({info.st_size:,} bytes).")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read(limit + 1)
    finally:
        os.close(fd)


class ArtifactStore:
    def __init__(self, path: Path, clock=time.time):
        self.path = path
        self.clock = clock

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if not isinstance(data, dict) or not isinstance(data.get("artifacts"), list):
            data = {"version": 1, "note": "Files the agent made, and which turn made them.", "artifacts": []}
        return data

    def record(self, *, path: str, size: int, sha256: str, made_by: dict, kind: str | None = None,
               note: str = "") -> dict:
        rel = safe_relative(path)
        now = self.clock()
        version = {"at": _iso(now), "bytes": size, "sha256": sha256,
                   **{k: v for k, v in made_by.items() if v is not None}}
        if note:
            version["note"] = note[:200]
        with locked(self.path):
            data = self._load()
            found = next((a for a in data["artifacts"] if a["path"] == rel), None)
            if found is None:
                found = {"id": "f-" + _random.token_hex(4), "path": rel, "name": PurePosixPath(rel).name,
                         "kind": kind or kind_of(rel), "created_at": _iso(now), "versions": []}
                data["artifacts"].append(found)
                data["artifacts"] = data["artifacts"][-MAX_RECORDS:]
            found["versions"] = (found["versions"] + [version])[-VERSIONS_KEPT:]
            found.update(updated_at=_iso(now), bytes=size, sha256=sha256)
            paths.ensure_private_dir(self.path.parent)
            write_json(self.path, data)
        return self.view(found)

    @staticmethod
    def view(a: dict) -> dict:
        first, last = a["versions"][0], a["versions"][-1]
        return {"id": a["id"], "name": a["name"], "path": a["path"], "kind": a["kind"], "bytes": a.get("bytes"),
                "sha256": a.get("sha256"), "created_at": a["created_at"], "updated_at": a.get("updated_at"),
                "versions": len(a["versions"]),
                "created_by": {k: first.get(k) for k in ("session", "turn_id", "door", "brain", "bot", "task_id",
                                                         "source")},
                "last_by": {k: last.get(k) for k in ("session", "turn_id", "door", "brain", "bot", "task_id",
                                                     "source")}}

    def list(self, **match) -> list[dict]:
        with locked(self.path):
            items = self._load()["artifacts"]
        out = []
        for a in reversed(items):
            v = self.view(a)
            if match.get("kind") and v["kind"] != match["kind"]:
                continue
            if match.get("session") and match["session"] not in {x.get("session") for x in a["versions"]}:
                continue
            if match.get("bot") and match["bot"] not in {x.get("bot") for x in a["versions"]}:
                continue
            out.append(v)
        return out

    def raw(self, artifact_id: str) -> dict:
        with locked(self.path):
            found = next((a for a in self._load()["artifacts"] if a["id"] == artifact_id), None)
        if found is None:
            raise PluginError(f"There is no artifact {artifact_id}.", "not_found")
        return found

    def forget(self, artifact_id: str) -> dict:
        with locked(self.path):
            data = self._load()
            found = next((a for a in data["artifacts"] if a["id"] == artifact_id), None)
            if found is None:
                raise PluginError(f"There is no artifact {artifact_id}.", "not_found")
            data["artifacts"].remove(found)
            write_json(self.path, data)
        return self.view(found)


class Artifacts(Plugin):
    id = "artifacts"
    name = "Artifacts"
    category = "workspace"
    summary = "Every file the agent makes — code, documents, images — with the turn that made it."
    description = (__doc__ or "").strip()

    def __init__(self, host):
        super().__init__(host)
        try:
            self.attach()
        except Exception:                             # no agent yet (a bare host): attached on first use
            pass

    def attach(self) -> None:
        """Listen to the tool gate once (it is the agent's; the plugin may be built more than once)."""
        gate = self.host.agent.tools
        if getattr(gate, "listeners", None) is None:
            return
        # One Artifacts listener per tool gate: a newer instance replaces an older one, never joins it.
        gate.listeners[:] = [f for f in gate.listeners if not isinstance(getattr(f, "__self__", None), Artifacts)]
        gate.listeners.append(self.heard)

    @property
    def store(self) -> ArtifactStore:
        return ArtifactStore(self.host.home / "artifacts.json")

    @property
    def root(self) -> Path:
        return Path(self.host.agent.tools.workspace.root)

    def heard(self, name: str, args: dict, ctx, status: str, content: dict) -> None:
        if name != "write_file" or status != "ok" or not self.enabled:
            return
        self.store.record(path=content["path"], size=int(content.get("bytes") or 0),
                          sha256=str(content.get("sha256") or ""),
                          made_by={"session": ctx.session_id, "turn_id": ctx.turn_id, "door": ctx.door_name,
                                   "brain": ctx.brain, "bot": ctx.bot, "task_id": ctx.task_id, "source": "write_file"})

    def record_file(self, relative: str, *, source: str, note: str = "", **made_by) -> dict:
        """For other plugins: note a file they put in the workspace."""
        data = read_jailed(self.root, relative)
        return self.store.record(path=relative, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                                 made_by={"source": source, **made_by}, note=note)

    def detail(self, artifact_id: str) -> dict:
        raw = self.store.raw(artifact_id)
        out = self.store.view(raw)
        out["history"] = raw["versions"]
        try:
            data = read_jailed(self.root, raw["path"])
            out["on_disk"] = {"present": True, "bytes": len(data),
                              "changed_since": hashlib.sha256(data).hexdigest() != raw.get("sha256")}
        except PluginError as exc:
            out["on_disk"] = {"present": False, "why": str(exc)}
        return out

    def routes(self):
        self.attach()
        return [route("GET", r"/api/v1/artifacts", "chat", _list, "every artifact"),
                route("GET", r"/api/v1/artifacts/(f-[0-9a-f]{8})", "chat", _get, "one artifact"),
                route("GET", r"/api/v1/artifacts/(f-[0-9a-f]{8})/content", "chat", _content, "its bytes"),
                route("DELETE", r"/api/v1/artifacts/(f-[0-9a-f]{8})", "approvals", _forget,
                      "forget the record (the file stays)")]


def _p(app) -> Artifacts:
    return app.plugins.get(Artifacts.id)


def _list(app, req, node, match):
    kind = req.query.get("kind") or None
    if kind and kind not in (*KINDS, "other"):
        raise PluginError(f"`kind` is one of: {', '.join((*KINDS, 'other'))}.")
    items = _p(app).store.list(kind=kind, session=req.query.get("session") or None, bot=req.query.get("bot") or None)
    return {"artifacts": items[:500], "count": len(items), "kinds": [*KINDS, "other"]}


def _get(app, req, node, match):
    return {"artifact": _p(app).detail(match.group(1))}


def _content(app, req, node, match):
    plugin = _p(app)
    raw = plugin.store.raw(match.group(1))
    data = read_jailed(plugin.root, raw["path"])
    ext = PurePosixPath(raw["path"]).suffix.lower()
    if ext in _MEDIA:
        ctype = _MEDIA[ext]
    else:
        try:
            data.decode("utf-8")
            ctype = "text/plain; charset=utf-8"
        except UnicodeDecodeError:
            ctype = "application/octet-stream"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw["name"])[:100] or "artifact"
    return Raw(data, ctype, {"Content-Disposition": f'attachment; filename="{safe_name}"',
                             "Cache-Control": "no-store", "X-Artifact-Sha256": hashlib.sha256(data).hexdigest()})


def _forget(app, req, node, match):
    gone = _p(app).store.forget(match.group(1))
    app._record("artifact_forgotten", node, artifact=gone["id"], path=gone["path"])
    return {"forgotten": gone["id"], "note": "Only the record was removed; the file is still in the workspace."}
