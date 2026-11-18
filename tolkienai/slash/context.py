"""Context commands (Hermes-parity Phase 3, item 16): /compress (= /compact).

  /compress                   summarise everything but the last 4 of your turns into one message
  /compress here [N]          keep your last N turns as they are (default 4)
  /compress focus <topic>     the summary keeps what matters for <topic> and drops the rest
  /compress --preview         say what would happen; nothing is sent and nothing changes
  (--dry-run is the same as --preview; the options combine: /compress here 2 focus budget --preview)

The summary is written by the brain in private mode: it gets only the transcript to summarise —
no system prompt, no notes or skills, no tools — and the token counter counts it. The messages it
replaces stay in the conversation's file (under "compressions"); the brain just stops seeing them.
"""

from __future__ import annotations

from ..sessions import SessionError
from . import Command, Reply, SlashContext, SlashError

KEEP_DEFAULT = 4
DOORS = {"cli": "test_chat", "web": "web", "app": "app", "telegram": "telegram", "discord": "discord"}
TRANSCRIPT_MAX = 120_000


def _options(args: list[str]) -> tuple[int, str, bool]:
    keep, topic, preview, i = KEEP_DEFAULT, "", False, 0
    while i < len(args):
        word = args[i].lower()
        if word in ("--preview", "--dry-run"):
            preview = True
        elif word == "here":
            if i + 1 < len(args) and args[i + 1].isdigit():
                keep = int(args[i + 1])
                i += 1
        elif word == "focus":
            rest = [a for a in args[i + 1:] if a.lower() not in ("--preview", "--dry-run")]
            preview = preview or any(a.lower() in ("--preview", "--dry-run") for a in args[i + 1:])
            topic = " ".join(rest).strip()
            if not topic:
                raise SlashError("Usage: /compress focus <topic>")
            break
        else:
            raise SlashError("Usage: /compress [here [N] | focus <topic> | --preview | --dry-run]")
        i += 1
    return keep, topic, preview


def cmd_compress(ctx: SlashContext, args: list[str]) -> Reply:
    keep, topic, preview = _options(args)
    try:
        data = ctx.sessions.get(ctx.session_id)
    except SessionError:
        raise SlashError("There is nothing to compress yet.") from None
    msgs = data["messages"]
    user_at = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
    if len(user_at) <= keep:
        return Reply(f"Nothing to compress: there are {len(user_at)} of your turns and the last {keep} are kept.",
                     data={"compressed": False})
    upto = user_at[-keep] if keep else len(msgs)
    old = [m for m in msgs[:upto] if m.get("text")]
    before_chars = sum(len(m["text"]) for m in old)
    plan = {"messages_replaced": upto, "messages_kept": len(msgs) - upto, "turns_kept": keep,
            "chars_replaced": before_chars, "focus": topic or None}
    if preview:
        return Reply(f"Would summarise {upto} earlier message(s) (~{before_chars:,} characters) into one, and keep "
                     f"the last {keep} of your turns as they are" + (f", focusing on {topic!r}" if topic else "")
                     + ". Nothing was sent or changed.", data={**plan, "compressed": False, "preview": True})
    transcript = "\n\n".join(f"{'OWNER' if m['role'] == 'user' else 'ASSISTANT'}: {m['text']}" for m in old)
    if len(transcript) > TRANSCRIPT_MAX:
        transcript = "[…earliest part cut…]\n\n" + transcript[-TRANSCRIPT_MAX:]
    ask = ("Summarise this conversation between the owner and their assistant, so the assistant can carry on "
           "without the full text. Keep every decision, fact, number, name, open question and promise; drop "
           "small talk. Write plain bullet points, at most about 300 words."
           + (f" Focus on what matters for: {topic}. Leave out what does not." if topic else "")
           + "\n\n--- conversation ---\n" + transcript)
    result = ctx.agent.turn(session_id=ctx.session_id, text=ask, brain=ctx.brain,
                            door_name=DOORS.get(ctx.door, "test_chat"), private=True)
    summary = result.text.strip()
    if not summary or result.status != "complete":
        raise SlashError("The brain did not give a usable summary, so nothing was changed.")
    now = ctx.sessions.compress(ctx.session_id, upto=upto, summary=summary, expected=len(msgs),
                                note={"focus": topic or None, "brain": result.brain, "by": ctx.by})
    ctx.agent.tools.audit.write("session_compressed", session=ctx.session_id, replaced=upto, kept=len(msgs) - upto,
                                focus=topic or None, decided_by=ctx.by)
    return Reply(f"Compressed {upto} earlier message(s) (~{before_chars:,} characters) into a summary of "
                 f"{len(summary):,} characters; the last {keep} of your turns are unchanged. The originals stay "
                 "in the conversation's file.", data={**plan, "compressed": True, "summary": summary,
                                                      "messages_now": now})


COMMANDS = [
    Command("compress", "/compress [here [N] | focus <topic> | --preview | --dry-run]",
            "Summarise the earlier part of this conversation (keep your last N turns; focus on a topic; "
            "--preview shows what would happen).", cmd_compress, group="context"),
    Command("compact", "/compact [here [N] | focus <topic> | --preview | --dry-run]", "Same as /compress.",
            cmd_compress, group="context"),
]
