"""Daily backups: everything the service keeps on this machine, one file a day, and the way back.

This is the disaster-recovery copy. It is NOT Backup & Transfer (`checkpoints.Snapshots`, `tolkienai backup`),
which makes a portable file of settings that deliberately carries no secrets, sign-ins, devices or audit log.
A daily backup carries all of those, so it never leaves this machine by itself and has no API route: only the
service (when switched on) and the owner's terminal touch it.

What goes in one file (<backup folder>/tolkienai-YYYYMMDD.zip):
  data/           the whole private data folder (~/.tolkienai), found by walking it: a new file the service
                  starts writing is carried without anyone adding it to a list. Left out: the downloaded Codex
                  CLI (tools/), scratch and temp files, empty lock files, and the folders that are themselves
                  copies (snapshots/, checkpoints/). SQLite databases are copied with SQLite's backup API.
  workspace/      the file jail
  code-plugins/   installed Git plugin code (its pinned hashes are in data/code-plugins.json)
  extra/          the shared Claude spend ledger and the systemd unit, when present
Links are never followed (the unit's own path is the one exception); they are listed in the manifest as
skipped. MANIFEST.json holds a sha256 per file.

The backup folder (~/tolkienai-backups; TOLKIENAI_BACKUP_DIR overrides it) is owner-only, sits OUTSIDE the data
folder so losing that folder does not lose the backups, and is hidden from the command sandbox and builder jail
exactly like the data folder, because it holds the same secrets.

Restoring:
  extract()  unpacks into a new, empty folder. Touches nothing else.
  apply()    puts a backup back in place, with the service stopped. What was there is moved (never deleted) to
             <backup folder>/before-restore-<time>/. Some things a restore must not wind back: the audit log,
             pending approvals, build jobs, paired devices and the spend ledger stay as they are now (see
             _KEEP_CURRENT). Everything else, settings included, goes back to how it was: restore only your own backups (the
check proves a file is undamaged, not who made it).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets as _random
import shutil
import socket
import sqlite3
import stat
import subprocess
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from . import __version__, hostos, logs, paths

log = logs.get("daily_backup")

FORMAT = "tolkienai-daily-backup"
VERSION = 1
MANIFEST = "MANIFEST.json"
DEFAULT_KEEP = 14
DEFAULT_HOUR = 3
CHECK_EVERY_S = 300
RETRY_AFTER_FAILURE_S = 3600
FREE_SPACE_MARGIN = 512 * 1024 * 1024
SQLITE_WAIT_S = 30
_NAME = re.compile(r"^tolkienai-(\d{8})\.zip$")
_SQLITE_MAGIC = b"SQLite format 3\x00"
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

TREES = ("data", "workspace", "code-plugins")
EXTRAS = ("extra/claude-spend-ledger.json", "extra/tolkienai.service")

# Folders of the data folder that are never backed up. A restore moves the current ones across untouched.
DATA_LEFT_OUT = ("tools", "snapshots", "checkpoints", "codex-home/tmp", "codex-home/log",
                 "state/codex-scratch", "state/claude-scratch")
_TEMP_SUFFIXES = (".tmp", ".restore-tmp", ".rollback-tmp")

# A restore never winds these back: what is on the machine now wins. When there is nothing now:
#   True  -> the backup's copy is restored (the audit log: an old history beats none)
#   False -> it is held back, in before-restore-<time>/held-back/ (an old approval must never come back to life, a
#            revoked device must not return by accident; `--with-devices` restores the paired devices on purpose)
_KEEP_CURRENT = {"audit": True, "state/approvals.json": False, "state/builds": False, "state/nodes.json": False}
DEVICES = "state/nodes.json"


class BackupError(Exception):
    """A plain-words problem. Nothing the owner already had was lost."""


@dataclass(frozen=True)
class Sources:
    """Where the live files are. Tests point all of these at made-up folders."""
    data: Path
    workspace: Path
    code_plugins: Path
    spend_ledger: Path
    unit: Path

    @classmethod
    def default(cls) -> "Sources":
        from .plugins.gitcode import code_dir
        ledger = os.environ.get("ANTHROPIC_SPEND_LEDGER")
        if not ledger:
            profile = os.environ.get("USERPROFILE") if hostos.IS_WINDOWS else None
            ledger = Path(profile or Path.home()) / "claude-agent" / "api-spend-shared.json"
        return cls(data=paths.home_dir(), workspace=paths.workspace_dir(), code_plugins=code_dir(),
                   spend_ledger=Path(ledger),
                   unit=Path.home() / ".config" / "systemd" / "user" / "tolkienai.service")

    def tree(self, name: str) -> Path:
        return {"data": self.data, "workspace": self.workspace, "code-plugins": self.code_plugins}[name]


# --- the backup folder ---------------------------------------------------------

def _overlaps(a: Path, b: Path) -> bool:
    a, b = Path(os.path.realpath(a)), Path(os.path.realpath(b))
    return a == b or a in b.parents or b in a.parents


def _prepare_folder(folder: Path, sources: Sources) -> None:
    """Make the backup folder, owner-only, or refuse. It holds secrets: it fails closed."""
    if hostos.is_link(folder):
        raise BackupError(f"{folder} is a link. The backup folder must be a real folder, or the command sandbox "
                          "cannot hide it.")
    for name in TREES:
        if _overlaps(folder, sources.tree(name)):
            raise BackupError(f"The backup folder {folder} overlaps {sources.tree(name)}. Choose a separate folder.")
    if Path(os.path.realpath(Path.home())).is_relative_to(os.path.realpath(folder)):
        raise BackupError(f"The backup folder cannot be {folder}: it contains your whole home folder.")
    hostos.ensure_private_dir(folder)
    if hostos.readable_by_others(folder):
        raise BackupError(f"{folder} cannot be made owner-only (some drives ignore permissions). Backups hold your "
                          "secrets, so none was written.")


@contextlib.contextmanager
def _exclusive(folder: Path) -> Iterator[None]:
    """One backup or restore at a time, across the service and the terminal."""
    fd = os.open(folder / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        if not hostos.try_file_lock(handle):
            raise BackupError("Another backup or restore is running. Try again when it has finished.")
        try:
            yield
        finally:
            hostos.unlock_file(handle)


def _private_file(path: Path) -> int:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | hostos.O_BINARY, 0o600)
    if hostos.IS_WINDOWS:
        hostos.restrict_to_owner(path, directory=False)
    return fd


# --- collecting ----------------------------------------------------------------

def _left_out(rel: str) -> bool:
    return any(rel == d or rel.startswith(d + "/") for d in DATA_LEFT_OUT)


def _storable(name: str) -> bool:
    try:
        name.encode("utf-8")
    except UnicodeError:
        return False
    return "\\" not in name


def _collect(sources: Sources) -> tuple[list[tuple[str, Path]], list[str], list[dict], list[str]]:
    """(files as (member, path), folders, skipped, problems)."""
    files: list[tuple[str, Path]] = []
    folders: list[str] = []
    skipped: list[dict] = []
    problems: list[str] = []
    for tree in TREES:
        root = sources.tree(tree)
        if hostos.is_link(root):
            problems.append(f"{tree}: {root} is a link, so it was not backed up")
            continue
        if not root.is_dir():
            continue
        folders.append(tree)

        def unreadable(exc: OSError, tree=tree) -> None:
            if not isinstance(exc, FileNotFoundError):
                problems.append(f"{tree}: a folder could not be read ({exc.strerror}): {exc.filename}")

        for here, dirs, names in os.walk(root, followlinks=False, onerror=unreadable):
            rel_dir = Path(here).relative_to(root)
            keep = []
            for name in sorted(dirs):
                rel = (rel_dir / name).as_posix()
                if tree == "data" and _left_out(rel):
                    continue
                if hostos.is_link(os.path.join(here, name)):
                    skipped.append({"path": f"{tree}/{rel}", "why": "link"})
                elif not _storable(name):
                    problems.append(f"{tree}: a folder name cannot be stored: {rel!r}")
                else:
                    keep.append(name)
                    folders.append(f"{tree}/{rel}")
            dirs[:] = keep
            for name in sorted(names):
                rel = (rel_dir / name).as_posix()
                member, path = f"{tree}/{rel}", Path(here) / name
                if tree == "data" and (_left_out(rel) or name.endswith(_TEMP_SUFFIXES)
                                       or (rel_dir == Path(".") and name.startswith(".vault-"))):
                    continue
                try:
                    info = os.lstat(path)
                except FileNotFoundError:
                    continue                      # gone between the listing and now: temp files come and go
                if stat.S_ISLNK(info.st_mode):
                    skipped.append({"path": member, "why": "link"})
                elif not stat.S_ISREG(info.st_mode):
                    skipped.append({"path": member, "why": "not a regular file"})
                elif tree == "data" and name.endswith(".lock") and info.st_size == 0:
                    continue
                elif not _storable(name):
                    problems.append(f"{tree}: a file name cannot be stored: {rel!r}")
                else:
                    files.append((member, path))
    # The unit is usually a link to the copy in the repo (`systemctl --user link`): its one fixed path is followed.
    unit = Path(os.path.realpath(sources.unit))
    for member, path in zip(EXTRAS, (sources.spend_ledger, unit)):
        if hostos.is_link(path):
            skipped.append({"path": member, "why": "link"})
        elif path.is_file():
            files.append((member, path))
    return files, folders, skipped, problems


# --- writing -------------------------------------------------------------------

def _is_sqlite(path: Path) -> bool:
    if path.suffix not in (".sqlite", ".sqlite3", ".db"):
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC
    except OSError:
        return False


def _copy_sqlite(source: Path, target: Path) -> None:
    """A consistent copy of a database that may be in use.

    The source is opened as an ordinary connection (never creating it), not read-only: a read-only one leaves
    -wal and -shm files behind that were not there, while the last ordinary connection to close tidies them."""
    deadline = time.monotonic() + SQLITE_WAIT_S

    def watch(*_progress) -> None:
        if time.monotonic() > deadline:
            raise sqlite3.OperationalError("the database stayed busy")

    os.close(_private_file(target))
    with contextlib.closing(sqlite3.connect(source.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)) as src, \
            contextlib.closing(sqlite3.connect(target)) as dst:
        src.backup(dst, pages=1024, progress=watch)


@contextlib.contextmanager
def _appenders_held(path: Path) -> Iterator[None]:
    """The audit log is appended to in place: hold its writers off while reading, so no half line is copied.
    The lock file is opened, never created or emptied."""
    try:
        handle = open(path.with_name(path.name + ".lock"), "r+b")
    except FileNotFoundError:
        yield
        return
    with handle, hostos.file_lock(handle):
        yield


def _add(zf: zipfile.ZipFile, member: str, path: Path, mode: int | None = None) -> dict:
    """Stream one file into the zip; the recorded sha256 is of exactly the bytes stored."""
    fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | hostos.O_BINARY)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(0, "not a regular file")
        digest, size = hashlib.sha256(), 0
        block = src.read(1 << 20)                 # a file that cannot be read fails before a member is started
        stamp = min(max(info.st_mtime, 315_619_200), 4_000_000_000)      # the zip format's range of dates
        entry = zipfile.ZipInfo(member, time.localtime(stamp)[:6])
        entry.compress_type = zipfile.ZIP_DEFLATED
        with zf.open(entry, "w", force_zip64=True) as out:
            while block:
                digest.update(block)
                size += len(block)
                out.write(block)
                block = src.read(1 << 20)
    return {"path": member, "size": size, "sha256": digest.hexdigest(),
            "mode": stat.S_IMODE(info.st_mode if mode is None else mode), "mtime": info.st_mtime}


def _write_zip(target: Path, sources: Sources, folder: Path, now: float) -> dict:
    files, folders, skipped, problems = _collect(sources)
    if not any(member.startswith("data/") for member, _ in files):
        raise BackupError(f"There is nothing to back up in {sources.data}. No backup was written and none removed.")
    total = 0
    for _, path in files:
        with contextlib.suppress(OSError):
            total += path.stat().st_size
    free = shutil.disk_usage(folder).free
    if free < total + FREE_SPACE_MARGIN:
        raise BackupError(f"Not enough free space in {folder}: the files take {total:,} bytes and {free:,} are free.")

    databases = {path for _, path in files if _is_sqlite(path)}
    sidecars = {Path(str(db) + s) for db in databases for s in _SQLITE_SIDECARS}
    entries: list[dict] = []

    def store(zf, member, path, mode=None) -> None:
        try:
            appended = member.startswith("data/audit/") and member.endswith(".jsonl")
            held = _appenders_held(path) if appended else contextlib.nullcontext()
            with held:
                entries.append(_add(zf, member, path, mode))
        except FileNotFoundError:
            return
        except OSError as exc:
            if member in {i.filename for i in zf.filelist}:
                raise BackupError(f"Reading {path} failed half way; no backup was written.") from None
            problems.append(f"{member} could not be read ({exc.strerror})")

    with os.fdopen(_private_file(target), "w+b") as raw:
        with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as zf:
            for member, path in files:
                if path in sidecars:
                    continue
                if path not in databases:
                    store(zf, member, path)
                    continue
                copy = folder / f".partial-db-{_random.token_hex(4)}"
                try:
                    _copy_sqlite(path, copy)
                    store(zf, member, copy, mode=path.stat().st_mode)
                except (sqlite3.Error, OSError) as exc:
                    problems.append(f"{member}: SQLite could not copy it ({str(exc)[:120]}); the raw files are stored")
                    store(zf, member, path)
                    for suffix in _SQLITE_SIDECARS:
                        if Path(str(path) + suffix).is_file():
                            store(zf, member + suffix, Path(str(path) + suffix))
                finally:
                    copy.unlink(missing_ok=True)
            manifest = {"format": FORMAT, "version": VERSION, "app_version": __version__,
                        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
                        "sources": {t: str(sources.tree(t)) for t in TREES},
                        "left_out": list(DATA_LEFT_OUT), "folders": folders, "files": entries,
                        "skipped": skipped, "problems": problems}
            zf.writestr(MANIFEST, json.dumps(manifest, indent=1))
        raw.flush()
        os.fsync(raw.fileno())
    return manifest


def run(folder: Path | None = None, sources: Sources | None = None, *, keep: int = DEFAULT_KEEP,
        replace: bool = False, now: float | None = None) -> dict:
    """Make today's backup, check it, put it in place, then remove old ones."""
    folder, sources = Path(folder or paths.backup_dir()), sources or Sources.default()
    now = time.time() if now is None else now
    if keep < 1:
        raise BackupError("Keep at least one backup.")
    _prepare_folder(folder, sources)
    with _exclusive(folder):
        for stale in folder.glob(".partial-*"):          # left by a run that was cut off; we hold the lock
            stale.unlink(missing_ok=True)
        final = folder / f"tolkienai-{time.strftime('%Y%m%d', time.localtime(now))}.zip"
        if final.exists() and not replace:
            raise BackupError(f"Today's backup already exists: {final}. Nothing was changed.")
        partial = folder / f".partial-{_random.token_hex(4)}.zip"
        try:
            manifest = _write_zip(partial, sources, folder, now)
            verify(partial)
            if manifest["problems"] and final.exists():
                raise BackupError("The new backup had problems, so today's earlier one was kept: "
                                  + "; ".join(manifest["problems"][:3]))
            os.replace(partial, final)
        except OSError as exc:
            raise BackupError(f"The backup failed ({exc.strerror or exc}); earlier backups are untouched.") from None
        finally:
            partial.unlink(missing_ok=True)
        removed = _prune(folder, keep, just_made=final)
    return {"file": str(final), "files": len(manifest["files"]), "bytes": final.stat().st_size,
            "skipped": len(manifest["skipped"]), "problems": manifest["problems"], "removed": removed}


