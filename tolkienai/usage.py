"""The token counter.

Every brain call lands here: input / output / total tokens per turn, per
session, per brain, and since the last manual reset, with an estimated cost.
It is a plain JSON file (~/.tolkienai/state/usage.json) the owner can open.

Rules:
* A turn is recorded once. Replaying the same turn id never double-counts.
* Totals survive restarts, reconnects and brain switches.
* Nothing resets on its own. Reset is the owner's manual action only, and it
  clears only the "since reset" bucket — session history is kept.
* If a provider does not report usage, the turn is marked unknown, not invented.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from . import paths
from .brains.base import Usage
from .storage import locked, read_json, write_json

VERSION = 1


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _zero() -> dict[str, Any]:
    return {"turns": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
            "est_cost_usd": 0.0, "turns_usage_unknown": 0}


def _add(bucket: dict, turn: dict) -> None:
    bucket["turns"] += 1
    if turn["usage_known"]:
        bucket["input_tokens"] += turn["input_tokens"]
        bucket["output_tokens"] += turn["output_tokens"]
        bucket["total_tokens"] += turn["total_tokens"]
    else:
        bucket["turns_usage_unknown"] += 1
    bucket["est_cost_usd"] = round(bucket["est_cost_usd"] + turn["est_cost_usd"], 6)


def estimate_cost(usage: Usage, pricing: dict | None) -> float:
    if not usage.known or not pricing:
        return 0.0
    cost = (usage.input_tokens * float(pricing.get("input_per_mtok_usd", 0.0))
            + usage.output_tokens * float(pricing.get("output_per_mtok_usd", 0.0))) / 1_000_000
    return round(cost, 6)


class UsageLedger:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.usage_file()

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": VERSION, "note": "TolkienAI token counter. Resets are manual only.",
                    "all_time": {"total": _zero(), "brains": {}},
                    "since_reset": {"reset_at": None, "total": _zero(), "brains": {}},
                    "sessions": {}}
        return data

    def record(self, *, session_id: str, turn_id: str, brain: str, model: str,
               usage: Usage, pricing: dict | None = None) -> dict:
        """Record one brain call. Returns {'turn', 'session', 'brain_since_reset'}."""
        with locked(self.path):
            data = self._load()
            session = data["sessions"].setdefault(session_id, {
                "created_at": _now(), "updated_at": _now(),
                "total": _zero(), "brains": {}, "turns": []})
            for existing in session["turns"]:
                if existing["turn_id"] == turn_id:  # replay: do not double-count
                    return self._view(data, session, existing)
            turn = {
                "turn_id": turn_id, "at": _now(), "brain": brain, "model": model,
                "usage_known": bool(usage.known),
                "input_tokens": int(usage.input_tokens) if usage.known else 0,
                "output_tokens": int(usage.output_tokens) if usage.known else 0,
                "total_tokens": int(usage.total_tokens) if usage.known else 0,
                "est_cost_usd": estimate_cost(usage, pricing),
                "details": dict(usage.details),
            }
            session["turns"].append(turn)
            session["updated_at"] = turn["at"]
            for scope in (session, data["all_time"], data["since_reset"]):
                _add(scope["total"], turn)
                _add(scope["brains"].setdefault(brain, _zero()), turn)
            write_json(self.path, data)
            return self._view(data, session, turn)

    @staticmethod
    def _view(data: dict, session: dict, turn: dict) -> dict:
        return {"turn": turn, "session": session["total"],
                "session_brain": session["brains"].get(turn["brain"], _zero()),
                "brain_since_reset": data["since_reset"]["brains"].get(turn["brain"], _zero())}

    def snapshot(self) -> dict:
        with locked(self.path):
            return self._load()

    def session_total(self, session_id: str) -> dict:
        return self.snapshot()["sessions"].get(session_id, {}).get("total", _zero())

    def reset(self) -> dict:
        """The owner's manual reset button. Clears the since-reset bucket only."""
        with locked(self.path):
            data = self._load()
            previous = data["since_reset"]
            data["since_reset"] = {"reset_at": _now(), "total": _zero(), "brains": {}}
            write_json(self.path, data)
            return previous


def format_bucket(b: dict) -> str:
    """One totals bucket on one line — the same words on every door."""
    unknown = f" · {b['turns_usage_unknown']} turn(s) with unreported usage" if b["turns_usage_unknown"] else ""
    return (f"in {b['input_tokens']:,} · out {b['output_tokens']:,} · total {b['total_tokens']:,} · "
            f"{b['turns']} turn(s) · est. cost ${b['est_cost_usd']:.2f}{unknown}")


def format_counter(view: dict) -> str:
    """The line printed after every reply."""
    turn, session, since = view["turn"], view["session"], view["brain_since_reset"]
    if turn["usage_known"]:
        this = f"in {turn['input_tokens']:,} · out {turn['output_tokens']:,} · total {turn['total_tokens']:,}"
    else:
        this = "usage not reported by the brain (counted as unknown, not guessed)"
    return (
        f"[tokens · {turn['brain']} ({turn['model']})]\n"
        f"  this turn : {this} · est. cost ${turn['est_cost_usd']:.2f}\n"
        f"  session   : in {session['input_tokens']:,} · out {session['output_tokens']:,} · "
        f"total {session['total_tokens']:,} over {session['turns']} turn(s) · est. cost ${session['est_cost_usd']:.2f}\n"
        f"  {turn['brain']} since last reset: total {since['total_tokens']:,} over {since['turns']} turn(s) · "
        f"est. cost ${since['est_cost_usd']:.2f}"
    )
