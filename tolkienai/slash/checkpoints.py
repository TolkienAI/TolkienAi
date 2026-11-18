"""Checkpoint commands (Hermes-parity Phase 3, item 12): /rollback, /snapshot (= /snap).

The code is tolkienai/checkpoints.py — the same code Tech Support Mode's "restore point first" rule calls.
"""

from __future__ import annotations

from ..checkpoints import CheckpointError, Checkpoints, Snapshots
from . import Command, Reply, SlashContext, SlashError


def _cps(ctx: SlashContext) -> Checkpoints:
    return Checkpoints(ctx.home, ctx.workspace)


def cmd_rollback(ctx: SlashContext, args: list[str]) -> Reply:
    everything = "--all" in args
    args = [a for a in args if a != "--all"]
    store = _cps(ctx)
    if not args:
        items = store.list()
        if not items:
            return Reply("No workspace checkpoints yet. One is taken before the agent's first file write in each "
                         "turn.", data={"checkpoints": []})
        lines = ["Workspace checkpoints, newest first — /rollback N to go back (your own edits are kept; "
                 "--all overrides):"]
        lines += [f"  {i}. {c['created_at'][:16].replace('T', ' ')} · {c['files']} files · {c['reason']}"
                  for i, c in enumerate(items, 1)]
        return Reply("\n".join(lines), data={"checkpoints": items})
    try:
        done = store.restore(args[0], everything=everything)
    except CheckpointError as exc:
        raise SlashError(str(exc)) from None
    ctx.agent.tools.audit.write("workspace_rollback", checkpoint=done["checkpoint"], before=done["before"],
                                restored=len(done["restored"]), kept=len(done["kept"]),
                                moved_aside=len(done["moved_aside"]), everything=everything, decided_by=ctx.by)
    lines = [f"Rolled the workspace back to {done['checkpoint']}: {len(done['restored'])} file(s) restored."]
    if done["kept"]:
        lines.append(f"Kept {len(done['kept'])} file(s) you changed yourself: {', '.join(done['kept'][:8])}"
                     + (" …" if len(done["kept"]) > 8 else "") + " (use --all to roll those back too).")
    if done["moved_aside"]:
        lines.append(f"Moved {len(done['moved_aside'])} newer file(s) aside to {done['moved_to']} (nothing deleted).")
    lines.append(f"Changed your mind? /rollback {done['before']} puts it back.")
    return Reply("\n".join(lines), data=done)


def cmd_snapshot(ctx: SlashContext, args: list[str]) -> Reply:
    store = Snapshots(ctx.home)
    word = args[0].lower() if args else "list"
    try:
        if word == "list":
            items = store.list()
            if not items:
                return Reply("No state snapshots yet. /snapshot create [reason] makes one.", data={"snapshots": []})
            return Reply("State snapshots, newest first:\n" + "\n".join(
                f"  {i}. {s['id']} · {s['created_at'][:16].replace('T', ' ')} · {s['files']} files · {s['reason']}"
                for i, s in enumerate(items, 1)), data={"snapshots": items})
        if word == "create":
            made = store.create(" ".join(args[1:]) or "made by hand")
            ctx.agent.tools.audit.write("snapshot_created", snapshot=made["id"], files=made["files"], decided_by=ctx.by)
            return Reply(f"Snapshot {made['id']}: {made['files']} files (no secrets, no audit log).", data=made)
        if word == "restore":
            refs = [a for a in args[1:] if a != "--yes"]
            if not refs:
                raise SlashError("Usage: /snapshot restore <id | N> [--yes]")
            path = store.path_of(refs[0])
            done = store.restore(path, confirmed="--yes" in args)
            if not done["restored"]:
                return Reply(f"Restoring {done['snapshot']} would overwrite {len(done['would_overwrite'])} file(s) "
                             f"and add {len(done['would_add'])}. Nothing was changed. To go ahead: "
                             f"/snapshot restore {refs[0]} --yes (a snapshot of now is taken first).", data=done)
            ctx.agent.tools.audit.write("snapshot_restored", snapshot=done["snapshot"], before=done["before"],
                                        files=done["files"], decided_by=ctx.by)
            return Reply(f"Restored {done['snapshot']} ({done['files']} files). The state before it is snapshot "
                         f"{done['before']}. Restart the service for every part to pick it up.", data=done)
        if word == "prune":
            keep = 10
            if len(args) > 1:
                if not args[1].isdigit():
                    raise SlashError("Usage: /snapshot prune [how many to keep, default 10]")
                keep = int(args[1])
            gone = store.prune(keep)
            ctx.agent.tools.audit.write("snapshots_pruned", removed=gone, kept=keep, decided_by=ctx.by)
            return Reply(f"Removed {len(gone)} old snapshot(s); kept the newest {keep}.", data={"removed": gone})
    except CheckpointError as exc:
        raise SlashError(str(exc)) from None
    raise SlashError("Usage: /snapshot [create [reason] | restore <id> [--yes] | prune [keep]]")


COMMANDS = [
    Command("rollback", "/rollback [N] [--all]",
            "List workspace checkpoints, or go back to one (your own edits are kept unless --all).", cmd_rollback,
            group="checkpoints", capability="approvals", doors=("cli", "web", "app")),
    Command("snapshot", "/snapshot [create [reason] | restore <id> [--yes] | prune [keep]]",
            "Make, restore or prune snapshots of TolkienAI's own settings and state.", cmd_snapshot,
            aliases=("snap",), group="checkpoints", capability="approvals", doors=("cli", "web", "app")),
]