def backups(folder: Path | None = None) -> list[Path]:
    """The daily files, newest first. Nothing else in the folder counts, and nothing else is ever pruned."""
    folder = Path(folder or paths.backup_dir())
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir() if _NAME.match(p.name) and p.is_file() and not p.is_symlink()),
                  key=lambda p: p.name, reverse=True)


def _prune(folder: Path, keep: int, just_made: Path) -> list[str]:
    """Keep the newest `keep`. Never remove the one just made, nor the newest backup that had no problems."""
    items = backups(folder)
    clean = None
    for path in items:
        with contextlib.suppress(BackupError):
            if not read_manifest(path)["problems"]:
                clean = path
                break
    removed = []
    for path in items[keep:]:
        if path not in (just_made, clean):
            path.unlink(missing_ok=True)
            removed.append(path.name)
    return removed


# --- reading and checking --------------------------------------------------------

def resolve(ref: str, folder: Path | None = None) -> Path:
    """A backup by date (20261126), by file name, or by path."""
    folder = Path(folder or paths.backup_dir())
    for candidate in (folder / f"tolkienai-{ref}.zip", folder / ref, Path(ref).expanduser()):
        if candidate.is_file():
            return candidate
    raise BackupError(f"There is no backup {ref!r}. `tolkienai daily-backup list` shows them.")


