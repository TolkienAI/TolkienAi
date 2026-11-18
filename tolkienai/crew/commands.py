"""`tolkienai bot …` and `tolkienai task …` — the crew from the terminal.

  tolkienai bot add NAME --role "…" [--personality "…"] [--color #rrggbb] [--glyph W]
                         [--brain NAME] [--tools files,commands,web] [--group "…"]
  tolkienai bot list | show NAME | edit NAME [the same options, plus --name] | remove NAME
  tolkienai task assign [--bot NAME] "what to do" [--run]
  tolkienai task list [--bot NAME] [--all] | show ID | reassign ID BOT | cancel ID | run [ID]

Without `--bot`, the chief picks the bot by role match and says which one.
With the Advanced Delegation plugin switched on, `task assign` consults its
model and profile routes too, the same as a task queued through the service.
A queued task is worked by the running service; `--run` (or `task run`) works
it in this terminal instead. Approvals are the usual queue: `tolkienai approvals`.
"""

from __future__ import annotations

import getpass
import json
import sys

from ..approvals import describe
from ..audit import AuditError
from . import tasks as T
from .bots import BotError, tools_words
from .chief import Crew, CrewError, WarningNeeded
from .tasks import TaskError


def crew_for(agent) -> Crew:
    """The crew behind an agent — the one place the terminal makes it. Tasks queued from the terminal
    consult Advanced Delegation's routes too (owner decision, Nov 17 2026), exactly as tasks queued
    through the service do; while that plugin is switched off it changes nothing."""
    return wire_delegation(Crew(agent))


def wire_delegation(crew: Crew) -> Crew:
    """Give the crew's agent the Advanced Delegation planner, unless one is already there (the service's
    WebApp installs its own)."""
    if getattr(crew.agent, "delegation", None) is None:
        crew.agent.delegation = terminal_delegation(crew)
    return crew


def terminal_delegation(crew: Crew):
    """The planner the service's WebApp installs, made for the terminal: the same plugin, the same
    owner files (delegation.json, plugins.json in the owner's data folder), read fresh for every task."""
    def plan(text: str, bot: dict):
        from ..plugins.delegation import Delegation
        from ..plugins.registry import PluginHost, PluginRegistry
        registry = PluginRegistry(PluginHost(agent=crew.agent, crew=crew, home=crew.bots.path.parent),
                                  builtins=[Delegation], load_git=False)
        plugin = registry.builtin(Delegation.id)
        return plugin.planner(text, bot) if plugin is not None else None
    return plan


def _crew() -> Crew:
    from .. import cli
    return crew_for(cli._agent())


def _by() -> str:
    return f"cli:{getpass.getuser()}"


def _bucket(b: dict) -> str:
    return (f"{b['total_tokens']:,} tokens over {b['turns']} turn(s) · est. cost ${b['est_cost_usd']:.2f}"
            if b["turns"] else "nothing spent")


def _card(card: dict, detail: bool = False) -> str:
    avatar = card["avatar"]
    brain = card["brain"] or f"default ({card['brain_effective']})"
    counts = card["tasks"]
    doing = (f"{counts[T.RUNNING] + counts[T.WAITING]} working" if counts[T.RUNNING] + counts[T.WAITING] else "")
    lines = [f"[{avatar['glyph']}] {card['name']}" + ("  (the chief)" if card["is_chief"] else f"  · id {card['id']}")
             + f"  · {card['status']}",
             f"    role   : {card['role'] or '(none given)'}",
             f"    avatar : {avatar['color']} · glyph {avatar['glyph']}"
             + (f" · group {card['group']}" if card["group"] else ""),
             f"    brain  : {brain}" + (" · ABLITERATED — every task needs the warning confirmed"
                                         if card["brain_kind"] == "abliterated" else ""),
             f"    tools  : {tools_words(card['tools'])}",
             "    tasks  : " + (", ".join(x for x in (doing, f"{counts[T.QUEUED]} queued" if counts[T.QUEUED] else "",
                                                       f"{counts[T.DONE]} done" if counts[T.DONE] else "",
                                                       f"{counts[T.FAILED]} failed" if counts[T.FAILED] else "")
                                              if x) or "none yet") + f" · {card['thread_count']} thread(s)",
             f"    spent  : {_bucket(card['usage']['since_reset'])} since last reset"]
    if card["last_activity"]:
        lines.append(f"    last   : {card['last_activity']['at']} — {card['last_activity']['preview']}")
    if detail and card.get("personality"):
        lines.append("    personality :")
        lines += [f"      {line}" for line in card["personality"].splitlines()]
    return "\n".join(lines)


