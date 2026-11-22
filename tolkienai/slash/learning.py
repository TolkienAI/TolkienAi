"""Learning timeline (Hermes-parity Phase 3, item 17): /journey (= /learning, /memory-graph).

Owner decision (Nov 17 2026): until the memory slice (Slice 4) exists, /journey SHOWS THE MEMORY LOG —
the change log of what the owner has written into each bot's memory. Nothing in TolkienAI learns by
itself yet, so this is the honest timeline: every change to a bot's MEMORY.md and topic files, newest
first, across every bot (the chief included).

Where it comes from (the bot-settings slice, already built — no new log was invented):
  ~/.tolkienai/bots/<id>/memory/changes.json    each change: id, when, file, action, who, +/- lines, diff
  ~/.tolkienai/bots/<id>/memory/history/<id>.json   the file before and after, so a change can be undone
Written by `BotFiles._save` whenever the owner (API, app or terminal) or an import changes memory.

  /journey [list] [N]            the last N changes (default 20, at most 100), every bot
  /journey bot <id> [N]          one bot's changes
  /journey show <change id>      one change in full, with its diff
  /journey edit|delete <id>      reserved for learned entries (Slice 4); says how to change memory today

Read-only: it never writes anything. Undo stays where it was:
POST /api/v1/bots/<id>/memory/changes/<change>/undo.
"""

from __future__ import annotations

from .. import hostos
from . import Command, Reply, SlashContext, SlashError

DEFAULT_SHOWN = 20
MAX_SHOWN = 100
USAGE = "Usage: /journey [list [N] | bot <id> [N] | show <change id>]"
SLICE4 = ("Learned entries need the memory slice (Slice 4), which is not built: nothing in TolkienAI learns by "
          "itself yet, so there is nothing learned to {word}. To change what a bot remembers, edit its memory "
          "(PUT /api/v1/bots/<id>/memory, or the bot's Memory page); to take a change back, undo it: "
          "POST /api/v1/bots/<id>/memory/changes/<change>/undo.")


def _files(ctx: SlashContext):
    from ..crew.settings import BotFiles
    if ctx.crew is not None and getattr(ctx.crew, "files", None) is not None:
        return ctx.crew.files
    return BotFiles(ctx.home / "bots")


def _names(ctx: SlashContext) -> dict:
    try:
        from ..crew.bots import chief_bot
        from ..storage import read_json
        path = ctx.crew.bots.path if ctx.crew is not None else ctx.home / "bots.json"
        data = read_json(path, None) or {}       # read only: no lock file, nothing written
        bots = [chief_bot(data.get("chief") or {})] + list(data.get("bots") or [])
        return {b["id"]: b["name"] for b in bots}
    except Exception:                           # names are a courtesy; ids are enough
        return {}


def _bot_ids(files) -> list[str]:
    from ..crew.settings import BOT_ID
    root = files.root
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir()
                  if p.is_dir() and not hostos.is_link(p) and BOT_ID.match(p.name))


def _count(word: str | None) -> int:
    if word is None:
        return DEFAULT_SHOWN
    if not word.isdigit() or int(word) < 1:
        raise SlashError(USAGE)
    return min(int(word), MAX_SHOWN)


def _row(change: dict, bot_id: str, names: dict) -> dict:
    keep = ("id", "at", "file", "action", "by", "by_name", "added", "removed", "summary", "undo_of", "undone_by")
    return {"bot": bot_id, "bot_name": names.get(bot_id, bot_id), **{k: change.get(k) for k in keep}}


def _line(row: dict) -> str:
    who = row["by_name"] or row["by"] or "?"
    undone = f"  [undone by {row['undone_by']}]" if row.get("undone_by") else ""
    return (f"{row['at']}  {row['id']}  {row['bot_name']}: {row['summary']} "
            f"(+{row['added']} −{row['removed']}) · by {who}{undone}")


def cmd_journey(ctx: SlashContext, args: list[str]) -> Reply:
    word = args[0].lower() if args else "list"
    if word in ("edit", "delete"):
        if len(args) < 2:
            raise SlashError(f"Usage: /journey {word} <id>")
        return Reply(SLICE4.format(word=word), data={"memory_built": False, "needs": "Slice 4 (memory)",
                                                     "asked": word, "view": "memory_log"})
    files, names = _files(ctx), _names(ctx)
    if word == "show":
        if len(args) < 2:
            raise SlashError("Usage: /journey show <change id>")
        wanted = args[1]
        for bot_id in _bot_ids(files):
            for change in files.changes(bot_id, limit=10_000):
                if change.get("id") == wanted:
                    row = _row(change, bot_id, names)
                    diff = change.get("diff") or "(no line changes)"
                    return Reply(_line(row) + "\n\n" + diff,
                                 data={"memory_built": False, "view": "memory_log", "change": {**row, "diff": diff}})
        raise SlashError(f"There is no memory change {wanted!r} (only each bot's last 300 are kept).")
    if word == "bot":
        if len(args) < 2:
            raise SlashError("Usage: /journey bot <id> [N]")
        bot_ref = args[1].lower()
        ids = [i for i in _bot_ids(files) if i == bot_ref or names.get(i, "").lower() == bot_ref]
        if not ids:
            raise SlashError(f"No bot {args[1]!r} has a memory log.")
        limit = _count(args[2] if len(args) > 2 else None)
    elif word == "list" or word.isdigit():
        ids = _bot_ids(files)
        limit = _count(args[1] if word == "list" and len(args) > 1 else (word if word.isdigit() else None))
    else:
        raise SlashError(USAGE)
    rows = []
    for bot_id in ids:
        rows += [_row(c, bot_id, names) | {"_epoch": c.get("epoch", 0)} for c in files.changes(bot_id, limit=limit)]
    rows.sort(key=lambda r: r["_epoch"], reverse=True)
    rows = [{k: v for k, v in r.items() if k != "_epoch"} for r in rows[:limit]]
    head = ("Memory log — what you have written into your bots' memory, newest first. (Nothing learns by itself "
            "yet: the learning timeline arrives with the memory slice.)")
    if not rows:
        text = head + "\n\nNo memory changes yet. Give a bot something to remember on its Memory page."
    else:
        text = head + "\n\n" + "\n".join(_line(r) for r in rows) + (
            "\n\n/journey show <change id> for the full change; undo it from the bot's Memory page.")
    return Reply(text, data={"memory_built": False, "view": "memory_log", "changes": rows, "count": len(rows),
                             "source": "~/.tolkienai/bots/<id>/memory/changes.json"})


COMMANDS = [
    Command("journey", "/journey [list [N] | bot <id> [N] | show <change id>]",
            "The memory log: every change you made to your bots' memory, newest first.", cmd_journey,
            group="learning"),
    Command("learning", "/learning [list [N] | bot <id> [N] | show <change id>]", "Same as /journey.", cmd_journey,
            group="learning"),
    Command("memory-graph", "/memory-graph [list [N] | bot <id> [N] | show <change id>]", "Same as /journey.",
            cmd_journey, group="learning"),
]
