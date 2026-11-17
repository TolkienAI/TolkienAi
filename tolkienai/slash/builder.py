"""Builder commands (Hermes-parity Phase 3, item 13): /worktree.

An isolated working tree of this repo, for trying a change without touching the live code. It is
made exactly the way the builder-driver makes a build's staging copy (tolkienai/builder/staging.py):
a standalone `git clone --no-hardlinks` at the current commit, under <repo>/.build/, with no remote
back to the live repo. Deliberately NOT a `git worktree` — a git worktree shares the live repo's
.git, so work inside it could move the live repo's branches; a clone shares nothing.

  /worktree                    this conversation's tree, and the trees there are
  /worktree list               every tree: yours (wt-…) and the builder's (build-…), with changes
  /worktree new [name]         make one at the live repo's current commit
  /worktree prune [--dry-run]  remove your trees that have no changes (the builder's are left to it)

Owner-only (the `approvals` capability); terminal and apps.
"""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from .. import paths
from ..builder import staging
from ..storage import locked, read_json, write_json
from . import Command, Reply, SlashContext, SlashError

PREFIX = "wt-"
MAX_TREES = 10


class Worktrees:
    def __init__(self, live: Path | None = None, root: Path | None = None):
        self.live = Path(live or paths.REPO_ROOT)
        self.root = Path(root or paths.BUILD_ROOT)
        self.index = self.root / "worktrees.json"

    def _known(self) -> dict:
        return read_json(self.index, None) or {}

    def trees(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        known = self._known()
        out = []
        for folder in sorted(self.root.iterdir()):
            if not folder.is_dir() or folder.is_symlink() or not (folder / ".git").exists():
                continue
            mine = folder.name.startswith(PREFIX)
            entry = {"name": folder.name, "path": str(folder), "owner": "you" if mine else "builder",
                     **{k: v for k, v in known.get(folder.name, {}).items() if k in ("created_at", "base", "by")}}
            try:
                entry["head"] = staging.head(folder)[:12]
                changes = staging.dirty(folder)
                ahead = staging.git(folder, "rev-list", "--count", f"{entry.get('base', entry['head'])}..HEAD",
                                    check=False).decode().strip() if entry.get("base") else "0"
                entry.update(changes=len(changes), commits=int(ahead or 0))
            except staging.StagingError as exc:
                entry["problem"] = str(exc)[:200]
            out.append(entry)
        return out

    def create(self, name: str, by: str) -> dict:
        slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:30] or time.strftime("%Y%m%d-%H%M%S")
        folder = self.root / f"{PREFIX}{slug}"
        if folder.exists():
            raise SlashError(f"There is already a tree called {folder.name}.")
        if sum(1 for t in self.trees() if t["owner"] == "you") >= MAX_TREES:
            raise SlashError(f"You already have {MAX_TREES} trees. /worktree prune removes the unchanged ones.")
        base = staging.head(self.live)
        staging.create(self.live, folder, base)
        with locked(self.index):
            data = self._known()
            data[folder.name] = {"created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "base": base, "by": by}
            write_json(self.index, data)
        return {"name": folder.name, "path": str(folder), "base": base[:12],
                "uncommitted_left_behind": len(staging.dirty(self.live))}

    def prune(self, dry_run: bool) -> tuple[list[str], list[str]]:
        gone, kept = [], []
        for tree in self.trees():
            if tree["owner"] != "you":
                continue
            if tree.get("problem") or tree.get("changes") or tree.get("commits"):
                kept.append(tree["name"])
                continue
            gone.append(tree["name"])
            if not dry_run:
                staging.remove_tree(self.root / tree["name"], self.root)
        if gone and not dry_run:
            with locked(self.index):
                data = self._known()
                for name in gone:
                    data.pop(name, None)
                write_json(self.index, data)
        return gone, kept


def _trees(ctx: SlashContext) -> Worktrees:
    return ctx.state.get("worktrees") or Worktrees()


def _line(t: dict) -> str:
    status = t.get("problem") or (f"{t['changes']} uncommitted change(s), {t['commits']} commit(s)"
                                  if t.get("changes") or t.get("commits") else "no changes")
    return f"  {t['name']} ({t['owner']}) · at {t.get('head', '?')} · {status}"


def cmd_worktree(ctx: SlashContext, args: list[str]) -> Reply:
    trees = _trees(ctx)
    if shutil.which("git") is None:
        raise SlashError("git is not installed on this machine, so there are no trees to manage.")
    word = args[0].lower() if args else "show"
    try:
        if word in ("show", "list"):
            items = trees.trees()
            lines = [f"This conversation works in the live repo: {trees.live}"] if word == "show" else []
            lines.append(f"Isolated trees in {trees.root}:" if items else "There are no isolated trees yet. "
                                                                           "/worktree new [name] makes one.")
            lines += [_line(t) for t in items]
            return Reply("\n".join(lines), data={"live": str(trees.live), "trees": items})
        if word == "new":
            made = trees.create(" ".join(args[1:]), ctx.by)
            ctx.agent.tools.audit.write("worktree_created", tree=made["name"], base=made["base"], decided_by=ctx.by)
            note = (f" Your {made['uncommitted_left_behind']} uncommitted change(s) in the live repo are not in it."
                    if made["uncommitted_left_behind"] else "")
            return Reply(f"Made {made['name']} at {made['base']}: {made['path']}. It has no remote back to the "
                         f"live repo.{note}", data=made)
        if word == "prune":
            dry = any(a in ("--dry-run", "--preview") for a in args[1:])
            gone, kept = trees.prune(dry)
            if not dry and gone:
                ctx.agent.tools.audit.write("worktrees_pruned", trees=gone, decided_by=ctx.by)
            verb = "Would remove" if dry else "Removed"
            text = f"{verb} {len(gone)} unchanged tree(s){': ' + ', '.join(gone) if gone else ''}."
            if kept:
                text += f" Kept {len(kept)} with changes: {', '.join(kept)}."
            return Reply(text, data={"removed": [] if dry else gone, "would_remove": gone if dry else [],
                                     "kept": kept})
    except staging.StagingError as exc:
        raise SlashError(f"git said no: {exc}") from None
    raise SlashError("Usage: /worktree [new [name] | list | prune [--dry-run]]")


COMMANDS = [
    Command("worktree", "/worktree [new [name] | list | prune [--dry-run]]",
            "Show, list, make or prune isolated working trees of the repo (separate clones, never git worktrees).",
            cmd_worktree, group="builder", capability="approvals", doors=("cli", "web", "app")),
]
