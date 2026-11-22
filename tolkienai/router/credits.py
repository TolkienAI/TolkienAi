"""The credits table: what each provider has left, where the number came from, and how sure it is.

One entry per provider, stored owner-only (mode 600) in <home>/credits.json. Balances are not secrets, but they
are the owner's money: nothing here is ever returned by a route a member or guest device can use, and the
router's audit record is the owner's own log.

Three sources, the best available wins per provider, and every answer says which one it used:

  live      the provider's own balance API, read with the provider's own key. Verified endpoints only:
              OpenRouter  GET  https://openrouter.ai/api/v1/credits       total_credits - total_usage (USD)
              NanoGPT     POST https://api.nano-gpt.com/api/check-balance  usd_balance (USD), x-api-key, no body
              DeepSeek    GET  <base>/user/balance                         balance_infos[].total_balance (a
                          string, in CNY or USD per entry). Only a USD entry is used: no exchange rate is ever
                          guessed, so a CNY-only balance reads as "unknown in dollars".
            Every other provider's balance is console-only; none is guessed at.
  entered   what the owner typed ("$10 on Groq"), less TolkienAI's own tracked spend since they typed it.
  tracked   TolkienAI's own usage records (the ledger). Honest limit: it only knows what TolkienAI spent, not what
            was spent in Claude Code, on a website, or in another app. So an entered balance minus tracked spend
            is a CEILING ("at most this much is left"), never the whole truth. And tracked spend needs a
            confirmed price: with none configured, spend is unknown and is never counted as $0.

Subscriptions (Claude Pro/Max, ChatGPT/Codex sign-in) have no dollar balance. They are flat-rate with limits the
CLIs do not expose, so they are $0 marginal with an availability check, not a balance.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

from .. import paths
from ..storage import locked, read_json, write_json

STAMP = "%Y-%m-%dT%H:%M:%S%z"
LIVE_TIMEOUT_S = 10
LIVE_FRESH_S = 3600            # a live reading older than this is shown, but not trusted over a newer entry

SUBSCRIPTION_KIND = "cli-subscription"


def _now() -> str:
    return time.strftime(STAMP)


def _parse(stamp: str | None) -> float | None:
    try:
        return datetime.strptime(stamp, STAMP).timestamp()
    except (TypeError, ValueError):
        return None


class CreditsError(Exception):
    pass


# -- live balance readers -------------------------------------------------------------------------
def _fetch(req: urllib.request.Request, opener: Callable | None) -> dict:
    """One small JSON GET/POST. `opener(req, timeout=)` is injectable so tests never touch the network."""
    open_ = opener or urllib.request.urlopen
    try:
        with open_(req, timeout=LIVE_TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:                                    # network, HTTP status, bad JSON: all "no reading"
        raise CreditsError(f"{exc.__class__.__name__}: {str(exc)[:160]}") from None
    if not isinstance(data, dict):
        raise CreditsError("the balance answer was not a JSON object")
    return data


def _num(value) -> float:
    if isinstance(value, bool):
        raise CreditsError("not a number")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise CreditsError(f"not a number: {str(value)[:40]!r}") from None


def read_openrouter(key: str, opener=None, base_url: str = "https://openrouter.ai/api/v1") -> float:
    req = urllib.request.Request(base_url.rstrip("/") + "/credits", headers={"Authorization": f"Bearer {key}"})
    data = _fetch(req, opener).get("data")
    if not isinstance(data, dict):
        raise CreditsError("OpenRouter's credits answer had no `data`")
    return round(_num(data.get("total_credits")) - _num(data.get("total_usage")), 6)


def read_nanogpt(key: str, opener=None, base_url: str = "https://api.nano-gpt.com") -> float:
    req = urllib.request.Request(base_url.rstrip("/") + "/api/check-balance", data=b"", method="POST",
                                 headers={"x-api-key": key})
    return round(_num(_fetch(req, opener).get("usd_balance")), 6)


def read_deepseek(key: str, opener=None, base_url: str = "https://api.deepseek.com") -> float:
    """DeepSeek's documented GET /user/balance. Amounts are strings; an entry is in CNY or USD. Only USD counts."""
    req = urllib.request.Request(base_url.rstrip("/") + "/user/balance", headers={"Authorization": f"Bearer {key}"})
    infos = _fetch(req, opener).get("balance_infos")
    if not isinstance(infos, list):
        raise CreditsError("DeepSeek's balance answer had no `balance_infos`")
    for info in infos:
        if isinstance(info, dict) and info.get("currency") == "USD":
            return round(_num(info.get("total_balance")), 6)
    raise CreditsError("DeepSeek reports this balance in another currency; no exchange rate is guessed, "
                       "so type the dollar amount yourself if you want it counted")


