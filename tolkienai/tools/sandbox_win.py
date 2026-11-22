"""Sandbox launcher for Windows: the only way TolkienAI starts a command here.

Run as its own tiny process (python -I sandbox_win.py ...), the Windows
counterpart of sandbox_exec.py. Before the command starts it:
  * puts ITSELF in a Job Object — so the command and everything it starts are
    in the job from their first instruction, with no window in which a child
    could escape. The job kills every process in it when the launcher goes away
    (the runner's kill, a timeout, a crash), limits the number of processes and
    the memory, and blocks the desktop/clipboard/system-settings calls;
  * starts the command under a RESTRICTED TOKEN made from this process's own:
    every privilege dropped, Administrators turned into a deny-only group, and
    a restricting-SID list of Users, Everyone, Authenticated Users, Interactive,
    the logon session and RESTRICTED.
    A restricted token must pass the access check twice, so a file is readable
    only if its ACL ALSO names one of those. System files do (Users); the
    owner-only folders (secrets, sign-ins, the approval queue, the audit log:
    hostos.restrict_to_owner) do not; and the runner puts an explicit DENY for
    RESTRICTED on every listed folder (hostos.hide_from_sandbox) because some
    profiles hand Everyone read access to the whole home folder. That is what
    "hide the listed folders" means here;
  * switches to the given working directory and starts the command directly —
    no shell unless the command itself is one.
If any step fails it exits without running the command. There is no fallback
to running unsandboxed. Standard library only.

What Windows cannot do from an unprivileged process, and this launcher does NOT
claim: an empty network namespace. `--net none` is accepted and recorded, but
the command is not cut off from the network (that needs AppContainer or a
firewall rule, i.e. a later slice). The status line says so ("net-not-enforced").
"""

import ctypes
import ctypes.wintypes as wt
import msvcrt
import os
import subprocess
import sys

SETUP_FAILED = 125
INVALID_HANDLE = wt.HANDLE(-1).value

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
adv = ctypes.WinDLL("advapi32", use_last_error=True)

k32.GetCurrentProcess.restype = wt.HANDLE
k32.CreateJobObjectW.restype = wt.HANDLE
k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
k32.GetStdHandle.restype = wt.HANDLE
k32.SetHandleInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD]
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
k32.CloseHandle.argtypes = [wt.HANDLE]
adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
adv.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
adv.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
adv.CreateRestrictedToken.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p,
                                      wt.DWORD, ctypes.c_void_p, ctypes.POINTER(wt.HANDLE)]
adv.SetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
adv.CreateProcessAsUserW.argtypes = [wt.HANDLE, wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL,
                                     wt.DWORD, ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]


class BASIC_LIMITS(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]


class EXTENDED_LIMITS(ctypes.Structure):
    _fields_ = [("Basic", BASIC_LIMITS), ("Io", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wt.DWORD)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
                ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
                ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
                ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
                ("hStdError", wt.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE), ("dwProcessId", wt.DWORD),
                ("dwThreadId", wt.DWORD)]


def _check(ok, what):
    if not ok:
        raise OSError(ctypes.get_last_error(), what)


def make_job(max_processes=32, memory_bytes=1 << 30):
    job = k32.CreateJobObjectW(None, None)
    _check(job, "CreateJobObject")
    limits = EXTENDED_LIMITS()
    limits.Basic.LimitFlags = 0x2000 | 0x8 | 0x200 | 0x400     # kill-on-close, process count, job memory, no WER
    limits.Basic.ActiveProcessLimit = max_processes
    limits.JobMemoryLimit = memory_bytes
    _check(k32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)), "job limits")
    ui = wt.DWORD(0xFF)         # handles, clipboard, system parameters, display, atoms, desktop, exit-windows
    _check(k32.SetInformationJobObject(job, 4, ctypes.byref(ui), ctypes.sizeof(ui)), "job UI limits")
    _check(k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()), "AssignProcessToJobObject")
    return job


