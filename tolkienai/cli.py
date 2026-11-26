"""Command line: `tolkienai <command>`.

  test-chat   talk to a brain from this terminal (the test door; it has the tools)
  approvals   list approval requests waiting for you
  approve     say YES to one request:  tolkienai approve <id>
  deny        say NO to one request:   tolkienai deny <id>
  audit       show the audit log (every tool call, request, decision, result)
  allowlist   show the approved command forms
  bot         the crew: add, list, edit and remove your bots
  task        give a bot a task; list, show, reassign, cancel, run
  build       commission a build from a slice prompt (sealed staging copy)
  builds      list builds, show one, approve / deny its merge
  brains      show each brain's readiness
  usage       show the token counter (and where its file is)
  usage-reset the owner's manual counter reset
  login       one-time sign-in for the ChatGPT brain
  status      ask the running service if it is healthy
  serve       run the service (systemd does this; on Windows the `service` task does)
  service     Windows: install / remove / start / stop / status the always-on Scheduled Task
  secure-secrets  make secrets.env owner-only (Windows ACL; Linux chmod 600)
  pair        make a one-time code to pair a browser, phone or desktop app
  nodes       list paired devices
  unpair      remove a paired device
  telegram    show the Telegram door's state; `tolkienai telegram unpair` forgets the paired account
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import urllib.error
import urllib.request

from . import __version__, hostos, logs, paths
from .agent import Agent
from .approvals import ApprovalError, ApprovalQueue, describe
from .audit import AuditError, AuditLog
from .brains import BrainError
from .config import ConfigError, load_config
from .nodes import CAPABILITIES, DEFAULT_CAPABILITIES, NodeError, NodeStore
from .safety import BrainBlocked
from .sessions import SessionError
from .storage import StorageError
from .usage import format_bucket, format_counter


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

    def approval_needed(self, request: dict) -> None:
        print(f"\n\n⏳ APPROVAL NEEDED — nothing runs unless you say yes\n{describe(request)}\n"
              f"  decide in another terminal:  tolkienai approve {request['id']}   or   "
              f"tolkienai deny {request['id']}\n  waiting…", flush=True)

    def approval_closed(self, request: dict) -> None:
        word = {"running": "✅ APPROVED — running it once", "denied": "❌ DENIED — nothing ran",
                "expired": "⌛ EXPIRED (no answer = no) — nothing ran"}.get(
                    request["status"], f"{request['status'].upper()} — nothing ran")
        print(f"  {request['id']}: {word}\n", flush=True)


def _agent() -> Agent:
    agent = Agent()
    logs.setup_logging(agent.secrets.redact)
    return agent


def _crew_turn(agent: Agent, session: str, text: str) -> bool | None:
    """If this message hands work to a crew bot ("ask Wren to …"), do that: the
    chief names the bot, the bot works the task here, the chief reports back.
    None means it was an ordinary message for the chief."""
    from .crew import BotError, CrewError, TaskError
    from .crew.commands import assign_from_terminal, crew_for, work_here
    if not (agent.cfg.get("crew") or {}).get("chat_routing", True):
        return None
    try:
        crew = crew_for(agent)
        routed = crew.parse(text)
        if routed is None:
            return None
        made = assign_from_terminal(crew, routed.text, door="test_chat", origin_session=session, routed=routed)
        if made is None:
            return False
        task, said = made
        print(f"\nTolkienAI> {said}")
        return work_here(crew, task["id"])["status"] == "done"
    except (BotError, CrewError, TaskError, SessionError, StorageError) as exc:
        print(f"\n[not assigned] {exc}")
        return False


def _one_turn(agent: Agent, door: TerminalDoor, session: str, brain: str, text: str,
              approval_timeout_s: float | None = None) -> bool:
    handed = _crew_turn(agent, session, text)
    if handed is not None:
        return handed
    print(f"\n{brain}> ", end="", flush=True)
    try:
        result = agent.turn(session_id=session, text=text, brain=brain, door=door,
                            on_delta=lambda piece: print(piece, end="", flush=True),
                            approval_timeout_s=approval_timeout_s)
    except KeyboardInterrupt:
        print("\n[stopped] turn interrupted; any pending approval request was abandoned and nothing ran")
        return False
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
    for used in result.tools_used:
        print(f"[tool] {used['status']:8} {used['action']}")
    print(format_counter(result.counter))
    return True


def _splash(agent: Agent | None = None) -> None:
    """The startup banner, for a person at a terminal. It must never break a command."""
    from . import splash
    try:
        splash.show(agent if agent is not None else _agent(), nodes=_nodes())
    except Exception:
        pass


def cmd_test_chat(args) -> int:
    agent = _agent()
    brain = args.brain or agent.default_brain
    if brain not in agent.brains:
        print(f"Unknown brain {brain!r}. Available: {', '.join(agent.brains)}")
        return 2
    door = TerminalDoor()
    from . import splash
    if not args.message and splash.should_show(quiet=getattr(args, "quiet", False)):
        _splash(agent)
    from . import checkpoints
    checkpoints.watch(agent.tools, paths.home_dir)       # a workspace checkpoint before each turn's first write
    print(f"TolkienAI test chat · brain: {brain} · session: {args.session}")
    print(f"Token counter file: {agent.ledger.path}")
    if args.message:
        ok = True
        for text in args.message:
            print(f"\nyou> {text}", end="")
            ok = _one_turn(agent, door, args.session, brain, text, args.approval_timeout) and ok
        return 0 if ok else 1

    print(CHAT_HELP)
    from .slash import SlashContext, registry
    slash = registry()
    session = args.session
    state: dict = {}

    def run_turns(text: str | None) -> None:
        """One turn, then each queued prompt in order (/queue), until the queue is empty."""
        while text:
            _one_turn(agent, door, session, brain, text, args.approval_timeout)
            follow = slash.run("/queue next", SlashContext(agent=agent, session_id=session, door="cli", brain=brain,
                                                           state=state))
            text = follow.send if follow is not None else None
            if text:
                print(f"\n[queued] you> {text}", end="")

    while True:
        try:
            text = _ask_line("\nyou> ", state.pop("prefill", None)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in ("/quit", "/exit"):
            return 0
        reply = None if text.startswith(("/brain", "/usage")) else slash.run(
            text, SlashContext(agent=agent, session_id=session, door="cli", brain=brain, state=state))
        if reply is not None:
            session = _carry_out(reply, session, state)
            if reply.send:
                print(f"\nyou> {reply.send}", end="")
                run_turns(reply.send)
            continue
        if text == "/help":
            print(CHAT_HELP)
        elif text == "/brains":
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
            print("Unknown command. " + CHAT_HELP)
        else:
            run_turns(text)


def _ask_line(prompt: str, prefill: str | None) -> str:
    """input(), with `prefill` already typed in where the terminal can do that (readline)."""
    if not prefill:
        return input(prompt)
    try:
        import readline
    except ImportError:                              # no readline here: show it, to copy
        print(f"\n(to edit and send) {prefill}")
        return input(prompt)
    readline.set_startup_hook(lambda: readline.insert_text(prefill))
    try:
        return input(prompt)
    finally:
        readline.set_startup_hook()


def _carry_out(reply, session: str, state: dict) -> str:
    """What a slash command asked the terminal to do. Returns the conversation to carry on in."""
    if reply.clear_screen or reply.redraw:
        print("\033[2J\033[3J\033[H", end="", flush=True)   # clear, drop the scrollback, cursor home
    if reply.file is not None:
        import os
        from pathlib import Path
        name, body, _ = reply.file
        target = Path(name) if ("/" in name or os.sep in name) else \
            paths.ensure_private_dir(paths.home_dir() / "exports") / name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | hostos.O_BINARY, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
        print(f"[written to {target}]")
    if reply.text:
        print(reply.text)
    if reply.prefill:
        state["prefill"] = reply.prefill
    if reply.session_id:
        print(f"[session: {reply.session_id}]")
        return reply.session_id
    return session


CHAT_HELP = "Type a message. Commands: /help · /brain <name> · /brains · /usage · /quit · /commands for the rest"


def _print_brains(agent: Agent) -> None:
    for name, st in agent.status().items():
        default = " (default)" if name == agent.default_brain else ""
        print(f"- {name}{default}: {st['state']} — {st['label']}")
        if st["detail"]:
            print(f"    {st['detail']}")
        if st["owner_action"]:
            print(f"    to fix: {st['owner_action']}")


_bucket = format_bucket


def _print_usage(agent: Agent) -> None:
    snap = agent.ledger.snapshot()
    print(f"Token counter file: {agent.ledger.path}")
    since = snap["since_reset"]
    print(f"\nSince last reset ({since['reset_at'] or 'never reset'}):")
    print(f"  all brains: {_bucket(since['total'])}")
    for name, b in since["brains"].items():
        print(f"  {name}: {_bucket(b)}")
    from .usage import bot_buckets
    if since.get("bots"):
        print("\nPer bot since last reset (the chief = everything no bot spent):")
        for name, b in bot_buckets(since).items():
            print(f"  {name}: {_bucket(b)}")
    print("\nAll time:")
    print(f"  all brains: {_bucket(snap['all_time']['total'])}")
    if snap["all_time"].get("bots"):
        for name, b in bot_buckets(snap["all_time"]).items():
            print(f"  bot {name}: {_bucket(b)}")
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
    pol = status["policy"]
    print(f"command policy: {pol['command_policy']} · command execution: "
          f"{'on' if pol.get('command_execution_enabled') else 'off'} · "
          f"allowlist: {pol.get('allowlisted_forms', 0)} exact form(s) usable here · "
          f"approvals waiting: {status.get('approvals_pending', 0)}")
    if pol.get("allowlist_problem"):
        print(f"  allowlist problem: {pol['allowlist_problem']}")
    for name, st in status["brains"].items():
        print(f"brain {name}: {st['state']} — {st['detail']}")
    total = status["usage"]["all_time"]["total"]
    print(f"tokens all time: {_bucket(total)}")
    for sid, b in status["usage"]["sessions"].items():
        print(f"  session {sid}: {_bucket(b)}")
    return 0


def _queue() -> tuple[ApprovalQueue, AuditLog]:
    from .secrets import Secrets
    audit = AuditLog(redact=Secrets().redact)
    return ApprovalQueue(audit=audit), audit


def cmd_approvals(args) -> int:
    queue, _ = _queue()
    requests = queue.list(include_closed=args.all)
    if args.json:
        print(json.dumps(requests, indent=2, ensure_ascii=False))
        return 0
    if not requests:
        print("No approval requests waiting." if not args.all else "No approval requests on record.")
        return 0
    for req in requests[-args.last:] if args.all else requests:
        print(describe(req))
        if req["status"] == "pending":
            print(f"  → tolkienai approve {req['id']}   |   tolkienai deny {req['id']}")
        print()
    return 0


def _decide(args, approve: bool) -> int:
    queue, _ = _queue()
    try:
        from .builder.commands import cmd_builds, merge_job_for
        job_id = merge_job_for(queue.get(args.id))
        if job_id:  # a build merge: same queue entry, and this door also carries the merge out
            return cmd_builds(argparse.Namespace(items=["approve" if approve else "deny", job_id], diff=False,
                                                 json=False, note=getattr(args, "note", "") or ""))
    except ApprovalError:
        pass
    try:
        req = queue.decide(args.id, approve, by=f"cli:{getpass.getuser()}", note=getattr(args, "note", "") or "")
    except ApprovalError as exc:
        print(f"Not done: {exc}")
        return 1
    if approve:
        print(f"APPROVED {req['id']} — it will run once, exactly this:\n  {req['action']}")
    else:
        print(f"DENIED {req['id']} — nothing will run:\n  {req['action']}")
    return 0


def cmd_approve(args) -> int:
    return _decide(args, True)


def cmd_deny(args) -> int:
    return _decide(args, False)


def cmd_audit(args) -> int:
    _, audit = _queue()
    if args.verify:
        ok, detail = audit.verify()
        print(f"audit log {audit.path}: {'OK' if ok else 'PROBLEM'} — {detail}")
        return 0 if ok else 1
    records = audit.tail(args.tail)
    if args.json:
        for record in records:
            print(json.dumps(record, ensure_ascii=False))
        return 0
    print(f"Audit log: {audit.path} (last {len(records)} record(s))")
    for r in records:
        bits = [r.get("status") or r.get("decision") or "", r.get("approval_id") or "",
                f"by {r['decided_by']}" if r.get("decided_by") else "",
                f"exit {r['exit_code']}" if r.get("exit_code") is not None else "",
                r.get("allowlist_id") or "", r.get("error") or r.get("why") or r.get("why_asked") or ""]
        print(f"#{r.get('seq')} {r.get('ts')} {r.get('event', ''):18} {r.get('action', '')}"
              + (" · " + " · ".join(b for b in bits if b) if any(bits) else ""))
    return 0


def cmd_allowlist(args) -> int:
    from .tools.commands import Allowlist
    allow = Allowlist()
    print(f"Command policy STRICT · allowlist {allow.version} · {allow.file}")
    if allow.problem:
        print(f"PROBLEM: {allow.problem}")
        return 1
    print(f"{len(allow.forms)} exact form(s) run without approval on this machine "
          f"({allow.recorded} recorded in all; the rest are for other systems):")
    for form in allow.forms:
        print(f"  {form.id}  {form.command:58} [{form.exe}; network: {form.net}]")
    for form_id, why in allow.unusable.items():
        print(f"  {form_id}  not usable here: {why}")
    print("Everything else — any other command, flag, path, pipe, redirect or chain — needs your approval.")
    return 0


def cmd_serve(args) -> int:
    from .service import serve
    return serve()


def _restart_hint() -> str:
    return "tolkienai service stop && tolkienai service start" if hostos.IS_WINDOWS \
        else "systemctl --user restart tolkienai"


def _start_hint() -> str:
    return "tolkienai service start" if hostos.IS_WINDOWS else "systemctl --user start tolkienai"


def cmd_service(args) -> int:
    """Windows: the always-on launcher (a per-user Scheduled Task). See winservice.py for why."""
    if not hostos.IS_WINDOWS:
        print("This is the Windows launcher. On Linux the service is the systemd user unit: "
              "systemctl --user enable --now tolkienai")
        return 2
    from . import winservice
    try:
        if args.action == "install":
            mode, meaning = winservice.install(only=args.only)
            print(f"Installed the Scheduled Task '{winservice.TASK_NAME}' ({mode}: {meaning}).")
            if mode != "boot":
                print("To also start at boot (before anyone logs in), run `tolkienai service install` once from "
                      "an elevated (Administrator) PowerShell.")
            return 0
        if args.action == "uninstall":
            print(f"Task {winservice.uninstall()}.")
            return 0
        if args.action in ("start", "stop"):
            print(f"Task {getattr(winservice, args.action)()}.")
            return 0
        info = winservice.status()
        if not info["installed"]:
            print(f"Not installed. Install it with: tolkienai service install")
            return 1
        print(f"Installed: {info['state']} (trigger: {info['trigger']}, logon: {info['logon_type']})")
        return 0
    except winservice.ServiceError as exc:
        print(f"service {args.action}: {exc}")
        return 1


def cmd_secure_secrets(args) -> int:  # (also what makes a hand-made secrets.env private on Windows)
    """Make secrets.env (and the private folder holding it) owner-only."""
    folder = paths.ensure_private_dir(paths.home_dir())
    target = paths.secrets_file()
    if not target.exists():
        print(f"No secrets file yet ({target}). The private folder {folder} is owner-only; "
              "create the file there and run this again.")
        return 1
    hostos.restrict_to_owner(target, directory=False)
    others = hostos.readable_by_others(target)
    print(f"{target}: owner-only." if not others else f"{target}: still readable by {', '.join(others)}.")
    return 0 if not others else 1


def _nodes() -> NodeStore:
    _, audit = _queue()
    return NodeStore(audit=audit)


def cmd_pair(args) -> int:
    from . import qr as qrmod
    caps = [c.strip() for c in str(args.capabilities).split(",") if c.strip()]
    try:
        base_override = qrmod.check_address(args.address) if getattr(args, "address", "") else None
        paths.ensure_home()
        made = _nodes().new_code(args.name, caps)
    except (NodeError, qrmod.QrError) as exc:
        print(f"Not done: {exc}")
        return 1
    cfg = load_config()
    local = f"http://{cfg['service']['bind']}:{cfg['service']['port']}/"
    note = None
    if base_override:
        base = base_override
    else:
        base, note = qrmod.default_base(local)
    url = qrmod.pairing_url(base, made["code"], args.name)
    show_qr = sys.stdout.isatty() and not getattr(args, "no_qr", False)
    if show_qr:
        try:
            code_art = qrmod.make_qr(url)
        except ValueError:
            code_art, note = None, "the pairing URL is too long for a QR code"
            show_qr = False
    print(f"Pairing code:  {made['code']}\n"
          f"  good for {made['ttl_s'] // 60} minutes and for one device · gives: {', '.join(made['capabilities'])}")
    if show_qr:
        print("  scan this with the phone camera or the TolkienAI app:\n")
        print(qrmod.render_ascii(code_art))
        print()
    print(f"  in a browser on your tailnet, open the TolkienAI page and type the code;\n"
          f"  on this machine the page is {local}\n"
          f"  pairing URL (what the QR code holds):  {url}")
    if note:
        print(f"  note: {note}")
    if getattr(args, "open", False):
        try:
            print("  " + qrmod.open_png(qrmod.make_qr(url)))
        except (OSError, ValueError) as exc:
            print(f"  --open: could not make the picture ({exc})")
    print("The code is shown only here. It is not a password for anything else, and it is not stored.")
    return 0


def cmd_nodes(args) -> int:
    nodes = _nodes().list(include_revoked=args.all)
    if args.json:
        print(json.dumps(nodes, indent=2, ensure_ascii=False))
        return 0
    if not nodes:
        print("No paired devices. Pair one with:  tolkienai pair --name NAME")
        return 0
    for node in nodes:
        state = f"UNPAIRED {node['revoked_at']}" if node.get("revoked_at") else \
            f"last seen {node.get('last_seen_at') or 'never'}"
        print(f"{node['id']}  {node['name']:24} {node['platform']:8} {','.join(node['capabilities']):24} "
              f"paired {node['created_at']} · {state}")
    return 0


def cmd_unpair(args) -> int:
    try:
        node = _nodes().revoke(args.id, by=f"cli:{getpass.getuser()}")
    except NodeError as exc:
        print(f"Not done: {exc}")
        return 1
    print(f"Unpaired {node['id']} ({node['name']}). Its token no longer works.")
    return 0


def cmd_telegram(args) -> int:
    from .secrets import Secrets
    from .telegram import DOOR, TOKEN_NAME, Pairing, PairingError
    cfg = load_config()
    _, audit = _queue()
    pairing = Pairing(audit=audit)
    try:
        if args.action == "unpair":
            previous = pairing.unpair(by=f"cli:{getpass.getuser()}")
            print(f"Unpaired Telegram account {previous}. The bot answers nobody until someone pairs again: "
                  "send it /start, then the code from the log." if previous else "No Telegram account is paired.")
            return 0
        owner = pairing.owner_id()
    except PairingError as exc:
        print(f"Not done: {exc}")
        return 1
    door = cfg["doors"].get(DOOR) or {}
    print(f"telegram door: {'on' if door.get('enabled') else 'off'} · long-polling only (no webhook, no open port) · "
          f"tools: {'yes' if door.get('tools') else 'no'}")
    print(f"bot token ({TOKEN_NAME} in {paths.secrets_file()}): {'present' if Secrets().has(TOKEN_NAME) else 'MISSING'}")
    if owner is None:
        print("paired account: none yet. Send /start to the bot from your Telegram account; a one-time code is\n"
              f"  written to {paths.LOG_FILE} (the line marked telegram_pairing_code). Send that code to the bot.")
    else:
        print(f"paired account: Telegram user id {owner} — the only one that gets an answer.\n"
              "  to forget it:  tolkienai telegram unpair")
    return 0


def cmd_vault_migrate(args) -> int:
    """Import secrets.env into the encrypted vault (creating it if needed). Never deletes secrets.env."""
    from .secrets import Secrets
    from .vault import VaultError
    secrets = Secrets()
    if not secrets.file_values():
        print(f"Nothing to migrate: no keys found in {secrets.display_path}"
              + (f" ({secrets.problem})" if secrets.problem else "") + ".")
        return 1
    vault = secrets.vault
    try:
        if vault.exists:
            vault.unlock(getpass.getpass("Vault passphrase: "))
        else:
            first = getpass.getpass("Choose a vault passphrase (8+ characters): ")
            if getpass.getpass("Again: ") != first:
                print("The two passphrases differ. Nothing was changed.")
                return 2
            vault.create(first)
        result = vault.import_env(secrets.file_values())
    except VaultError as exc:
        print(f"{exc}")
        return 2
    print(f"Imported {len(result['imported'])} key(s): {', '.join(result['imported']) or 'none'}")
    if result["already_in_vault"]:
        print(f"Already in the vault (left as they were): {', '.join(result['already_in_vault'])}")
    print(f"\nYour keys are now encrypted in {vault.path}.\n"
          f"NEXT STEP (yours — TolkienAI will not do it): once you have unlocked the vault in the app and checked "
          f"your brains are Ready, delete the plaintext file:\n    rm {secrets.display_path}")
    return 0


def cmd_backup(args) -> int:
    """0.6.0 feature set: Backup & Transfer from the terminal (the same snapshot code as /snapshot)."""
    from pathlib import Path
    from .checkpoints import CheckpointError, Snapshots
    store = Snapshots(paths.home_dir())
    try:
        if args.action == "list":
            items = store.list()
            if not items:
                print("No snapshots yet. tolkienai backup export FILE makes a portable backup.")
            for s in items:
                print(f"- {s['id']} · {s['created_at']} · {s['files']} files · {s['reason']}")
            return 0
        if not args.file:
            print(f"Give the file: tolkienai backup {args.action} FILE")
            return 2
        if args.action == "export":
            made = store.create("export from the terminal", target=Path(args.file))
            print(f"Wrote {args.file}: {made['files']} files (never secrets.env, sign-ins, the audit log, pending "
                  "approvals or build jobs). Keep it somewhere private.")
            return 0
        done = store.restore(Path(args.file), confirmed=args.yes)
        if not done["restored"]:
            print(f"{args.file} is snapshot {done['snapshot']} from {done['created_at']}. Restoring it would overwrite "
                  f"{len(done['would_overwrite'])} file(s) and add {len(done['would_add'])}. Nothing was changed. "
                  "Add --yes to restore (a snapshot of now is taken first).")
            return 0
        print(f"Restored {done['files']} files. The state before it is snapshot {done['before']}. Restart the "
              f"service: {_restart_hint()}")
        return 0
    except CheckpointError as exc:
        print(str(exc))
        return 1


def cmd_daily_backup(args, *, running=None) -> int:
    """The service's daily backups: make one, list them, check one, restore one. Terminal only."""
    import os
    from pathlib import Path
    from . import dailybackup
    try:
        try:
            cfg = load_config()
        except (ConfigError, OSError) as exc:            # a broken config.json is a reason to restore
            if args.action == "run":
                raise
            print(f"note: your config.json does not load ({exc}); using the built-in settings.")
            cfg = load_config(user_file=paths.DEFAULT_CONFIG_FILE)
        folder, wanted = paths.backup_dir(), dailybackup.settings(cfg)
        if args.action == "list":
            state = f"ON, daily from {wanted['hour']:02d}:00" if wanted["enabled"] else "OFF"
            print(f"Scheduled daily backups: {state} · keeping {wanted['keep']} · {folder}")
            items = dailybackup.backups(folder)
            if not items:
                print("No daily backups yet.")
            for item in items:
                try:
                    manifest = dailybackup.read_manifest(item)
                    note = f"{len(manifest['files'])} files" + \
                        (f" · {len(manifest['problems'])} PROBLEM(S)" if manifest["problems"] else "")
                except dailybackup.BackupError:
                    note = "NOT READABLE"
                print(f"- {item.name} · {item.stat().st_size:,} bytes · {note}")
            return 0
        if args.action == "run":
            done = dailybackup.run(folder, keep=wanted["keep"], replace=args.replace)
            print(f"Wrote {done['file']}: {done['files']} files, {done['bytes']:,} bytes, checked. "
                  f"Removed {len(done['removed'])} old backup(s).")
            if done["skipped"]:
                print(f"{done['skipped']} link(s) or special file(s) were not followed (listed in the manifest).")
            for problem in done["problems"]:
                print(f"PROBLEM: {problem}")
            return 1 if done["problems"] else 0
        if not args.backup:
            print(f"Give the backup (a date, a file name or a path): tolkienai daily-backup {args.action} BACKUP")
            return 2
        archive = dailybackup.resolve(args.backup, folder)
        if args.action == "verify":
            manifest = dailybackup.verify(archive)
            print(f"{archive} is intact: {len(manifest['files'])} files from {manifest['created_at']}.")
            for problem in manifest["problems"]:
                print(f"PROBLEM noted when it was made: {problem}")
            return 0
        if bool(args.to) == bool(args.apply):
            print("Say where: --to NEW_FOLDER (unpack a copy) or --apply (put it back in place).")
            return 2
        if args.to:
            manifest = dailybackup.extract(archive, Path(args.to).expanduser())
            print(f"Unpacked {len(manifest['files'])} files into {args.to}. Nothing else was changed. "
                  "That folder holds your secrets: delete it when you are done."
                  + ("" if Path(os.path.realpath(os.path.expanduser(args.to))).is_relative_to(os.path.realpath(folder)) else
                     f" The agent's commands can read it unless it is inside {folder}."))
            return 0
        done = dailybackup.apply(archive, folder=folder, confirmed=args.yes, with_devices=args.with_devices,
                                 running=running or (lambda: dailybackup.service_running(cfg)))
        if not done["restored"]:
            print(f"{archive} is from {done['created_at']}: {done['files']} files. Restoring replaces:")
            for name, where in done["replaces"].items():
                print(f"  {name}: {where}")
            print("Nothing was changed. Stop the service and any terminal chat, then add --yes. What is there now "
                  "is moved aside, not deleted.")
            return 0
        try:
            AuditLog().write("daily_backup_restored", file=str(archive), moved_aside=done["before"],
                             held_back=done["held_back"])
        except AuditError as exc:
            print(f"warning: the restore is done but could not be written to the audit log ({exc})")
        print(f"Restored from {archive}.\nWhat was there before: {done['before']}")
        if done["kept_current"]:
            print(f"Left as they are now (never wound back): {', '.join(done['kept_current'])}")
        if done["held_back"]:
            print(f"Not restored, saved under held-back/ there: {', '.join(done['held_back'])}")
        if "state/nodes.json" in done["held_back"]:
            print("Paired devices were not restored: pair them again with `tolkienai pair`.")
        print("Anything revoked or switched off since that backup is back (Telegram and Discord owner pairing, "
              "webhooks, team members, plugins, keys): check those, then start the service: "
              f"{_start_hint()}")
        return 0
    except dailybackup.BackupError as exc:
        print(str(exc))
        return 1