# provider id -> (reader, the secrets.env line holding that provider's key)
LIVE_READERS: dict[str, tuple[Callable, str]] = {
    "openrouter": (read_openrouter, "OPENROUTER_API_KEY"),
    "nanogpt": (read_nanogpt, "NANOGPT_API_KEY"),
    "deepseek": (read_deepseek, "DEEPSEEK_API_KEY"),
}


# -- pricing ----------------------------------------------------------------------------------------
def _clean_pricing(pricing) -> dict | None:
    if not isinstance(pricing, dict):
        return None
    try:
        out = {"input_per_mtok_usd": float(pricing["input_per_mtok_usd"]),
               "output_per_mtok_usd": float(pricing["output_per_mtok_usd"])}
    except (KeyError, TypeError, ValueError):
        return None
    return out if min(out.values()) >= 0 else None


def pricing_for(cfg: dict, pid: str, owner_prices: dict | None = None) -> dict | None:
    """The confirmed price of a provider's model: the config's `pricing` ({input_per_mtok_usd,
    output_per_mtok_usd}), else a price the owner entered in the credits table; None when neither is set.
    Nothing is ever filled in from memory."""
    return (_clean_pricing(((cfg.get("brains") or {}).get(pid) or {}).get("pricing"))
            or _clean_pricing((owner_prices or {}).get(pid)))


def tracked_spend(snapshot: dict, pid: str, since: str | None, priced: bool) -> float | None:
    """Dollars TolkienAI's own usage records show spent on `pid` since `since` (None = ever). None when the
    provider has no confirmed price: its est_cost_usd is then 0.0 for "unknown", and that must not read as $0."""
    if not priced:
        return None
    cutoff = _parse(since) if since else None
    total = 0.0
    for session in (snapshot.get("sessions") or {}).values():
        for turn in session.get("turns", ()):
            if turn.get("brain") != pid:
                continue
            at = _parse(turn.get("at"))
            if cutoff is not None and (at is None or at < cutoff):
                continue
            total += float(turn.get("est_cost_usd") or 0.0)
    return round(total, 6)


