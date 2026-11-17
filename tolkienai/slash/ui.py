"""Terminal commands (Hermes-parity Phase 3, item 18): /redraw.

/help (every door) lists the commands this door has.
"""

from __future__ import annotations

from . import Command, Reply, SlashContext


def cmd_redraw(ctx: SlashContext, args: list[str]) -> Reply:
    return Reply("", redraw=True)


def cmd_help(ctx: SlashContext, args: list[str]) -> Reply:
    from . import registry
    rows = registry(ctx.plugins).palette(ctx.door)
    width = max((len(r["usage"]) for r in rows), default=10)
    return Reply("\n".join(f"{r['usage']:<{width}}  {r['summary']}" for r in rows), data={"commands": rows})


COMMANDS = [
    Command("redraw", "/redraw", "Repaint the whole terminal (when the screen has drifted).", cmd_redraw,
            group="terminal", doors=("cli",)),
    Command("commands", "/commands", "List the slash commands this door has.", cmd_help, aliases=("palette",),
            group="terminal"),
]
