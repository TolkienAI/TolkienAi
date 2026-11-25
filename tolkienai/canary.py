"""Canary tokens: fake secrets the owner plants to catch a leak.

A canary looks like a password or API key but is worthless on its own -- its only job is to never leave the
home. If one turns up in an outbound message, a model's reply, or a tool result, something that should have
stayed local got out, and the owner is told immediately.

Stored in ~/.tolkienai/canaries.json (mode 600): owner data, never in the repo. Unlike the vault, a canary's
own value is not a secret from the owner -- they need it back to plant it somewhere -- so `list()` returns it
in full.
"""

from __future__ import annotations

import re
import secrets as _random
import time
from pathlib import Path

from . import paths
from .storage import locked, read_json, write_json

ID = re.compile(r"^cnr-[0-9a-f]{8}$")
MAX_CANARIES = 50
LABEL_MAX = 120


class CanaryError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _new_id() -> str:
    return f"cnr-{_random.token_hex(4)}"


def _new_token() -> str:
    """Shaped like a real secret (so it reads as one to a filter or a careless paste) but random and useless."""
    return f"canary_{_random.token_hex(16)}"


class CanaryStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.canaries_file()

    def _load(self) -> list[dict]:
        return read_json(self.path, [])

    def _save(self, canaries: list[dict]) -> None:
        write_json(self.path, canaries)

    def list(self) -> list[dict]:
        """Every canary, token included -- the owner needs it to plant it somewhere."""
        return [dict(c) for c in self._load()]

    def add(self, *, label: str | None = None) -> dict:
        with locked(self.path):
            canaries = self._load()
            if len(canaries) >= MAX_CANARIES:
                raise CanaryError(f"a maximum of {MAX_CANARIES} canaries are kept at once; delete one first")
            if label is not None and (not isinstance(label, str) or len(label) > LABEL_MAX):
                raise CanaryError(f"`label` must be text of {LABEL_MAX} characters or fewer")
            canary = {"id": _new_id(), "label": (label or "").strip() or None, "token": _new_token(),
                     "created_at": _iso(), "triggered": 0, "last_triggered_at": None}
            canaries.append(canary)
            self._save(canaries)
            return dict(canary)

    def delete(self, canary_id: str) -> dict:
        with locked(self.path):
            canaries = self._load()
            keep, gone = [], None
            for canary in canaries:
                if canary["id"] == canary_id:
                    gone = canary
                else:
                    keep.append(canary)
            if gone is None:
                raise CanaryError(f"no such canary {canary_id!r}", "not_found")
            self._save(keep)
            return dict(gone)

    def values(self) -> list[str]:
        """Every live token, for a filter or a leak scan to look for."""
        return [c["token"] for c in self._load() if c.get("token")]

    def find(self, text: str) -> list[str]:
        """Which of the owner's canary tokens appear in `text`, if any."""
        if not text:
            return []
        return [token for token in self.values() if token in text]

    def mark_triggered(self, token: str) -> None:
        """Record a hit for every canary matching `token` (there is only ever one, but never trust that)."""
        with locked(self.path):
            canaries = self._load()
            changed = False
            for canary in canaries:
                if canary.get("token") == token:
                    canary["triggered"] = canary.get("triggered", 0) + 1
                    canary["last_triggered_at"] = _iso()
                    changed = True
            if changed:
                self._save(canaries)