def cmd_connect(args, *, opener=None, tunnel=None) -> int:
    """0.6.0 feature set: the Gateways picker in the terminal — local, remote by address, or an SSH tunnel."""
    from . import gateway
    saved = gateway.Connections(paths.home_dir() / "connections.json")
    check = (lambda url: gateway.check_health(url, opener)) if opener else gateway.check_health
    try:
        if args.mode == "list":
            items = saved.list()
            if not items:
                print("No saved connections. tolkienai connect local | remote <address> | ssh <user@host> --name N")
            for name, entry in items.items():
                where = entry.get("url") or f"ssh {entry.get('ssh')} → 127.0.0.1:{entry.get('local_port')}"
                print(f"- {name}: {entry['mode']} · {where}")
            return 0
        if args.mode in ("local", "remote"):
            url = f"http://127.0.0.1:{args.remote_port}" if args.mode == "local" else (args.target or "")
            if not url.startswith(("http://", "https://")):
                print("Give the backend's address, e.g. https://yourhost.tail1234.ts.net or http://100.98.1.2:8787")
                return 2
            health = check(url)
            print(f"TolkienAI {health.get('version')} answers at {url}.")
            if args.name:
                saved.save(args.name, {"mode": args.mode, "url": url})
                print(f"Saved as {args.name!r}.")
            return 0
        if not args.target:
            print("Give the server as user@host (key-based SSH only).")
            return 2
        opened = tunnel or gateway.open_tunnel
        proc, health = opened(args.target, local_port=args.local_port, remote_port=args.remote_port, start=args.start)
        url = f"http://127.0.0.1:{args.local_port}"
        print(f"Tunnel open: TolkienAI {health.get('version')} on {args.target} answers at {url} (this machine "
              "only). Point the app there. Ctrl-C closes the tunnel.")
        if args.name:
            saved.save(args.name, {"mode": "ssh", "ssh": args.target, "local_port": args.local_port,
                                   "remote_port": args.remote_port})
        try:
            proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
        return 0
    except gateway.GatewayError as exc:
        print(str(exc))
        return 1


