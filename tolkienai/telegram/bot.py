"""The Telegram door. Dreamed by Tolkien · Coded by Muse & Claude.

Long-polling only: this service asks Telegram for new messages; Telegram never
calls in, no webhook is registered and no port is opened for it.

Who gets an answer: the paired owner, in a private chat with the bot. Anyone
and anything else — another account, a group, a button tapped by someone else —
gets silence and a line in the log (see pairing.py for how the owner is set).

What the owner can do here:
  a message      one turn through `Agent.turn`, the same path every door uses:
                 same STRICT allowlist, approval queue, sandbox, token counter
                 and audit log. The reply is edited in place as it streams.
  /brain [name]  pick the brain (buttons with no name)
  /usage         the token counter: last turn, this conversation, each brain
  /new           start a fresh conversation
  ✅ / ❌         decide an approval request. Every pending request in the
                 queue — whichever door asked — is shown here as a card naming
                 the exact action. A tap calls `ApprovalQueue.decide`, nothing
                 more: this file cannot run anything itself.

Three threads: the poller (reads updates, answers commands and button taps),
one worker (runs turns one at a time, so a turn waiting on ✅ never blocks the
tap that answers it), and the approval watcher.
"""

from __future__ import annotations

import queue
import re
import secrets as _random
import threading
import time
from pathlib import Path
from typing import Callable

from .. import logs, paths
from ..approvals import ApprovalError
from ..brains import BrainError
from ..safety import BrainBlocked
from ..sessions import SessionError
from ..storage import StorageError, read_json, write_json
from ..usage import format_bucket
from .api import NO_BUTTONS, BotApi, TelegramError, keyboard
from .pairing import Pairing, PairingError, valid_owner_id
from .text import StreamingReply, split_text, units

log = logs.get("telegram")

DOOR = "telegram"
MERGE_KIND = "build_merge"
MAX_WAITING_TURNS = 3
_ACTION_UNITS = 3000                 # an action longer than this cannot be shown whole: no ✅ here
_AP = re.compile(r"^ap:(a-[0-9a-f]{4,32}):([yn])$")
_PR = re.compile(r"^pr:([0-9a-f]{8}):(\d{1,2})$")
_BR = re.compile(r"^br:([A-Za-z0-9_.\-]{1,40})$")

HELP = ("Send me a message and the selected brain answers.\n"
        "/brain — show or switch the brain (/brain gemini)\n"
        "/usage — the token counter\n"
        "/new — start a fresh conversation (/clear does the same)\n"
        "/history — this conversation so far · /title [name] — name it\n"
        "/retry — send your last message again · /undo — take back your last turn\n"
        "/save md|json|html [redact] — this conversation as text\n"
        "When something needs your yes, it arrives here with ✅ / ❌ buttons. No tap = no.")
COMMANDS = [{"command": "brain", "description": "Show or switch the brain"},
            {"command": "usage", "description": "Token counter"},
            {"command": "new", "description": "Start a fresh conversation"},
            {"command": "history", "description": "This conversation so far"},
            {"command": "retry", "description": "Send your last message again"},
            {"command": "title", "description": "Name this conversation"},
            {"command": "save", "description": "Export this conversation (md, json, html)"},
            {"command": "help", "description": "What I can do here"}]
PAIR_TEXT = ("TolkienAI is not paired with anyone yet.\n\n"
             "A one-time pairing code has been written to the service log on the machine running the service "
             "(logs/tolkienai.log, the line marked telegram_pairing_code). Send that code here within "
             "10 minutes and this bot will answer only this account.")
TEXT_ONLY = ("I can only read text messages here for now. I can't see photos, voice notes, files or stickers, "
             "so I won't guess at what that was — tell me in words.")