class CreditsTable:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.home_dir() / "credits.json"

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if not isinstance(data, dict) or not isinstance(data.get("providers"), dict):
            data = {"version": 1, "note": "Owner-only. Balances in US dollars.", "providers": {}}
        return data

    def _write(self, mutate) -> None:
        with locked(self.path):
            data = self._load()
            mutate(data["providers"])
            write_json(self.path, data)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def raw(self, pid: str) -> dict:
        return dict(self._load()["providers"].get(pid) or {})

    # -- what the owner types ---------------------------------------------------------------------
    def set_entered(self, pid: str, usd: float) -> None:
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or usd < 0 or usd != usd or usd > 1e7:
            raise CreditsError("A balance is a dollar amount of zero or more, e.g. 10 or 4.20.")
        self._write(lambda p: p.setdefault(pid, {}).update(entered_usd=round(float(usd), 6), entered_at=_now()))

    def clear_entered(self, pid: str) -> None:
        def drop(p):
            entry = p.get(pid) or {}
            entry.pop("entered_usd", None)
            entry.pop("entered_at", None)
            if entry:
                p[pid] = entry
            else:
                p.pop(pid, None)
        self._write(drop)

    def set_pricing(self, pid: str, input_per_mtok_usd: float, output_per_mtok_usd: float) -> None:
        """A price the owner confirms from the provider's own price page (dollars per million tokens)."""
        clean = _clean_pricing({"input_per_mtok_usd": input_per_mtok_usd, "output_per_mtok_usd": output_per_mtok_usd})
        if clean is None:
            raise CreditsError("A price is two dollar amounts per million tokens (input, output), zero or more.")
        self._write(lambda p: p.setdefault(pid, {}).update(pricing=clean))

    def owner_prices(self) -> dict:
        return {pid: e["pricing"] for pid, e in self._load()["providers"].items() if e.get("pricing")}

    # -- the live reading ---------------------------------------------------------------------------
    def refresh_live(self, pid: str, secrets, cfg: dict, opener=None) -> dict:
        """Read `pid`'s live balance if it has a verified endpoint and a key. Returns {ok, usd?, error?}."""
        spec = LIVE_READERS.get(pid)
        if spec is None:
            return {"ok": False, "error": "no verified balance endpoint for this provider"}
        reader, key_name = spec
        key_name = ((cfg.get("brains") or {}).get(pid) or {}).get("key_name") or key_name
        key = secrets.get(key_name)
        if not key:
            return {"ok": False, "error": f"{key_name} is not in the secrets file"}
        kwargs = {}
        base = ((cfg.get("brains") or {}).get(pid) or {}).get("base_url")
        if base and pid in ("openrouter", "deepseek"):
            kwargs["base_url"] = base
        try:
            usd = reader(key, opener, **kwargs)
        except CreditsError as exc:
            self._write(lambda p: p.setdefault(pid, {}).update(live_error=str(exc)[:200], live_checked_at=_now()))
            return {"ok": False, "error": str(exc)}
        self._write(lambda p: (p.setdefault(pid, {}).update(live_usd=usd, live_checked_at=_now()),
                               p[pid].pop("live_error", None)))
        return {"ok": True, "usd": usd}

    # -- the answer ----------------------------------------------------------------------------------
    def view(self, pid: str, *, kind: str, cfg: dict, snapshot: dict, now: float | None = None) -> dict:
        """What is known about `pid`'s credits, and from which source.
        source: subscription | live | entered | none.  balance_usd None means unknown (never 0)."""
        now = time.time() if now is None else now
        raw = self.raw(pid)
        pricing = pricing_for(cfg, pid, {pid: raw.get("pricing")})
        out = {"provider": pid, "balance_usd": None, "source": "none", "last_checked": None,
               "ceiling": False, "tracked_spend_usd": None, "price_confirmed": pricing is not None,
               "note": ""}
        if kind == SUBSCRIPTION_KIND:
            out.update(source="subscription", note="flat-rate subscription: no dollar balance, $0 marginal cost; "
                                                   "its usage limits are not visible to TolkienAI")
            return out
        live_at = _parse(raw.get("live_checked_at"))
        entered_at = _parse(raw.get("entered_at"))
        live_ok = raw.get("live_usd") is not None and live_at is not None and now - live_at <= LIVE_FRESH_S
        if live_ok:
            out.update(balance_usd=float(raw["live_usd"]), source="live", last_checked=raw["live_checked_at"],
                       tracked_spend_usd=tracked_spend(snapshot, pid, raw.get("live_checked_at"), pricing is not None))
            return out
        if raw.get("entered_usd") is not None:
            spent = tracked_spend(snapshot, pid, raw.get("entered_at"), pricing is not None)
            balance = max(float(raw["entered_usd"]) - (spent or 0.0), 0.0)
            note = "you entered this; less what TolkienAI has spent since. At most this much is left"
            if spent is None:
                note = ("you entered this; no confirmed price for this provider's model, so TolkienAI cannot "
                        "count its own spend against it. It will not go down by itself")
            out.update(balance_usd=round(balance, 6), source="entered", last_checked=raw.get("entered_at"),
                       ceiling=True, tracked_spend_usd=spent, note=note)
            return out
        if raw.get("live_error"):
            out["note"] = f"live balance unavailable: {raw['live_error']}"
        elif raw.get("live_usd") is not None:
            out["note"] = "the last live reading is more than an hour old"
        else:
            out["note"] = "no balance known: type one in, or add this provider's key for a live reading"
        return out