def cmd_mcp_stdio(args) -> int:
    """0.6.0 feature set: a stdio bridge to the MCP server plugin (the plugin must be switched on)."""
    import os
    from .plugins.mcp import DEFAULT_URL, TOKEN_ENV, stdio_bridge
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        print(f"Set {TOKEN_ENV} to a paired device's token (pair one with: tolkienai pair --name 'MCP client').",
              file=sys.stderr)
        return 2
    return stdio_bridge(args.url or DEFAULT_URL, token, sys.stdin, sys.stdout)


SHORT_LIST = ("test-chat", "approvals", "pair", "nodes", "status", "brains", "usage", "audit")


def chunk_pages(lines: list[str], height: int) -> list[list[str]]:
    """Split lines into screenfuls of at most `height` lines (always at least 1)."""
    height = max(1, height)
    return [lines[i:i + height] for i in range(0, len(lines), height)]


def builtin_pager(text: str, height: int, out=None, inp=None) -> None:
    """One screenful at a time. Enter = next page, q = quit."""
    out = out or sys.stdout
    inp = inp or sys.stdin
    pages = chunk_pages(text.splitlines(), height - 1)  # keep a row for the prompt
    for n, page in enumerate(pages):
        out.write("\n".join(page) + "\n")
        if n == len(pages) - 1:
            break
        out.write("-- more (Enter = next page, q = quit) --")
        out.flush()
        try:
            answer = inp.readline()
        except (KeyboardInterrupt, EOFError):
            answer = "q"
        out.write("\r" + " " * 42 + "\r")
        if not answer or answer.strip().lower().startswith("q"):
            break


