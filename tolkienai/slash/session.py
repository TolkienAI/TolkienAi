"""Session commands (Hermes-parity Phase 3, item 10):
/new /reset /clear /history /save /retry /title /undo /rewind.

They work on the real conversation store (tolkienai/sessions.py). Nothing a
command does is lost for good: /undo, /retry and /rewind drop messages from the
conversation the brain sees, but the dropped messages stay in the conversation's
file (under "rewinds"); /new and /clear start a new conversation and keep the old.
"""

from __future__ import annotations

import time

from ..exporting import FORMATS, export, redactor
from ..sessions import SessionError, new_session_id
from . import Command, Reply, SlashContext, SlashError

HISTORY_DEFAULT = 20


def _turns(ctx: SlashContext) -> list[tuple[int, str]]:
    try:
        return ctx.sessions.user_turns(ctx.session_id)
    except SessionError:
        return []


def _count(args: list[str], default: int, what: str) -> int:
    if not args:
        return default
    if not args[0].isdigit() or int(args[0]) < 1:
        raise SlashError(f"{what} is a whole number of 1 or more.")
    return int(args[0])


def cmd_new(ctx: SlashContext, args: list[str]) -> Reply:
    name = " ".join(args).strip()
    new_id = new_session_id(ctx.door, name)
    if name:
        ctx.sessions.set_title(new_id, name, door=ctx.door)
    return Reply(f"New conversation{f' “{name}”' if name else ''} ({new_id}). The earlier one is kept.",
                 session_id=new_id, data={"previous": ctx.session_id})


def cmd_clear(ctx: SlashContext, args: list[str]) -> Reply:
    reply = cmd_new(ctx, [])
    reply.clear_screen = True
    return reply


def cmd_history(ctx: SlashContext, args: list[str]) -> Reply:
    limit = 10_000 if args[:1] == ["all"] else _count(args, HISTORY_DEFAULT, "The number of messages")
    try:
        data = ctx.sessions.get(ctx.session_id)
    except SessionError:
        return Reply("Nothing in this conversation yet.", data={"messages": []})
    msgs = [m for m in data["messages"] if m.get("text")][-limit:]
    if not msgs:
        return Reply("Nothing in this conversation yet.", data={"messages": []})
    lines = [f"{data.get('title') or ctx.session_id} — {len(data['messages'])} messages"
             + (f", showing the last {len(msgs)}" if len(msgs) < len(data["messages"]) else "")]
    for m in msgs:
        who = "you" if m["role"] == "user" else (m.get("bot") or "tolkienai")
        text = " ".join(m["text"].split())
        lines.append(f"[{(m.get('at') or '')[11:16]}] {who}: {text[:300]}{'…' if len(text) > 300 else ''}")
    return Reply("\n".join(lines), data={"messages": [{k: m.get(k) for k in ("role", "text", "at", "brain")}
                                                      for m in msgs]})


SAVE_USAGE = "Usage: /save <json|md|html> [filename] [redact] — e.g. /save md notes.md redact"


def cmd_save(ctx: SlashContext, args: list[str]) -> Reply:
    if not args or args[0].lower() not in FORMATS:
        return Reply(SAVE_USAGE)
    fmt = args[0].lower()
    rest = args[1:]
    redact = bool(rest) and rest[-1].lower() == "redact"
    if redact:
        rest = rest[:-1]
    try:
        data = ctx.sessions.get(ctx.session_id)
    except SessionError:
        raise SlashError("Nothing to save: this conversation is empty.") from None
    # The service's own secret values are always taken out; `redact` takes out much more (see exporting.py).
    body, ctype = export(data, fmt, redact=redactor(ctx.agent.secrets.redact) if redact else
                         ctx.agent.secrets.redact, redacted=redact)
    name = rest[0] if rest else f"{ctx.session_id}-{time.strftime('%Y%m%d-%H%M%S')}.{fmt}"
    if not name.lower().endswith(f".{fmt}"):
        name += f".{fmt}"
    return Reply(f"Saved {len(data['messages'])} messages as {fmt.upper()}"
                 + (" (redacted)" if redact else "") + f": {name}", file=(name, body, ctype),
                 data={"format": fmt, "redacted": redact})


