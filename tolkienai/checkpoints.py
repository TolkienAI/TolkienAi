"""Checkpoints and snapshots — one piece of code, every user of it (Hermes-parity Phase 3, item 12).

Two kinds:

  workspace checkpoints   copies of the files in the workspace jail, taken automatically just
                          before the agent's first file write in each turn (and on demand).
                          Stored content-addressed (a file that did not change is stored once).
                          `/rollback` lists and restores them.
  state snapshots         a zip of the owner's configuration and state: config.json, the bots and
                          their files, commands, routines, plugins, jobs, projects, delegation,
                          artifacts and the state folder (conversations, counters, queues).
                          NEVER included: secrets.env and sign-ins (secrets live only in the
                          secrets file) and the audit log (hash-chained; it is never rewritten).
                          `/snapshot` creates, restores and prunes them; Backup & Transfer
                          exports and imports them.

`restore_point(reason)` takes both at once. It is the "restore point first" rule of Tech Support
Mode (its fix half is not built yet): every fix it makes must call this first and report the ids.

Restores never lose anything:
  - a rollback first checkpoints the workspace as it is now ("before rollback"), keeps files the
    owner edited by hand since the agent last wrote them (unless --all), and moves files it would
    drop into .rollback-kept/<checkpoint>/ instead of deleting them;
  - a snapshot restore first snapshots the current state ("before restore") and only overwrites
    after an explicit yes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets as _random
import shutil
import stat
import time
import zipfile

from . import hostos
from pathlib import Path

from .storage import locked, read_json, write_json

MAX_FILES = 20_000
MAX_BYTES = 500 * 1024 * 1024
KEEP_CHECKPOINTS = 50
KEEP_SNAPSHOTS = 20
KEPT_DIR = ".rollback-kept"
_ID = re.compile(r"^(cp|ss)-\d{8}-\d{6}-[0-9a-f]{4}$")
STATE_FILES = ("config.json", "bots.json", "commands.json", "routines.json", "plugins.json", "jobs.json",
               "projects.json", "delegation.json", "artifacts.json")
STATE_DIRS = ("bots", "state", "skills", "plugins")
NEVER = ("secrets.env", "codex-home", "audit", "checkpoints", "snapshots", "exports", "tools")
# Inside state/: never carried — an old approval (a build merge's above all) must never come back to life,
# and a build's job record belongs to the machine it ran on.
# Paired devices are never carried either: restoring an old snapshot must not bring back a revoked device,
# and importing another machine's backup must not add its devices. Door state (polling offsets, the chat in
# use) belongs to the running doors.
NEVER_STATE = ("state/approvals.json", "state/builds/", "state/builder-usage.json", "state/nodes.json",
               "state/telegram.json", "state/discord.json")

# A restore never writes these, even though a snapshot carries them (fix pass Nov 22, section 3). config.json says
# where each provider's requests go (`base_url`) and which secret they carry (`key_name`): a restored config could
# send the owner's API keys to any server, and an `approvals` device token was all it took to upload one. The
# snapshot's copy is set aside in exports/ (never snapshotted, never loaded) for the owner to compare and copy by hand.
RESTORE_KEEPS = ("config.json",)
RESTORE_MAX_BYTES = 1 << 30                           # unpacked; a backup larger than this is refused, not unpacked


def _clean_name(name: str) -> bool:
    """A member name in canonical form: no empty, '.' or '..' parts, no backslashes, not absolute."""
    parts = name.split("/")
    return bool(name) and "\\" not in name and not name.startswith("/") and all(p not in ("", ".", "..")
                                                                                  for p in parts)


def _never(name: str) -> bool:
    if not _clean_name(name):
        return True                                   # anything not in canonical form is refused outright
    return name.split("/")[0] in NEVER or any(name == n or (n.endswith("/") and name.startswith(n))
                                              for n in NEVER_STATE)


class CheckpointError(Exception):
    pass


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def _new_id(prefix: str, now: float) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}-{_random.token_hex(2)}"


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _walk(root: Path) -> dict[str, Path]:
    """Regular files under root (no links followed), relative posix path -> path. Skips the kept folder."""
    out: dict[str, Path] = {}
    if not root.is_dir():
        return out
    for here, dirs, files in os.walk(root, followlinks=False):
        rel_dir = Path(here).relative_to(root)
        dirs[:] = [d for d in dirs if not (rel_dir == Path(".") and d == KEPT_DIR) and
                   not hostos.is_link(os.path.join(here, d))]
        for name in files:
            path = Path(here) / name
            try:
                if stat.S_ISREG(os.lstat(path).st_mode):
                    out[(rel_dir / name).as_posix()] = path
            except OSError:
                continue
    return out


class Checkpoints:
    """Workspace checkpoints: <home>/checkpoints/workspace/{index.json, <id>.json, blobs/<sha>}."""

    def __init__(self, home: Path, workspace: Path, clock=time.time):
        self.root = Path(home) / "checkpoints" / "workspace"
        self.workspace = Path(os.path.abspath(workspace))
        self.clock = clock
        self.journal = self.root / "agent-writes.json"

    # -- what the agent wrote (so a rollback can tell its work from the owner's) ----------
    def noted_write(self, relative: str, sha256: str) -> None:
        with locked(self.journal):
            data = read_json(self.journal, None) or {}
            data[relative] = {"sha256": sha256, "at": self.clock()}
            write_json(self.journal, data)

    def _agent_writes(self) -> dict:
        return read_json(self.journal, None) or {}

    # -- create / list ----------------------------------------------------------------
    def create(self, reason: str) -> dict:
        files = _walk(self.workspace)
        if len(files) > MAX_FILES:
            raise CheckpointError(f"The workspace has more than {MAX_FILES:,} files; no checkpoint was taken.")
        total = 0
        manifest: dict[str, dict] = {}
        blobs = self.root / "blobs"
        blobs.mkdir(parents=True, exist_ok=True)
        for rel, path in sorted(files.items()):
            size = path.stat().st_size
            total += size
            if total > MAX_BYTES:
                raise CheckpointError("The workspace is larger than a checkpoint holds (500 MB); none was taken.")
            sha = _sha(path)
            blob = blobs / sha
            if not blob.exists():
                tmp = blob.with_suffix(".tmp")
                shutil.copyfile(path, tmp)
                os.replace(tmp, blob)
            manifest[rel] = {"sha256": sha, "bytes": size}
        now = self.clock()
        cp = {"id": _new_id("cp", now), "created_at": _iso(now), "epoch": now, "reason": reason[:200],
              "files": manifest, "bytes": total}
        with locked(self.root / "index.json"):
            write_json(self.root / f"{cp['id']}.json", cp)
            index = read_json(self.root / "index.json", None) or []
            index.append({k: cp[k] for k in ("id", "created_at", "epoch", "reason", "bytes")} |
                         {"files": len(manifest)})
            for old in index[:-KEEP_CHECKPOINTS]:
                (self.root / f"{old['id']}.json").unlink(missing_ok=True)
            index = index[-KEEP_CHECKPOINTS:]
            write_json(self.root / "index.json", index)
            self._gc(index)
        return {k: cp[k] for k in ("id", "created_at", "reason", "bytes")} | {"files": len(manifest)}

    def _gc(self, index: list) -> None:
        live = set()
        for entry in index:
            data = read_json(self.root / f"{entry['id']}.json", None) or {}
            live.update(f["sha256"] for f in (data.get("files") or {}).values())
        for blob in (self.root / "blobs").glob("*"):
            if blob.name not in live and not blob.name.endswith(".tmp"):
                blob.unlink(missing_ok=True)

    def list(self) -> list[dict]:
        return list(reversed(read_json(self.root / "index.json", None) or []))

    def get(self, ref: str) -> dict:
        """By number (1 = newest, as /rollback lists them) or by id."""
        items = self.list()
        if ref.isdigit() and 1 <= int(ref) <= len(items):
            ref = items[int(ref) - 1]["id"]
        if not _ID.match(ref) or not (self.root / f"{ref}.json").exists():
            raise CheckpointError(f"There is no checkpoint {ref!r}. /rollback lists them.")
        return read_json(self.root / f"{ref}.json", None)

    # -- restore ------------------------------------------------------------------
    def restore(self, ref: str, *, everything: bool = False) -> dict:
        cp = self.get(ref)
        before = self.create(f"before rollback to {cp['id']}")
        writes = self._agent_writes()
        now_files = _walk(self.workspace)
        restored, kept, moved = [], [], []
        kept_dir = self.workspace / KEPT_DIR / cp["id"]
        for rel in sorted(set(cp["files"]) | set(now_files)):
            want = cp["files"].get(rel)
            path = self.workspace / rel
            current = _sha(path) if rel in now_files else None
            if want is not None and current == want["sha256"]:
                continue
            agent_left_it = rel in writes and writes[rel]["sha256"] == current and writes[rel]["at"] >= cp["epoch"]
            if not everything and not agent_left_it and current is not None:
                kept.append(rel)                       # the owner's (or something else's) change: theirs to keep
                continue
            if want is None:                            # made after the checkpoint: moved aside, never deleted
                target = kept_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, target)
                moved.append(rel)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".rollback-tmp")
            shutil.copyfile(self.root / "blobs" / want["sha256"], tmp)
            os.replace(tmp, path)
            restored.append(rel)
        return {"checkpoint": cp["id"], "before": before["id"], "restored": restored, "kept": kept,
                "moved_aside": moved, "moved_to": f"{KEPT_DIR}/{cp['id']}" if moved else None,
                "everything": everything}


class Snapshots:
    """State snapshots: <home>/snapshots/<id>.zip (+ index.json)."""

    def __init__(self, home: Path, clock=time.time):
        self.home = Path(home)
        self.root = self.home / "snapshots"
        self.clock = clock

    def _members(self) -> list[tuple[str, Path]]:
        out = []
        for name in STATE_FILES:
            path = self.home / name
            if path.is_file() and not hostos.is_link(path):
                out.append((name, path))
        for folder in STATE_DIRS:
            for rel, path in sorted(_walk(self.home / folder).items()):
                if not rel.endswith((".lock", ".tmp")):
                    out.append((f"{folder}/{rel}", path))
        return [(n, p) for n, p in out if not _never(n)]

    def create(self, reason: str, *, target: Path | None = None) -> dict:
        now = self.clock()
        sid = _new_id("ss", now)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            hostos.restrict_to_owner(self.root, directory=True, mode=0o700)
        except OSError:
            pass
        path = target or self.root / f"{sid}.zip"
        members = self._members()
        manifest = {"format": "tolkienai-snapshot", "version": 1, "id": sid, "created_at": _iso(now),
                    "reason": reason[:200], "files": [n for n, _ in members],
                    "never_included": list(NEVER) + list(NEVER_STATE)}
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | hostos.O_BINARY, 0o600)
        with os.fdopen(fd, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("MANIFEST.json", json.dumps(manifest, indent=2))
            for name, member in members:
                zf.write(member, f"data/{name}")
        entry = {"id": sid, "created_at": manifest["created_at"], "reason": manifest["reason"],
                 "files": len(members), "bytes": path.stat().st_size}
        if target is None:
            with locked(self.root / "index.json"):
                index = read_json(self.root / "index.json", None) or []
                index.append(entry)
                write_json(self.root / "index.json", index)
        return entry

    def list(self) -> list[dict]:
        return list(reversed(read_json(self.root / "index.json", None) or []))

    def path_of(self, ref: str) -> Path:
        items = self.list()
        if ref.isdigit() and 1 <= int(ref) <= len(items):
            ref = items[int(ref) - 1]["id"]
        path = self.root / f"{ref}.zip"
        if not _ID.match(ref) or not path.exists():
            raise CheckpointError(f"There is no snapshot {ref!r}. /snapshot lists them.")
        return path

    @staticmethod
    def read_manifest(path: Path) -> dict:
        try:
            with zipfile.ZipFile(path) as zf:
                manifest = json.loads(zf.read("MANIFEST.json"))
        except (zipfile.BadZipFile, KeyError, ValueError, OSError):
            raise CheckpointError("That is not a TolkienAI snapshot (no readable MANIFEST.json).") from None
        if manifest.get("format") != "tolkienai-snapshot":
            raise CheckpointError("That is not a TolkienAI snapshot.")
        return manifest

    def plan(self, path: Path) -> dict:
        """What restoring this file would do — nothing is changed."""
        manifest = self.read_manifest(path)
        with zipfile.ZipFile(path) as zf:
            names = [n[5:] for n in zf.namelist() if n.startswith("data/") and not n.endswith("/")]
            size = sum(i.file_size for i in zf.infolist())
        bad = [n for n in names if n.startswith("/") or ".." in n.split("/") or _never(n)
               or not (n in STATE_FILES or n.split("/")[0] in STATE_DIRS)]
        if not bad and len(set(names)) != len(names):
            bad = [next(n for n in names if names.count(n) > 1)]
        if not bad:
            bad = [n for n in names if self._through_link(n)]
        if bad:
            raise CheckpointError(f"The snapshot holds files it must not ({bad[0]!r}); nothing was restored. Make a "
                                  "new backup from Backup & Transfer on the machine it came from and import that.")
        if size > RESTORE_MAX_BYTES:
            raise CheckpointError("That backup unpacks to more than 1 GB, so nothing was restored. Make a new backup "
                                  "after clearing old conversations or artifacts, then import that.")
        kept = [n for n in names if n in RESTORE_KEEPS]
        names = [n for n in names if n not in RESTORE_KEEPS]
        overwrite = [n for n in names if (self.home / n).exists()]
        sid = manifest.get("id") if isinstance(manifest.get("id"), str) and _ID.match(manifest["id"]) else "upload"
        return {"snapshot": sid, "created_at": manifest.get("created_at"), "reason": manifest.get("reason"),
                "files": len(names), "would_overwrite": overwrite, "would_add": [n for n in names if n not in overwrite],
                "kept": kept}

    def _through_link(self, rel: str) -> bool:
        """True when writing `rel` under home would pass through (or replace) a link: a restore never follows one."""
        path = self.home
        for part in rel.split("/"):
            path = path / part
            if hostos.is_link(path):
                return True
        return False

    def restore(self, path: Path, *, confirmed: bool) -> dict:
        plan = self.plan(path)
        if not confirmed:
            return {**plan, "restored": False}
        before = self.create(f"before restoring {plan['snapshot']}")
        set_aside = None
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if not info.filename.startswith("data/") or info.is_dir():
                    continue
                rel = info.filename[5:]
                if rel in RESTORE_KEEPS:              # never written; its copy goes to exports/ for the owner
                    aside = self.home / "exports"
                    aside.mkdir(parents=True, exist_ok=True)
                    set_aside = aside / f"{rel.rsplit('.', 1)[0]}-from-{plan['snapshot']}.json"
                    fd = os.open(set_aside, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | hostos.O_BINARY, 0o600)
                    with os.fdopen(fd, "wb") as out, zf.open(info) as src:
                        shutil.copyfileobj(src, out)
                    continue
                if self._through_link(rel):           # checked again just before the write
                    raise CheckpointError(f"{rel!r} is a link on this machine; the restore stopped there. The state "
                                          f"before it is snapshot {before['id']}.")
                target = self.home / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".restore-tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | hostos.O_BINARY, 0o600)
                with os.fdopen(fd, "wb") as out, zf.open(info) as src:
                    shutil.copyfileobj(src, out)
                os.replace(tmp, target)
        return {**plan, "restored": True, "before": before["id"],
                "config_set_aside": str(set_aside.relative_to(self.home)) if set_aside else None}

    def prune(self, keep: int = KEEP_SNAPSHOTS) -> list[str]:
        with locked(self.root / "index.json"):
            index = read_json(self.root / "index.json", None) or []
            gone = index[:-keep] if keep else index
            for entry in gone:
                (self.root / f"{entry['id']}.zip").unlink(missing_ok=True)
            write_json(self.root / "index.json", index[len(gone):])
        return [e["id"] for e in gone]


def restore_point(home: Path, workspace: Path, reason: str) -> dict:
    """Tech Support Mode's "restore point first": a state snapshot and a workspace checkpoint, before a fix."""
    snap = Snapshots(home).create(f"restore point: {reason}")
    cp = Checkpoints(home, workspace).create(f"restore point: {reason}")
    return {"snapshot": snap["id"], "checkpoint": cp["id"], "reason": reason}


def watch(gate, home) -> None:
    """Checkpoint the workspace before the first file write of each turn, and note what the agent
    wrote (so a rollback can tell the agent's work from the owner's). `home()` is the owner's folder.
    Attached once per tool gate; a newer watcher replaces an older one."""
    seen: list[str] = []

    def before(name, args, ctx):
        if name != "write_file" or ctx.turn_id in seen:
            return
        seen.append(ctx.turn_id)
        del seen[:-200]
        Checkpoints(home(), gate.workspace.root).create(f"before {ctx.door_name} turn {ctx.turn_id[:12]}"
                                                        + (f" (bot {ctx.bot})" if ctx.bot else ""))

    def after(name, args, ctx, status, content):
        if name == "write_file" and status == "ok":
            Checkpoints(home(), gate.workspace.root).noted_write(content["path"], content["sha256"])

    before.checkpoint_watch = after.checkpoint_watch = True
    gate.before_listeners[:] = [f for f in gate.before_listeners if not getattr(f, "checkpoint_watch", False)]
    gate.listeners[:] = [f for f in gate.listeners if not getattr(f, "checkpoint_watch", False)]
    gate.before_listeners.append(before)
    gate.listeners.append(after)
