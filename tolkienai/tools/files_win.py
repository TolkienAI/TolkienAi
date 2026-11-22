"""The file jail on Windows.

Windows has no openat()/O_NOFOLLOW, so the jail is enforced a different way with the same promise: every
path is walked one component at a time from an open handle on the workspace, and nothing may be a link,
a junction, a drive letter, a data stream or a device name.

* Each folder on the way is opened by handle WITHOUT delete-sharing and kept open until the operation is
  done, so none of them can be renamed, replaced or swapped for a link underneath it (Windows refuses to
  rename a folder that holds open handles). That is what the directory file descriptors do on Linux.
* Every handle is asked for its FINAL path (GetFinalPathNameByHandle) and that must equal the path the
  walk built: a symlink, a junction or an 8.3 short name resolves to something else and is refused.
* Reparse points are refused outright; hard-linked files are refused, as on Linux.
* Names Windows treats specially (CON, NUL, COM1, "file.txt:stream", trailing dots/spaces, drive-relative
  "C:x") are refused before anything is opened.

Imported by files.py on Windows only.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import errno
import hashlib
import msvcrt
import os
import re
import stat

from .. import hostos
from .files import JailError, Workspace as _Workspace

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = wt.HANDLE
_k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE]
_k32.GetFinalPathNameByHandleW.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]

_INVALID = wt.HANDLE(-1).value
_REPARSE = 0x400
_DIRECTORY = 0x10
_RESERVED = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$",
                       re.I)
_OUTSIDE = "outside the workspace folder — refused. Files are limited to the workspace."


def _final_path(fd: int) -> str:
    buf = ctypes.create_unicode_buffer(2048)
    n = _k32.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(fd), buf, 2048, 0)
    if n == 0 or n >= 2048:
        raise OSError(errno.ENAMETOOLONG, "path too long")
    text = buf.value
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _same(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def _open_dir(path: str) -> int:
    """A directory fd that does not follow a link at `path` and does not allow the folder to be removed
    or renamed while it is open. Raises FileNotFoundError / OSError."""
    handle = _k32.CreateFileW("\\\\?\\" + path, 0x1 | 0x80, 0x3, None, 3,          # LIST_DIRECTORY|READ_ATTRIBUTES; share R+W
                              0x02000000 | 0x00200000, None)                      # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
    if handle == _INVALID or handle is None:
        code = ctypes.get_last_error()
        if code in (2, 3):
            raise FileNotFoundError(errno.ENOENT, "not found", path)
        if code == 5:
            raise PermissionError(errno.EACCES, "denied", path)
        raise OSError(errno.EIO, f"Win32 error {code}", path)
    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    try:
        attrs = os.fstat(fd).st_file_attributes
    except OSError:
        os.close(fd)
        raise
    if attrs & _REPARSE:
        os.close(fd)
        raise OSError(errno.ELOOP, "link", path)
    if not attrs & _DIRECTORY:
        os.close(fd)
        raise NotADirectoryError(errno.ENOTDIR, "not a folder", path)
    return fd


class WindowsWorkspace(_Workspace):
    # -- path handling ---------------------------------------------------
    def _parts(self, path) -> list[str]:
        if not isinstance(path, str) or not path.strip():
            raise JailError("a path is required")
        if "\x00" in path:
            raise JailError("that path is not valid")
        text = path.replace("\\", "/")
        root = str(self.root).replace("\\", "/")
        if text.lower() == root.lower():
            text = "."
        elif text.lower().startswith(root.lower() + "/"):
            text = text[len(root) + 1:]
        elif text.startswith("/") or text.startswith("~") or re.match(r"^[A-Za-z]:", text):
            raise JailError(_OUTSIDE)
        parts = [c for c in text.split("/") if c not in ("", ".")]
        if ".." in parts:
            raise JailError("'..' is not allowed in a path — refused. Files are limited to the workspace.")
        for name in parts:
            if ":" in name:
                raise JailError("that path is not valid here (drive letters and data streams are refused)")
            if name != name.rstrip(" ."):
                raise JailError("names ending in a dot or a space are refused")
            if _RESERVED.match(name):
                raise JailError("that name is reserved by Windows — refused")
            if any(ch in '<>"|?*' or ord(ch) < 32 for ch in name):
                raise JailError("that path is not valid")
        return parts

    @staticmethod
    def _why(exc: OSError) -> str:
        if isinstance(exc, NotADirectoryError) or exc.errno == errno.ENOTDIR:
            return "part of that path is not a folder (or is a link) — refused"
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            return "that path goes through a symbolic link — refused. Links are not followed."
        if isinstance(exc, FileNotFoundError) or exc.errno == errno.ENOENT:
            return "no such file in the workspace"
        if isinstance(exc, IsADirectoryError) or exc.errno == errno.EISDIR:
            return "that is a folder, not a file"
        if isinstance(exc, PermissionError) or exc.errno == errno.EACCES:
            return "permission denied"
        return f"could not be opened ({exc.strerror})"

    def _root_real(self) -> str:
        return os.path.realpath(self.root)

    def _walk(self, parts: list[str], *, create: bool = False) -> tuple[str, list[int]]:
        """Open every folder from the workspace down to the one holding the last component and keep the
        handles open. Returns (that folder's real path, the open fds — close them when done)."""
        fds: list[int] = []
        try:
            cur = self._root_real()
            try:
                fd = _open_dir(cur)
            except OSError:
                raise JailError("the workspace folder is missing or is not a plain folder") from None
            fds.append(fd)
            if not _same(_final_path(fd), cur):
                raise JailError("the workspace folder is missing or is not a plain folder")
            for name in parts:
                nxt = cur + "\\" + name
                try:
                    fd = _open_dir(nxt)
                except FileNotFoundError:
                    if not create:
                        raise JailError("no such folder in the workspace") from None
                    try:
                        os.mkdir(nxt)
                        fd = _open_dir(nxt)
                    except OSError as exc:
                        raise JailError(self._why(exc)) from None
                except OSError as exc:
                    raise JailError(self._why(exc)) from None
                fds.append(fd)
                final = _final_path(fd)
                if not _same(final, nxt):           # a link, a junction or a short name resolved elsewhere
                    raise JailError("that path goes through a symbolic link — refused. Links are not followed.")
                cur = final
            return cur, fds
        except BaseException:
            for fd in fds:
                os.close(fd)
            raise

    def _open_file(self, path: str, flags: int, *, mode: int = 0o600) -> int:
        fd = os.open(path, flags | hostos.O_BINARY, mode)
        try:
            if not _same(_final_path(fd), path) or os.fstat(fd).st_file_attributes & _REPARSE:
                raise JailError("that path goes through a symbolic link — refused. Links are not followed.")
        except BaseException:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def _close_all(fds) -> None:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass

    # -- the three operations ---------------------------------------------
    def list(self, path=".") -> dict:
        parts = self._parts(path)
        here, fds = self._walk(parts)
        try:
            entries = []
            names = sorted(os.listdir(here))
            for name in names[: self.max_list_entries]:
                st = os.stat(here + "\\" + name, follow_symlinks=False)
                if st.st_file_attributes & _REPARSE:
                    kind = "link (not followed)"
                elif stat.S_ISDIR(st.st_mode):
                    kind = "folder"
                elif stat.S_ISREG(st.st_mode):
                    kind = "file"
                else:
                    kind = "other"
                entries.append({"name": name, "type": kind, "bytes": st.st_size if kind == "file" else None})
            return {"path": "/".join(parts) or ".", "entries": entries, "count": len(names),
                    "truncated": len(names) > self.max_list_entries}
        finally:
            self._close_all(fds)

    def read(self, path) -> dict:
        parts = self._parts(path)
        if not parts:
            raise JailError("that is the workspace folder itself, not a file")
        here, fds = self._walk(parts[:-1])
        try:
            try:
                fd = self._open_file(here + "\\" + parts[-1], os.O_RDONLY)
            except OSError as exc:
                raise JailError(self._why(exc)) from None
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
        finally:
            self._close_all(fds)
        truncated = len(data) > self.max_read_bytes
        data = data[: self.max_read_bytes]
        info = {"path": "/".join(parts), "bytes": st.st_size, "sha256": hashlib.sha256(data).hexdigest(),
                "truncated": truncated}
        if b"\x00" in data:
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
        here, fds = self._walk(parts[:-1], create=True)
        try:
            target = here + "\\" + parts[-1]
            previous = None
            try:
                fd = self._open_file(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                existed = False
            except FileExistsError:
                try:
                    fd = self._open_file(target, os.O_WRONLY)
                except OSError as exc:
                    raise JailError(self._why(exc)) from None
                existed = True
            except OSError as exc:
                raise JailError(self._why(exc)) from None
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
        finally:
            self._close_all(fds)
        return {"path": "/".join(parts), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "created": not existed, "overwrote_bytes": previous}
