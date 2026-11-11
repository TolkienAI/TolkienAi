"""Builder jail: the only way TolkienAI starts a builder (or builder-written tests).

Run as its own process (python3 -I jail_exec.py ...). Slice 2's sandbox hides
four folders from a short command; a builder runs for hours with every
permission prompt switched off, so this jail goes the other way round: it
starts from an EMPTY root and adds back only what is named on the command line.

  * private user, mount, PID, IPC and UTS namespaces (same unprivileged user
    id as before, no capabilities after exec, no new privileges);
  * a fresh tmpfs root: system folders read-only, a made-up /etc with no real
    account list, a private /tmp, /proc for the jail's own processes only;
  * `--ro PATH` / `--rw PATH` bind one host path at the same place;
    `--ro-at SRC DST` shows a host folder read-only under another name (the
    Claude Code program lives in ~/.hermes/tools; the jail sees it as
    /opt/claude-code, so no ~/.hermes exists inside);
    `--tmpfs PATH` makes an empty writable folder; `--copy SRC DST` copies
    one small file in; nothing else from the host
    exists inside — not the home folder, not the live repo, not /run;
  * `--net none` adds an empty network namespace with only loopback switched
    on (used for test runs: 127.0.0.1 works, no other machine is reachable);
    `--net host` keeps the network (a builder must reach its own API);
  * `--view host` (test runs only) keeps the machine's own root and system
    folders, all read-only, and puts an empty folder over every other top-level
    folder (/home, /root, /var, /run, /opt, …). Tests then see the same
    root-owned system programs the service will run on, and nothing personal;
  * the command runs under a tiny init (pid 1 of the jail). When that init
    dies, the kernel kills everything left inside.

If any step fails it exits 125 without running the command. There is no
fallback to running unjailed. Standard library only.
"""

import ctypes
import os
import platform
import resource
import shutil
import signal
import sys

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_REMOUNT, MS_NOATIME, MS_NODIRATIME, MS_BIND = 32, 1024, 2048, 4096
MS_REC, MS_PRIVATE, MS_RELATIME = 0x4000, 0x40000, 0x200000
ST_RELATIME = 4096
MNT_DETACH = 2
PR_SET_PDEATHSIG, PR_SET_NO_NEW_PRIVS = 1, 38
CLONE_NEWIPC, CLONE_NEWUTS = 0x08000000, 0x04000000
SYS_PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}
SYS_MOUNT_SETATTR = 442                       # same number on every architecture
AT_RECURSIVE, MOUNT_ATTR_RDONLY = 0x8000, 0x1
SETUP_FAILED = 125

ROOT_CANDIDATES = ("/mnt", "/srv", "/media", "/opt")
SYSTEM_DIRS = ("/usr",)                       # read-only
MERGED_LINKS = ("/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32")
ETC_COPY = ("resolv.conf", "hosts", "nsswitch.conf", "ld.so.cache", "ld.so.conf", "localtime",
            "os-release", "mime.types", "gai.conf", "host.conf", "protocols", "services")
ETC_BIND = ("ssl", "ca-certificates", "alternatives", "ld.so.conf.d", "python3", "python3.13",
            "pki", "terminfo")
DEV_NODES = ("null", "zero", "full", "random", "urandom", "tty")


class Setup(Exception):
    pass


def _libc():
    return ctypes.CDLL(None, use_errno=True)


def _mount(libc, src, dst, fstype, flags, data=None):
    args = (os.fsencode(src) if src else None, os.fsencode(dst),
            fstype.encode() if fstype else None, flags, data.encode() if data else None)
    if libc.mount(*args) != 0:
        err = ctypes.get_errno()
        raise Setup(f"mount {src or fstype} on {dst}: {os.strerror(err)}")


def _bind(libc, src, dst, readonly):
    _mount(libc, src, dst, None, MS_BIND | MS_REC)
    if readonly:
        # A remount inside a user namespace must keep the flags the host locked.
        held = os.statvfs(dst).f_flag
        keep = held & (MS_NOSUID | MS_NODEV | MS_NOEXEC | MS_NOATIME | MS_NODIRATIME)
        if held & ST_RELATIME:
            keep |= MS_RELATIME
        _mount(libc, None, dst, None, MS_BIND | MS_REMOUNT | MS_RDONLY | keep)


def _place(root, path):
    """Where a host path lands inside the new root (same absolute path)."""
    if not os.path.isabs(path) or ".." in path.split("/"):
        raise Setup(f"not a plain absolute path: {path}")
    return root + path


