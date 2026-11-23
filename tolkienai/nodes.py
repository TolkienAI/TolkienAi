"""Paired devices ("nodes"): who may talk to the service over HTTP.

Dreamed by Tolkien · Coded by Muse & Claude.

The web page and the phone / desktop apps are all the same thing to the
service: a device the owner paired, holding one opaque token. Rules:

* Pairing starts on this machine. `tolkienai pair --name "Pixel"` prints a
  one-time code in that terminal; it is good for ten minutes and for one use.
  Making the code is the owner's approval — nothing pairs itself.
* The device swaps the code for a token exactly once. Only a SHA-256 of the
  token (and of the code) is stored here, so this file cannot be used to log in.
* A node holds only the capabilities it was given at pairing (`chat`,
  `approvals`, `status`). No capability, no access: the default is deny.
* Wrong codes are counted. After a handful in five minutes every pairing
  attempt is refused for a while, right code or not.
* Everything that happens here lands in the audit log — never a code or token.

Plain JSON in ~/.tolkienai/state/nodes.json (mode 600), outside the repo.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets as _random
import time
from pathlib import Path
from typing import Callable

from . import paths
from .audit import AuditLog
from .storage import locked, read_json, write_json

CAPABILITIES = ("chat", "approvals", "status", "relay")
# What a plain `tolkienai pair` (no --capabilities) grants. "relay" is never a default: it is only for
# the Android relay app, given explicitly (`tolkienai pair --capabilities relay`) so an ordinary paired
# device (phone/desktop web UI) never gets it by accident.
DEFAULT_CAPABILITIES = ("chat", "approvals", "status")
PLATFORMS = ("web", "android", "windows")
CODE_TTL_S = 600
MAX_NODES = 32
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I: read aloud, typed on a phone
_FAILS_ALLOWED, _FAIL_WINDOW_S = 5, 300.0
_NAME = re.compile(r"[^\w .,'()+\-]", re.UNICODE)


class NodeError(Exception):
    """Pairing or node management was refused. `code` is the API's machine code."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean_name(text: object, fallback: str = "device") -> str:
    """A device name the owner will read in a list: printable, short, one line."""
    name = _NAME.sub("", str(text or "")).strip()[:40]
    return name or fallback


def normalise_code(text: object) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


def public(node: dict) -> dict:
    """A node record without anything that could be used to log in."""
    return {key: node.get(key) for key in ("id", "name", "platform", "capabilities", "created_at",
                                           "last_seen_at", "revoked_at")}