def _task_line(task: dict) -> str:
    return (f"{task['id']}  {task['status']:14} {task['bot_name']:14} {task['created_at']}  {task['title']}"
            + (f"  (waiting on {task['approval_id']})" if task.get("approval_id") else ""))


def _fields(args) -> dict:
    out = {}
    for key in ("name", "role", "personality", "brain", "tools", "group"):
        if getattr(args, key, None) is not None:
            out[key] = getattr(args, key)
    avatar = {k: v for k, v in (("color", getattr(args, "color", None)), ("glyph", getattr(args, "glyph", None)))
              if v is not None}
    if avatar:
        out["avatar"] = avatar
    return out


def cmd_bot(args) -> int:
    crew = _crew()
    try:
        if args.action == "list":
            cards = crew.roster()
            if args.json:
                print(json.dumps(cards, indent=2, ensure_ascii=False))
                return 0
            print(f"The crew ({len(cards) - 1} bot(s) + the chief) · file: {crew.bots.path}")
            for card in cards:
                print("\n" + _card(card))
            if len(cards) == 1:
                print('\nNo bots yet. Make one:  tolkienai bot add Wren --role "drafts posts"')
            return 0
        if args.action == "show":
            card = crew.card(args.ref)
            if args.json:
                print(json.dumps(card, indent=2, ensure_ascii=False))
                return 0
            print(_card(card, detail=True))
            for task in crew.tasks.list(bot=card["id"])[-10:]:
                print("    " + _task_line(task))
            return 0
        if args.action == "add":
            fields = _fields(args)
            fields.setdefault("role", "")
            bot = crew.add_bot(by=_by(), **fields)
            print(f"Added {bot['name']} to the crew.\n\n{_card(crew.card(bot['id']), detail=True)}")
            if bot["tools"]:
                print("\nIts tools are on the chief's leash: the approved command list runs directly, anything "
                      "else waits for your yes.")
            else:
                print("\nIt is chat-only: it cannot run commands, touch files or read the web. If a task needs "
                      "that, it will ask you instead.")
            return 0
        if args.action == "edit":
            changes = _fields(args)
            if not changes:
                print("Nothing to change. Options: --name --role --personality --color --glyph --brain --tools --group")
                return 1
            bot, changed = crew.edit_bot(args.ref, changes, by=_by())
            print((f"Changed {bot['name']}: {', '.join(changed)}." if changed
                   else f"{bot['name']} already was like that.")
                  + f"\n\n{_card(crew.card(bot['id']), detail=True)}")
            return 0
        if args.action == "remove":
            bot = crew.bots.get(args.ref)
            if not args.yes:
                if not sys.stdin.isatty() or input(f"Remove {bot['name']} from the crew? Its past threads are "
                                                   "kept. Type its name to confirm: ").strip() != bot["name"]:
                    print("Not removed.")
                    return 1
            removed = crew.remove_bot(bot["id"], by=_by())
            print(f"Removed {removed['name']} from the crew. Its past tasks and threads are kept.")
            return 0
    except (BotError, CrewError, TaskError) as exc:
        print(f"Not done: {exc}")
        return 1
    except AuditError as exc:
        print(f"Not done — the audit log could not be written, so nothing was changed: {exc}")
        return 2
    return 2