def read_manifest(archive: Path) -> dict:
    try:
        with zipfile.ZipFile(archive) as zf:
            manifest = json.loads(zf.read(MANIFEST))
        if manifest["format"] != FORMAT or manifest["version"] != VERSION:
            raise ValueError("not this format")
        manifest["files"], manifest["folders"], manifest["problems"]
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, OSError, RuntimeError):
        raise BackupError(f"{archive} is not a readable TolkienAI daily backup.") from None
    return manifest


def _safe_member(name: object) -> bool:
    if not isinstance(name, str) or "\\" in name or "\x00" in name:
        return False
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts) or (hostos.IS_WINDOWS and ":" in name):
        return False
    return parts[0] in TREES or name in EXTRAS


def _hash_member(zf: zipfile.ZipFile, name: str, out=None) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with zf.open(name) as src:
        for block in iter(lambda: src.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
            if out is not None:
                out.write(block)
    return digest.hexdigest(), size


def verify(archive: Path) -> dict:
    """Check the whole file: only safe names, exactly the listed members, every sha256. Changes nothing."""
    manifest = read_manifest(archive)
    damaged = f"{archive} failed its check"
    try:
        names = [f["path"] for f in manifest["files"]]
        for name in [*names, *manifest["folders"]]:
            if not _safe_member(name):
                raise BackupError(f"{damaged}: it holds a path it must not ({str(name)[:120]!r}).")
        with zipfile.ZipFile(archive) as zf:
            stored = [i.filename for i in zf.infolist()]
            if len(stored) != len(set(stored)) or len(names) != len(set(names)) \
                    or set(stored) != set(names) | {MANIFEST}:
                raise BackupError(f"{damaged}: its contents do not match its list.")
            for entry in manifest["files"]:
                if _hash_member(zf, entry["path"]) != (entry["sha256"], entry["size"]):
                    raise BackupError(f"{damaged}: {entry['path']} is not what was backed up.")
    except BackupError:
        raise
    except Exception as exc:                   # a damaged zip fails in many ways; every one of them means no
        raise BackupError(f"{damaged}: {exc.__class__.__name__}.") from None
    return manifest


# --- restoring -------------------------------------------------------------------

def extract(archive: Path, target: Path) -> dict:
    """Unpack a checked backup into a new or empty folder. Files are owner-only. Nothing else is touched."""
    archive, target = Path(archive), Path(target)
    manifest = verify(archive)
    jail = Path(os.path.realpath(paths.workspace_dir()))
    if Path(os.path.realpath(target)).is_relative_to(jail):
        raise BackupError(f"{target} is inside the workspace, where the agent can read. A backup holds your secrets: "
                          "choose another folder. Nothing was written.")
    if hostos.is_link(target) or (target.exists() and (not target.is_dir() or any(target.iterdir()))):
        raise BackupError(f"{target} is not an empty folder. Give a new folder; nothing was written.")
    hostos.ensure_private_dir(target)
    if hostos.readable_by_others(target):
        raise BackupError(f"{target} cannot be made owner-only, and a backup holds your secrets. Nothing was written.")
    need = sum(f["size"] for f in manifest["files"])
    if shutil.disk_usage(target).free < need + FREE_SPACE_MARGIN:
        raise BackupError(f"Not enough free space in {target} for {need:,} bytes.")
    try:
        for name in sorted(manifest["folders"]):
            (target / name).mkdir(parents=True, exist_ok=True, mode=0o700)
        with zipfile.ZipFile(archive) as zf:
            for entry in manifest["files"]:
                path = target / entry["path"]
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with os.fdopen(_private_file(path), "wb") as out:
                    if _hash_member(zf, entry["path"], out) != (entry["sha256"], entry["size"]):
                        raise BackupError(f"{entry['path']} changed while it was being restored.")
                if not hostos.IS_WINDOWS:                    # owner bits only; a script stays runnable
                    os.chmod(path, (int(entry["mode"]) & 0o700) | 0o600)
                os.utime(path, (entry["mtime"], entry["mtime"]))
    except OSError as exc:
        raise BackupError(f"Unpacking into {target} failed ({exc.strerror}); that folder is incomplete.") from None
    return manifest


def service_running(cfg: dict) -> str | None:
    """Why the service looks alive (None = it does not). A restore under a running service would be overwritten."""
    if not hostos.IS_WINDOWS:
        unit = (cfg.get("builder") or {}).get("service_unit") or "tolkienai.service"
        try:
            done = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True,
                                  timeout=15)
            if done.stdout.strip() in ("active", "activating", "reloading", "deactivating"):
                return f"the unit {unit} is {done.stdout.strip()}"
        except (OSError, subprocess.SubprocessError):
            pass                                              # no systemd here: the port check below still runs
    service = cfg.get("service") or {}
    host, port = str(service.get("bind") or "127.0.0.1"), int(service.get("port") or 8787)
    try:
        with socket.create_connection((host, port), timeout=2):
            return f"something is listening on {host}:{port}"
    except OSError:
        return None


