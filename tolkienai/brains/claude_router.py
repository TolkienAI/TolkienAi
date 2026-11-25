"""Claude router brain — one registered plug, two legs.

The `"claude"` brain is a router, not a single route. Leg 1 is the CLI
(`claude -p` on the machine's own Pro/Max sign-in); leg 2 is the Anthropic
Messages API (the `ANTHROPIC_API_KEY` in secrets.env). Since June 15, 2026
both legs draw from the SAME monthly credit pool, so switching legs saves no
money — the router exists for availability and capability, and the shared
spend ledger (`tolkienai/spend.py`) is what protects the pool.

Routing rules (spec §2–§5):
* CLI first for plain chat (it carries the CLI's agentic shape and keeps the
  key out of the hot path); API first when the turn offers tools, because
  the CLI leg is chat-only.
* A leg that fails before saying anything is classified (§3) and the other
  leg is tried once. A leg that fails after it started streaming cannot be
  replaced — the owner already saw its words.
* TRANSIENT failures retry the same leg with back-off (30s, 2min, 5min; at
  most 3 retries), then fall back. AUTH / CLI_BROKEN / API_KEY_BAD mark the
  leg down until a re-probe succeeds; POOL_EXHAUSTED checks the shared
  ledger first — if the pool is spent, the turn refuses outright.
* Caps are checked before spending: the monthly hard stop and the daily soft
  cap refuse new turns. The per-run cap is enforced by the CLI's own
  `--max-budget-usd` flag and reported as a warning on the API leg (its cost
  is only known after the call).
* Down legs are re-probed at most once an hour, lazily, at the start of a
  turn — there is no background loop. A probe that succeeds clears the leg.
"""

from __future__ import annotations

import datetime
import logging
import time
from dataclasses import replace
from typing import Iterator

from .. import paths
from ..storage import StorageError, locked, read_json, write_json
from ..usage import estimate_cost
from .base import (Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, ToolSpec,
                   Usage)
from .claude_api import ClaudeApiBrain
from .claude_cli import ClaudeCLIBrain
from .claude_errors import API_KEY_BAD, AUTH, CLI_BROKEN, POOL_EXHAUSTED, TRANSIENT, UNKNOWN
from ..spend import (DAILY_SOFT_CAP_USD, MONTHLY_HARD_STOP_USD, PER_RUN_CAP_USD, POOL_TOTAL_USD,
                     check_caps, pool_remaining, read_ledger, record_spend)

log = logging.getLogger(__name__)

# Reset counts live in ONE constant so they are easy to update when Errin
# uses one. A reset restores the interactive limits (terminal/chat) only —
# it does NOT refill the API pool, and the nudge text says so.
RESETS = {"pro": 3, "max": 1, "expires": "2026-12-15"}

BACKOFFS = (30.0, 120.0, 300.0)          # TRANSIENT retries: 30s, 2min, 5min
COOLDOWN_S = {TRANSIENT: 300.0, CLI_BROKEN: 3600.0}   # AUTH / POOL_EXHAUSTED / API_KEY_BAD: until a probe succeeds
DEFAULT_REPROBE_S = 3600


def _blank_leg_state() -> dict:
    return {"down": False, "cooldown_until": None, "last_error": "", "last_error_class": "",
            "last_probe_at": None}


def _blank_state() -> dict:
    return {"version": 1, "legs": {"cli": _blank_leg_state(), "api": _blank_leg_state()},
            "pool_exhausted_logged": False, "updated_at": ""}