def _sid(text):
    out = ctypes.c_void_p()
    _check(adv.ConvertStringSidToSidW(text, ctypes.byref(out)), "SID " + text)
    return out


def _token_groups(token):
    size = wt.DWORD(0)
    adv.GetTokenInformation(token, 2, None, 0, ctypes.byref(size))          # TokenGroups
    buf = ctypes.create_string_buffer(size.value)
    _check(adv.GetTokenInformation(token, 2, buf, size, ctypes.byref(size)), "token groups")
    count = ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0]
    offset = ctypes.sizeof(ctypes.c_void_p)                                  # GroupCount is padded to pointer size
    groups = (SID_AND_ATTRIBUTES * count).from_address(ctypes.addressof(buf) + offset)
    return buf, [(g.Sid, g.Attributes) for g in groups]


def _token_user_sid(token):
    size = wt.DWORD(0)
    adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))           # TokenUser
    buf = ctypes.create_string_buffer(size.value)
    _check(adv.GetTokenInformation(token, 1, buf, size, ctypes.byref(size)), "token user")
    sid_ptr = ctypes.c_void_p.from_buffer(buf).value
    out = wt.LPWSTR()
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    _check(adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(out)), "user sid string")
    return out.value


def _set_default_dacl(new_token, user_sid):
    """Objects the command creates (its own process, pipes, events) get this DACL. A restricted token's second
    access check needs the restricting SIDs in it, or the process cannot open its own objects and dies at
    start-up with STATUS_DLL_INIT_FAILED."""
    sddl = "D:" + "".join(f"(A;;GA;;;{s})" for s in (user_sid, "S-1-5-18", "S-1-5-12", "S-1-1-0", "S-1-5-32-545"))
    psd = ctypes.c_void_p()
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR, wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    _check(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(psd), None), "default dacl")
    present, defaulted, dacl = wt.BOOL(), wt.BOOL(), ctypes.c_void_p()
    adv.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.BOOL),
                                              ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.BOOL)]
    _check(adv.GetSecurityDescriptorDacl(psd, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)),
           "default dacl ptr")
    holder = ctypes.c_void_p(dacl.value)
    _check(adv.SetTokenInformation(new_token, 6, ctypes.byref(holder), ctypes.sizeof(holder)), "default dacl set")
    return psd      # keep alive until the process is created


def make_restricted_token():
    token = wt.HANDLE()
    want = 0x2 | 0x1 | 0x8 | 0x80      # TOKEN_DUPLICATE | ASSIGN_PRIMARY | QUERY | ADJUST_DEFAULT
    _check(adv.OpenProcessToken(k32.GetCurrentProcess(), want, ctypes.byref(token)), "OpenProcessToken")
    keep, groups = _token_groups(token)
    admins = _sid("S-1-5-32-544")
    admins_value = admins.value
    disable, logon = [], None
    for sid, attrs in groups:
        if attrs & 0xC0000000 == 0xC0000000:                                  # SE_GROUP_LOGON_ID
            logon = sid
    # Is Administrators among this token's groups? Then turn it into a deny-only group.
    admins_entry = SID_AND_ATTRIBUTES(admins_value, 0)
    disable.append(admins_entry)
    # Users + Everyone: what the system's own files grant (without them nothing starts). Authenticated Users +
    # Interactive: what the Service Control Manager and the system-information providers grant (Get-Service,
    # systeminfo need them). RESTRICTED: the SID a folder must name — as the sandbox's working folder does.
    restrict = [SID_AND_ATTRIBUTES(_sid(s).value, 0) for s in ("S-1-5-32-545", "S-1-1-0", "S-1-5-11", "S-1-5-4", "S-1-5-12")]
    if logon:
        restrict.append(SID_AND_ATTRIBUTES(logon, 0))
    d_arr = (SID_AND_ATTRIBUTES * len(disable))(*disable)
    r_arr = (SID_AND_ATTRIBUTES * len(restrict))(*restrict)
    new = wt.HANDLE()
    _check(adv.CreateRestrictedToken(token, 0x1, len(disable), d_arr, 0, None, len(restrict), r_arr,
                                     ctypes.byref(new)), "CreateRestrictedToken")
    del keep
    return new, _token_user_sid(token)