def _make_target(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(src):
        os.makedirs(dst, exist_ok=True)
    elif not os.path.exists(dst):
        with open(dst, "w"):
            pass


def parse(argv):
    opts = {"status_fd": -1, "net": "none", "cwd": "/", "binds": [], "copies": [], "dirs": [], "tmpfs": [],
            "hostname": "builder-jail", "view": "empty", "binds_at": []}
    args = list(argv)
    while args and args[0] != "--":
        flag = args.pop(0)
        if flag == "--status-fd":
            opts["status_fd"] = int(args.pop(0))
        elif flag == "--net":
            opts["net"] = args.pop(0)
            if opts["net"] not in ("none", "host"):
                raise ValueError("bad --net")
        elif flag == "--view":
            opts["view"] = args.pop(0)
            if opts["view"] not in ("empty", "host"):
                raise ValueError("bad --view")
        elif flag == "--cwd":
            opts["cwd"] = args.pop(0)
        elif flag in ("--ro", "--rw"):
            opts["binds"].append((args.pop(0), flag == "--ro"))
        elif flag == "--ro-at":
            opts["binds_at"].append((args.pop(0), args.pop(0)))
        elif flag == "--copy":
            opts["copies"].append((args.pop(0), args.pop(0)))
        elif flag == "--dir":
            opts["dirs"].append(args.pop(0))
        elif flag == "--tmpfs":
            opts["tmpfs"].append(args.pop(0))
        else:
            raise ValueError("unknown option " + flag)
    if len(args) < 3:
        raise ValueError("usage: ... -- EXECUTABLE ARGV0 [ARG...]")
    opts["exe"], opts["argv"] = args[1], args[2:]
    return opts


def pick_root(opts):
    """An existing, unused host folder to build the new root on. The tmpfs is
    mounted over it inside the jail's own mount namespace only, so nothing is
    created or left behind on the host."""
    sources = ([src for src, _ in opts["binds"]] + [src for src, _ in opts["copies"]]
               + [path for pair in opts["binds_at"] for path in pair])
    for candidate in ROOT_CANDIDATES:
        if os.path.isdir(candidate) and not os.path.islink(candidate) and not any(
                src == candidate or src.startswith(candidate + "/") for src in sources):
            return candidate
    raise Setup("no free folder to build the jail root on")


def host_view(libc, opts):
    """The other way to make the jail's root: keep the machine's own `/` and
    system folders, read-only, and cover every other top-level folder with an
    empty one. Returns {path: open handle} for everything that is put back
    afterwards (bound folders, a few /etc files, device nodes), taken before
    the folders they live in are covered."""
    wanted = ([src for src, _ in opts["binds"]] + ["/etc/" + name for name in ETC_COPY + ETC_BIND]
              + ["/dev/" + name for name in DEV_NODES])
    held = {}
    for path in wanted:
        if os.path.exists(path) and (path.startswith("/etc/") or not os.path.islink(path)):
            held[path] = os.open(path, os.O_PATH)
    attr = (ctypes.c_uint64 * 4)(MOUNT_ATTR_RDONLY, 0, 0, 0)
    if libc.syscall(SYS_MOUNT_SETATTR, -1, b"/", AT_RECURSIVE, attr, ctypes.sizeof(attr)) != 0:
        raise Setup("could not make the system read-only: " + os.strerror(ctypes.get_errno()))
    keep = {path.strip("/") for path in SYSTEM_DIRS + MERGED_LINKS} | {"proc"}   # /proc is replaced later
    for name in sorted(os.listdir("/")):
        path = "/" + name
        if name in keep or os.path.islink(path) or not os.path.isdir(path):
            continue
        _mount(libc, "tmpfs", path, "tmpfs", MS_NOSUID | MS_NODEV, "size=64m,mode=755")
    return held


def build_root(libc, root, opts, uid, gid):
    held = None
    if opts["view"] == "host":
        held = host_view(libc, opts)
        root = ""
    else:
        _mount(libc, "tmpfs", root, "tmpfs", MS_NOSUID | MS_NODEV, "size=64m,mode=755")

    def there(path):
        return path in held if held is not None else os.path.exists(path)

    def source(path):                   # a covered path is reached through its saved handle
        return f"/proc/self/fd/{held[path]}" if held is not None else path

    # "mnt" stays empty: a jail started inside this one (the verifier running
    # the test suite, which itself tests the jail) builds its root there.
    for name in ("proc", "dev", "tmp", "etc", "var/tmp", "run", "mnt"):
        os.makedirs(f"{root}/{name}", exist_ok=True)
    os.makedirs(f"{root}/dev/shm", exist_ok=True)
    for path in ("/tmp", "/var/tmp", "/dev/shm"):
        _mount(libc, "tmpfs", root + path, "tmpfs", MS_NOSUID | MS_NODEV, "size=2g,mode=1777")

    if held is None:
        for path in SYSTEM_DIRS:
            if os.path.isdir(path):
                os.makedirs(root + path, exist_ok=True)
                _bind(libc, path, root + path, True)
        for path in MERGED_LINKS:
            if os.path.islink(path):
                os.symlink(os.readlink(path), root + path)
            elif os.path.isdir(path):
                os.makedirs(root + path, exist_ok=True)
                _bind(libc, path, root + path, True)

    # A made-up /etc: name lookups work, the machine's real account list is absent.
    user = "builder"
    with open(f"{root}/etc/passwd", "w") as handle:
        handle.write(f"root:x:0:0:root:/nonexistent:/usr/sbin/nologin\n"
                     f"{user}:x:{uid}:{gid}:TolkienAI builder jail:{opts['home']}:/bin/sh\n")
    with open(f"{root}/etc/group", "w") as handle:
        handle.write(f"root:x:0:\n{user}:x:{gid}:\n")
    with open(f"{root}/etc/hostname", "w") as handle:
        handle.write(opts["hostname"] + "\n")
    for name in ETC_COPY:
        src = "/etc/" + name
        if there(src) and os.path.isfile(source(src)):      # follows links: the content is copied
            try:
                shutil.copyfile(source(src), f"{root}/etc/{name}")
            except OSError:
                pass
    for name in ETC_BIND:
        src = "/etc/" + name
        if there(src) and os.path.isdir(source(src)) and (held is not None or not os.path.islink(src)):
            os.makedirs(f"{root}/etc/{name}", exist_ok=True)
            _bind(libc, source(src), f"{root}/etc/{name}", True)

    for name in DEV_NODES:
        src = "/dev/" + name
        if there(src):
            with open(f"{root}/dev/{name}", "a"):
                pass
            _mount(libc, source(src), f"{root}/dev/{name}", None, MS_BIND)
    for link, target in (("fd", "/proc/self/fd"), ("stdin", "/proc/self/fd/0"),
                         ("stdout", "/proc/self/fd/1"), ("stderr", "/proc/self/fd/2")):
        os.symlink(target, f"{root}/dev/{link}")

    for path in opts["dirs"]:
        os.makedirs(_place(root, path), exist_ok=True)
    for path in sorted(opts["tmpfs"], key=lambda item: item.count("/")):   # writable scratch, e.g. HOME
        os.makedirs(_place(root, path), exist_ok=True)
        _mount(libc, "tmpfs", _place(root, path), "tmpfs", MS_NOSUID | MS_NODEV, "size=1g,mode=700")
    # Shallow paths first, so a bind inside another bind lands on top of it.
    for src, readonly in sorted(opts["binds"], key=lambda item: item[0].count("/")):
        if not there(src) or (held is None and os.path.islink(src)):
            raise Setup(f"cannot bind {src}: missing or a symbolic link")
        dst = _place(root, src)
        _make_target(source(src), dst)
        _bind(libc, source(src), dst, readonly)
        if held is not None and not readonly:      # the bind copied the read-only mark set above: lift it here only
            attr = (ctypes.c_uint64 * 4)(0, MOUNT_ATTR_RDONLY, 0, 0)
            if libc.syscall(SYS_MOUNT_SETATTR, -1, os.fsencode(dst), AT_RECURSIVE, attr, ctypes.sizeof(attr)) != 0:
                raise Setup(f"could not make {src} writable: " + os.strerror(ctypes.get_errno()))
    for src, dst in opts["binds_at"]:   # a host folder shown read-only under another name (empty view only)
        if held is not None or not os.path.isdir(src) or os.path.islink(src):
            raise Setup(f"cannot bind {src}: not a plain folder, or not available in this view")
        os.makedirs(_place(root, dst), exist_ok=True)
        _bind(libc, src, _place(root, dst), True)
    for src, dst in opts["copies"]:
        target = _place(root, dst)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(src, target)
        os.chmod(target, 0o600)
    for fd in (held or {}).values():
        os.close(fd)


def enter_root(libc, root, view="empty"):
    if view == "host":                  # already standing in it: only /proc is swapped for the jail's own
        _mount(libc, "proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)
        os.chdir("/")
        return
    nr = SYS_PIVOT_ROOT.get(platform.machine())
    if nr is None:
        raise Setup("unsupported machine type for the jail: " + platform.machine())
    _mount(libc, "proc", f"{root}/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    os.makedirs(f"{root}/.old", exist_ok=True)
    if libc.syscall(nr, os.fsencode(root), os.fsencode(f"{root}/.old")) != 0:
        raise Setup("pivot_root: " + os.strerror(ctypes.get_errno()))
    os.chdir("/")
    if libc.umount2(b"/.old", MNT_DETACH) != 0:
        raise Setup("could not drop the host filesystem: " + os.strerror(ctypes.get_errno()))
    os.rmdir("/.old")
    _mount(libc, None, "/", None, MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV)


def _loopback_up():
    """Switch on `lo` in the empty network namespace: tests that talk to a
    server on 127.0.0.1 work, and there is still no road to any other machine."""
    import fcntl
    import socket
    import struct
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        request = struct.pack("16sH14s", b"lo", 0, b"")
        flags = struct.unpack("16sH14s", fcntl.ioctl(sock, 0x8913, request))[1]     # SIOCGIFFLAGS
        fcntl.ioctl(sock, 0x8914, struct.pack("16sH14s", b"lo", flags | 1, b""))    # SIOCSIFFLAGS, IFF_UP


def init_and_run(opts):
    """Runs as pid 1 of the jail: start the command, reap, pass the exit status up."""
    child = os.fork()
    if child == 0:
        try:
            os.execve(opts["exe"], opts["argv"], dict(os.environ))
        except OSError as exc:
            os.write(2, f"tolkienai-jail: could not start {opts['exe']}: {exc.strerror}\n".encode())
            os._exit(127)
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, lambda s, _f: os.kill(child, s))
    status = 1
    while True:
        try:
            pid, raw = os.wait()
        except ChildProcessError:
            break
        except InterruptedError:
            continue
        if pid == child:
            status = os.waitstatus_to_exitcode(raw)
            break                               # leaving pid 1 kills whatever is left
    return status if status >= 0 else 128 - status


def main(argv):
    try:
        opts = parse(argv)
    except (ValueError, IndexError) as exc:
        os.write(2, f"tolkienai-jail: bad arguments: {exc}\n".encode())
        return SETUP_FAILED
    status_fd = opts["status_fd"]
    opts["home"] = os.environ.get("HOME", "/")

    def report(text):
        if status_fd >= 0:
            try:
                os.write(status_fd, text.encode())
            except OSError:
                pass

    try:
        if status_fd >= 0:
            os.set_inheritable(status_fd, False)
        uid, gid = os.getuid(), os.getgid()
        root = pick_root(opts) if opts["view"] == "empty" else "/"
        flags = os.CLONE_NEWUSER | os.CLONE_NEWNS | os.CLONE_NEWPID | CLONE_NEWIPC | CLONE_NEWUTS
        if opts["net"] == "none":
            flags |= os.CLONE_NEWNET
        os.unshare(flags)
        with open("/proc/self/setgroups", "w") as handle:
            handle.write("deny")
        with open("/proc/self/uid_map", "w") as handle:
            handle.write(f"{uid} {uid} 1")
        with open("/proc/self/gid_map", "w") as handle:
            handle.write(f"{gid} {gid} 1")
        if opts["net"] == "none":
            _loopback_up()
        libc = _libc()
        _mount(libc, None, "/", None, MS_REC | MS_PRIVATE)
        build_root(libc, root, opts, uid, gid)
        read_end, write_end = os.pipe()
        inner = os.fork()                       # the child is pid 1 of the new PID namespace
    except Exception as exc:                    # any failure = the command does not run
        report(f"setup-failed: {exc.__class__.__name__}: {exc}")
        os.write(2, b"tolkienai-jail: setup failed; the command was not run\n")
        return SETUP_FAILED

    if inner == 0:
        os.close(read_end)
        try:
            libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
            enter_root(libc, root, opts["view"])
            try:
                libc.sethostname(opts["hostname"].encode(), len(opts["hostname"]))
            except Exception:
                pass
            if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
                raise Setup("could not set no-new-privileges")
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            os.chdir(opts["cwd"])
        except Exception as exc:
            os.write(write_end, f"setup-failed: {exc.__class__.__name__}: {exc}".encode())
            os._exit(SETUP_FAILED)
        os.write(write_end, b"ok")
        os.close(write_end)
        if status_fd >= 0:
            os.close(status_fd)
        os._exit(init_and_run(opts))

    os.close(write_end)
    note = os.read(read_end, 4096).decode("utf-8", "replace")
    os.close(read_end)
    report(note or "setup-failed: the jail's init died before it was ready")
    if status_fd >= 0:
        os.close(status_fd)
    if note != "ok":
        os.write(2, b"tolkienai-jail: setup failed; the command was not run\n")

    def stop(_signum, _frame):
        try:
            os.kill(inner, signal.SIGKILL)      # pid 1 gone = the whole jail is gone
        except ProcessLookupError:
            pass
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, stop)
    code = SETUP_FAILED
    while True:
        try:
            _, raw = os.waitpid(inner, 0)
            code = os.waitstatus_to_exitcode(raw)
            break
        except InterruptedError:
            continue
        except ChildProcessError:
            break
    if note != "ok":
        return SETUP_FAILED
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