class ClaudeRouter(Brain):
    supports_tools = True   # the API leg can call tools; the CLI leg cannot (routing decides)

    def __init__(self, name: str, cfg: dict, secrets=None, clock=None, sleeper=None):
        super().__init__(name, cfg)
        self._secrets = secrets
        self._clock = clock or time.time
        self._sleeper = sleeper or time.sleep
        self._cli = ClaudeCLIBrain(name, cfg, secrets)
        self._api = ClaudeApiBrain(name, cfg, secrets)
        self._legs = {"cli": self._cli, "api": self._api}
        self._state = self._load_state()

    # -- config ---------------------------------------------------------------
    def _caps(self) -> dict:
        raw = self.cfg.get("caps") or {}
        return {"daily_soft_usd": float(raw.get("daily_soft_usd", DAILY_SOFT_CAP_USD)),
                "per_run_usd": float(raw.get("per_run_usd", PER_RUN_CAP_USD)),
                "monthly_hard_usd": float(raw.get("monthly_hard_usd", MONTHLY_HARD_STOP_USD)),
                "pool_total_usd": float(raw.get("pool_total_usd", POOL_TOTAL_USD)),
                "pool_expires": str(raw.get("pool_expires", "")),
                "next_credit": str(raw.get("next_credit", ""))}

    def _reprobe_interval(self) -> float:
        return float(self.cfg.get("reprobe_interval_s", DEFAULT_REPROBE_S))

    def _ledger_path(self):
        return paths.shared_spend_ledger()

    def reset_nudge(self) -> str:
        """The honest reset line: a reset restores interactive limits only."""
        caps = self._caps()
        return (f"Resets restore the interactive limits (terminal/chat) only — they do NOT refill the "
                f"${caps['pool_total_usd']:.0f} API pool. Pro has {RESETS['pro']} full resets left, Max "
                f"has {RESETS['max']}; all expire {RESETS['expires']}. The pool refills on its own: "
                f"next ${caps['pool_total_usd']:.0f} lands {caps['next_credit'] or 'on the next credit date'}.")

    # -- persisted router state -------------------------------------------------
    def _state_path(self):
        return paths.claude_router_file()

    def _load_state(self) -> dict:
        try:
            data = read_json(self._state_path(), None)
        except StorageError:
            data = None
        if not isinstance(data, dict) or data.get("version") != 1:
            return _blank_state()
        state = _blank_state()
        state.update({k: v for k, v in data.items() if k in state})
        for name in ("cli", "api"):
            saved = (data.get("legs") or {}).get(name)
            if isinstance(saved, dict):
                state["legs"][name].update({k: v for k, v in saved.items() if k in state["legs"][name]})
        return state

    def _save_state(self) -> None:
        self._state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self._clock()))
        try:
            with locked(self._state_path()):
                write_json(self._state_path(), self._state)
        except Exception as exc:      # router state is advisory; a full disk never strands the owner
            log.warning("claude_router_state_unsaved", extra={"error": str(exc)[:200]})

    # -- leg health ---------------------------------------------------------------
    def _leg_usable(self, name: str) -> bool:
        st = self._state["legs"][name]
        if not st["down"]:
            return True
        until = st["cooldown_until"]
        return until is not None and self._clock() >= until

    def _note_failure(self, name: str, error_class: str, message: str) -> None:
        now = self._clock()
        st = self._state["legs"][name]
        st["down"] = True
        st["last_error"] = message[:300]
        st["last_error_class"] = error_class
        st["cooldown_until"] = (now + COOLDOWN_S[error_class]) if error_class in COOLDOWN_S else None
        self._save_state()

    def _clear_leg(self, name: str) -> None:
        st = self._state["legs"][name]
        st.update({"down": False, "cooldown_until": None, "last_error": "", "last_error_class": "",
                   "last_probe_at": self._clock()})
        self._save_state()

    def _probe_leg(self, name: str) -> bool:
        """One minimal check that a down leg is worth trying again. The CLI
        probe is only its sign-in state (cheap, no spend); the API probe is
        one tiny real call (the only way to know the key works). A probe that
        succeeds clears the leg; one that fails extends its cooldown."""
        leg = self._legs[name]
        now = self._clock()
        try:
            if name == "cli":
                ok, _line = leg.login_state()
                if not ok:
                    raise BrainNotReady("CLI probe: not signed in")
            else:
                events = list(leg.send([Message("user", "Reply with just OK")], "",
                                       reasoning="medium", fast=True))
                done = events[-1] if events else None
                if not isinstance(done, Completed):
                    raise BrainError("API probe: no answer")
                self._record_cost(name, done)
            self._clear_leg(name)
            return True
        except BrainError:
            st = self._state["legs"][name]
            st["last_probe_at"] = now
            st["cooldown_until"] = now + self._reprobe_interval()
            self._save_state()
            return False

    def _reprobe_due_legs(self) -> None:
        now = self._clock()
        for name in ("cli", "api"):
            st = self._state["legs"][name]
            if not st["down"]:
                continue
            until = st["cooldown_until"]
            if until is not None and now < until:
                continue
            last = st["last_probe_at"]
            if last is not None and now - last < self._reprobe_interval():
                continue
            self._probe_leg(name)

    # -- status ---------------------------------------------------------------------
    def status(self) -> BrainStatus:
        caps = self._caps()
        try:
            ledger = read_ledger(self._ledger_path(), caps["pool_total_usd"], caps["pool_expires"])
            remaining = pool_remaining(ledger)
            pool_text = (f"pool ${remaining:.2f} of "
                         f"${ledger.get('pool_total_usd', caps['pool_total_usd']):.2f} left")
        except Exception as exc:
            remaining, pool_text = None, f"pool ledger unreadable ({exc.__class__.__name__})"
        parts = []
        for name, leg in (("CLI", self._cli), ("API", self._api)):
            st = leg.status()
            lst = self._state["legs"][name.lower()]
            state_txt = st.state
            if lst["down"]:
                until = lst["cooldown_until"]
                state_txt = ("down until " + time.strftime("%H:%M", time.localtime(until))
                             if until else "down until a re-probe succeeds")
            parts.append(f"{name} leg {state_txt}: {st.detail}")
        detail = "; ".join(parts) + f". {pool_text} (next ${caps['pool_total_usd']:.0f} lands " \
                 f"{caps['next_credit'] or 'on the next credit date'})."
        if remaining is not None and remaining < 10:
            detail += " Pool low. " + self.reset_nudge()
        if self._resets_expiring_soon():
            detail += (f" Use-or-lose: the Pro/Max resets expire {RESETS['expires']} — a reset restores "
                       "interactive limits only, it does not refill the pool.")
        ready = ((self._cli.status().state == "ready" and self._leg_usable("cli"))
                 or (self._api.status().state == "ready" and self._leg_usable("api")))
        if ready:
            return BrainStatus("ready", detail)
        if (self._cli.status().state == "sign_in_required"
                or self._api.status().state == "sign_in_required"):
            return BrainStatus("sign_in_required", detail,
                               "CLI: run `claude auth login`; API: add ANTHROPIC_API_KEY to secrets.env (mode 600).")
        return BrainStatus("unavailable", detail)

    def _resets_expiring_soon(self) -> bool:
        try:
            expiry = datetime.date.fromisoformat(RESETS["expires"])
            today = datetime.date.fromtimestamp(self._clock())
            return 0 <= (expiry - today).days <= 7
        except ValueError:
            return False

    # -- one turn ----------------------------------------------------------------------
    def send(self, messages: list[Message], system: str, tools: list[ToolSpec] | None = None, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        yield from self._send(messages, system, tools, reasoning, fast)

    def _send(self, messages, system, tools, reasoning, fast):
        caps = self._caps()
        try:
            ledger = read_ledger(self._ledger_path(), caps["pool_total_usd"], caps["pool_expires"])
        except StorageError as exc:
            raise BrainError(f"The shared spend ledger is unreadable ({exc}). Delete "
                             f"{self._ledger_path()} to start it fresh — the pool totals are in the config.",
                             before_output=True) from None
        refusal = check_caps(ledger, caps)
        if refusal:
            if "hard stop" in refusal:
                raise BrainError(f"Claude pool out: {refusal}. Next "
                                 f"${caps['pool_total_usd']:.0f} lands {caps['next_credit']}. "
                                 f"{self.reset_nudge()}", before_output=True)
            raise BrainError(f"Claude day budget spent: {refusal}. New turns open again tomorrow.",
                             before_output=True)
        self._reprobe_due_legs()
        order = ["api", "cli"] if tools else ["cli", "api"]
        failures: list[tuple[str, str, str]] = []
        for leg_name in order:
            if not self._leg_usable(leg_name):
                continue
            leg = self._legs[leg_name]
            attempt = 0
            while True:
                box = {"delivered": False}
                try:
                    yield from self._drain(leg_name, leg, messages, system, tools, reasoning, fast, box,
                                           self._fallback_note(failures))
                    return
                except BrainError as exc:
                    if box["delivered"]:
                        raise   # the owner already saw its words; no leg can take them back
                    error_class = getattr(exc, "error_class", UNKNOWN) or UNKNOWN
                    failures.append((leg_name, error_class, str(exc)[:300]))
                    if error_class == POOL_EXHAUSTED:
                        self._log_pool_exhausted_once(exc)
                        self._note_failure(leg_name, error_class, str(exc))
                        try:
                            ledger = read_ledger(self._ledger_path(), caps["pool_total_usd"],
                                                 caps["pool_expires"])
                            pool_out = check_caps(ledger, caps)
                        except StorageError:
                            pool_out = None
                        if pool_out:
                            raise BrainError(
                                f"Claude pool out: the shared ledger shows the pool spent. Next "
                                f"${caps['pool_total_usd']:.0f} lands {caps['next_credit']}. "
                                f"{self.reset_nudge()}", before_output=True) from exc
                        break   # the error may be misclassified: try the other leg once
                    if error_class == TRANSIENT and attempt < 3:
                        self._sleeper(BACKOFFS[attempt])
                        attempt += 1
                        continue
                    if error_class == API_KEY_BAD and leg_name == "api":
                        # The CLI leg may still work: try it once, then report the key problem either way.
                        self._note_failure(leg_name, error_class, str(exc))
                        break
                    if error_class in (AUTH, CLI_BROKEN, TRANSIENT):
                        self._note_failure(leg_name, error_class, str(exc))
                        break
                    raise   # UNKNOWN: the turn itself was the problem — no fallback, no penalty
        if failures:
            if any(cls == API_KEY_BAD for _leg, cls, _msg in failures):
                detail = "; ".join(f"{leg} ({cls}): {msg}" for leg, cls, msg in failures)
                raise BrainNotReady(f"Anthropic rejected the API key; the CLI leg also failed: {detail}",
                                    "Check ANTHROPIC_API_KEY in the secrets file (mode 600).")
            detail = "; ".join(f"{leg} ({cls}): {msg}" for leg, cls, msg in failures)
            raise BrainError(f"Claude is down on both legs: {detail}", before_output=True)
        detail = "; ".join(
            f"{name} leg down ({st['last_error_class'] or 'unknown'}): {st['last_error'] or 'no detail'}"
            for name, st in self._state["legs"].items() if st["down"])
        raise BrainError(f"Claude is down: no leg is available right now. {detail}", before_output=True)

    def _drain(self, leg_name, leg, messages, system, tools, reasoning, fast, box, fallback_note):
        if leg.supports_tools:
            stream = leg.send(messages, system, tools=tools, reasoning=reasoning, fast=fast)
        else:
            stream = leg.send(messages, system, reasoning=reasoning, fast=fast)
        for event in stream:
            if isinstance(event, Delta):
                box["delivered"] = True
                yield event
            elif isinstance(event, Completed):
                yield self._finish(leg_name, leg, event, fallback_note, bool(tools))
                return
        raise BrainError(f"The {leg_name} leg ended the turn without a final answer.",
                         before_output=not box["delivered"])

    def _fallback_note(self, failures) -> str:
        if not failures:
            return ""
        parts = []
        for leg_name, error_class, message in failures:
            if error_class == API_KEY_BAD:
                parts.append("the API key was rejected — check ANTHROPIC_API_KEY in secrets.env")
            elif error_class == POOL_EXHAUSTED:
                parts.append(f"the {leg_name} leg hit the pool limit (a reset does not refill the pool — "
                             f"next ${self._caps()['pool_total_usd']:.0f} lands "
                             f"{self._caps()['next_credit']})")
            elif error_class == AUTH:
                parts.append("the CLI leg needs a re-login (`claude auth login`)")
            elif error_class == TRANSIENT:
                parts.append(f"the {leg_name} leg was busy, so this answered on the other leg")
            elif error_class == CLI_BROKEN:
                parts.append("the CLI leg is down, so this answered via the API")
            else:
                parts.append(f"the {leg_name} leg failed ({message})")
        return "answered via the other leg because " + "; ".join(parts)

    def _log_pool_exhausted_once(self, exc: BrainError) -> None:
        """The full error text, redacted, logged once per outage episode so the
        match patterns can be tightened from real evidence (spec §3)."""
        if self._state.get("pool_exhausted_logged"):
            return
        full = getattr(exc, "full_error", "") or str(exc)
        log.warning("claude_pool_exhausted_first_seen", extra={"error": full[:2000]})
        self._state["pool_exhausted_logged"] = True
        self._save_state()

    def _cost_of(self, completed: Completed) -> float:
        details = completed.usage.details or {}
        if details.get("total_cost_usd") is not None:
            try:
                return round(float(details["total_cost_usd"]), 6)
            except (TypeError, ValueError):
                pass
        return estimate_cost(completed.usage, self.pricing)

    def _record_cost(self, leg_name: str, completed: Completed, cost: float | None = None) -> float:
        cost = self._cost_of(completed) if cost is None else cost
        caps = self._caps()
        try:
            record_spend(self._ledger_path(), "tolkienai", cost,
                         caps["pool_total_usd"], caps["pool_expires"])
        except Exception as exc:   # the ledger is a guard, never a reason to fail a turn that answered
            log.warning("shared_ledger_record_failed", extra={"error": str(exc)[:200]})
        return cost

    def _finish(self, leg_name, leg, completed: Completed, fallback_note: str,
                tools_requested: bool) -> Completed:
        cost = self._record_cost(leg_name, completed)
        details = dict(completed.usage.details or {})
        details["leg"] = leg_name
        details["spend_usd"] = round(cost, 6)
        if fallback_note:
            details["fallback_note"] = fallback_note
        note = completed.note or ""
        if tools_requested and not leg.supports_tools:
            tools_note = "tools were offered but the API leg is down — answered chat-only"
            note = f"{note}; {tools_note}" if note else tools_note
        per_run = float(self._caps().get("per_run_usd", PER_RUN_CAP_USD))
        if cost > per_run:
            over = f"this turn cost ${cost:.2f} — over the ${per_run:.2f} per-turn cap"
            note = f"{note}; {over}" if note else over
        if fallback_note:
            note = f"{note}; {fallback_note}" if note else fallback_note
        if self._state.get("pool_exhausted_logged"):
            self._state["pool_exhausted_logged"] = False   # the outage is over; log the next one
            self._save_state()
        return replace(completed, usage=replace(completed.usage, details=details), note=note)
