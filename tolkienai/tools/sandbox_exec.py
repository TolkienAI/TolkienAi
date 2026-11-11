"""Sandbox launcher: the only way TolkienAI starts a command.

Run as its own tiny process (python3 -I sandbox_exec.py ...). Before the
command starts it:
  * enters a private user + mount namespace (no new privileges, no capabilities
    after exec, same unprivileged user id as before);
  * hides the listed folders (secrets, sign-ins, the approval queue, the audit
    log) behind empty unreadable mounts;
  * with --net none, enters an empty network namespace: no interfaces, no
    outbound traffic at all;
  * switches to the given working directory and execs the command directly —
    no shell unless the command itself is one.
If any step fails it exits without running the command. There is no fallback
to running unsandboxed. Standard library only.
"""

import ctypes
import os
import resource
import sys

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_REC, MS_PRIVATE = 0x4000, 0x40000
PR_SET_NO_NEW_PRIVS = 38
SETUP_FAILED = 125


def main(argv):
    status_fd, net, cwd, masks = -1, "none", "/", []
    args = list(argv)
    try:
        while args and args[0] != "--":
            flag = args.pop(0)
            value = args.pop(0)
            if flag == "--status-fd":
                status_fd = int(value)
            elif flag == "--net":
                if value not in ("none", "host-view"):
                    raise ValueError("bad --net")
                net = value
            elif flag == "--cwd":
                cwd = value
            elif flag == "--mask":
                masks.append(value)
            else:
                raise ValueError("unknown option " + flag)
        if not args or len(args) < 3:
            raise ValueError("usage: ... -- EXECUTABLE ARGV0 [ARG...]")
        exe, command_argv = args[1], args[2:]
    except (ValueError, IndexError) as exc:
        os.write(2, f"tolkienai-sandbox: bad arguments: {exc}\n".encode())
        return SETUP_FAILED

    def report(text):
        if status_fd >= 0:
            try:
                os.write(status_fd, text.encode())
            except OSError:
                pass

    try:
        os.set_inheritable(status_fd, False) if status_fd >= 0 else None
        uid, gid = os.getuid(), os.getgid()
        flags = os.CLONE_NEWUSER | os.CLONE_NEWNS
        if net == "none":
            flags |= os.CLONE_NEWNET
        os.unshare(flags)
        with open("/proc/self/setgroups", "w") as handle:
            handle.write("deny")
        with open("/proc/self/uid_map", "w") as handle:
            handle.write(f"{uid} {uid} 1")
        with open("/proc/self/gid_map", "w") as handle:
            handle.write(f"{gid} {gid} 1")
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.mount(None, b"/", None, MS_REC | MS_PRIVATE, None) != 0:
            raise OSError(ctypes.get_errno(), "could not make mounts private")
        for path in masks:
            if not os.path.isdir(path) or os.path.islink(path):
                continue  # nothing there to hide
            if libc.mount(b"tmpfs", os.fsencode(path), b"tmpfs",
                          MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC, b"size=4k,mode=000") != 0:
                raise OSError(ctypes.get_errno(), "could not hide " + path)
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "could not set no-new-privileges")
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.chdir(cwd)
    except Exception as exc:  # any failure = the command does not run
        report(f"setup-failed: {exc.__class__.__name__}: {exc}")
        os.write(2, b"tolkienai-sandbox: setup failed; the command was not run\n")
        return SETUP_FAILED

    report("ok")
    try:
        os.execve(exe, command_argv, dict(os.environ))
    except OSError as exc:
        report(f" exec-failed: {exc.strerror}")
        os.write(2, f"tolkienai-sandbox: could not start {exe}: {exc.strerror}\n".encode())
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
