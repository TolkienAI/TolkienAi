"""Command line: `tolkienai <command>`.

  test-chat   talk to a brain from this terminal (the Slice 0 test door)
  brains      show each brain's readiness
  usage       show the token counter (and where its file is)
  usage-reset the owner's manual counter reset
  login       one-time sign-in for the ChatGPT brain
  status      ask the running service if it is healthy
  serve       run the service (systemd does this)
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

from . import __version__, logs, paths
from .agent import Agent
from .brains import BrainError
from .config import ConfigError, load_config
from .safety import BrainBlocked
from .sessions import SessionError
from .storage import StorageError
from .usage import format_counter


class TerminalDoor:
    """The test-chat door: can show a warning and take a yes/no from the owner."""

    name = "test_chat"

    def confirm(self, text: str) -> bool:
        print(f"\n⚠️  {text}")
        if not sys.stdin.isatty():
            print("(no terminal to confirm on — refused)")
            return False
        return input("Type YES to continue: ").strip() == "YES"

    def remind(self, text: str, switch_options: list[str]) -> str | None:
        print(f"\n⚠️  {text}")
        if not sys.stdin.isatty() or not switch_options:
            return None
        answer = input(f"Switch back? [{'/'.join(switch_options)}/no]: ").strip().lower()
        return answer if answer in switch_options else None


def _agent() -> Agent:
    agent = Agent()
    logs.setup_logging(agent.secrets.redact)
    return agent


def _one_turn(agent: Agent, door: TerminalDoor, session: str, brain: str, text: str) -> bool:
    print(f"\n{brain}> ", end="", flush=True)
    try:
        result = agent.turn(session_id=session, text=text, brain=brain, door=door,
                            on_delta=lambda piece: print(piece, end="", flush=True))
    except (BrainBlocked, SessionError, StorageError) as exc:
        print(f"\n[not sent] {exc}")
        return False
    except BrainError as exc:
        print(f"\n[brain error] {exc}")
        if exc.owner_action:
            print(f"[what to do] {exc.owner_action}")
        return False
    print()
    if result.note:
        print(f"[note] {result.note}")
    print(format_counter(result.counter))
    return True


def cmd_test_chat(args) -> int:
    agent = _agent()
    brain = args.brain or agent.default_brain
    if brain not in agent.brains:
        print(f"Unknown brain {brain!r}. Available: {', '.join(agent.brains)}")
        return 2
    door = TerminalDoor()
    print(f"TolkienAI test chat · brain: {brain} · session: {args.session}")
    print(f"Token counter file: {agent.ledger.path}")
    if args.message:
        ok = True
        for text in args.message:
            print(f"\nyou> {text}", end="")
            ok = _one_turn(agent, door, args.session, brain, text) and ok
        return 0 if ok else 1

    print("Type a message. Commands: /brain <name> · /brains · /usage · /quit")
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in ("/quit", "/exit"):
            return 0
        if text == "/brains":
            _print_brains(agent)
        elif text == "/usage":
            _print_usage(agent)
        elif text.startswith("/brain"):
            parts = text.split()
            if len(parts) == 2 and parts[1] in agent.brains:
                brain = parts[1]
                print(f"[brain is now {brain}]")
            else:
                print(f"Usage: /brain <{'|'.join(agent.brains)}>")
        elif text.startswith("/"):
            print("Unknown command. Commands: /brain <name> · /brains · /usage · /quit")
        else:
            _one_turn(agent, door, args.session, brain, text)


def _print_brains(agent: Agent) -> None:
    for name, st in agent.status().items():
        default = " (default)" if name == agent.default_brain else ""
        print(f"- {name}{default}: {st['state']} — {st['label']}")
        if st["detail"]:
            print(f"    {st['detail']}")
        if st["owner_action"]:
            print(f"    to fix: {st['owner_action']}")


def _bucket(b: dict) -> str:
    unknown = f" · {b['turns_usage_unknown']} turn(s) with unreported usage" if b["turns_usage_unknown"] else ""
    return (f"in {b['input_tokens']:,} · out {b['output_tokens']:,} · total {b['total_tokens']:,} · "
            f"{b['turns']} turn(s) · est. cost ${b['est_cost_usd']:.2f}{unknown}")


def _print_usage(agent: Agent) -> None:
    snap = agent.ledger.snapshot()
    print(f"Token counter file: {agent.ledger.path}")
    since = snap["since_reset"]
    print(f"\nSince last reset ({since['reset_at'] or 'never reset'}):")
    print(f"  all brains: {_bucket(since['total'])}")
    for name, b in since["brains"].items():
        print(f"  {name}: {_bucket(b)}")
    print("\nAll time:")
    print(f"  all brains: {_bucket(snap['all_time']['total'])}")
    print("\nSessions:")
    if not snap["sessions"]:
        print("  (none yet)")
    for sid, s in snap["sessions"].items():
        print(f"  {sid}: {_bucket(s['total'])}")
        for name, b in s["brains"].items():
            print(f"      {name}: {_bucket(b)}")


def cmd_brains(args) -> int:
    _print_brains(_agent())
    return 0


def cmd_usage(args) -> int:
    agent = _agent()
    if args.json:
        print(json.dumps(agent.ledger.snapshot(), indent=2, ensure_ascii=False))
    else:
        _print_usage(agent)
    return 0


def cmd_usage_reset(args) -> int:
    agent = _agent()
    if not args.yes:
        if not sys.stdin.isatty() or input(
                "Reset the 'since last reset' counters? Session history is kept. Type RESET: ").strip() != "RESET":
            print("Not reset.")
            return 1
    previous = agent.ledger.reset()
    logs.get("cli").info("usage_reset", extra={"previous_total_tokens": previous["total"]["total_tokens"]})
    print(f"Counter reset. Before the reset: {_bucket(previous['total'])}")
    return 0


def cmd_login(args) -> int:
    agent = _agent()
    brain = agent.brains.get(args.brain)
    if brain is None or not hasattr(brain, "login"):
        print("Only the ChatGPT brain has a sign-in step:  tolkienai login chatgpt")
        return 2
    print("This runs OpenAI's own Codex CLI sign-in. Sign in with your ChatGPT account when asked.\n"
          "Nothing is typed into TolkienAI and no token passes through chat.\n")
    code = brain.login(browser=args.browser)
    st = brain.status()
    logs.get("cli").info("login_attempt", extra={"brain": args.brain, "state": st.state})
    print(f"\nChatGPT brain is now: {st.state} — {st.detail}")
    return 0 if st.state == "ready" else (code or 1)


def cmd_status(args) -> int:
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"config error: {exc}")
        return 2
    base = f"http://{cfg['service']['bind']}:{cfg['service']['port']}"
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=5) as resp:
            health = json.load(resp)
        with urllib.request.urlopen(f"{base}/api/status", timeout=60) as resp:
            status = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"service: NOT healthy — no answer at {base} ({getattr(exc, 'reason', exc)})")
        return 1
    if args.json:
        print(json.dumps(status, indent=2))
        return 0
    print(f"service: healthy · version {health['version']} · pid {health['pid']} · up {health['uptime_s']}s")
    print(f"command policy: {status['policy']['command_policy']} (command execution: off)")
    for name, st in status["brains"].items():
        print(f"brain {name}: {st['state']} — {st['detail']}")
    total = status["usage"]["all_time"]["total"]
    print(f"tokens all time: {_bucket(total)}")
    for sid, b in status["usage"]["sessions"].items():
        print(f"  session {sid}: {_bucket(b)}")
    return 0


def cmd_serve(args) -> int:
    from .service import serve
    return serve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tolkienai", description="TolkienAI — Dreamed by Tolkien · Coded by Muse")
    parser.add_argument("--version", action="version", version=f"tolkienai {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("test-chat", help="talk to a brain from this terminal")
    p.add_argument("--brain", "-b", help="gemini or chatgpt (default: the configured default brain)")
    p.add_argument("--session", "-s", default="test-chat", help="conversation name (default: test-chat)")
    p.add_argument("--message", "-m", action="append", help="send this message and exit (repeat for more turns)")
    p.set_defaults(func=cmd_test_chat)

    p = sub.add_parser("brains", help="show each brain's readiness")
    p.set_defaults(func=cmd_brains)

    p = sub.add_parser("usage", help="show the token counter")
    p.add_argument("--json", action="store_true", help="print the raw counter file")
    p.set_defaults(func=cmd_usage)

    p = sub.add_parser("usage-reset", help="manually reset the 'since last reset' counters")
    p.add_argument("--yes", action="store_true", help="skip the confirmation question")
    p.set_defaults(func=cmd_usage_reset)

    p = sub.add_parser("login", help="one-time sign-in for a brain")
    p.add_argument("brain", choices=["chatgpt"])
    p.add_argument("--browser", action="store_true",
                   help="sign in through a browser on this machine instead of a device code")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("status", help="ask the running service if it is healthy")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("serve", help="run the service (systemd does this)")
    p.set_defaults(func=cmd_serve)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}")
        return 2
    except StorageError as exc:
        print(f"storage error: {exc}")
        return 2
