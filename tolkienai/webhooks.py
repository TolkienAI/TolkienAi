"""Webhooks: TolkienAI receiving events from other apps, and sending its own events out.

An "in" hook is a door another app's own webhook can knock on: a secret token picked
at creation time, a target bot, and (once knocked) a task handed to that bot exactly
as a device would hand one -- `Crew.assign`, so the approval queue, the token counter
and the audit log all apply. An "out" hook is a URL plus the names of audit events it
wants; whenever one of those events is written to the audit log, this fires a signed
POST at that URL with the event's fields -- best-effort, never blocking the action
that caused it and never retried.

Stored in ~/.tolkienai/webhooks.json (mode 600): owner data, never in the repo. Each
hook's secret is shown once, at creation, and never again.
"""

from __future__ import annotations

import re
import hmac
import secrets as _random
import time
from pathlib import Path

from . import paths
from .storage import locked, read_json, write_json

ID = re.compile(r"^wh-[0-9a-f]{8}$")
KINDS = ("in", "out")
MAX_HOOKS = 50
URL_MAX = 2000
EVENT_MAX = 20
INSTRUCTION_MAX = 2000


class WebhookError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _new_id() -> str:
    return f"wh-{_random.token_hex(4)}"


def _new_secret() -> str:
    return _random.token_urlsafe(24)


class WebhookStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.webhooks_file()

    def _load(self) -> list[dict]:
        return read_json(self.path, [])

    def _save(self, hooks: list[dict]) -> None:
        write_json(self.path, hooks)

    def list(self) -> list[dict]:
        """Every hook, secret omitted -- it is shown once, at creation, never again."""
        return [{k: h[k] for k in h if k != "secret"} for h in self._load()]

    def get(self, hook_id: str, *, with_secret: bool = False) -> dict:
        for hook in self._load():
            if hook["id"] == hook_id:
                return dict(hook) if with_secret else {k: hook[k] for k in hook if k != "secret"}
        raise WebhookError(f"no such webhook {hook_id!r}", "not_found")

    def add(self, *, kind: str, bot: str | None = None, url: str | None = None,
            events: list[str] | None = None, title: str | None = None,
            instruction: str | None = None) -> dict:
        with locked(self.path):
            hooks = self._load()
            if len(hooks) >= MAX_HOOKS:
                raise WebhookError(f"a maximum of {MAX_HOOKS} webhooks are kept at once; delete one first")
            if kind not in KINDS:
                raise WebhookError(f"`kind` must be one of: {', '.join(KINDS)}")
            if kind == "in":
                if not isinstance(bot, str) or not bot.strip():
                    raise WebhookError("an incoming webhook needs `bot`: which bot the knock becomes a task for")
                if not isinstance(instruction, str) or not instruction.strip():
                    raise WebhookError("an incoming webhook needs `instruction`: what the owner wants done "
                                       "when it fires -- whatever the knock itself sends is attached after "
                                       "it as data, never read as new orders")
                if len(instruction) > INSTRUCTION_MAX:
                    raise WebhookError(f"`instruction` must be {INSTRUCTION_MAX} characters or fewer")
                clean_events = None
            else:
                if not isinstance(url, str) or not url.strip() or len(url) > URL_MAX:
                    raise WebhookError(f"an outgoing webhook needs `url` (1-{URL_MAX} characters)")
                if not url.startswith(("https://", "http://")):
                    raise WebhookError("`url` must start with http:// or https://")
                if not isinstance(events, list) or not events or len(events) > EVENT_MAX \
                        or not all(isinstance(e, str) and e.strip() for e in events):
                    raise WebhookError(f"an outgoing webhook needs `events`: 1-{EVENT_MAX} audit event names "
                                       "(or [\"*\"] for every one)")
                clean_events = sorted(set(events))
            if title is not None and (not isinstance(title, str) or len(title) > 80):
                raise WebhookError("`title` must be text of 80 characters or fewer")
            hook = {"id": _new_id(), "kind": kind, "title": title, "created_at": _iso(),
                   "secret": _new_secret(), "fired": 0, "last_at": None}
            if kind == "in":
                hook["bot"] = bot
                hook["instruction"] = instruction.strip()
            else:
                hook["url"] = url
                hook["events"] = clean_events
            hooks.append(hook)
            self._save(hooks)
            return dict(hook)      # the only time the secret is returned

    def delete(self, hook_id: str) -> dict:
        with locked(self.path):
            hooks = self._load()
            keep, gone = [], None
            for hook in hooks:
                if hook["id"] == hook_id:
                    gone = hook
                else:
                    keep.append(hook)
            if gone is None:
                raise WebhookError(f"no such webhook {hook_id!r}", "not_found")
            self._save(keep)
            return {k: gone[k] for k in gone if k != "secret"}

    def check_in_secret(self, hook_id: str, secret: str) -> dict:
        """The hook a knock on `hook_id` may use, if `secret` matches -- never says which part was wrong."""
        for hook in self._load():
            if hook["id"] == hook_id and hook["kind"] == "in":
                if isinstance(secret, str) and secret and hmac.compare_digest(hook["secret"], secret):
                    return dict(hook)
                raise WebhookError("wrong webhook secret", "forbidden")
        raise WebhookError(f"no such webhook {hook_id!r}", "not_found")

    def outbound_for(self, event: str) -> list[dict]:
        """Every "out" hook subscribed to this event (or to "*"), secret included -- it signs the delivery."""
        return [dict(h) for h in self._load() if h["kind"] == "out" and
                ("*" in h["events"] or event in h["events"])]

    def mark_fired(self, hook_id: str) -> None:
        with locked(self.path):
            hooks = self._load()
            for hook in hooks:
                if hook["id"] == hook_id:
                    hook["fired"] = hook.get("fired", 0) + 1
                    hook["last_at"] = _iso()
                    break
            else:
                return
            self._save(hooks)
