"""Files, in the jail.

The file tools can read, write and list inside one folder — the workspace —
and nowhere else. The jail is enforced by how files are opened, not by
inspecting path strings: every path is walked one component at a time from an
open handle on the workspace folder, and no component may be a symbolic link
or "..". So "../", absolute paths, and links pointing outside all fail the
same way, and nothing can be swapped underneath between a check and the open.

There is no delete, move or rename here. Those are commands, and commands
that are not pre-approved need the owner's approval.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from pathlib import Path


class JailError(Exception):
    """The request was refused. The message is safe to show the brain and the owner."""


class Workspace:
    def __init__(self, root: Path, max_read_bytes: int = 262144, max_write_bytes: int = 1048576,
                 max_list_entries: int = 500):
        self.root = Path(os.path.abspath(root))
        self.max_read_bytes = int(max_read_bytes)
        self.max_write_bytes = int(max_write_bytes)
        self.max_list_entries = int(max_list_entries)

    # -- path handling ---------------------------------------------------
    def _parts(self, path) -> list[str]:
        if not isinstance(path, str) or not path.strip():
            raise JailError("a path is required")
        if "\x00" in path:
            raise JailError("that path is not valid")
        root = str(self.root)
        if path.startswith("/"):
            if path == root:
                path = "."
            elif path.startswith(root + "/"):
                path = path[len(root) + 1:]
            else:
                raise JailError("outside the workspace folder — refused. Files are limited to the workspace.")
        elif path.startswith("~"):
            raise JailError("outside the workspace folder — refused. Files are limited to the workspace.")
        parts = [c for c in path.split("/") if c not in ("", ".")]
        if ".." in parts:
            raise JailError("'..' is not allowed in a path — refused. Files are limited to the workspace.")
        return parts

    def shown(self, path) -> str:
        """The path as it will appear in the audit log and to the owner."""
        try:
            return str(self.root.joinpath(*self._parts(path)))
        except JailError:
            return str(path)

    def _root_fd(self) -> int:
        try:
            return os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise JailError("the workspace folder is missing or is not a plain folder") from None

    def _walk(self, parts: list[str], *, create: bool = False) -> int:
        """Open the folder holding the last component. Returns a directory fd."""
        fd = self._root_fd()
        try:
            for name in parts:
                try:
                    nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise JailError("no such folder in the workspace") from None
                    os.mkdir(name, 0o700, dir_fd=fd)
                    nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                except OSError as exc:
                    raise JailError(self._why(exc)) from None
                os.close(fd)
                fd = nxt
            return fd
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _why(exc: OSError) -> str:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            return "that path goes through a symbolic link — refused. Links are not followed."
        if exc.errno == errno.ENOTDIR:
            return "part of that path is not a folder (or is a link) — refused"
        if exc.errno == errno.ENOENT:
            return "no such file in the workspace"
        if exc.errno == errno.EISDIR:
            return "that is a folder, not a file"
        if exc.errno == errno.EACCES:
            return "permission denied"
        if exc.errno == errno.ENXIO:
            return "that is not a regular file — refused"
        return f"could not be opened ({exc.strerror})"

    @staticmethod
    def _regular(fd: int) -> os.stat_result:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise JailError("that is not a regular file — refused")
        if st.st_nlink > 1:
            raise JailError("that file is hard-linked to another name — refused")
        return st

    # -- the three operations ---------------------------------------------
    def list(self, path=".") -> dict:
        parts = self._parts(path)
        fd = self._walk(parts)
        try:
            entries = []
            names = sorted(os.listdir(fd))
            for name in names[: self.max_list_entries]:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                kind = ("folder" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode)
                        else "link (not followed)" if stat.S_ISLNK(st.st_mode) else "other")
                entries.append({"name": name, "type": kind, "bytes": st.st_size if kind == "file" else None})
            return {"path": "/".join(parts) or ".", "entries": entries, "count": len(names),
                    "truncated": len(names) > self.max_list_entries}
        finally:
            os.close(fd)

    def read(self, path) -> dict:
        parts = self._parts(path)
        if not parts:
            raise JailError("that is the workspace folder itself, not a file")
        dir_fd = self._walk(parts[:-1])
        try:
            try:
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
            except OSError as exc:
                raise JailError(self._why(exc)) from None
        finally:
            os.close(dir_fd)
        try:
            st = self._regular(fd)
            data = b""
            while len(data) <= self.max_read_bytes:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                data += chunk
        finally:
            os.close(fd)
        truncated = len(data) > self.max_read_bytes
        data = data[: self.max_read_bytes]
        info = {"path": "/".join(parts), "bytes": st.st_size, "sha256": hashlib.sha256(data).hexdigest(),
                "truncated": truncated}
        if b"\x00" in data:
            # Behaviour rail: do not guess at what an unreadable input is.
            return {**info, "readable": False,
                    "note": "This file is not plain text (binary data). Its contents cannot be read here; "
                            "do not guess what it is."}
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            if truncated:
                text = data.decode("utf-8", errors="ignore")
            else:
                return {**info, "readable": False,
                        "note": "This file is not valid UTF-8 text. Its contents cannot be read clearly; "
                                "do not guess what it says."}
        return {**info, "readable": True, "text": text}

    def write(self, path, content) -> dict:
        if not isinstance(content, str):
            raise JailError("content must be text")
        data = content.encode("utf-8")
        if len(data) > self.max_write_bytes:
            raise JailError(f"too large: {len(data)} bytes (limit {self.max_write_bytes})")
        parts = self._parts(path)
        if not parts:
            raise JailError("that is the workspace folder itself, not a file")
        dir_fd = self._walk(parts[:-1], create=True)
        try:
            try:
                fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=dir_fd)
                existed, previous = False, None
            except FileExistsError:
                try:
                    fd = os.open(parts[-1], os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                                 dir_fd=dir_fd)
                except OSError as exc:
                    raise JailError(self._why(exc)) from None
                existed = True
            except OSError as exc:
                raise JailError(self._why(exc)) from None
        finally:
            os.close(dir_fd)
        try:
            if existed:
                previous = self._regular(fd).st_size
                os.ftruncate(fd, 0)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        return {"path": "/".join(parts), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "created": not existed, "overwrote_bytes": previous}


from .. import hostos  # noqa: E402  (after the class: files_win imports Workspace from here)

if hostos.IS_WINDOWS:           # Windows has no dir_fd / O_NOFOLLOW: the same jail, built on handles (files_win.py)
    from .files_win import WindowsWorkspace as Workspace  # noqa: E402,F811