def page_text(text: str) -> None:
    """Show `text`; page it only when a person is reading (stdout is a terminal) and it is taller
    than the screen. Piped or redirected output is printed whole, exactly as before."""
    import os
    import shutil
    import subprocess
    if not sys.stdout.isatty():
        sys.stdout.write(text)
        return
    height = shutil.get_terminal_size((80, 24)).lines
    if len(text.splitlines()) < height:
        sys.stdout.write(text)
        return
    cmd = None
    pager = os.environ.get("PAGER", "").strip()
    if pager:
        import shlex
        cmd = shlex.split(pager)
    elif shutil.which("less"):
        cmd = ["less", "-F", "-X"]
    if cmd:
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), check=False)
            return
        except OSError:
            pass
    builtin_pager(text, height)


class _PagedHelp(argparse._HelpAction):
    def __call__(self, parser, namespace, values, option_string=None):
        page_text(parser.format_help())
        parser.exit()


def short_help(sub) -> str:
    """The 'most used' list: real subcommands with the help text already on their parsers."""
    helps = {a.dest: a.help for a in sub._choices_actions}
    names = [n for n in SHORT_LIST if n in helps]
    width = max(len(n) for n in names)
    lines = ["Most used commands:"] + [f"  {n:<{width}}  {helps[n]}" for n in names]
    lines.append("")
    lines.append("Full list: tolkienai --help")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tolkienai", description="TolkienAI — Dreamed by Tolkien · Coded by Muse & Claude",
                                     add_help=False)
    parser.add_argument("-h", "--help", action=_PagedHelp, help="show this help message and exit")
    parser.add_argument("--version", action="version", version=f"tolkienai {__version__}")
    parser.add_argument("--quiet", "-q", action="store_true", help="no startup banner")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("test-chat", help="talk to a brain from this terminal")
    p.add_argument("--brain", "-b", help="gemini or chatgpt (default: the configured default brain)")
    p.add_argument("--session", "-s", default="test-chat", help="conversation name (default: test-chat)")
    p.add_argument("--message", "-m", action="append", help="send this message and exit (repeat for more turns)")
    p.add_argument("--quiet", "-q", action="store_true", default=argparse.SUPPRESS, help="no startup banner")
    p.add_argument("--approval-timeout", type=float, metavar="SECONDS",
                   help="shorten the approval deadline for this chat (it can never exceed the 10-minute limit)")
    p.set_defaults(func=cmd_test_chat)

    p = sub.add_parser("approvals", help="list approval requests waiting for you")
    p.add_argument("--all", action="store_true", help="include requests already decided, expired or abandoned")
    p.add_argument("--last", type=int, default=20, help="with --all: how many to show (default 20)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_approvals)

    p = sub.add_parser("approve", help="say YES to one approval request (it runs once)")
    p.add_argument("id")
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("deny", help="say NO to one approval request (nothing runs)")
    p.add_argument("id")
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_deny)

    p = sub.add_parser("audit", help="show the audit log")
    p.add_argument("--tail", type=int, default=30, help="how many records (default 30)")
    p.add_argument("--json", action="store_true", help="raw JSON lines")
    p.add_argument("--verify", action="store_true", help="check the log has not been edited")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("allowlist", help="show the approved command forms")
    p.set_defaults(func=cmd_allowlist)

    p = sub.add_parser("brains", help="show each brain's readiness")
    p.set_defaults(func=cmd_brains)

    from .builder import commands as build_commands
    build_commands.register(sub)

    from .crew import commands as crew_commands
    crew_commands.register(sub)

    from .plugins import commands as plugin_commands
    plugin_commands.register(sub)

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

    p = sub.add_parser("serve", help="run the service (systemd does this; on Windows the `service` task does)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("service", help="Windows: install / remove / start / stop / status the always-on task")
    p.add_argument("action", choices=["install", "uninstall", "start", "stop", "status"])
    p.add_argument("--only", choices=["boot", "logon-s4u", "logon"], default=None,
                   help="install: use only this form of the task instead of the best one that registers")
    p.set_defaults(func=cmd_service)

    p = sub.add_parser("secure-secrets", help="make secrets.env owner-only")
    p.set_defaults(func=cmd_secure_secrets)

    p = sub.add_parser("pair", help="make a one-time code to pair a browser, phone or desktop app")
    p.add_argument("--name", default="", help='a name for the device, e.g. "laptop browser"')
    p.add_argument("--capabilities", default=",".join(DEFAULT_CAPABILITIES), metavar="LIST",
                   help=f"what the device may do, comma-separated (default: {','.join(DEFAULT_CAPABILITIES)}; "
                        f"all choices: {','.join(CAPABILITIES)} — add 'relay' only for the Android relay app)")
    p.add_argument("--no-qr", action="store_true", help="no QR code: print the code and the pairing URL as text")
    p.add_argument("--address", metavar="URL", default="",
                   help="the address the QR code points at (default: this machine's Tailscale Serve URL), "
                        "e.g. http://203.0.113.10:8082")
    p.add_argument("--open", action="store_true", help="also open a picture of the QR code on this machine's screen")
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("nodes", help="list paired devices")
    p.add_argument("--all", action="store_true", help="include unpaired (revoked) devices")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_nodes)

    p = sub.add_parser("unpair", help="remove a paired device: its token stops working at once")
    p.add_argument("id", help="the device id from `tolkienai nodes`, e.g. n-1a2b3c4d")
    p.set_defaults(func=cmd_unpair)

    p = sub.add_parser("telegram", help="show the Telegram door's state, or forget the paired account")
    p.add_argument("action", nargs="?", choices=["status", "unpair"], default="status")
    p.set_defaults(func=cmd_telegram)

    p = sub.add_parser("backup", help="Backup & Transfer: export or import TolkienAI's settings and state")
    p.add_argument("action", choices=["list", "export", "import"])
    p.add_argument("file", nargs="?", help="export: where to write it; import: the backup file")
    p.add_argument("--yes", action="store_true", help="import: really restore (otherwise it only says what it would do)")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("daily-backup", help="the service's daily backups: make, list, check, restore")
    p.add_argument("action", choices=["run", "list", "verify", "restore"])
    p.add_argument("backup", nargs="?", help="verify / restore: a date (YYYYMMDD), a file name or a path")
    p.add_argument("--replace", action="store_true", help="run: overwrite today's backup if there is one")
    p.add_argument("--to", default=None, help="restore: unpack into this new folder (changes nothing else)")
    p.add_argument("--apply", action="store_true", help="restore: put it back in place (service stopped)")
    p.add_argument("--yes", action="store_true", help="with --apply: really do it (otherwise only the plan)")
    p.add_argument("--with-devices", action="store_true",
                   help="with --apply: also restore the paired devices from the backup")
    p.set_defaults(func=cmd_daily_backup)

    p = sub.add_parser("vault-migrate", help="import secrets.env into the encrypted vault (you delete the file after)")
    p.set_defaults(func=cmd_vault_migrate)

    p = sub.add_parser("connect", help="reach a TolkienAI backend: local, remote (by address) or via SSH")
    p.add_argument("mode", choices=["local", "remote", "ssh", "list"])
    p.add_argument("target", nargs="?", help="remote: the address (http(s)://host:port); ssh: user@host")
    p.add_argument("--name", default=None, help="save it under this name")
    p.add_argument("--local-port", type=int, default=18787, help="ssh: the port on this machine")
    p.add_argument("--remote-port", type=int, default=8787, help="ssh: the backend's port on the server")
    p.add_argument("--start", action="store_true", help="ssh: start the backend on the server first")
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("mcp-stdio", help="MCP over stdio for desktop MCP clients (token from TOLKIENAI_MCP_TOKEN)")
    p.add_argument("--url", default=None, help="the service's MCP endpoint (default: this machine's)")
    p.set_defaults(func=cmd_mcp_stdio)

    args = parser.parse_args(argv)
    if args.command is None:  # bare `tolkienai`: banner (people only), then the command help
        from . import splash
        if splash.should_show(quiet=args.quiet):
            _splash()
        sys.stdout.write(short_help(sub))
        return 0
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}")
        return 2
    except StorageError as exc:
        print(f"storage error: {exc}")
        return 2
    except AuditError as exc:
        print(f"audit log error: {exc}")
        return 2
