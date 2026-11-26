"""Commands, on the STRICT leash.

Two pieces:

Allowlist — the approved exact command forms (policy/allowlist.v1.json, which
must match the table in docs/ALLOWLIST-APPROVED.md). A request matches only if
its tokens are exactly a form's tokens. Anything with a shell metacharacter,
an extra flag, a different argument or a different spelling does not match.
When a request matches, what runs is the form's own pinned executable and
arguments — never the text the brain sent.

CommandRunner — starts a command through the sandbox launcher only: no shell
for allowlisted forms, a clean environment with no secrets, a time limit, an
output cap per stream, and no fallback to running outside the sandbox.
"""

from __future__ import annotations

import json
import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import hostos, paths

# Anything here means "this is shell syntax", so the request cannot be an
# allowlisted form. Quotes and backslashes count: exact forms never need them.
SHELL_METACHARACTERS = frozenset(";|&<>()$`\\\"'{}[]*?~!#%^\n\r\t\x0b\x0c\x00")
_TABLE_ROW = re.compile(r"^\| ([LW]\d\d) \| `([^`]+)` \|", re.M)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

IS_WINDOWS = hostos.IS_WINDOWS
if IS_WINDOWS:
    _SYS32 = hostos.windows_dir() + "\\System32"
    PYTHON = sys.executable
    # Approved command lines run in PowerShell: it is the shell the Windows allowlist forms are written for.
    SHELL = _SYS32 + "\\WindowsPowerShell\\v1.0\\powershell.exe"
    SHELL_ARGV = ["powershell.exe", "-NoProfile", "-NonInteractive", "-NoLogo", "-Command"]
    CLEAN_PATH = _SYS32 + ";" + hostos.windows_dir()
else:
    PYTHON = "/usr/bin/python3"
    SHELL = "/bin/sh"
    SHELL_ARGV = ["sh", "-c"]
    CLEAN_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# Windows owners we trust to have installed a pinned executable: SYSTEM, Administrators, TrustedInstaller.