def _short(text: object, limit: int = 300) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def approval_card(req: dict) -> tuple[str, bool]:
    """The card for one approval request, and whether it can be decided from
    Telegram. The action is shown whole and exactly, or there is no ✅."""
    kind, action = req.get("kind"), str(req.get("action") or "")
    whole = units(action) <= _ACTION_UNITS
    lead = {"command": "Run this command line, exactly:",
            "web_fetch": "Fetch this address (read-only):",
            "web_search": "Search the web (read-only):",
            MERGE_KIND: "Merge this build into the live code:"}.get(kind, f"Do this ({kind}):")
    lines = ["⏳ APPROVAL NEEDED — nothing runs unless you say yes", "", lead,
             action if whole else "(too long to show in full here)", ""]
    if req.get("why_asked"):
        lines.append(f"Why it needs you: {_short(req['why_asked'])}")
    if req.get("effects"):
        lines.append(f"How it would run: {_short(req['effects'])}")
    if req.get("agent_reason"):
        lines.append(f"Agent's stated reason (unverified): {_short(req['agent_reason'])}")
    lines.append(f"Asked through: {req.get('door') or '-'} · id {req.get('id')}")
    lines.append(f"Expires {str(req.get('expires_at') or '')[11:19]} — no answer counts as NO.")
    if kind == MERGE_KIND:
        job = (req.get("meta") or {}).get("job_id") or "<id>"
        lines.append(f"A merge restarts the service, so say yes in a terminal on the machine running the service:  "
                     f"tolkienai builds approve {job}   — you can deny it here.")
        return "\n".join(lines), False
    if not whole:
        lines.append(f"Read it and decide on the machine running the service:  tolkienai approvals   — you can deny it here.")
    return "\n".join(lines), whole


def outcome_line(req: dict) -> str:
    status, by = req.get("status"), req.get("decided_by") or "-"
    return {"approved": f"✅ APPROVED by {by} — it runs once, exactly as shown.",
            "running": f"✅ APPROVED by {by} — it runs once, exactly as shown.",
            "done": f"✅ APPROVED by {by} — it ran once.",
            "denied": f"❌ DENIED by {by} — nothing ran.",
            "expired": "⌛ EXPIRED — no answer counts as NO. Nothing ran.",
            "abandoned": "⚪ ABANDONED — the turn that asked stopped waiting. Nothing ran."}.get(
                status, f"Closed ({status}). Nothing more will happen from this card.")


def usage_text(ledger, session_id: str) -> str:
    """The /usage reply. Every number is read straight from the counter file."""
    snap = ledger.snapshot()
    lines = ["Token counter"]
    session = snap["sessions"].get(session_id)
    if session and session.get("turns"):
        last = session["turns"][-1]
        this = (f"in {last['input_tokens']:,} · out {last['output_tokens']:,} · total {last['total_tokens']:,}"
                if last["usage_known"] else "usage not reported by the brain (counted as unknown, not guessed)")
        lines += ["", f"Last turn — {last['brain']} ({last['model']}):", f"  {this} · est. cost ${last['est_cost_usd']:.2f}",
                  "", "This conversation:", f"  all brains: {format_bucket(session['total'])}"]
        lines += [f"  {name}: {format_bucket(b)}" for name, b in session["brains"].items()]
    else:
        lines += ["", "This conversation: no turns yet."]
    since = snap["since_reset"]
    lines += ["", f"Since last reset ({since['reset_at'] or 'never reset'}):",
              f"  all brains: {format_bucket(since['total'])}"]
    lines += [f"  {name}: {format_bucket(b)}" for name, b in since["brains"].items()]
    lines += ["", "All time:", f"  all brains: {format_bucket(snap['all_time']['total'])}"]
    lines += [f"  {name}: {format_bucket(b)}" for name, b in snap["all_time"]["brains"].items()]
    lines += ["", f"Counter file: {ledger.path}"]
    return "\n".join(lines)


class ChatDoor:
    """The door object a Telegram turn hands to the agent: it can show the
    abliterated warning and take a tap, and show approval cards."""

    name = DOOR

    def __init__(self, bot: "TelegramBot", chat_id: int):
        self.bot, self.chat_id = bot, chat_id

    def confirm(self, text: str) -> bool:
        return self.bot.ask(self.chat_id, f"⚠️ {text}", [("✅ I understand — continue", True), ("❌ Cancel", False)],
                            self.bot.confirm_timeout_s) is True

    def remind(self, text: str, switch_options: list[str]) -> str | None:
        choices = [(f"Switch to {name}", name) for name in switch_options if name in self.bot.agent.brains]
        return self.bot.ask(self.chat_id, f"⚠️ {text}", choices + [("Keep going", None)], self.bot.remind_timeout_s)

    def approval_needed(self, request: dict) -> None:
        self.bot.show_approval(request)

    def approval_closed(self, request: dict) -> None:
        self.bot.finish_card(request)