def cmd_retry(ctx: SlashContext, args: list[str]) -> Reply:
    turns = _turns(ctx)
    if not turns:
        raise SlashError("There is no earlier message to retry.")
    index, text = turns[-1]
    ctx.sessions.truncate(ctx.session_id, index)
    return Reply("Sending your last message again.", send=text)


def cmd_title(ctx: SlashContext, args: list[str]) -> Reply:
    if not args:
        try:
            title = ctx.sessions.get(ctx.session_id).get("title")
        except SessionError:
            title = ""
        return Reply(f"This conversation is called “{title}”." if title else
                     "This conversation has no title. Set one: /title <name>", data={"title": title or ""})
    title = ctx.sessions.set_title(ctx.session_id, " ".join(args), door=ctx.door)
    return Reply(f"Title set: “{title}”.", data={"title": title})


def cmd_undo(ctx: SlashContext, args: list[str]) -> Reply:
    n = _count(args, 1, "N")
    turns = _turns(ctx)
    if n > len(turns):
        raise SlashError(f"There are only {len(turns)} of your messages in this conversation.")
    index, text = turns[-n]
    ctx.sessions.truncate(ctx.session_id, index)
    return Reply(f"Backed up {n} turn{'s' if n > 1 else ''}. Your message is back in the box to edit and send.",
                 prefill=text)


def cmd_rewind(ctx: SlashContext, args: list[str]) -> Reply:
    turns = _turns(ctx)
    if not turns:
        raise SlashError("There is nothing to rewind to yet.")
    if not args:
        lines = ["Your earlier messages — /rewind N to edit and resend one, /rewind fork N to branch from there:"]
        lines += [f"  {i}. {' '.join(t.split())[:100]}" for i, (_, t) in enumerate(turns, 1)]
        return Reply("\n".join(lines), data={"prompts": [t for _, t in turns]})
    fork = args[0].lower() == "fork"
    number = args[1:2] if fork else args[:1]
    if not number or not number[0].isdigit() or not 1 <= int(number[0]) <= len(turns):
        raise SlashError(f"Usage: /rewind [N | fork N] — N from 1 to {len(turns)}.")
    index, text = turns[int(number[0]) - 1]
    if fork:
        new_id = new_session_id(ctx.door, "fork")
        ctx.sessions.fork(ctx.session_id, new_id, upto_index=index, door=ctx.door)
        return Reply(f"Forked into a new conversation ({new_id}) just before message {number[0]}; the original "
                     "is unchanged. Edit the message and send it.", session_id=new_id, prefill=text)
    ctx.sessions.truncate(ctx.session_id, index)
    return Reply(f"Rewound to message {number[0]}. Edit it and send it again.", prefill=text)


COMMANDS = [
    Command("new", "/new [name]", "Start a new conversation: a fresh session id and an empty history.", cmd_new),
    Command("reset", "/reset [name]", "Same as /new.", cmd_new),
    Command("clear", "/clear", "Clear the screen and start a new conversation.", cmd_clear),
    Command("history", "/history [N | all]", "Show this conversation's messages (the last 20 by default).",
            cmd_history),
    Command("save", "/save <json|md|html> [filename] [redact]",
            "Export this conversation; add `redact` to take out keys, e-mails, numbers. Bare /save shows usage.",
            cmd_save),
    Command("retry", "/retry", "Send your last message again (its old answer is dropped).", cmd_retry),
    Command("title", "/title [name]", "Show or set this conversation's title.", cmd_title),
    Command("undo", "/undo [N]", "Back up N of your turns (default 1) and put that message back to edit.", cmd_undo),
    Command("rewind", "/rewind [N | fork N]",
            "Go back to an earlier message to edit and resend it — or fork a new conversation from there.",
            cmd_rewind),
]
