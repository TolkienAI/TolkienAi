"""The staging copy: where a builder works, and how the chief reads what it did.

Staging is a standalone `git clone --no-hardlinks` of the live repo at the base
commit, in <repo>/.build/<job-id>. It is NOT a `git worktree`: a worktree
shares the live repo's .git, so a builder inside it could move the live repo's
branches. A clone shares nothing — inside the jail the live repo does not
exist at all.

The chief never asks staging's own .git what changed (the builder controls
it). The diff is computed with the LIVE repo's object store against staging's
working tree, through a throwaway index, and that same patch is what the merge
applies.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths

SECRET_FILE_NAMES = re.compile(
    r"^(secrets\.env|.*\.env|auth\.json|\.credentials\.json|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|.*\.pem|.*\.key|"
    r"known_hosts|authorized_keys|.*\.gpg|.*\.kbx)$", re.I)


class StagingError(Exception):
    pass


def hidden_dirs(home: Path | None = None) -> list[Path]:
    """What a builder and its staging copy must never see."""
    home = home or Path.home()
    return [paths.home_dir(), paths.backup_dir(), home / ".ssh", home / ".gnupg", home / ".hermes"]


def git(repo: Path, *args: str, env: dict | None = None, check: bool = True,
        stdin: bytes | None = None) -> bytes:
    full_env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "C.UTF-8",
                "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"}
    full_env.update(env or {})
    proc = subprocess.run(["git", "-C", str(repo), *args], input=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=full_env, timeout=300)
    if check and proc.returncode != 0:
        raise StagingError(f"git {' '.join(args[:3])} failed: {proc.stderr.decode('utf-8', 'replace').strip()[:400]}")
    return proc.stdout


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").decode().strip()


def dirty(repo: Path) -> list[str]:
    """Uncommitted changes in a repo: modified, staged or untracked (ignored files do not count)."""
    out = git(repo, "status", "--porcelain", "--untracked-files=all").decode("utf-8", "replace")
    return [line for line in out.splitlines() if line.strip()]


def create(live: Path, staging: Path, base: str) -> None:
    if staging.exists():
        raise StagingError(f"{staging} already exists")
    staging.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(live), str(staging)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
                          env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(Path.home()),
                               "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"})
    if proc.returncode != 0:
        raise StagingError(f"could not create the staging copy: {proc.stderr.decode('utf-8', 'replace')[:400]}")
    git(staging, "checkout", "--quiet", "--detach", base)
    git(staging, "remote", "remove", "origin")           # staging has no road back to the live repo
    git(staging, "config", "user.name", "TolkienAI builder")
    git(staging, "config", "user.email", "builder@staging.invalid")


def seal_problems(staging: Path, hidden: list[Path]) -> list[str]:
    """Why this staging copy is NOT sealed (empty list = sealed)."""
    problems = []
    real = Path(os.path.realpath(staging))
    for secret_dir in hidden:
        secret_real = Path(os.path.realpath(secret_dir))
        if real == secret_real or secret_real in real.parents or real in secret_real.parents:
            problems.append(f"staging and {secret_dir} overlap")
    for root, dirs, files in os.walk(real, followlinks=False):
        for name in dirs + files:
            path = Path(root) / name
            rel = path.relative_to(real)
            if rel.parts[0] == ".git" and not path.is_symlink():
                continue
            if path.is_symlink():
                target = Path(os.path.realpath(path))
                if target != real and real not in target.parents:
                    problems.append(f"{rel} is a link that leaves staging")
            elif name in (".ssh", ".gnupg", ".hermes", ".tolkienai") or SECRET_FILE_NAMES.match(name):
                problems.append(f"{rel} looks like secret material")
    return problems


@dataclass
class Diff:
    patch: bytes = b""
    sha256: str = ""
    files: int = 0
    added: int = 0
    removed: int = 0
    paths: list[tuple[str, str]] = field(default_factory=list)   # (status letter, path)
    odd_entries: list[str] = field(default_factory=list)         # links, nested repos

    @property
    def stat(self) -> str:
        return f"{self.files} files, +{self.added} / -{self.removed}"


def _index_env(live: Path, staging: Path, tmp: str) -> dict:
    os.makedirs(os.path.join(tmp, "objects"), exist_ok=True)
    return {"GIT_DIR": str(live / ".git"), "GIT_WORK_TREE": str(staging),
            "GIT_INDEX_FILE": os.path.join(tmp, "index"),
            "GIT_OBJECT_DIRECTORY": os.path.join(tmp, "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(live / ".git" / "objects")}


def diff(live: Path, staging: Path, base: str, export_to: Path | None = None) -> Diff:
    """What staging's working tree changes relative to `base`, as the live repo
    sees it. Nothing is written to the live repo. With `export_to`, the exact
    tree that a merge would produce is also written there (for test runs)."""
    with tempfile.TemporaryDirectory(prefix="tolkienai-diff-") as tmp:
        env = _index_env(live, staging, tmp)
        git(staging, "read-tree", base, env=env)
        git(staging, "add", "-A", ".", env=env)
        common = ("diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color")
        result = Diff(patch=git(staging, *common, "--binary", "--full-index", base, env=env))
        result.sha256 = hashlib.sha256(result.patch).hexdigest()
        for line in git(staging, *common, "--numstat", "-z", base, env=env).split(b"\0"):
            parts = line.split(b"\t", 2)
            if len(parts) == 3:
                result.files += 1
                result.added += int(parts[0]) if parts[0].isdigit() else 0
                result.removed += int(parts[1]) if parts[1].isdigit() else 0
        raw = git(staging, *common, "--raw", "-z", base, env=env).split(b"\0")
        for meta, name in zip(raw[0::2], raw[1::2]):
            fields = meta.decode().lstrip(":").split()
            path = name.decode("utf-8", "replace")
            result.paths.append((fields[4][:1], path))
            if fields[1] == "120000":
                result.odd_entries.append(f"{path} is a symbolic link")
            elif fields[1] == "160000":
                result.odd_entries.append(f"{path} is a nested git repository")
        if export_to is not None:
            export_to.mkdir(parents=True, exist_ok=True)
            git(staging, "checkout-index", "-a", f"--prefix={export_to}/", env=env)
    return result


def apply_patch(live: Path, patch: bytes) -> None:
    git(live, "apply", "--check", "--index", "-", stdin=patch)
    git(live, "apply", "--index", "-", stdin=patch)


def remove_tree(path: Path, build_root: Path) -> None:
    """Delete a staging or control folder — only ever a direct child of the build root."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or Path(os.path.realpath(path)).parent != Path(os.path.realpath(build_root)):
        raise StagingError(f"refusing to delete {path}: not a folder directly inside {build_root}")
    shutil.rmtree(path)


def jail_command(*, net: str, cwd: Path, home: Path, ro: list[Path] = (), rw: list[Path] = (),
                 status_fd: int | None = None, view: str = "empty",
                 ro_at: list[tuple[Path, str]] = ()) -> list[str]:
    """The argv prefix that runs a command inside the builder jail (see jail_exec.py).
    view="host" is for test runs: the machine's own system folders, read-only."""
    cmd = ["/usr/bin/python3", "-I", str(paths.JAIL_HELPER), "--net", net, "--view", view, "--cwd", str(cwd),
           "--tmpfs", str(home)]
    if status_fd is not None:
        cmd += ["--status-fd", str(status_fd)]
    for src, dst in ro_at:
        cmd += ["--ro-at", str(src), dst]
    for path in ro:
        cmd += ["--ro", str(path)]
    for path in rw:
        cmd += ["--rw", str(path)]
    return cmd + ["--"]
