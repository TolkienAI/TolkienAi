"""Prompt commands (Hermes-parity Phase 3, item 11): /prompt (= /compose), /queue (= /q), /steer, /btw.

/prompt   write the next message in your editor ($VISUAL / $EDITOR, as markdown), then it is sent.
          In the apps it opens their own composer (the reply's `prefill`, with data.compose = true).
/queue    prompts waiting to be sent one after another, after the current turn: add, list, edit, rm,
          move, clear, next. The terminal sends them by itself as each turn ends; an app asks for
          the next one with `/queue next`. Kept per conversation in the state folder.
/steer    a message for the turn that is running now: delivered right after its next tool call,
          without stopping it. If nothing is running, it joins your next message.
/btw      a side question about this conversation, answered from a copy of it — nothing is added
          to the conversation itself, and the side answer uses no tools.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import threading

from ..sessions import SessionError, new_session_id
from ..storage import locked, read_json, write_json
from . import Command, Reply, SlashContext, SlashError

MAX_QUEUED = 20
PROMPT_MAX = 32_000
_LOCK = threading.Lock()


class PromptQueue:
    """Queued prompts per conversation: <state>/prompt-queues.json."""

    def __init__(self, ctx: SlashContext):
        self.path = ctx.sessions.dir.parent / "prompt-queues.json"
        self.session = ctx.session_id

    def _all(self) -> dict:
        data = read_json(self.path, None)
        return data if isinstance(data, dict) else {}

    def items(self) -> list[str]:
        with locked(self.path):
            return list(self._all().get(self.session, []))

    def change(self, fn) -> list[str]:
        with _LOCK, locked(self.path):
            data = self._all()
            items = list(data.get(self.session, []))
            fn(items)
            if items:
                data[self.session] = items
            else:
                data.pop(self.session, None)
            write_json(self.path, data)
            return items


def queued(sessions, session_id: str) -> int:
    """How many prompts wait in this conversation's queue (for the chat API's answer)."""
    try:
        data = read_json(sessions.dir.parent / "prompt-queues.json", None)
    except Exception:
        return 0
    return len((data or {}).get(session_id) or []) if isinstance(data, dict) else 0


def _number(text: str, items: list, what: str = "N") -> int:
    if not text.isdigit() or not 1 <= int(text) <= len(items):
        raise SlashError(f"{what} is a number from the queue: 1 to {len(items)}." if items else
                         "The queue is empty.")
    return int(text) - 1


def _show(items: list[str]) -> str:
    if not items:
        return "The queue is empty."
    return "Queued, in order:\n" + "\n".join(f"  {i}. {' '.join(t.split())[:100]}" for i, t in enumerate(items, 1))


def cmd_queue(ctx: SlashContext, args: list[str]) -> Reply:
    queue = PromptQueue(ctx)
    word = args[0].lower() if args else "list"
    if word == "list":
        items = queue.items()
        return Reply(_show(items), data={"queue": items})
    if word == "clear":
        queue.change(lambda items: items.clear())
        return Reply("The queue is cleared.", data={"queue": []})
    if word == "next":
        box: dict = {}
        items = queue.change(lambda items: box.update(next=items.pop(0)) if items else None)
        if "next" not in box:
            return Reply("The queue is empty.", data={"queue": []})
        return Reply(f"Sending the next queued prompt ({len(items)} left).", send=box["next"], data={"queue": items})
    if word == "rm":
        def rm(items):
            items.pop(_number(args[1] if len(args) > 1 else "", items))
        items = queue.change(rm)
        return Reply(_show(items), data={"queue": items})
    if word == "edit":
        if len(args) < 3:
            raise SlashError("Usage: /queue edit N <prompt>")

        def edit(items):
            items[_number(args[1], items)] = " ".join(args[2:])[:PROMPT_MAX]
        items = queue.change(edit)
        return Reply(_show(items), data={"queue": items})
    if word == "move":
        if len(args) != 3:
            raise SlashError("Usage: /queue move A B")

        def move(items):
            a, b = _number(args[1], items, "A"), _number(args[2], items, "B")
            items.insert(b, items.pop(a))
        items = queue.change(move)
        return Reply(_show(items), data={"queue": items})
    prompt = " ".join(args)[:PROMPT_MAX]

    def add(items):
        if len(items) >= MAX_QUEUED:
            raise SlashError(f"The queue holds at most {MAX_QUEUED} prompts.")
        items.append(prompt)
    items = queue.change(add)
    return Reply(f"Queued as number {len(items)}. It is sent after the current turn.", data={"queue": items})


def _edit_in_editor(initial: str) -> str | None:
    """Open $VISUAL / $EDITOR on a markdown file holding `initial`; the saved text, or None (no editor)."""
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if not editor:
        return None
    fd, path = tempfile.mkstemp(prefix="tolkienai-prompt-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(initial)
        subprocess.run([*shlex.split(editor), path], check=False)
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def cmd_prompt(ctx: SlashContext, args: list[str]) -> Reply:
    initial = " ".join(args)
    if ctx.door != "cli":                                  # the app opens its own composer
        return Reply("Write your message in the composer, then send it.", prefill=initial,
                     data={"compose": True, "format": "markdown"})
    editor = ctx.state.get("editor") or _edit_in_editor
    written = editor(initial)
    if written is None:
        return Reply("No editor is set: export EDITOR (or VISUAL), e.g. EDITOR=nano. Your text is in the box.",
                     prefill=initial)
    text = written.strip()
    if not text:
        return Reply("The file was empty, so nothing was sent.")
    return Reply("", send=text[:PROMPT_MAX])


def cmd_steer(ctx: SlashContext, args: list[str]) -> Reply:
    text = " ".join(args).strip()
    if not text:
        raise SlashError("Usage: /steer <message> — delivered to the running turn after its next tool call.")
    waiting = ctx.agent.steer(ctx.session_id, text)
    return Reply(f"Noted. It goes to the turn right after its next tool call ({waiting} waiting); if nothing is "
                 "running, it joins your next message.", data={"waiting": waiting})


def cmd_btw(ctx: SlashContext, args: list[str]) -> Reply:
    question = " ".join(args).strip()
    if not question:
        raise SlashError("Usage: /btw <question> — a side question; the conversation is not changed.")
    side = new_session_id("btw")
    try:
        ctx.sessions.fork(ctx.session_id, side, door=ctx.door)
    except SessionError:                                   # nothing in this conversation yet: ask fresh
        pass
    door_name = {"web": "web", "app": "app", "telegram": "telegram"}.get(ctx.door, "test_chat")
    result = ctx.agent.turn(session_id=side, text=question, brain=ctx.brain, door_name=door_name, no_tools=True)
    try:
        ctx.sessions.set_flag(side, "closed", True)       # kept for the record; never offered as a chat
    except SessionError:
        pass
    return Reply(f"(by the way) {result.text}", data={"side_session": side, "brain": result.brain})


COMMANDS = [
    Command("prompt", "/prompt [initial text]",
            "Write your next message in your editor ($EDITOR, markdown), then send it.", cmd_prompt, group="prompt"),
    Command("compose", "/compose [initial text]", "Same as /prompt.", cmd_prompt, group="prompt"),
    Command("queue", "/queue [<prompt> | list | edit N <prompt> | rm N | move A B | clear | next]",
            "Queue prompts to send one after another after the current turn; manage the queue.", cmd_queue,
            aliases=("q",), group="prompt"),
    Command("steer", "/steer <message>",
            "Send a message to the running turn: it arrives after its next tool call, without stopping it.",
            cmd_steer, group="prompt"),
    Command("btw", "/btw <question>",
            "Ask a side question about this conversation without adding anything to it.", cmd_btw, group="prompt",
            doors=("cli", "web", "app", "telegram")),
]