def _present(path: Path) -> bool:
    return path.exists() or hostos.is_link(path)


def _remove(path: Path) -> None:
    if path.is_dir() and not hostos.is_link(path):
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _clone(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if source.is_dir() and not hostos.is_link(source):
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target, follow_symlinks=False)


def _prepare_data(staged: Path, current: Path, held: Path, with_devices: bool) -> tuple[list[str], list[str]]:
    """Settle, inside the unpacked copy, what must not be wound back. Returns (kept from now, held back)."""
    kept, held_back = [], []
    for rel, restore_if_absent in _KEEP_CURRENT.items():
        mine, theirs = current / rel, staged / rel
        wanted = rel == DEVICES and with_devices and _present(theirs)
        if _present(mine) and not wanted:
            if _present(theirs):
                _remove(theirs)
            _clone(mine, theirs)
            kept.append(rel)
        elif _present(theirs) and not restore_if_absent and not wanted:
            (held / rel).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.move(theirs, held / rel)
            held_back.append(rel)
    return kept, held_back


def apply(archive: Path, sources: Sources | None = None, folder: Path | None = None, *, confirmed: bool = False,
          with_devices: bool = False, running: Callable[[], str | None], now: float | None = None) -> dict:
    """Put a backup back in place. Without `confirmed` it only says what it would do.

    `running` answers whether the service is up (see service_running); a restore is refused while it is."""
    archive, sources = Path(archive), sources or Sources.default()
    folder = Path(folder or paths.backup_dir())
    manifest = verify(archive)
    trees = [t for t in TREES if t in manifest["folders"]]
    plan = {"file": str(archive), "created_at": manifest["created_at"], "files": len(manifest["files"]),
            "replaces": {t: str(sources.tree(t)) for t in trees}, "problems": manifest["problems"],
            "restored": False}
    if "data" not in trees:
        raise BackupError("That backup holds no data folder; nothing was restored.")
    for tree in trees:
        if hostos.is_link(sources.tree(tree)):
            raise BackupError(f"{sources.tree(tree)} is a link; a restore never replaces a link. Nothing was changed.")
    if not confirmed:
        return plan
    why = running()
    if why:
        raise BackupError(f"The service is running ({why}). Stop it first; nothing was changed.")
    _prepare_folder(folder, sources)
    with _exclusive(folder):
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
        stamp = f"{stamp}-{_random.token_hex(2)}"
        staging, aside = folder / f".restore-{stamp}", folder / f"before-restore-{stamp}"
        swapped: list[tuple[str, bool]] = []          # (tree, there was one before)
        try:
            extract(archive, staging)
            hostos.ensure_private_dir(aside)
            kept, held_back = _prepare_data(staging / "data", sources.data, aside / "held-back", with_devices)
            for tree in trees:
                target, had = sources.tree(tree), sources.tree(tree).exists()
                target.parent.mkdir(parents=True, exist_ok=True)
                if had:
                    shutil.move(target, aside / tree)
                swapped.append((tree, had))           # only once the earlier copy is safely aside
                shutil.move(staging / tree, target)
            for rel in DATA_LEFT_OUT:                 # never backed up, so the current ones stay in service
                old, new = aside / "data" / rel, sources.data / rel
                if _present(old) and not _present(new):
                    new.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    shutil.move(old, new)
            ledger = staging / EXTRAS[0]
            if ledger.is_file() and not _present(sources.spend_ledger):
                sources.spend_ledger.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(ledger, sources.spend_ledger)
            elif ledger.is_file():
                kept.append(EXTRAS[0])
            if (staging / "extra").is_dir():          # what was not put in place is left for the owner to read
                shutil.move(staging / "extra", aside / "from-backup-extra")
        except (OSError, shutil.Error) as exc:
            stuck = _roll_back(swapped, sources, aside)
            raise BackupError(f"The restore failed ({str(exc)[:200]}). " +
                              (f"Check these by hand, the earlier copies are in {aside}: {', '.join(stuck)}" if stuck
                               else "What was there before has been put back.")) from None
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return {**plan, "restored": True, "before": str(aside), "kept_current": kept, "held_back": held_back}


