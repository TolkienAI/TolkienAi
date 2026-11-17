"""Handoff commands (Hermes-parity Phase 3, item 15): /handoff, /branch (= /fork).

/handoff <telegram|discord>   carry on this conversation in that messaging door: the door switches the
                              owner's chat to it and says so. This conversation is not changed.
/branch [--here] [name]       branch this conversation: a copy that goes its own way from here. With
                              --here the branch opens in this door; without it, it is handed to the
                              owner's messaging door (Telegram if it is set up, else Discord).
/fork                         the same as /branch.

The doors that exist: Telegram, and Discord once its plugin is on and set up. Slack and Matrix are
not built.
"""

from __future__ import annotations

from ..handoff import DOORS, HandoffInbox
from ..sessions import SessionError, new_session_id
from ..storage import read_json
from . import Command, Reply, SlashContext, SlashError


def _ready(ctx: SlashContext, door: str) -> str | None:
    """None when the door can take a conversation; else why not."""
    secrets, cfg = ctx.agent.secrets, ctx.agent.cfg
    if door == "telegram":
        if not ((cfg.get("doors") or {}).get("telegram") or {}).get("enabled"):
            return "the Telegram door is switched off"
        if not secrets.has("TELEGRAM_BOT_TOKEN"):
            return "the Telegram door is not set up (no TELEGRAM_BOT_TOKEN in secrets.env)"
        return None
    if door == "discord":
        on = ctx.plugins.enabled("discord-door") if ctx.plugins is not None else bool(
            ((read_json(ctx.home / "plugins.json", None) or {}).get("plugins") or {}).get("discord-door", {})
            .get("enabled"))
        if not on:
            return "the Discord door plugin is switched off"
        if not secrets.has("DISCORD_BOT_TOKEN") or not (cfg.get("discord") or {}).get("owner_id"):
            return "the Discord door is not set up (DISCORD_BOT_TOKEN and discord.owner_id)"
        return None
    return f"there is no {door} door (Telegram and Discord are the ones that exist)"


def _inbox(ctx: SlashContext) -> HandoffInbox:
    return HandoffInbox(ctx.home / "state" / "handoffs.json")


def _about(ctx: SlashContext, session_id: str) -> tuple[str, str]:
    try:
        data = ctx.sessions.get(session_id)
    except SessionError:
        return "", ""
    last = next((m.get("text", "") for m in reversed(data["messages"]) if m.get("text")), "")
    return data.get("title") or "", last


def cmd_handoff(ctx: SlashContext, args: list[str]) -> Reply:
    if not args:
        raise SlashError("Usage: /handoff <telegram|discord>")
    door = args[0].lower()
    if door == ctx.door:
        raise SlashError(f"You are already on {door}.")
    why = _ready(ctx, door)
    if why:
        raise SlashError(f"Cannot hand off to {door}: {why}.")
    title, last = _about(ctx, ctx.session_id)
    _inbox(ctx).put(door, ctx.session_id, title=title, last=last, by=ctx.by)
    ctx.agent.tools.audit.write("session_handed_off", session=ctx.session_id, door=door, decided_by=ctx.by)
    return Reply(f"Handed off to {door.capitalize()}: carry on there, where this conversation will be waiting. "
                 "This one is unchanged.", data={"door": door, "session_id": ctx.session_id})


def cmd_branch(ctx: SlashContext, args: list[str]) -> Reply:
    here = "--here" in args
    name = " ".join(a for a in args if a != "--here").strip()
    target = None
    if not here:
        target = next((d for d in DOORS if d != ctx.door and _ready(ctx, d) is None), None)
        if target is None:
            raise SlashError("There is no messaging door set up to branch to. Use /branch --here [name] to branch "
                             "in this door.")
    branch_id = new_session_id(ctx.door if here else target, name or "branch")
    try:
        copy = ctx.sessions.fork(ctx.session_id, branch_id, title=name, door=ctx.door)
    except SessionError:
        raise SlashError("There is nothing in this conversation to branch yet.") from None
    ctx.agent.tools.audit.write("session_branched", session=ctx.session_id, branch=branch_id,
                                door=ctx.door if here else target, decided_by=ctx.by)
    if here:
        return Reply(f"Branched into {branch_id}{f' “{name}”' if name else ''}; you are in the branch now. The "
                     "original is unchanged.", session_id=branch_id, data={"branch": branch_id})
    title, last = copy.get("title") or name, _about(ctx, branch_id)[1]
    _inbox(ctx).put(target, branch_id, title=title, last=last, by=ctx.by)
    return Reply(f"Branched into {branch_id} and sent it to {target.capitalize()}; you stay here in the original.",
                 data={"branch": branch_id, "door": target})


COMMANDS = [
    Command("handoff", "/handoff <telegram|discord>", "Carry on this conversation in a messaging door.", cmd_handoff,
            group="handoff", doors=("cli", "web", "app", "telegram", "discord")),
    Command("branch", "/branch [--here] [name]",
            "Branch this conversation: to your messaging door, or with --here, right here.", cmd_branch,
            group="handoff", doors=("cli", "web", "app", "telegram", "discord")),
    Command("fork", "/fork [--here] [name]", "Same as /branch.", cmd_branch, group="handoff",
            doors=("cli", "web", "app", "telegram", "discord")),
]