_TRUSTED_OWNERS = {"S-1-5-18", "S-1-5-32-544",
                   "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}


def shell_syntax_in(command: str) -> list[str]:
    """The shell metacharacters (and non-plain characters) present, for the audit trail."""
    found = []
    for ch in command:
        if ch in SHELL_METACHARACTERS or not (" " <= ch <= "~"):
            label = ch if " " < ch <= "~" else repr(ch).strip("'")
            if label not in found:
                found.append(label)
    return found


def clean_text(data: bytes) -> str:
    """Command output is untrusted data: decode it and neutralise control characters.
    Windows line endings (CR LF) are plain newlines, not control noise."""
    data = data.replace(b"\r\n", b"\n")
    return _CONTROL.sub("\ufffd", data.decode("utf-8", errors="replace"))


@dataclass
class Form:
    id: str
    command: str
    tokens: list[str]
    exe: str
    net: str
    purpose: str
    run_argv: list[str] | None = None   # what is actually run, when it differs from the command's own words
                                        # (a PowerShell cmdlet is run as `powershell.exe -Command <cmdlet>`)

    @property
    def argv(self) -> list[str]:
        return list(self.run_argv) if self.run_argv else list(self.tokens)


def _root_owned(uid: int) -> bool:
    """Owned by root. One more case counts (Slice B): inside a user namespace
    that maps neither root nor the kernel's stand-in id — the builder jail,
    where a build's tests are run — the machine's root-owned files show up
    under that stand-in id. A process in there can no more write such a file
    than a root-owned one. Outside a user namespace nothing changes: root is id 0."""
    if uid == 0:
        return True
    try:
        with open("/proc/self/uid_map") as handle:
            rows = [tuple(int(n) for n in line.split()) for line in handle if line.strip()]
        with open("/proc/sys/kernel/overflowuid") as handle:
            stand_in = int(handle.read())
    except (OSError, ValueError):
        return False
    mapped = lambda ident: any(len(r) == 3 and r[0] <= ident < r[0] + r[2] for r in rows)   # noqa: E731
    return bool(rows) and uid == stand_in and not mapped(0) and not mapped(stand_in)


def _vet_windows_executable(path: str) -> str | None:
    """A pinned Windows executable must be a real file inside the Windows folder (admin-only to change),
    owned by SYSTEM, Administrators or TrustedInstaller — not a link someone could repoint."""
    try:
        real = os.path.realpath(path, strict=True)
    except OSError:
        return "not found"
    if not os.path.isfile(real):
        return "not an executable file"
    win = os.path.normcase(hostos.windows_dir()).rstrip("\\") + "\\"
    if not os.path.normcase(real).startswith(win) or os.path.normcase(real) != os.path.normcase(path):
        return "is not directly inside the Windows folder"
    try:
        owner = hostos.file_owner_sid(real)
    except OSError:
        return "its owner could not be read"
    if owner not in _TRUSTED_OWNERS:
        return f"is owned by {owner}, not by the system"
    return None


def vet_executable(path: str) -> str | None:
    """Return a problem description, or None if the pinned executable is trustworthy:
    an absolute path to a root-owned file nobody else can write, in such folders."""
    if not os.path.isabs(path):
        return "not an absolute path"
    if IS_WINDOWS:
        return _vet_windows_executable(path)
    try:
        real = os.path.realpath(path, strict=True)
        st = os.stat(real)
    except OSError:
        return "not found"
    if not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        return "not an executable file"
    probe = real
    while True:
        st = os.stat(probe)
        if not _root_owned(st.st_uid) or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not st.st_mode & stat.S_ISVTX:
            return f"{probe} is not root-owned or is writable by others"
        if probe == "/":
            return None
        probe = os.path.dirname(probe)


def _expand_exe(exe: str) -> str:
    """A policy entry may start with %SystemRoot%, which is the OS's own answer, never the environment's."""
    if IS_WINDOWS and exe.lower().startswith("%systemroot%"):
        return hostos.windows_dir() + exe[len("%SystemRoot%"):]
    return exe


class Allowlist:
    def __init__(self, policy_file: Path | None = None, source_doc: Path | None = None,
                 platform: str | None = None):
        self.file = Path(policy_file) if policy_file else paths.ALLOWLIST_FILE
        self.doc = Path(source_doc) if source_doc else paths.ALLOWLIST_DOC
        self.platform = platform or ("linux" if sys.platform.startswith("linux")
                                     else "windows" if IS_WINDOWS else sys.platform)
        self.version = "unavailable"
        self.problem: str | None = None  # set = fail closed: nothing is allowlisted
        self.forms: list[Form] = []
        self.unusable: dict[str, str] = {}  # form id -> why it cannot run here
        self.recorded = 0
        # Forms the owner switched off in Settings > Safety (0.6.0 feature set): they no longer run without asking.
        # Only ever a subset of the approved forms; nothing can be added this way.
        self.switched_off: set[str] = set()
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
            doc_rows = dict(_TABLE_ROW.findall(self.doc.read_text(encoding="utf-8")))
            if data.get("policy") != "STRICT":
                raise ValueError("policy file is not STRICT")
            file_rows = {f["id"]: f["command"] for f in data["forms"]}
            if file_rows != doc_rows or len(file_rows) != len(data["forms"]):
                raise ValueError(f"{self.file.name} does not match the approved table in {self.doc.name}")
            self.version = str(data["version"])
            self.recorded = len(file_rows)
            forms = []
            for f in data["forms"]:
                if f["platform"] != self.platform:
                    continue
                f = dict(f, exe=_expand_exe(f.get("exe", "")))
                if f.get("net") not in ("none", "host-view"):
                    raise ValueError(f"{f['id']}: net must be 'none' or 'host-view'")
                if shell_syntax_in(f["command"]):
                    raise ValueError(f"{f['id']}: an allowlisted form may not contain shell syntax")
                trouble = vet_executable(f.get("exe", ""))
                if trouble:
                    self.unusable[f["id"]] = f"{f.get('exe')}: {trouble}"
                    continue
                run_argv = f.get("argv")
                if run_argv is not None and not (isinstance(run_argv, list)
                                                 and all(isinstance(a, str) for a in run_argv)):
                    raise ValueError(f"{f['id']}: argv must be a list of strings")
                forms.append(Form(id=f["id"], command=f["command"], tokens=f["command"].split(" "),
                                  exe=f["exe"], net=f["net"], purpose=f.get("purpose", ""), run_argv=run_argv))
            self.forms = forms
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.forms = []
            self.problem = f"allowlist unavailable ({exc}); every command needs approval"

    def match(self, command: str) -> Form | None:
        """Exact-token match only. No prefixes, no patterns, no 'close enough'."""
        if not isinstance(command, str) or shell_syntax_in(command):
            return None
        tokens = [t for t in command.split(" ") if t]
        for form in self.forms:
            if tokens == form.tokens and form.id not in self.switched_off:
                return form
        return None


@dataclass
class Outcome:
    ran: bool                      # False = the command never started
    problem: str = ""              # why it did not run / how it ended badly
    exit_code: int | None = None
    timed_out: bool = False
    stdout: bytes = b""
    stderr: bytes = b""
    stdout_bytes: int = 0          # total produced, even if cut
    stderr_bytes: int = 0
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    started_utc: str = ""
    ended_utc: str = ""
    seconds: float = 0.0
    argv: list[str] = field(default_factory=list)


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class CommandRunner:
    def __init__(self, sandbox_cfg: dict, cwd: Path, hidden: list[Path] | None = None):
        self.timeout_s = min(float(sandbox_cfg.get("timeout_s", 30)), 30.0)
        self.max_bytes = min(int(sandbox_cfg.get("max_output_bytes_per_stream", 1048576)), 1048576)
        self.cwd = Path(cwd)
        home = Path.home()
        self.hidden = hidden if hidden is not None else [
            paths.home_dir(), paths.backup_dir(), home / ".ssh", home / ".gnupg", home / ".hermes"]

    def effects(self) -> str:
        if IS_WINDOWS:
            # What the Windows sandbox really does (no network cut-off yet: say so, never claim it).
            return (f"in a sandbox: Job Object + restricted token (no privileges, secrets and sign-in folders "
                    f"unreachable), the network is NOT cut off, folder {self.cwd}, "
                    f"{int(self.timeout_s)} s limit, runs once")
        return (f"in a sandbox: no network, secrets and sign-in folders hidden, folder {self.cwd}, "
                f"{int(self.timeout_s)} s limit, runs once")

    def run_form(self, form: Form) -> Outcome:
        return self._run(form.exe, form.argv, form.net)

    def run_shell_line(self, line: str) -> Outcome:
        """An owner-approved command line, run exactly as written, still sandboxed."""
        return self._run(SHELL, [*SHELL_ARGV, line], "none")

    def run_argv(self, exe: str, argv: list[str]) -> Outcome:
        """An owner-approved program run (a Git code plugin's tool): exact argv, no shell, no network,
        still sandboxed."""
        return self._run(exe, list(argv), "none")

    def _run(self, exe: str, argv: list[str], net: str) -> Outcome:
        out = Outcome(ran=False, argv=list(argv), started_utc=_utc())
        if IS_WINDOWS:
            return self._run_windows(out, exe, argv, net)
        if not paths.SANDBOX_HELPER.is_file() or not self.cwd.is_dir():
            out.problem = "sandbox unavailable (launcher or working folder missing); nothing ran"
            out.ended_utc = _utc()
            return out
        status_r, status_w = os.pipe()
        cmd = [PYTHON, "-I", str(paths.SANDBOX_HELPER), "--status-fd", str(status_w),
               "--net", net, "--cwd", str(self.cwd)]
        for path in self.hidden:
            cmd += ["--mask", str(path)]
        cmd += ["--", exe, *argv]
        env = {"PATH": CLEAN_PATH, "HOME": str(Path.home()), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
               "TERM": "dumb"}
        started = time.monotonic()
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env, cwd="/", close_fds=True,
                                    pass_fds=(status_w,), start_new_session=True)
        except OSError as exc:
            os.close(status_r)
            os.close(status_w)
            out.problem = f"sandbox launcher could not start ({exc.strerror}); nothing ran"
            out.ended_utc = _utc()
            return out
        os.close(status_w)

        chunks = {"stdout": [], "stderr": []}
        totals = {"stdout": 0, "stderr": 0}
        status = b""
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
        sel.register(proc.stderr, selectors.EVENT_READ, "stderr")
        sel.register(status_r, selectors.EVENT_READ, "status")
        deadline = started + self.timeout_s
        while sel.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                out.timed_out = True
                break
            for key, _ in sel.select(timeout=left):
                fd = key.fileobj if isinstance(key.fileobj, int) else key.fileobj.fileno()
                data = os.read(fd, 65536)
                if not data:
                    sel.unregister(key.fileobj)
                    continue
                if key.data == "status":
                    status += data[:500]
                    continue
                room = self.max_bytes - sum(len(c) for c in chunks[key.data])
                if room > 0:
                    chunks[key.data].append(data[:room])
                totals[key.data] += len(data)
        sel.close()
        os.close(status_r)
        if not out.timed_out:
            # Its output closed, so it is finishing. Many tools close stdout and stderr a moment
            # BEFORE they exit; killing in that gap would report a clean run as exit -9. Give it
            # a short, bounded moment to exit on its own — the kill below still happens.
            try:
                proc.wait(timeout=max(0.0, min(2.0, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the whole group: no stragglers left behind
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        proc.stdout.close()
        proc.stderr.close()

        out.seconds = round(time.monotonic() - started, 3)
        out.ended_utc = _utc()
        out.stdout, out.stderr = b"".join(chunks["stdout"]), b"".join(chunks["stderr"])
        out.stdout_bytes, out.stderr_bytes = totals["stdout"], totals["stderr"]
        out.stdout_truncated = totals["stdout"] > len(out.stdout)
        out.stderr_truncated = totals["stderr"] > len(out.stderr)
        note = status.decode("utf-8", errors="replace")
        if not note.startswith("ok"):
            # The sandbox was not established. No host fallback: report and stop.
            out.stdout = out.stderr = b""
            out.problem = "sandbox could not be set up; nothing ran" + (f" ({note[:200]})" if note else "")
            return out
        if "exec-failed" in note:
            out.problem = "the command could not be started:" + note.split("exec-failed:", 1)[1][:200]
            return out
        out.ran = True
        out.exit_code = proc.returncode
        if out.timed_out:
            out.problem = f"stopped after the {int(self.timeout_s)} s limit"
        return out


    # -- Windows ----------------------------------------------------------------
    def _run_windows(self, out: Outcome, exe: str, argv: list[str], net: str) -> Outcome:
        """The same contract as the Linux path, through sandbox_win.py: the launcher puts itself in a Job
        Object (everything it starts dies with it) and starts the command under a restricted token."""
        import msvcrt
        import threading
        helper = paths.SANDBOX_HELPER_WIN
        if not helper.is_file() or not self.cwd.is_dir():
            out.problem = "sandbox unavailable (launcher or working folder missing); nothing ran"
            out.ended_utc = _utc()
            return out
        problem = hostos.grant_sandbox_folder(self.cwd)
        for hidden in self.hidden:                      # no host fallback: a folder that cannot be hidden = nothing runs
            problem = problem or hostos.hide_from_sandbox(hidden)
        if problem:
            out.problem = f"sandbox could not prepare its folders ({problem}); nothing ran"
            out.ended_utc = _utc()
            return out
        status_r, status_w = os.pipe()
        w_handle = msvcrt.get_osfhandle(status_w)
        os.set_handle_inheritable(w_handle, True)
        cmd = [PYTHON, "-I", str(helper), "--status-fd", str(w_handle), "--net", net, "--cwd", str(self.cwd),
               "--", exe, *argv]
        root = hostos.windows_dir()
        env = {"SystemRoot": root, "windir": root, "PATH": CLEAN_PATH, "TEMP": root + "\\Temp",
               "TMP": root + "\\Temp"}
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [w_handle]})
        started = time.monotonic()
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env, cwd=root, close_fds=True, startupinfo=startup,
                                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError as exc:
            os.close(status_r)
            os.close(status_w)
            out.problem = f"sandbox launcher could not start ({exc.strerror}); nothing ran"
            out.ended_utc = _utc()
            return out
        os.close(status_w)

        chunks = {"stdout": [], "stderr": []}
        totals = {"stdout": 0, "stderr": 0}
        status = bytearray()
        lock = threading.Lock()

        def pump(read, key):
            kept = 0
            while True:
                try:
                    data = read(65536)
                except (OSError, ValueError):
                    return
                if not data:
                    return
                with lock:
                    if key == "status":
                        status.extend(data[:500])
                        continue
                    room = self.max_bytes - kept
                    if room > 0:
                        chunks[key].append(data[:room])
                        kept += min(len(data), room)
                    totals[key] += len(data)

        readers = [threading.Thread(target=pump, args=(lambda n: os.read(status_r, n), "status"), daemon=True),
                   threading.Thread(target=pump, args=(lambda n: os.read(proc.stdout.fileno(), n), "stdout"),
                                    daemon=True),
                   threading.Thread(target=pump, args=(lambda n: os.read(proc.stderr.fileno(), n), "stderr"),
                                    daemon=True)]
        for r in readers:
            r.start()
        try:
            proc.wait(timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            out.timed_out = True
        finally:
            # Killing the launcher closes its Job Object, and the job kills every process still in it:
            # the whole tree, no stragglers. (A no-op when everything already ended.)
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for r in readers:
            r.join(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        try:
            os.close(status_r)
        except OSError:
            pass

        out.seconds = round(time.monotonic() - started, 3)
        out.ended_utc = _utc()
        out.stdout, out.stderr = b"".join(chunks["stdout"]), b"".join(chunks["stderr"])
        out.stdout_bytes, out.stderr_bytes = totals["stdout"], totals["stderr"]
        out.stdout_truncated = totals["stdout"] > len(out.stdout)
        out.stderr_truncated = totals["stderr"] > len(out.stderr)
        note = bytes(status).decode("utf-8", errors="replace")
        if not note.startswith("ok"):
            out.stdout = out.stderr = b""
            out.problem = "sandbox could not be set up; nothing ran" + (f" ({note[:200]})" if note else "")
            return out
        if "exec-failed" in note:
            out.problem = "the command could not be started:" + note.split("exec-failed:", 1)[1][:200]
            return out
        out.ran = True
        out.exit_code = proc.returncode
        if out.timed_out:
            out.problem = f"stopped after the {int(self.timeout_s)} s limit"
        return out