def _print_progress(event: str, task: dict, text: str) -> None:
    if event == "report":
        return
    mark = "⏳" if event == "waiting-review" else "·"
    print(f"  {mark} [{task['id']} {task['bot_name']}] {text}", flush=True)
    if event == "waiting-review" and task.get("approval_id"):
        print(f"      decide in another terminal:  tolkienai approve {task['approval_id']}   or   "
              f"tolkienai deny {task['approval_id']}", flush=True)


def assign_from_terminal(crew: Crew, text: str, *, bot=None, door: str = "cli", origin_session: str | None = None,
                         routed=None) -> dict | None:
    """Assign a task, showing the abliterated warning first if the bot's brain needs it."""
    confirm = False
    while True:
        try:
            if routed is not None:
                return crew.handoff(routed, session_id=origin_session, door=door, by=_by(),
                                    confirm_warning=confirm)
            return crew.assign(text, bot=bot, by=_by(), door=door, origin_session=origin_session,
                               confirm_warning=confirm)
        except WarningNeeded as exc:
            if confirm:
                raise
            print(f"\n⚠️  {exc.warning}")
            if not sys.stdin.isatty() or input("Type YES to continue: ").strip() != "YES":
                print(f"Not assigned: {exc}")
                return None
            confirm = True


def work_here(crew: Crew, task_id: str) -> dict:
    """Work a task in this terminal, printing progress, then the chief's report."""
    crew.listeners.append(_print_progress)
    try:
        task = crew.run(task_id)
    except KeyboardInterrupt:
        print("\n[stopped] interrupted; the task is closed as failed and any pending approval was abandoned")
        task = crew.tasks.get(task_id)
    finally:
        crew.listeners.remove(_print_progress)
    print(f"\nTolkienAI> {task.get('report') or '(no report)'}")
    return task


def cmd_task(args) -> int:
    crew = _crew()
    try:
        if args.action == "assign":
            text = " ".join(args.text).strip()
            made = assign_from_terminal(crew, text, bot=args.bot)
            if made is None:
                return 1
            task, said = made
            print(f"TolkienAI> {said}")
            if args.run:
                return 0 if work_here(crew, task["id"])["status"] == T.DONE else 1
            print(f"\nQueued as {task['id']}. The running service works it when {task['bot_name']} is free.\n"
                  f"  follow it:           tolkienai task show {task['id']}\n"
                  f"  or work it here:     tolkienai task run {task['id']}")
            return 0
        if args.action == "list":
            tasks = crew.tasks.list(bot=crew.bots.get(args.bot)["id"] if args.bot else None,
                                    statuses=None if args.all else T.OPEN)
            if args.json:
                print(json.dumps(tasks, indent=2, ensure_ascii=False))
                return 0
            if not tasks:
                print("No tasks queued or running." if not args.all else "No tasks on record.")
                return 0
            for task in tasks[-args.last:]:
                print(_task_line(task))
            return 0
        if args.action == "show":
            task = crew.tasks.get(args.id)
            if args.json:
                print(json.dumps(task, indent=2, ensure_ascii=False))
                return 0
            print(_task_line(task))
            print(f"  {task.get('owner', 'owner')}'s task · given through {task['by']} · {task['how']}"
                  + (f" — {task['routing']}" if task["routing"] else "")
                  + f" · thread {task['thread']}")
            for step in task.get("progress") or []:
                print(f"  {step['at']}  {step['note']}")
            if task.get("approval_id"):
                try:
                    print("\n" + describe(crew.agent.tools.approvals.get(task["approval_id"])))
                except Exception:
                    pass
            if task.get("report"):
                print(f"\nTolkienAI> {task['report']}")
            return 0
        if args.action == "reassign":
            task, said = crew.reassign(args.id, args.bot_name, by=_by())
            print(f"TolkienAI> {said}")
            return 0
        if args.action == "cancel":
            task = crew.cancel(args.id, by=_by())
            print(f"Cancelled {task['id']} ({task['title']}). Nothing ran.")
            return 0
        if args.action == "run":
            if args.id:
                return 0 if work_here(crew, args.id)["status"] == T.DONE else 1
            waiting = crew.tasks.list(statuses=(T.QUEUED,))
            if not waiting:
                print("Nothing queued.")
                return 0
            ok = True
            for task in waiting:
                if crew.tasks.get(task["id"])["status"] == T.QUEUED:
                    print(f"\n{_task_line(task)}")
                    ok = work_here(crew, task["id"])["status"] == T.DONE and ok
            return 0 if ok else 1
    except (BotError, CrewError, TaskError) as exc:
        print(f"Not done: {exc}")
        return 1
    except AuditError as exc:
        print(f"Not done — the audit log could not be written, so nothing was changed: {exc}")
        return 2
    return 2