class TelegramBot:
    def __init__(self, agent, api: BotApi, *, pairing: Pairing | None = None, state_path: Path | None = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.agent, self.api = agent, api
        cfg = agent.cfg.get("telegram") or {}
        self.pairing = pairing or Pairing(audit=agent.tools.audit)
        self.state_path = Path(state_path) if state_path else paths.state_dir() / "telegram.json"
        self.poll_timeout_s = max(1, min(int(cfg.get("poll_timeout_s", 25)), 50))
        self.edit_interval_s = max(0.0, float(cfg.get("edit_interval_s", 1.5)))
        self.confirm_timeout_s = float((agent.cfg.get("policy") or {}).get("capability_consent_timeout_s", 120))
        self.remind_timeout_s = 60.0
        self._clock, self._sleep = clock, sleep
        self._redact = agent.secrets.redact
        self._state_lock = threading.Lock()
        self._state = self._load_state()
        self._jobs: "queue.Queue[tuple[int, str]]" = queue.Queue()
        self._cards: dict[str, dict] = {}            # approval id -> the card on screen
        self._cards_lock = threading.Lock()
        self._prompts: dict[str, dict] = {}          # a question waiting for a tap
        self.username = ""

    # -- small state: where polling got to, the chosen brain, the conversation ----
    def _load_state(self) -> dict:
        try:
            data = read_json(self.state_path, None)
        except StorageError:
            data = None
        return data if isinstance(data, dict) else {"offset": 0, "brain": None, "session_seq": 0}

    def _save_state(self, **changes) -> None:
        with self._state_lock:
            self._state.update(changes)
            try:
                write_json(self.state_path, self._state)
            except OSError as exc:
                log.error("telegram_state_unsaved", extra={"error": exc.__class__.__name__})

    @property
    def brain(self) -> str:
        chosen = self._state.get("brain")
        return chosen if chosen in self.agent.brains else self.agent.default_brain

    def session_id(self, owner: int) -> str:
        override = self._state.get("session_override")      # a slash command switched conversations
        if isinstance(override, str) and override:
            return override
        seq = int(self._state.get("session_seq") or 0)
        return f"telegram-{owner}" + (f"-{seq}" if seq else "")

    def _slash(self, owner: int, text: str) -> bool:
        """The shared session commands (0.6.0 feature set): /clear /history /save /retry /title /undo /rewind.
        Returns False when `text` is not one of them."""
        from ..slash import SlashContext, registry
        reply = registry().run(text, SlashContext(agent=self.agent, session_id=self.session_id(owner),
                                                  door="telegram", brain=self.brain))
        if reply is None:
            return False
        if reply.session_id:
            self._save_state(session_override=reply.session_id)
        if reply.text:
            self.say(owner, reply.text)
        if reply.file is not None:                   # Telegram gets the export as text, in pieces
            self.say(owner, reply.file[1].decode("utf-8", errors="replace")[:12000])
        if reply.prefill:
            self.say(owner, f"To edit and send again:\n\n{reply.prefill}")
        if reply.send:
            self._enqueue(owner, reply.send)
        return True

    # -- talking ---------------------------------------------------------------
    def say(self, chat_id: int, text: str, markup: dict | None = None) -> int:
        """Send plain text (split if long; buttons go on the last piece). Never raises."""
        pieces = split_text(self._redact(text)) or ["(nothing to say)"]
        message_id = 0
        for index, piece in enumerate(pieces):
            try:
                message_id = self.api.send_message(chat_id, piece, markup if index == len(pieces) - 1 else None)
            except TelegramError as exc:
                log.error("telegram_send_failed", extra={"error": str(exc)[:200]})
                return 0
        return message_id

    def _answer(self, callback_id: str, text: str = "", alert: bool = False) -> None:
        try:
            self.api.answer_callback(callback_id, self._redact(text), alert)
        except TelegramError:
            pass                                     # the tap was still handled; only the little toast is lost

    @staticmethod
    def _ignored(why: str, user_id: object, chat: dict | None = None) -> None:
        """Silence for everyone who is not the owner — and a log line saying so."""
        log.warning("telegram_ignored", extra={"why": why, "telegram_id": user_id if valid_owner_id(user_id) else None,
                                               "chat_type": (chat or {}).get("type")})

    def _owner(self) -> tuple[bool, int | None]:
        try:
            return True, self.pairing.owner_id()
        except PairingError as exc:                  # cannot tell who the owner is: answer nobody
            log.error("telegram_locked", extra={"error": str(exc)[:200]})
            return False, None

    # -- updates -----------------------------------------------------------------
    def handle_update(self, update: dict) -> None:
        if isinstance(update.get("message"), dict):
            self._on_message(update["message"])
        elif isinstance(update.get("callback_query"), dict):
            self._on_callback(update["callback_query"])

    def _on_message(self, msg: dict) -> None:
        sender, chat = msg.get("from") or {}, msg.get("chat") or {}
        user_id = sender.get("id")
        if not valid_owner_id(user_id) or sender.get("is_bot"):
            return self._ignored("no human sender", user_id, chat)
        readable, owner = self._owner()
        if not readable:
            return self._ignored("owner unknown: config unreadable", user_id, chat)
        if chat.get("type") != "private" or chat.get("id") != user_id:
            return self._ignored("not a private chat", user_id, chat)
        text = msg.get("text") if isinstance(msg.get("text"), str) else None
        if owner is None:
            return self._unpaired(user_id, sender, text, chat)
        if user_id != owner:
            return self._ignored("not the owner", user_id, chat)
        if text is None or not text.strip():
            self.say(user_id, TEXT_ONLY)
        elif text.lstrip().startswith("/"):
            self._command(user_id, text.strip())
        else:
            self._enqueue(user_id, text.strip())

    def _unpaired(self, user_id: int, sender: dict, text: str | None, chat: dict) -> None:
        word = (text or "").strip().split(" ")[0].split("@")[0].lower()
        if word == "/start":
            name = " ".join(str(sender.get(k) or "") for k in ("first_name", "last_name")).strip()
            if sender.get("username"):
                name = f"{name} @{sender['username']}".strip()
            if self.pairing.begin(user_id, name) in ("issued", "already"):
                self.say(user_id, PAIR_TEXT)
            else:
                self._ignored("pairing refused (too many tries or accounts)", user_id, chat)
        elif text and self.pairing.waiting(user_id):
            if self.pairing.confirm(user_id, text):
                self.say(user_id, "Paired. This bot now answers only this account.\n\n" + HELP)
            elif self.pairing.waiting(user_id) and not self.pairing.throttled():
                self.say(user_id, "That code does not match. Read it again in the log on the machine running the service and send it here.")
            else:
                self._ignored("pairing refused (wrong codes)", user_id, chat)
        else:
            self._ignored("not paired", user_id, chat)

    # -- commands ------------------------------------------------------------------
    def _command(self, owner: int, text: str) -> None:
        word, _, arg = text.partition(" ")
        word, arg = word.split("@")[0].lower(), arg.strip()
        if word in ("/start", "/help"):
            self.say(owner, f"TolkienAI — this bot answers only you. Brain: {self.brain}.\n\n{HELP}")
        elif word in ("/brain", "/brains"):
            if arg and arg in self.agent.brains:
                self._switch_brain(owner, arg)
            else:
                self._brain_menu(owner, f"There is no brain called {_short(arg, 40)!r}.\n" if arg else "")
        elif word == "/usage":
            self.say(owner, usage_text(self.agent.ledger, self.session_id(owner)))
        elif word == "/new":
            self._save_state(session_seq=int(self._state.get("session_seq") or 0) + 1, session_override=None)
            self.say(owner, "New conversation started. The earlier one is kept; the token counter carries on.")
        elif self._slash(owner, f"{word} {arg}".strip()):
            pass
        else:
            self.say(owner, f"I don't know that command.\n\n{HELP}")

    def _brain_menu(self, owner: int, lead: str = "") -> None:
        lines = [f"{'→' if name == self.brain else '  '} {name} — {brain.label}"
                 for name, brain in self.agent.brains.items()]
        rows = [[(("✓ " if name == self.brain else "") + name, f"br:{name}")]
                for name in self.agent.brains if _BR.match(f"br:{name}")]
        self.say(owner, f"{lead}Brain now: {self.brain}\n" + "\n".join(lines) + "\n\nTap one, or send /brain <name>.",
                 keyboard(rows))

    def _switch_brain(self, owner: int, name: str) -> str:
        self._save_state(brain=name)
        brain = self.agent.brains[name]
        log.info("telegram_brain_selected", extra={"brain": name})
        note = ("\nIt is an abliterated brain: you will be shown the warning and asked to confirm before it answers."
                if brain.kind == "abliterated" else "")
        self.say(owner, f"Brain is now {name} — {brain.label}.{note}")
        return name

    # -- turns ---------------------------------------------------------------------
    def _enqueue(self, owner: int, text: str) -> None:
        if self._jobs.qsize() >= MAX_WAITING_TURNS:
            self.say(owner, "I'm still working through your earlier messages. Send that again once I've answered.")
            return
        self._jobs.put((owner, text))

    def process_pending(self) -> int:
        """Run every waiting turn in this thread (the worker's loop body; tests call it too)."""
        done = 0
        while True:
            try:
                owner, text = self._jobs.get_nowait()
            except queue.Empty:
                return done
            self._run_turn(owner, text)
            done += 1

    def _run_turn(self, owner: int, text: str) -> None:
        readable, current = self._owner()
        if not readable or current != owner:         # unpaired while the message waited
            return self._ignored("owner changed before the turn ran", owner)
        try:
            self.api.typing(owner)
        except TelegramError:
            pass
        reply = StreamingReply(self.api, owner, interval_s=self.edit_interval_s, clock=self._clock,
                               sleep=self._sleep, clean=self._redact)
        chosen = self._state.get("brain")       # a brain the owner picked with /brain is a pin; none picked = the router may choose
        brain = chosen if chosen in self.agent.brains else None
        try:
            result = self.agent.turn(session_id=self.session_id(owner), text=text, brain=brain,
                                     door=ChatDoor(self, owner), door_name=DOOR, on_delta=reply.feed)
        except BrainBlocked as exc:
            reply.finish(f"Not sent: {exc}")
        except BrainError as exc:
            action = f"\nWhat to do: {exc.owner_action}" if getattr(exc, "owner_action", "") else ""
            reply.finish(f"The {brain or self.agent.default_brain} brain failed: {_short(exc, 600) or 'no detail'}{action}")
        except (SessionError, StorageError) as exc:
            reply.finish(f"Not sent: {_short(exc, 300)}")
        except Exception as exc:                     # say so, keep the door open, never leak a traceback
            log.error("telegram_turn_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})
            reply.finish("Something went wrong inside the service; the details are in its log on the machine running the service.")
        else:
            final = result.display_text
            if result.switched_to:
                self._save_state(brain=result.switched_to)
                final = f"[switched to {result.switched_to}]\n{final}"
            if result.note:
                final += f"\n\n[note] {result.note}"
            reply.finish(final)

    # -- buttons -------------------------------------------------------------------
    def _on_callback(self, cb: dict) -> None:
        sender = cb.get("from") or {}
        user_id, data, callback_id = sender.get("id"), str(cb.get("data") or ""), str(cb.get("id") or "")
        chat = (cb.get("message") or {}).get("chat") or {}
        readable, owner = self._owner()
        if not readable or owner is None or user_id != owner:
            return self._ignored("button tap, not the owner", user_id, chat)
        if chat and (chat.get("type") != "private" or chat.get("id") != owner):
            return self._ignored("button tap outside the private chat", user_id, chat)
        match = _AP.match(data)
        if match:
            return self._decide(owner, callback_id, match.group(1), match.group(2) == "y")
        match = _PR.match(data)
        if match:
            return self._prompt_tapped(callback_id, match.group(1), int(match.group(2)))
        match = _BR.match(data)
        if match and match.group(1) in self.agent.brains:
            self._answer(callback_id, f"Brain: {match.group(1)}")
            self._switch_brain(owner, match.group(1))
            return None
        return self._answer(callback_id, "That button is no longer in use.")

    def _decide(self, owner: int, callback_id: str, approval_id: str, approve: bool) -> None:
        approvals = self.agent.tools.approvals
        try:
            current = approvals.get(approval_id)
            if approve and current.get("kind") == MERGE_KIND:
                return self._answer(callback_id, "A build merge is approved in a terminal on the machine running the service. "
                                                 "Nothing was recorded.", alert=True)
            card_text, here = approval_card(current)
            if approve and (not here or self._redact(card_text) != card_text):
                return self._answer(callback_id, "This one cannot be approved from Telegram. Nothing was recorded.",
                                    alert=True)
            decided = approvals.decide(approval_id, approve, by=f"telegram:{owner}")
        except ApprovalError as exc:                 # already decided, lapsed or gone: nothing changes
            self._answer(callback_id, str(exc), alert=True)
            return self._sync_card(approval_id)
        except Exception as exc:                     # fail closed: no decision was recorded
            log.error("telegram_decide_failed", extra={"approval_id": approval_id,
                                                       "error": f"{exc.__class__.__name__}: {str(exc)[:200]}"})
            return self._answer(callback_id, "That could not be recorded, so nothing will run.", alert=True)
        log.info("telegram_approval_decided", extra={"approval_id": approval_id, "decision": decided["status"],
                                                     "telegram_id": owner})
        self._answer(callback_id, "Approved — it runs once, exactly as shown." if approve
                     else "Denied — nothing will run.")
        self.finish_card(decided)

    # -- approval cards --------------------------------------------------------------
    def show_approval(self, req: dict) -> None:
        """Put one pending request in front of the owner, once."""
        readable, owner = self._owner()
        if not readable or owner is None or req.get("status") != "pending":
            return
        with self._cards_lock:
            if req["id"] in self._cards:
                return
            text, here = approval_card(req)
            if self._redact(text) != text:           # a secret value is in it: not sent, so not decidable here
                text = self._redact(text) + ("\nPart of this action is a secret value, which is never sent to "
                                             "Telegram. Read it and decide on the machine running the service:  tolkienai approvals")
                here = False
            yes, no = ("✅ Approve", f"ap:{req['id']}:y"), ("❌ Deny", f"ap:{req['id']}:n")
            try:
                message_id = self.api.send_message(owner, text, keyboard([[yes, no] if here else [no]]))
            except TelegramError as exc:             # the watcher tries again; the queue is the record
                log.error("telegram_card_failed", extra={"approval_id": req["id"], "error": str(exc)[:200]})
                return
            self._cards[req["id"]] = {"chat": owner, "message": message_id, "text": text}
        log.info("telegram_approval_shown", extra={"approval_id": req["id"], "kind": req.get("kind"),
                                                   "can_approve_here": here})

    def finish_card(self, req: dict) -> None:
        """A request closed (here or anywhere else): say how, and take the buttons away."""
        with self._cards_lock:
            card = self._cards.pop(req.get("id"), None)
        if card is None:
            return
        try:
            self.api.edit_message(card["chat"], card["message"], f"{card['text']}\n\n{outcome_line(req)}", NO_BUTTONS)
        except TelegramError as exc:
            log.warning("telegram_card_not_updated", extra={"approval_id": req.get("id"), "error": str(exc)[:200]})

    def _sync_card(self, approval_id: str) -> None:
        try:
            req = self.agent.tools.approvals.get(approval_id)
        except Exception:
            req = {"id": approval_id, "status": "closed"}
        if req.get("status") != "pending":
            self.finish_card(req)

    def watch_approvals_once(self) -> None:
        """Show every pending request that has no card yet; close the cards of requests that ended."""
        pending = {req["id"]: req for req in self.agent.tools.approvals.list()}
        for req in pending.values():
            if req["id"] not in self._cards:
                self.show_approval(req)
        for approval_id in [a for a in list(self._cards) if a not in pending]:
            self._sync_card(approval_id)

    # -- questions with buttons (the abliterated warning) ---------------------------
    def ask(self, chat_id: int, text: str, choices: list[tuple[str, object]], timeout_s: float):
        """Ask the owner one question with buttons and wait for the tap. No tap = None."""
        token = _random.token_hex(4)
        entry = {"event": threading.Event(), "answer": None, "label": None, "choices": choices}
        self._prompts[token] = entry
        message_id = self.say(chat_id, text, keyboard([[(label, f"pr:{token}:{i}")]
                                                       for i, (label, _) in enumerate(choices)]))
        if message_id:
            entry["event"].wait(max(0.0, timeout_s))
        self._prompts.pop(token, None)
        if message_id:
            closing = f"— {entry['label']}" if entry["label"] else "— no answer in time, which counts as no"
            try:
                self.api.edit_message(chat_id, message_id, f"{self._redact(text)}\n\n{closing}", NO_BUTTONS)
            except TelegramError:
                pass
        return entry["answer"]

    def _prompt_tapped(self, callback_id: str, token: str, index: int) -> None:
        entry = self._prompts.get(token)
        if entry is None or index >= len(entry["choices"]) or entry["event"].is_set():
            return self._answer(callback_id, "That question is closed.")
        entry["label"], entry["answer"] = entry["choices"][index]
        entry["event"].set()
        self._answer(callback_id, str(entry["label"]))

    # -- the three loops ---------------------------------------------------------------
    def startup(self) -> None:
        me = self.api.call("getMe") or {}
        self.username = str(me.get("username") or "")
        if (self.api.call("getWebhookInfo") or {}).get("url"):
            # Long-polling only. A webhook left on this bot would have Telegram pushing the
            # owner's messages to some address; remove it (waiting messages are kept).
            self.api.call("deleteWebhook", {"drop_pending_updates": False})
            log.warning("telegram_webhook_removed")
        try:
            self.api.call("setMyCommands", {"commands": COMMANDS})
        except TelegramError:
            pass
        readable, owner = self._owner()
        log.info("telegram_started", extra={"bot": self.username, "mode": "long-polling",
                                            "paired": bool(readable and owner is not None)})

    def poll_once(self) -> int:
        updates = self.api.call("getUpdates", {"offset": int(self._state.get("offset") or 0),
                                               "timeout": self.poll_timeout_s,
                                               "allowed_updates": ["message", "callback_query"]},
                                timeout=self.poll_timeout_s + 15) or []
        for update in updates:
            if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
                continue
            # Mark it read BEFORE acting: after a crash an update is dropped, never done twice.
            self._save_state(offset=update["update_id"] + 1)
            try:
                self.handle_update(update)
            except Exception as exc:
                log.error("telegram_update_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})
        return len(updates)

    def run_poller(self, stop: threading.Event) -> None:
        wait, started = 1.0, False
        while not stop.is_set():
            try:
                if not started:
                    self.startup()
                    started = True
                self.poll_once()
                wait = 1.0
            except TelegramError as exc:
                if exc.code in (401, 404):           # the token is wrong or revoked: retrying cannot help
                    log.error("telegram_token_rejected", extra={
                        "owner_action": "Check TELEGRAM_BOT_TOKEN in ~/.tolkienai/secrets.env on the machine running the service "
                                        "(BotFather → /mybots → API Token), then restart the service."})
                    return
                log.warning("telegram_poll_failed", extra={"error": str(exc)[:200], "retry_in_s": wait})
                stop.wait(max(wait, min(exc.retry_after, 120.0)))
                wait = min(wait * 2, 60.0)
            except Exception as exc:
                log.error("telegram_poll_crashed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})
                stop.wait(wait)
                wait = min(wait * 2, 60.0)

    def run_worker(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                owner, text = self._jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._run_turn(owner, text)
            except Exception as exc:
                log.error("telegram_turn_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})

    def watch_handoffs_once(self) -> bool:
        """A conversation handed to this door (/handoff, /branch — 0.6.0 feature set): switch the owner's chat to
        it and say so. Returns whether one arrived."""
        from ..handoff import HandoffInbox, arrival_text
        readable, owner = self._owner()
        if not readable or owner is None:            # nobody to give it to yet: the note waits
            return False
        entry = HandoffInbox(self.state_path.parent / "handoffs.json").take(DOOR)
        if entry is None:
            return False
        self._save_state(session_override=entry["session_id"])
        self.say(owner, arrival_text(entry))
        return True

    def run_watcher(self, stop: threading.Event, interval_s: float = 1.0) -> None:
        while not stop.wait(interval_s):
            try:
                self.watch_approvals_once()
                self.watch_handoffs_once()
            except Exception as exc:
                log.error("telegram_watch_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})

    def start(self, stop: threading.Event) -> list[threading.Thread]:
        threads = [threading.Thread(target=target, args=(stop,), daemon=True, name=name)
                   for name, target in (("telegram-poller", self.run_poller), ("telegram-worker", self.run_worker),
                                        ("telegram-approvals", self.run_watcher))]
        for thread in threads:
            thread.start()
        return threads
