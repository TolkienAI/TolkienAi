"""The spend both Claude agents share.

The Max $100 monthly pool pays for the claude-agent's runs AND TolkienAI's
Claude brain (and the hermes builder's `claude -p` runs, which are not
metered here yet — open question 3 in the brain report). One JSON file both
read before spending and update after every run, so neither can eat the
other's day.

Locking is the house pattern (`storage.locked` + atomic `write_json`): one
lockfile, temp file + rename. The spec asked for a lockfile with a stale
timeout; it is not needed here because the OS lock is released when its
holder dies (flock on Linux, LockFileEx on Windows), so a stale lock cannot
persist — a crashed writer frees the lock with it.

The claude-agent does not write to this ledger yet (it tracks spend in its
own STATE.md); until it adopts the schema below, "combined" here means
TolkienAI's spend only. The schema is the contract it adopts.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from . import paths
from .storage import StorageError, locked, read_json, write_json

# Spec §5 defaults. The config entry (brains.claude.caps) overrides them.
DAILY_SOFT_CAP_USD = 3.30    # ~$100 / 30 days; a soft cap: new turns refuse, it resets tomorrow
PER_RUN_CAP_USD = 1.00       # one TolkienAI turn must not eat the day
MONTHLY_HARD_STOP_USD = 95.00  # $5 buffer covers in-flight turns
POOL_TOTAL_USD = 100.00

VERSION = 1


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _month() -> str:
    return time.strftime("%Y-%m")


def _fresh(pool_total_usd: float, pool_expires: str) -> dict[str, Any]:
    return {"version": VERSION, "month": _month(), "pool_total_usd": float(pool_total_usd),
            "pool_expires": pool_expires, "spent_usd": 0.0,
            "by_agent": {}, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def _blank_agent() -> dict[str, Any]:
    return {"month_usd": 0.0, "today_usd": 0.0, "today_date": _today()}


def read_ledger(path: Path | None = None, pool_total_usd: float = POOL_TOTAL_USD,
                pool_expires: str = "") -> dict[str, Any]:
    """The shared ledger as it stands. A new month starts fresh (no rollover:
    the pool does not carry over). A corrupt file raises StorageError — fail
    closed, the owner deletes the file rather than the brain guessing."""
    path = Path(path) if path else paths.shared_spend_ledger()
    data = read_json(path, None)
    if data is None:
        return _fresh(pool_total_usd, pool_expires)
    if not isinstance(data, dict) or data.get("month") != _month():
        return _fresh(pool_total_usd, pool_expires or data.get("pool_expires", ""))
    return data


def record_spend(path: Path | None, agent: str, cost_usd: float,
                 pool_total_usd: float = POOL_TOTAL_USD, pool_expires: str = "") -> dict[str, Any]:
    """Add one run's spend, under the lock. Returns the updated ledger."""
    path = Path(path) if path else paths.shared_spend_ledger()
    cost = round(float(cost_usd), 6)
    with locked(path):
        ledger = read_ledger(path, pool_total_usd, pool_expires)
        entry = ledger.setdefault("by_agent", {}).setdefault(agent, _blank_agent())
        if entry.get("today_date") != _today():
            entry["today_usd"] = 0.0
            entry["today_date"] = _today()
        entry["month_usd"] = round(float(entry.get("month_usd", 0.0)) + cost, 6)
        entry["today_usd"] = round(float(entry.get("today_usd", 0.0)) + cost, 6)
        ledger["spent_usd"] = round(float(ledger.get("spent_usd", 0.0)) + cost, 6)
        ledger["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        write_json(path, ledger)
        return ledger


def today_spent(ledger: dict[str, Any]) -> float:
    """What every agent sharing this ledger spent today (the combined day)."""
    total = 0.0
    for entry in (ledger.get("by_agent") or {}).values():
        if entry.get("today_date") == _today():
            total += float(entry.get("today_usd", 0.0))
    return round(total, 6)


def pool_remaining(ledger: dict[str, Any]) -> float:
    return round(max(float(ledger.get("pool_total_usd", POOL_TOTAL_USD))
                     - float(ledger.get("spent_usd", 0.0)), 0.0), 6)


def check_caps(ledger: dict[str, Any], caps: dict | None = None) -> str | None:
    """The refusal reason when a cap is hit, else None. The monthly hard stop
    refuses until the next credit; the daily soft cap refuses until tomorrow.
    Both are checked before spending, never after."""
    caps = caps or {}
    monthly = float(caps.get("monthly_hard_usd", MONTHLY_HARD_STOP_USD))
    daily = float(caps.get("daily_soft_usd", DAILY_SOFT_CAP_USD))
    spent = float(ledger.get("spent_usd", 0.0))
    if spent >= monthly:
        return (f"monthly pool hard stop reached (${spent:.2f} of "
                f"${ledger.get('pool_total_usd', POOL_TOTAL_USD):.2f} spent)")
    today = today_spent(ledger)
    if today >= daily:
        return f"daily soft cap reached (${today:.2f} of ${daily:.2f} spent today)"
    return None
