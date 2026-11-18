"""Learning timeline (Hermes-parity Phase 3, item 17): /journey (= /learning, /memory-graph). A STUB.

The timeline of what the agent has learned needs the memory slice (Slice 4), which is not built:
today nothing in TolkienAI learns by itself. What exists is each bot's memory that the owner writes
(MEMORY.md and topic files, with a change log and undo — the bot-settings slice). This command does
not invent a memory system in the meantime; it says so, and points at what exists. When Slice 4
lands, `list`, `edit <id>` and `delete <id>` get their real meaning here.
"""

from __future__ import annotations

from . import Command, Reply, SlashContext, SlashError

NOT_BUILT = ("Memory is not built yet: the learning timeline needs the memory slice (Slice 4), so there is "
             "nothing the agent has learned by itself to show. What you have told a bot to remember is in its "
             "memory — GET /api/v1/bots/<id>/memory, with its change log at /memory/changes (each change can be "
             "undone).")


def cmd_journey(ctx: SlashContext, args: list[str]) -> Reply:
    word = args[0].lower() if args else "list"
    if word not in ("list", "edit", "delete"):
        raise SlashError("Usage: /journey [list | edit <id> | delete <id>]")
    if word in ("edit", "delete") and len(args) < 2:
        raise SlashError(f"Usage: /journey {word} <id>")
    return Reply(NOT_BUILT, data={"memory_built": False, "needs": "Slice 4 (memory)", "asked": word,
                                  "what_exists": "each bot's owner-written memory: GET /api/v1/bots/<id>/memory"})


COMMANDS = [
    Command("journey", "/journey [list | edit <id> | delete <id>]",
            "The timeline of what the agent has learned (needs the memory slice — not built yet).", cmd_journey,
            group="learning"),
    Command("learning", "/learning [list | edit <id> | delete <id>]", "Same as /journey.", cmd_journey,
            group="learning"),
    Command("memory-graph", "/memory-graph [list | edit <id> | delete <id>]", "Same as /journey.", cmd_journey,
            group="learning"),
]