def _roll_back(swapped: list[tuple[str, bool]], sources: Sources, aside: Path) -> list[str]:
    """Undo the folder swaps after a failure. Returns the folders that could not be put back."""
    stuck = []
    for tree, had in reversed(swapped):
        target = sources.tree(tree)
        try:
            if tree == "data":                        # folders already moved across go home first
                for rel in DATA_LEFT_OUT:
                    if _present(target / rel) and not _present(aside / "data" / rel):
                        (aside / "data" / rel).parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(target / rel, aside / "data" / rel)
            if target.exists():
                shutil.move(target, aside / f"failed-{tree}")
            if had:
                shutil.move(aside / tree, target)
        except (OSError, shutil.Error):
            stuck.append(str(target))
    return stuck


# --- the schedule ------------------------------------------------------------------

def settings(cfg: dict) -> dict:
    section = cfg.get("daily_backup") or {}
    return {"enabled": section.get("enabled", False) is True, "hour": int(section.get("hour", DEFAULT_HOUR)),
            "keep": int(section.get("keep", DEFAULT_KEEP))}


def due(now: float, folder: Path, hour: int) -> bool:
    """Due = the hour has come and today has no backup. A machine that was off at that hour catches up."""
    local = time.localtime(now)
    return local.tm_hour >= hour and not (Path(folder) / f"tolkienai-{time.strftime('%Y%m%d', local)}.zip").exists()