class NodeStore:
    def __init__(self, path: Path | None = None, audit: AuditLog | None = None,
                 clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else paths.nodes_file()
        self.audit = audit or AuditLog()
        self._clock = clock
        self._fails: list[float] = []            # wrong codes seen by this process, newest last
        self._seen: dict[str, float] = {}        # node id -> when last_seen_at was last written

    # -- storage ---------------------------------------------------------
    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": 1,
                    "note": "TolkienAI paired devices. Tokens and codes are stored as SHA-256 only. "
                            "Pair with: tolkienai pair --name NAME · remove with: tolkienai unpair ID",
                    "nodes": [], "codes": []}
        return data

    def _save(self, data: dict) -> None:
        now = self._clock()
        data["codes"] = [c for c in data["codes"] if not c.get("used_at") and c["expires_epoch"] > now]
        paths.ensure_private_dir(self.path.parent)
        write_json(self.path, data)

    # -- the owner's side (CLI on this machine) -----------------------------
    def new_code(self, name: str = "", capabilities: list[str] | tuple[str, ...] | None = None,
                 ttl_s: float = CODE_TTL_S) -> dict:
        """Make a one-time pairing code. Returns {'code', 'expires_at', ...}; the
        code itself is returned once and never stored."""
        caps = list(DEFAULT_CAPABILITIES if capabilities is None else capabilities)
        bad = [cap for cap in caps if cap not in CAPABILITIES]
        if bad or not caps:
            raise NodeError(f"capabilities are chosen from: {', '.join(CAPABILITIES)}")
        raw = "".join(_random.choice(_ALPHABET) for _ in range(8))
        now = self._clock()
        ttl_s = max(30.0, min(float(ttl_s), CODE_TTL_S))
        with locked(self.path):
            data = self._load()
            if len([n for n in data["nodes"] if not n.get("revoked_at")]) >= MAX_NODES:
                raise NodeError(f"{MAX_NODES} devices are already paired; unpair one first", "conflict")
            data["codes"].append({"code_sha256": _digest(raw), "name": clean_name(name, ""),
                                  "capabilities": caps, "created_at": _iso(now),
                                  "expires_at": _iso(now + ttl_s), "expires_epoch": now + ttl_s})
            self.audit.write("pair_code_created", name=clean_name(name, "") or None, capabilities=caps,
                             expires_at=_iso(now + ttl_s))
            self._save(data)
        return {"code": f"{raw[:4]}-{raw[4:]}", "expires_at": _iso(now + ttl_s), "ttl_s": int(ttl_s),
                "capabilities": caps}

    def revoke(self, node_id: str, *, by: str) -> dict:
        with locked(self.path):
            data = self._load()
            node = next((n for n in data["nodes"] if n["id"] == node_id and not n.get("revoked_at")), None)
            if node is None:
                raise NodeError(f"No paired device with id {node_id!r}.", "not_found")
            node["revoked_at"] = _iso(self._clock())
            node["token_sha256"] = ""
            self.audit.write("node_revoked", node_id=node["id"], name=node["name"], decided_by=by)
            self._save(data)
        return public(node)

    def list(self, *, include_revoked: bool = False) -> list[dict]:
        with locked(self.path):
            nodes = self._load()["nodes"]
        return [public(n) for n in nodes if include_revoked or not n.get("revoked_at")]

    def count(self) -> int:
        return len(self.list())

    # -- the device's side (HTTP) --------------------------------------------
    def throttled(self) -> bool:
        """True while too many wrong codes have been tried lately."""
        now = self._clock()
        self._fails = [t for t in self._fails if now - t < _FAIL_WINDOW_S]
        return len(self._fails) >= _FAILS_ALLOWED

    def pair(self, code: str, device_name: str, platform: str, *, peer: str = "") -> tuple[dict, str]:
        """Swap a one-time code for a token. Returns (node, token); the token is
        returned exactly once. Raises NodeError (unauthorized / rate_limited)."""
        if self.throttled():
            self.audit.write("node_pair_refused", why="too many wrong codes; pairing is paused", peer=peer or None)
            raise NodeError("Too many wrong pairing codes. Pairing is paused for a few minutes.", "rate_limited")
        if platform not in PLATFORMS:
            raise NodeError(f"platform must be one of: {', '.join(PLATFORMS)}")
        wanted = _digest(normalise_code(code))
        now = self._clock()
        with locked(self.path):
            data = self._load()
            match = None
            for entry in data["codes"]:      # look at every entry: no early exit to time
                if (hmac.compare_digest(entry["code_sha256"], wanted) and not entry.get("used_at")
                        and entry["expires_epoch"] > now):
                    match = entry
            if match is None:
                self._fails.append(now)
                self.audit.write("node_pair_failed", why="wrong, used or expired code", platform=platform,
                                 peer=peer or None)
                raise NodeError("That pairing code is wrong, already used or expired. Make a new one on the "
                                "the machine running the service:  tolkienai pair --name NAME", "unauthorized")
            match["used_at"] = _iso(now)
            token = _random.token_urlsafe(32)
            node = {"id": "n-" + _random.token_hex(4), "name": clean_name(device_name or match.get("name")),
                    "platform": platform, "capabilities": list(match["capabilities"]),
                    "token_sha256": _digest(token), "created_at": _iso(now), "last_seen_at": None,
                    "revoked_at": None}
            data["nodes"].append(node)
            self.audit.write("node_paired", node_id=node["id"], name=node["name"], platform=platform,
                             capabilities=node["capabilities"], peer=peer or None)
            self._save(data)
        return public(node), token

    def authenticate(self, token: str) -> dict | None:
        """The node this token belongs to, or None. Never raises on a bad token."""
        if not token or len(token) > 200:
            return None
        wanted = _digest(token)
        try:
            with locked(self.path):
                data = self._load()
                found = None
                for node in data["nodes"]:
                    if node.get("token_sha256") and not node.get("revoked_at") \
                            and hmac.compare_digest(node["token_sha256"], wanted):
                        found = node
                if found is None:
                    return None
                now = self._clock()
                if now - self._seen.get(found["id"], 0.0) > 60:      # at most one write a minute per node
                    found["last_seen_at"] = _iso(now)
                    self._seen[found["id"]] = now
                    self._save(data)
                return public(found)
        except Exception:        # an unreadable store authenticates nobody
            return None