def env_block(env):
    text = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


def main(argv):
    status_handle, net, cwd = -1, "none", "C:\\"
    args = list(argv)
    try:
        while args and args[0] != "--":
            flag = args.pop(0)
            value = args.pop(0)
            if flag == "--status-fd":
                status_handle = int(value)
            elif flag == "--net":
                if value not in ("none", "host-view"):
                    raise ValueError("bad --net")
                net = value
            elif flag == "--cwd":
                cwd = value
            elif flag == "--mask":
                pass        # folders are hidden by their owner-only ACLs + the restricting SIDs, not by a mount
            else:
                raise ValueError("unknown option " + flag)
        if not args or len(args) < 3:
            raise ValueError("usage: ... -- EXECUTABLE ARGV0 [ARG...]")
        exe, command_argv = args[1], args[2:]
    except (ValueError, IndexError) as exc:
        os.write(2, f"tolkienai-sandbox: bad arguments: {exc}\n".encode())
        return SETUP_FAILED

    status_fd = -1
    if status_handle >= 0:
        k32.SetHandleInformation(wt.HANDLE(status_handle), 1, 0)            # not inherited by the command
        status_fd = msvcrt.open_osfhandle(status_handle, os.O_WRONLY)

    def report(text):
        if status_fd >= 0:
            try:
                os.write(status_fd, text.encode())
            except OSError:
                pass

    try:
        job = make_job()
        token, user_sid = make_restricted_token()
        _dacl_guard = _set_default_dacl(token, user_sid)
        if not os.path.isdir(cwd):
            raise OSError(0, "working folder missing")
    except Exception as exc:  # any failure = the command does not run
        report(f"setup-failed: {exc.__class__.__name__}: {exc}")
        os.write(2, b"tolkienai-sandbox: setup failed; the command was not run\n")
        return SETUP_FAILED

    root = os.environ.get("SystemRoot", "C:\\Windows")
    env = {"SystemRoot": root, "windir": root, "SystemDrive": root[:2], "ComSpec": root + "\\System32\\cmd.exe",
           "PATH": root + "\\System32;" + root, "PATHEXT": ".COM;.EXE;.BAT;.CMD", "TERM": "dumb",
           "TEMP": os.environ.get("TEMP", root + "\\Temp"), "TMP": os.environ.get("TEMP", root + "\\Temp")}
    startup = STARTUPINFOW()
    startup.cb = ctypes.sizeof(startup)
    startup.dwFlags = 0x100                                                  # STARTF_USESTDHANDLES
    startup.hStdInput = k32.GetStdHandle(-10)
    startup.hStdOutput = k32.GetStdHandle(-11)
    startup.hStdError = k32.GetStdHandle(-12)
    info = PROCESS_INFORMATION()
    cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(command_argv))
    report("ok" + (" net-not-enforced" if net == "none" else ""))
    ok = adv.CreateProcessAsUserW(token, exe, cmdline, None, None, True, 0x08000400,   # NO_WINDOW | UNICODE_ENV
                                  ctypes.cast(env_block(env), ctypes.c_void_p), cwd,
                                  ctypes.byref(startup), ctypes.byref(info))
    if not ok:
        err = ctypes.get_last_error()
        report(f" exec-failed: Win32 error {err}")
        os.write(2, f"tolkienai-sandbox: could not start {exe}: Win32 error {err}\n".encode())
        return 127
    k32.CloseHandle(info.hThread)
    k32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = wt.DWORD()
    k32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    k32.CloseHandle(info.hProcess)
    return int(code.value) & 0xFFFFFFFF if code.value < 0x80000000 else int(code.value)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
