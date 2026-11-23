"""Who the Telegram bot answers: one person, the owner.

The owner's Telegram user id is a config value (`telegram.owner_id` in
~/.tolkienai/config.json). It starts empty and is set exactly once, by pairing:

1. Someone sends /start to the bot while no owner is set.
2. The service writes a one-time code to its log on the machine running the service — never to
   Telegram. Only a person who can read that machine's log can know it.
3. That same Telegram account sends the code to the bot. The id is locked in.

After that, every other account gets silence. A code is good for ten minutes,
for one account and for a few tries; wrong codes are counted and pairing pauses
after a handful. Pending codes live in memory only: a restart means /start again.
The id is read from the file each time, so `tolkienai telegram unpair` takes
effect at once.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets as _random
import time
from pathlib import Path
from typing import Callable

from .. import logs, paths
from ..audit import AuditLog
from ..nodes import clean_name, normalise_code
from ..storage import StorageError, locked, read_json, write_json

log = logs.get("telegram")

CODE_TTL_S = 600
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_TRIES_PER_CODE = 3
_FAILS_ALLOWED, _FAIL_WINDOW_S = 5, 300.0
_MAX_PENDING = 3
_REISSUE_AFTER_S = 60.0


class PairingError(Exception):
    pass


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def valid_owner_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


class Pairing:
    def __init__(self, config_path: Path | None = None, audit: AuditLog | None = None,
                 clock: Callable[[], float] = time.time):
        self.path = Path(config_path) if config_path else paths.user_config_file()
        self.audit = audit or AuditLog()
        self._clock = clock
        self._pending: dict[int, dict] = {}      # telegram user id -> its one-time code (hash only)
        self._fails: list[float] = []

    # -- the config value ------------------------------------------------
    def owner_id(self) -> int | None:
        """The paired owner's Telegram id, or None. Raises PairingError if the
        config cannot be read — the caller then answers nobody."""
        try:
            data = read_json(self.path, {})
        except (StorageError, OSError) as exc:
            raise PairingError(f"the owner's config file cannot be read ({exc.__class__.__name__})") from None
        value = ((data if isinstance(data, dict) else {}).get("telegram") or {}).get("owner_id")
        if value is None:
            return None
        if not valid_owner_id(value):
            raise PairingError("telegram.owner_id in the config is not a Telegram user id")
        return value

    def _write_owner(self, owner_id: int | None) -> None:
        data = read_json(self.path, {})
        if not isinstance(data, dict):
            raise PairingError("the owner's config file is not a JSON object")
        block = data.get("telegram") if isinstance(data.get("telegram"), dict) else {}
        block["owner_id"] = owner_id
        data["telegram"] = block
        paths.ensure_private_dir(self.path.parent)
        write_json(self.path, data)

    def unpair(self, *, by: str) -> int | None:
        with locked(self.path):
            previous = self.owner_id()
            if previous is not None:
                self._write_owner(None)
                self.audit.write("telegram_unpaired", telegram_id=previous, decided_by=by)
        return previous

    # -- pairing -----------------------------------------------------------
    def throttled(self) -> bool:
        now = self._clock()
        self._fails = [t for t in self._fails if now - t < _FAIL_WINDOW_S]
        return len(self._fails) >= _FAILS_ALLOWED

    def waiting(self, user_id: int) -> bool:
        entry = self._pending.get(user_id)
        return bool(entry and entry["expires"] > self._clock())

    def begin(self, user_id: int, name: str = "") -> str:
        """/start from an account while no owner is set. Returns
        'issued'   a fresh code was written to the log
        'already'  this account's code is still good; look in the log
        'refused'  too many accounts or wrong tries — say nothing."""
        now = self._clock()
        self._pending = {uid: e for uid, e in self._pending.items() if e["expires"] > now}
        if self.throttled():
            return "refused"
        entry = self._pending.get(user_id)
        if entry and now - entry["made"] < _REISSUE_AFTER_S:
            return "already"
        if entry is None and len(self._pending) >= _MAX_PENDING:
            return "refused"
        raw = "".join(_random.choice(_ALPHABET) for _ in range(8))
        code = f"{raw[:4]}-{raw[4:]}"
        self._pending[user_id] = {"sha256": _digest(raw), "made": now, "expires": now + CODE_TTL_S, "tries": 0}
        shown = clean_name(name, "(no name)")
        self.audit.write("telegram_pair_code_created", telegram_id=user_id, name=shown, ttl_s=CODE_TTL_S)
        # The one place the code appears: the service log on this machine.
        log.warning("telegram_pairing_code", extra={
            "code": code, "telegram_id": user_id, "telegram_name": shown, "good_for_s": CODE_TTL_S,
            "what_to_do": "If this is your Telegram account, send this code to the bot as a message. "
                          "If it is not you, do nothing: the code lapses on its own."})
        return "issued"

    def confirm(self, user_id: int, text: str) -> bool:
        """The account that asked sends the code back. True = locked in."""
        now = self._clock()
        entry = self._pending.get(user_id)
        if entry is None or entry["expires"] <= now or self.throttled():
            return False
        if not hmac.compare_digest(entry["sha256"], _digest(normalise_code(text))):
            entry["tries"] += 1
            self._fails.append(now)
            self.audit.write("telegram_pair_failed", telegram_id=user_id, why="wrong code")
            log.warning("telegram_pair_failed", extra={"telegram_id": user_id, "tries": entry["tries"]})
            if entry["tries"] >= _TRIES_PER_CODE:
                self._pending.pop(user_id, None)
            return False
        with locked(self.path):
            if self.owner_id() is not None:      # someone was paired in the meantime
                return False
            self._write_owner(user_id)
            self.audit.write("telegram_paired", telegram_id=user_id)
        self._pending.clear()
        log.warning("telegram_paired", extra={"telegram_id": user_id})
        return True
