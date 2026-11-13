#!/usr/bin/env python3
"""Slice 1 acceptance run: the Telegram door on the REAL agent, with the
Telegram transport stood in.

Real: config, secrets, both brains (they answer over the network), the token
counter file, the approval queue, the command sandbox, the audit log, and all
of the door's code. Stood in: the Bot API (every call is recorded and printed
instead of sent) and the phone (updates are handed to the door as Telegram
would deliver them). Nothing is sent to Telegram and getUpdates is never
called, so this can run beside a polling service.

Run it in a scratch copy with a throwaway home, never against the live data:
    TOLKIENAI_HOME=/tmp/some-scratch-home python3 scripts/slice1_acceptance.py
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if not os.environ.get("TOLKIENAI_HOME"):
    sys.exit("Set TOLKIENAI_HOME to a scratch folder first; this must not run on the owner's real data.")

from tolkienai import __version__, paths  # noqa: E402
from tolkienai.agent import Agent  # noqa: E402
from tolkienai.telegram.api import BotApi  # noqa: E402
from tolkienai.telegram.bot import TelegramBot  # noqa: E402
from tolkienai.usage import format_bucket  # noqa: E402

OWNER, STRANGER = 4242001, 9999002          # made-up ids: no real account is involved
RESULTS: list[tuple[str, bool]] = []


class Catcher(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)

    def events(self, name):
        return [r for r in self.records if r.getMessage() == name]


class RecordingApi(BotApi):
    """The Bot API with no network: remembers what the chat would show."""

    def __init__(self):
        super().__init__("0:not-a-real-token")
        self.calls, self.shown, self.next_id = [], {}, 100
        self._lock = threading.Lock()

    def call(self, method, params=None, timeout=20.0):
        params = dict(params or {})
        with self._lock:
            self.calls.append((method, params))
            if method == "sendMessage":
                self.next_id += 1
                self.shown[self.next_id] = params["text"]
                return {"message_id": self.next_id}
            if method == "editMessageText":
                self.shown[params["message_id"]] = params["text"]
            if method == "deleteMessage":
                self.shown.pop(params["message_id"], None)
            return True

    def of(self, method):
        return [p for m, p in self.calls if m == method]


def message(text, user=OWNER):
    return {"update_id": int(time.time() * 1000) % 10 ** 9, "message": {
        "message_id": 1, "from": {"id": user, "is_bot": False, "first_name": "Test", "username": "acceptance"},
        "chat": {"id": user, "type": "private"}, "text": text}}


def tap(data, user=OWNER):
    return {"update_id": 1, "callback_query": {"id": "cb", "from": {"id": user, "is_bot": False}, "data": data,
                                               "message": {"message_id": 5, "chat": {"id": user, "type": "private"}}}}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def indent(text: str) -> str:
    return "\n".join("      | " + line for line in text.splitlines())


def main() -> int:
    catcher = Catcher()
    logging.getLogger("tolkienai").addHandler(catcher)
    logging.getLogger("tolkienai").setLevel(logging.INFO)     # the service logs at INFO; so does this run
    agent = Agent()
    api = RecordingApi()
    bot = TelegramBot(agent, api)
    print(f"tolkienai {__version__} · home {paths.home_dir()} · brains: "
          f"{ {n: s['state'] for n, s in agent.status().items()} }")
    door = agent.cfg["doors"]["telegram"]
    print(f"door config: telegram = {json.dumps(door)}   web = {json.dumps(agent.cfg['doors']['web'])}")
    check("telegram door is private with tools, same as the web door",
          door == agent.cfg["doors"]["web"] and door["domain"] == "private" and door["tools"] is True)

    def send(text, user=OWNER, shown=None):
        print(f"\n  >> [{user}] {shown or text}")
        before = len(api.calls)
        bot.handle_update(message(text, user))
        bot.process_pending()
        return api.calls[before:]

    def last_screen():
        return list(api.shown.values())[-1] if api.shown else ""

    # ---- pairing -----------------------------------------------------------
    print("\n== Pairing: /start from an unknown id, code in the log, id locked in")
    send("/start")
    print(indent(last_screen()))
    codes = catcher.events("telegram_pairing_code")
    check("a one-time code was written to the log (not to Telegram)",
          len(codes) == 1 and codes[0].code not in json.dumps(api.calls))
    send(codes[0].code if codes else "nope", shown="(the code from the log line, sent back)")
    print(indent(last_screen()))
    check("the id is locked in as telegram.owner_id", bot.pairing.owner_id() == OWNER,
          f"config.json telegram.owner_id = {bot.pairing.owner_id()}")

    # ---- 1. a question gets a brain answer ------------------------------------
    print("\n== 1. A question gets a correct brain answer")
    first_brain = bot.brain
    calls = send("What is 17 times 23? Reply with just the number.")
    answer = last_screen()
    print(indent(answer))
    snap = agent.ledger.snapshot()
    turn = snap["sessions"][bot.session_id(OWNER)]["turns"][-1]
    print(f"     counter: brain={turn['brain']} model={turn['model']} in={turn['input_tokens']} "
          f"out={turn['output_tokens']} · Bot API calls: {[m for m, _ in calls]}")
    check("the selected brain answered correctly (391)", "391" in answer and turn["brain"] == first_brain,
          f"answered by {turn['brain']}")

    # ---- 2. /brain switches -----------------------------------------------------
    print("\n== 2. /brain switches brains and the next answer comes from the other one")
    other = next(n for n in agent.brains if n != first_brain)
    send(f"/brain {other}")
    print(indent(last_screen()))
    send("What is the capital of France? One word.")
    answer = last_screen()
    print(indent(answer))
    turn = agent.ledger.snapshot()["sessions"][bot.session_id(OWNER)]["turns"][-1]
    print(f"     counter: brain={turn['brain']} model={turn['model']} in={turn['input_tokens']} out={turn['output_tokens']}")
    check(f"the next answer came from {other}", turn["brain"] == other and "paris" in answer.lower(),
          f"was {first_brain}, now {turn['brain']}")

    # ---- 3. /usage matches the counter file ----------------------------------------
    print("\n== 3. /usage numbers match the counter file")
    send("/usage")
    usage = last_screen()
    print(indent(usage))
    on_disk = json.loads(Path(agent.ledger.path).read_text())
    session = on_disk["sessions"][bot.session_id(OWNER)]
    last = session["turns"][-1]
    expected = [f"in {last['input_tokens']:,} · out {last['output_tokens']:,} · total {last['total_tokens']:,}",
                f"all brains: {format_bucket(session['total'])}"]
    expected += [f"{name}: {format_bucket(b)}" for name, b in session["brains"].items()]
    expected += [f"{name}: {format_bucket(b)}" for name, b in on_disk["all_time"]["brains"].items()]
    print(f"     read straight from {agent.ledger.path}:")
    for line in expected:
        print(f"       {line}")
    check("every per-turn, session and per-brain number in the reply equals the file",
          all(line in usage for line in expected) and len(session["brains"]) == 2)

    # ---- 4. a stranger gets silence and a log line -----------------------------------
    print("\n== 4. A message from a non-allowlisted id gets silence and a log line")
    ignored_before = len(catcher.events("telegram_ignored"))
    turns_before = agent.ledger.snapshot()["all_time"]["total"]["turns"]
    calls = send("hello? who are you?", user=STRANGER) + send("/start", user=STRANGER)
    lines = catcher.events("telegram_ignored")[ignored_before:]
    for r in lines:
        print(f"     log: {r.levelname} telegram_ignored why={r.why!r} telegram_id={r.telegram_id}")
    check("nothing at all was sent to Telegram and no brain was called",
          calls == [] and agent.ledger.snapshot()["all_time"]["total"]["turns"] == turns_before,
          f"Bot API calls: {calls}")
    check("each ignored message left a log line naming the id",
          len(lines) == 2 and all(r.telegram_id == STRANGER and r.why == "not the owner" for r in lines))

    # ---- 5. approvals: ❌ runs nothing, ✅ runs once -----------------------------------
    print("\n== 5. An approval request arrives with ✅/❌ buttons; ❌ runs nothing, ✅ runs once")
    send(f"/brain {first_brain}")
    ws = paths.workspace_dir()
    queue, audit = agent.tools.approvals, agent.tools.audit

    def gated_turn(filename):
        command = f"touch {filename}"
        target = ws / filename
        target.unlink(missing_ok=True)
        text = (f"Use your run_command tool to run exactly this command line: {command}\n"
                "Then tell me in one short sentence what happened.")
        print(f"\n  >> [{OWNER}] {text.splitlines()[0]}")
        cards_before = len([p for p in api.of("sendMessage") if "APPROVAL NEEDED" in p["text"]])
        bot.handle_update(message(text))
        thread = threading.Thread(target=bot.process_pending, daemon=True)
        thread.start()
        deadline = time.time() + 240
        card = None
        while time.time() < deadline and thread.is_alive():
            cards = [p for p in api.of("sendMessage") if "APPROVAL NEEDED" in p["text"]]
            if len(cards) > cards_before:
                card = cards[-1]
                break
            time.sleep(0.1)
        return command, target, thread, card

    def decisions():
        return [(d["decision"], d["decided_by"], d["action"]) for d in audit.records()
                if d["event"] == "approval_decided"]

    command, target, thread, card = gated_turn("slice1-denied.txt")
    if card is None:
        thread.join(60)
        print(indent(last_screen()))
        check("an approval card arrived on Telegram", False, "the brain did not ask for the command")
    else:
        req = queue.list()[-1]
        buttons = [(b["text"], b["callback_data"]) for row in card["reply_markup"]["inline_keyboard"] for b in row]
        print(indent(card["text"]))
        print(f"     buttons: {buttons}")
        check("the card names the exact action and carries ✅/❌ buttons",
              f"Run this command line, exactly:\n{command}\n" in card["text"] and req["action"] == command
              and buttons == [("✅ Approve", f"ap:{req['id']}:y"), ("❌ Deny", f"ap:{req['id']}:n")])
        check("nothing ran while it waited", not target.exists())
        print("  >> tap ❌ Deny")
        bot.handle_update(tap(f"ap:{req['id']}:n"))
        thread.join(240)
        print(indent(api.shown[[k for k, v in api.shown.items() if req["id"] in v][-1]]))
        print("     the brain's reply:")
        print(indent(last_screen()))
        check("❌ ran nothing", not target.exists() and queue.get(req["id"])["status"] == "denied",
              f"{target.name} exists: {target.exists()} · request status: {queue.get(req['id'])['status']}")

        command2, target2, thread, card = gated_turn("slice1-approved.txt")
        if card is None:
            thread.join(60)
            check("a second approval card arrived", False, "the brain did not ask for the command")
        else:
            req2 = queue.list()[-1]
            print(indent(card["text"]))
            print("  >> tap ✅ Approve")
            bot.handle_update(tap(f"ap:{req2['id']}:y"))
            thread.join(240)
            print(indent(api.shown[[k for k, v in api.shown.items() if req2["id"] in v][-1]]))
            print("     the brain's reply:")
            print(indent(last_screen()))
            ran = target2.exists()
            consumed = [r for r in audit.records() if r["event"] == "approval_consumed"]
            check("✅ ran the harmless command", ran and queue.get(req2["id"])["status"] == "done",
                  f"{target2.name} exists: {ran} · request status: {queue.get(req2['id'])['status']}")
            target2.unlink(missing_ok=True)
            print("  >> tap ✅ Approve again on the same card, then ❌")
            bot.handle_update(tap(f"ap:{req2['id']}:y"))
            bot.handle_update(tap(f"ap:{req2['id']}:n"))
            time.sleep(1.0)
            print(f"     Telegram toast: {api.of('answerCallbackQuery')[-1]['text']!r}")
            check("once means once: a second tap ran nothing",
                  not target2.exists() and len(consumed) == 1
                  and len([r for r in audit.records() if r["event"] == "approval_consumed"]) == 1)
            print("     audit log, approval_decided:")
            for d in decisions():
                print(f"       {d}")
            logged = [(r.decision, r.approval_id) for r in catcher.events("telegram_approval_decided")]
            print(f"     service log, telegram_approval_decided: {logged}")
            check("both decisions are logged (audit log and service log), by telegram:<owner id>",
                  decisions() == [("denied", f"telegram:{OWNER}", command), ("approved", f"telegram:{OWNER}", command2)]
                  and [d for d, _ in logged] == ["denied", "approved"])
            ok, why = audit.verify()[:2]
            check("the audit log's chain verifies", ok, str(why))
    for leftover in ("slice1-denied.txt", "slice1-approved.txt"):
        (ws / leftover).unlink(missing_ok=True)

    secrets = [agent.secrets.get(n) for n in agent.secrets.names()]
    everything = json.dumps(api.calls)
    check("no secret value appears in anything bound for Telegram",
          not any(s and s in everything for s in secrets))

    passed = sum(1 for _, ok in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
