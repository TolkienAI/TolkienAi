"""Shared helpers for the test suite. Standard library only."""

import os
import subprocess
import sys
import unittest

WINDOWS = sys.platform == "win32"

# An allowlisted command on this platform, and the id its form has: tests that need "a command that runs
# without asking" use these instead of a hard-coded Linux one.
FREE_CMD = "hostname.exe" if WINDOWS else "uname -a"
FREE_ID = "W01" if WINDOWS else "L01"
FREE_ARGV = ["hostname.exe"] if WINDOWS else ["uname", "-a"]
# One argument more than an allowlisted form: close, but not the exact form, so it must ask first.
NEAR_MISS = "hostname.exe -s" if WINDOWS else "uname -r"


def touch_cmd(name: str) -> str:
    """A command that is NOT allowlisted and makes a small file called `name` in the working folder.
    Approved command lines run in PowerShell on Windows, in sh on Linux."""
    return f"Set-Content -Path {name} -Value ok" if WINDOWS else f"touch {name}"


def home_env(path) -> dict:
    """Environment variables that make `path` the user's home folder: HOME on Linux; Windows ignores HOME and
    asks USERPROFILE (then HOMEDRIVE + HOMEPATH), so all of them are set there."""
    path = str(path)
    env = {"HOME": path}
    if WINDOWS:
        drive, rest = os.path.splitdrive(path)
        env.update(USERPROFILE=path, HOMEDRIVE=drive, HOMEPATH=rest)
    return env


def linux_only(reason: str):
    """Skip a test on Windows. Every use is listed, with its reason, in the Windows port report."""
    return unittest.skipIf(WINDOWS, "Linux-only: " + reason)


def is_private(path) -> bool:
    """Nobody but the owner (and the system) can reach `path`: mode 700/600 on Linux, a private ACL on Windows."""
    from tolkienai import hostos
    return not hostos.readable_by_others(path)


def assert_private(test, path, *, directory: bool = False) -> None:
    """The portable form of `assertEqual(mode, 0o600)` / `0o700`."""
    if WINDOWS:
        from tolkienai import hostos
        test.assertEqual(hostos.readable_by_others(path), [], f"{path} is readable by others")
    else:
        import stat
        test.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700 if directory else 0o600, str(path))


def make_world_readable(path) -> None:
    """The portable form of `chmod(0o644)`: let everyone read the file."""
    if not WINDOWS:
        os.chmod(path, 0o644)
        return
    from tolkienai import hostos
    subprocess.run([hostos.windows_dir() + "\\System32\\icacls.exe", str(path), "/grant", "*S-1-1-0:(R)", "/Q"],
                   capture_output=True, check=True)


def link_to_dir(target, link) -> None:
    """A folder link pointing at `target`: a symlink on Linux, a junction on Windows (needs no privilege)."""
    if not WINDOWS:
        os.symlink(target, link)
        return
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if done.returncode != 0:
        raise unittest.SkipTest("could not make a junction: " + done.stderr.decode("oem", "replace").strip())


def link_to_file(target, link) -> None:
    """A file symlink. On Windows only an account with the symlink privilege (Developer Mode) can make one:
    without it the test is skipped — the junction tests cover the same refusal."""
    try:
        os.symlink(target, link)
    except OSError as exc:
        if WINDOWS:
            raise unittest.SkipTest(f"this Windows account may not create symlinks ({exc.strerror})") from None
        raise


def needs_command_sandbox(test):
    """For tests that need a real allowlisted program in the command sandbox.

    Inside the builder's jail (Slice B) the sandbox cannot work: the jail's
    root folder is a made-up one that is not root-owned, so no system program
    passes the allowlist's trust check, the allowlist is empty, and a command
    would sit out its whole approval wait (ten minutes a test). The
    builder-driver marks that jail with TOLKIENAI_BUILDER_JAIL=1 and these
    tests skip themselves there — and only there. The chief's verifying run
    never sets the mark, runs every one of them, and counts any skipped test
    as not passed (tolkienai/builder/verifier.py)."""
    return unittest.skipIf(os.environ.get("TOLKIENAI_BUILDER_JAIL") == "1",
                           "needs the command sandbox, which the builder jail cannot run; "
                           "the chief runs this test")(test)
