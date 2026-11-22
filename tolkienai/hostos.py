"""The few places where Windows and Linux differ, in one module.

Everything here is standard library only (ctypes for the Win32 calls). On Linux
these functions do what the code always did; on Windows they use the native
mechanism: LockFile for cross-process locks, protected owner-only ACLs instead of
chmod, process creation times instead of /proc, retrying os.replace for the
sharing violations Windows raises when a reader has a file open.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Iterator

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import ctypes
    import ctypes.wintypes as wt
    import msvcrt

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)

    _k32.GetCurrentProcess.restype = wt.HANDLE
    _k32.OpenProcess.restype = wt.HANDLE
    _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    _k32.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
    _k32.LocalFree.argtypes = [ctypes.c_void_p]
    _k32.LocalFree.restype = ctypes.c_void_p
    _adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    _adv.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
                                         ctypes.POINTER(wt.DWORD)]
    _adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR, wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    _adv.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.BOOL),
                                               ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.BOOL)]
    _adv.SetNamedSecurityInfoW.argtypes = [wt.LPWSTR, ctypes.c_int, wt.DWORD, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    _adv.SetNamedSecurityInfoW.restype = wt.DWORD
    _k32.GetSystemWindowsDirectoryW.argtypes = [wt.LPWSTR, wt.UINT]
    _adv.GetNamedSecurityInfoW.argtypes = [wt.LPCWSTR, ctypes.c_int, wt.DWORD, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                           ctypes.POINTER(ctypes.c_void_p)]
    _adv.GetNamedSecurityInfoW.restype = wt.DWORD
    _adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR), ctypes.c_void_p]

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x4
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_TOKEN_QUERY = 0x8
_TOKEN_USER = 1


# --- cross-process file lock -------------------------------------------------

@contextlib.contextmanager
def file_lock(handle) -> Iterator[None]:
    """Hold an exclusive lock on an open file until the block ends (blocks until it can)."""
    if IS_WINDOWS:
        fd = handle.fileno()
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                handle.seek(0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def try_file_lock(handle) -> bool:
    """Non-blocking exclusive lock. True = held until unlock_file()/close."""
    if IS_WINDOWS:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def unlock_file(handle) -> None:
    if IS_WINDOWS:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_UN)


# --- atomic replace ------------------------------------------------------------

def replace_file(src, dst, attempts: int = 100) -> None:
    """os.replace, retrying the sharing violations Windows raises while a reader has `dst` open."""
    if not IS_WINDOWS:
        os.replace(src, dst)
        return
    for n in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if n == attempts - 1:
                raise
            time.sleep(0.02)


# --- owner-only permissions ----------------------------------------------------

def _current_user_sid() -> str:
    token = wt.HANDLE()
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wt.DWORD(0)
        _adv.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not _adv.GetTokenInformation(token, _TOKEN_USER, buf, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid_ptr = ctypes.c_void_p.from_buffer(buf).value      # TOKEN_USER.User.Sid is the first pointer
        out = wt.LPWSTR()
        if not _adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return out.value
        finally:
            _k32.LocalFree(ctypes.cast(out, ctypes.c_void_p))
    finally:
        _k32.CloseHandle(token)


_SID_CACHE: list[str] = []


def current_user_sid() -> str:
    if not _SID_CACHE:
        _SID_CACHE.append(_current_user_sid())
    return _SID_CACHE[0]


def restrict_to_owner(path, *, directory: bool | None = None, mode: int = 0o600) -> None:
    """Make `path` private to the current user.

    Linux: chmod. Windows: replace the ACL with a single protected entry for the
    current user (no inherited entries, nobody else — not Users, not Everyone).
    A directory's entry is inherited by what is created inside it afterwards.
    """
    path = os.fspath(path)
    if not IS_WINDOWS:
        os.chmod(path, mode)
        return
    if directory is None:
        directory = os.path.isdir(path)
    flags = "OICI" if directory else ""
    sddl = f"D:P(A;{flags};FA;;;{current_user_sid()})"
    psd = ctypes.c_void_p()
    if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(psd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present, defaulted, dacl = wt.BOOL(), wt.BOOL(), ctypes.c_void_p()
        if not _adv.GetSecurityDescriptorDacl(psd, ctypes.byref(present), ctypes.byref(dacl),
                                              ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        rc = _adv.SetNamedSecurityInfoW(path, _SE_FILE_OBJECT,
                                        _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
                                        None, None, dacl, None)
        if rc != 0:
            raise OSError(rc, f"could not restrict {path} to its owner (Win32 error {rc})")
    finally:
        _k32.LocalFree(psd)


def acl_report(path) -> dict:
    """What the ACL of `path` says: {'sddl', 'protected', 'trustees'}. Windows only (tests, `doctor`)."""
    if not IS_WINDOWS:
        st = os.stat(path)
        return {"mode": oct(st.st_mode & 0o777)}
    sd = ctypes.c_void_p()
    rc = _adv.GetNamedSecurityInfoW(os.fspath(path), _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION,
                                    None, None, None, None, ctypes.byref(sd))
    if rc != 0:
        raise OSError(rc, f"could not read the ACL of {path} (Win32 error {rc})")
    try:
        out = wt.LPWSTR()
        if not _adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, _DACL_SECURITY_INFORMATION,
                                                                         ctypes.byref(out), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            sddl = out.value
        finally:
            _k32.LocalFree(ctypes.cast(out, ctypes.c_void_p))
    finally:
        _k32.LocalFree(sd)
    flags = sddl.split("(", 1)[0]                      # e.g. "D:PAI" — P = protected, AI = auto-inherited
    aces = [ace.split(";") for ace in re.findall(r"\(([^)]*)\)", sddl)]
    return {"sddl": sddl, "protected": "P" in flags[2:], "aces": aces,
            "trustees": [a[5] for a in aces]}


def is_owner_only(path) -> bool:
    """True if only the current user can reach `path` (Linux: no group/other bits)."""
    report = acl_report(path)
    if not IS_WINDOWS:
        return int(report["mode"], 8) & 0o077 == 0
    return report["protected"] and bool(report["trustees"]) and set(report["trustees"]) == {current_user_sid()}


# Who may share a private file besides its owner without it counting as "readable by other users":
# the system itself and Administrators — the Windows counterpart of root reading a mode-600 file.
_SYSTEM_TRUSTEES = {"SY", "BA", "S-1-5-18", "S-1-5-32-544", "OW", "CO", "S-1-3-4", "S-1-3-0",
                    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}


def readable_by_others(path) -> list[str]:
    """Trustees OTHER than the owner, SYSTEM and Administrators that the ACL lets in. [] = private.
    Linux: ['group/other'] if any group/other permission bit is set."""
    if not IS_WINDOWS:
        return ["group/other"] if os.stat(path).st_mode & 0o077 else []
    mine = current_user_sid()
    out = []
    for ace in acl_report(path)["aces"]:
        kind, trustee = ace[0], ace[5]
        if kind in ("A", "OA") and trustee != mine and trustee not in _SYSTEM_TRUSTEES:
            out.append(trustee)
    return out


O_BINARY = getattr(os, "O_BINARY", 0)          # Windows opens files in text mode unless told otherwise
O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)        # Windows files are not inherited by default


def windows_dir() -> str:
    """The real Windows folder (asked of the OS, not read from an environment variable anyone can set)."""
    buf = ctypes.create_unicode_buffer(260)
    _k32.GetSystemWindowsDirectoryW(buf, 260)
    return buf.value


def file_owner_sid(path) -> str:
    """The SID string of the owner of `path` (Windows)."""
    owner, sd = ctypes.c_void_p(), ctypes.c_void_p()
    rc = _adv.GetNamedSecurityInfoW(os.fspath(path), _SE_FILE_OBJECT, 0x1, ctypes.byref(owner), None, None, None,
                                    ctypes.byref(sd))
    if rc != 0:
        raise OSError(rc, f"could not read the owner of {path} (Win32 error {rc})")
    try:
        out = wt.LPWSTR()
        if not _adv.ConvertSidToStringSidW(owner, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return out.value
        finally:
            _k32.LocalFree(ctypes.cast(out, ctypes.c_void_p))
    finally:
        _k32.LocalFree(sd)


_GRANTED: set[str] = set()


def grant_sandbox_folder(path) -> str | None:
    """Let sandboxed commands work in `path` (Windows). A sandboxed command runs under a restricted token,
    which must pass the access check TWICE: once as the user, and once as its restricting SIDs. The working
    folder therefore gets two explicit entries (Modify, inherited by what is created in it later, and applied
    to what is already there): one for the user — a folder whose only user access is the implicit OWNER RIGHTS
    (what Python's own mkdtemp creates) fails the first pass — and one for RESTRICTED, the SID only the
    sandbox carries. It is the only folder that gets the second. None = ready; a string = why not."""
    if not IS_WINDOWS:
        return None
    key = os.path.normcase(os.path.abspath(path))
    if key in _GRANTED:
        return None
    import subprocess
    icacls = windows_dir() + "\\System32\\icacls.exe"
    try:
        done = subprocess.run([icacls, os.path.abspath(path), "/grant", f"*{current_user_sid()}:(OI)(CI)(M)",
                               "*S-1-5-12:(OI)(CI)(M)", "/T", "/C", "/Q"],
                              capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"icacls did not run: {exc.__class__.__name__}"
    if done.returncode != 0:
        return "icacls refused: " + done.stderr.decode("utf-8", "replace").strip()[:200]
    # PowerShell opens every folder above its starting folder to canonicalise the path, and quietly starts in
    # C:\ if it cannot. So climb from the working folder's parent and let each folder that is not already
    # listable by the sandbox's token be LISTED (not what is inside it: no inheritance flags) — and stop at
    # the first one that is, because everything above it is too.
    current = os.path.dirname(os.path.abspath(path))
    for _ in range(16):
        up = os.path.dirname(current)
        if not current or up == current or _listable_by_sandbox(current):      # a drive root, or already open
            break
        try:
            subprocess.run([icacls, current, "/grant", f"*{current_user_sid()}:(RX)", "*S-1-5-12:(RX)", "/Q"],
                           capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            break                                       # best effort: cmd and most programs do not need it
        current = up
    _GRANTED.add(key)
    return None


# Trustees the restricted token passes the second access check as (see tools/sandbox_win.py).
_RESTRICTING_TRUSTEES = {"WD", "BU", "AU", "IU", "S-1-1-0", "S-1-5-32-545", "S-1-5-11", "S-1-5-4"}


def _listable_by_sandbox(path) -> bool:
    """True if an ACE already lets Users, Everyone, Authenticated Users or Interactive into this folder."""
    try:
        return any(ace[0] in ("A", "OA") and ace[5] in _RESTRICTING_TRUSTEES and ace[2]
                   for ace in acl_report(path)["aces"])
    except OSError:
        return False


def grant_sandbox_read(path) -> str | None:
    """Let sandboxed commands READ (not change) a folder and everything in it (Windows) — e.g. the checked-out
    copy of a code plugin they are about to run. Explicit entries beat the inherited deny that hides the
    TolkienAI home folder, so this reaches exactly this folder. None = ready; a string = why not."""
    if not IS_WINDOWS:
        return None
    import subprocess
    try:
        done = subprocess.run([windows_dir() + "\\System32\\icacls.exe", os.path.abspath(path), "/grant",
                               f"*{current_user_sid()}:(OI)(CI)(RX)", "*S-1-5-12:(OI)(CI)(RX)", "/T", "/C", "/Q"],
                              capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"icacls did not run: {exc.__class__.__name__}"
    if done.returncode != 0:
        return "icacls refused: " + done.stderr.decode("utf-8", "replace").strip()[:200]
    return None


_HIDDEN: set[str] = set()


def hide_from_sandbox(path) -> str | None:
    """Make an existing folder or file unreachable to sandboxed commands (Windows): an explicit DENY for
    RESTRICTED, the SID the sandbox's restricted token relies on. The Windows counterpart of mounting an
    empty folder over it. It touches no one else: the owner's own token never carries RESTRICTED.
    Not relying on default ACLs matters — some profiles give Everyone read access to the whole home folder."""
    if not IS_WINDOWS or not os.path.exists(path):
        return None
    key = os.path.normcase(os.path.abspath(path))
    if key in _HIDDEN:
        return None
    import subprocess
    flags = "(OI)(CI)" if os.path.isdir(path) else ""
    try:
        done = subprocess.run([windows_dir() + "\\System32\\icacls.exe", os.path.abspath(path), "/deny",
                               f"*S-1-5-12:{flags}(F)", "/Q"],
                              capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"icacls did not run: {exc.__class__.__name__}"
    if done.returncode != 0:
        return "icacls refused: " + done.stderr.decode("utf-8", "replace").strip()[:200]
    _HIDDEN.add(key)
    return None


def ensure_private_dir(path: Path) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    try:
        restrict_to_owner(path, directory=True, mode=0o700)
    except OSError:
        pass
    return path


# --- processes -------------------------------------------------------------------

def process_start(pid: int) -> str | None:
    """A process's start marker — tells a live process from a recycled pid. None = no such process."""
    if not IS_WINDOWS:
        try:
            with open(f"/proc/{pid}/stat", "rb") as handle:
                return handle.read().rsplit(b")", 1)[1].split()[19].decode()
        except (OSError, IndexError):
            return None
    if pid <= 0:
        return None
    handle = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        code = wt.DWORD()
        if not _k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return None
        created, a, b, c = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        if not _k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(a), ctypes.byref(b),
                                    ctypes.byref(c)):
            return None
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        _k32.CloseHandle(handle)


def clean_env(*path_dirs: str) -> dict[str, str]:
    """The minimal environment for a child program on Windows: what Windows programs need to start and to
    find the user's own sign-in folders — and nothing else (no API keys, no TolkienAI secrets)."""
    root = windir = windows_dir()
    keep = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "USERNAME", "USERDOMAIN",
            "COMPUTERNAME", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "TEMP", "TMP", "COMSPEC",
            "PATHEXT", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["SystemRoot"] = env["windir"] = windir
    env["PATH"] = ";".join([*path_dirs, root + "\\System32", root, root + "\\System32\\WindowsPowerShell\\v1.0"])
    return env


def is_link(path) -> bool:
    """True for a symbolic link AND, on Windows, for a junction or any other reparse point — the things the
    jails refuse to follow. (Python's own is_symlink()/islink() say False for a junction, and a junction can
    be made without any privilege.) False for a missing path, like is_symlink()."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return IS_WINDOWS and bool(getattr(st, "st_file_attributes", 0) & 0x400)


def new_group_kwargs() -> dict:
    """subprocess.Popen kwargs that put the child in a group of its own."""
    if IS_WINDOWS:
        import subprocess
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}