def register(sub) -> None:
    def bot_options(parser, editing: bool) -> None:
        if editing:
            parser.add_argument("--name", default=None, help="rename the bot (its id stays the same)")
        parser.add_argument("--role", default=None, help='its job in one line, e.g. "android stuff"')
        parser.add_argument("--personality", default=None, help="how it should be, in your own words")
        parser.add_argument("--color", default=None, metavar="#RRGGBB", help="avatar colour (default: next free one)")
        parser.add_argument("--glyph", default=None, help="avatar glyph: a letter or an emoji (default: its initial)")
        parser.add_argument("--brain", default=None, help="preferred brain, or `default` for the chief's default")
        parser.add_argument("--tools", default=None, metavar="LIST",
                            help="comma-separated: files, commands, web, all, or none (default: none = chat-only)")
        parser.add_argument("--group", default=None, help='a group to file it under, e.g. "marketing"')

    p = sub.add_parser("bot", help="the crew: add, list, edit and remove your bots")
    actions = p.add_subparsers(dest="action", required=True)
    a = actions.add_parser("add", help="create a bot")
    a.add_argument("name")
    bot_options(a, editing=False)
    a = actions.add_parser("list", help="show the crew")
    a.add_argument("--json", action="store_true")
    a = actions.add_parser("show", help="one bot, with its recent tasks")
    a.add_argument("ref", metavar="name")
    a.add_argument("--json", action="store_true")
    a = actions.add_parser("edit", help="change a bot")
    a.add_argument("ref", metavar="name")
    bot_options(a, editing=True)
    a = actions.add_parser("remove", help="remove a bot (its past threads are kept)")
    a.add_argument("ref", metavar="name")
    a.add_argument("--yes", action="store_true", help="skip the confirmation question")
    p.set_defaults(func=cmd_bot)

    p = sub.add_parser("task", help="crew tasks: assign, list, show, reassign, cancel, run")
    actions = p.add_subparsers(dest="action", required=True)
    a = actions.add_parser("assign", help="give a task to a bot (or let the chief pick one by role)")
    a.add_argument("--bot", "-b", default=None, help="the bot's name; without it the chief picks by role match")
    a.add_argument("--run", action="store_true", help="work it in this terminal now and print the report")
    a.add_argument("text", nargs="+", help="what to do")
    a = actions.add_parser("list", help="tasks queued or running (--all: every task on record)")
    a.add_argument("--bot", "-b", default=None)
    a.add_argument("--all", action="store_true")
    a.add_argument("--last", type=int, default=30)
    a.add_argument("--json", action="store_true")
    a = actions.add_parser("show", help="one task: its progress and the chief's report")
    a.add_argument("id")
    a.add_argument("--json", action="store_true")
    a = actions.add_parser("reassign", help="give a queued task to another bot")
    a.add_argument("id")
    a.add_argument("bot_name", metavar="bot")
    a = actions.add_parser("cancel", help="cancel a queued task")
    a.add_argument("id")
    a = actions.add_parser("run", help="work queued tasks in this terminal (one id, or all of them)")
    a.add_argument("id", nargs="?")
    p.set_defaults(func=cmd_task)