class Scheduler:
    """The service's daily loop. `audit(event, **fields)` records each run."""

    def __init__(self, cfg: dict, audit: Callable[..., object] | None = None, *, folder: Path | None = None,
                 sources: Sources | None = None, clock: Callable[[], float] = time.time):
        self.settings = settings(cfg)
        self.audit = audit
        self.folder = Path(folder or paths.backup_dir())
        self.sources = sources or Sources.default()
        self.clock = clock
        self._retry_at = 0.0

    def tick(self) -> dict | None:
        """One look at the clock. Never raises: a failed backup must not take the service down."""
        now = self.clock()
        try:
            if not self.settings["enabled"] or now < self._retry_at or \
                    not due(now, self.folder, self.settings["hour"]):
                return None
            done = run(self.folder, self.sources, keep=self.settings["keep"], now=now)
        except Exception as exc:
            self._retry_at = now + RETRY_AFTER_FAILURE_S
            why = f"{exc.__class__.__name__}: {str(exc)[:300]}"
            log.error("daily_backup_failed", extra={"error": why})
            self._record("daily_backup_failed", error=why)
            return None
        level = log.warning if done["problems"] else log.info
        level("daily_backup_made", extra={"file": done["file"], "files": done["files"], "size": done["bytes"],
                                          "problems": done["problems"][:10], "removed": done["removed"]})
        self._record("daily_backup_made", file=done["file"], files=done["files"], bytes=done["bytes"],
                     problems=len(done["problems"]), removed=len(done["removed"]))
        return done

    def _record(self, event: str, **fields) -> None:
        if self.audit is None:
            return
        try:
            self.audit(event, **fields)
        except Exception as exc:
            log.error("daily_backup_audit_failed", extra={"error": exc.__class__.__name__})

    def serve(self, stop) -> None:
        while not stop.is_set():
            self.tick()
            stop.wait(CHECK_EVERY_S)
