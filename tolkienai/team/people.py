"""The team: the people on one server (team bots slice).

A person is an identity — a name, an email, a role — distinct from the devices (paired nodes) they use.
There is no new account system here: a member is a person whose paired device(s) the owner linked by an
invite. Rules:

* The team starts with just the owner. Nobody else exists until an invite is accepted — no fake members.
* The owner invites by email. The invite carries a one-time code the owner hands over (the service sends
  no email itself). The invitee, on a device the owner already paired for them, accepts with the code AND
  the email it was made for. Wrong tries are counted and throttled.
* Whoever pairs a device on the machine running the service is the owner. So a device the team does not know is the owner's
  (which keeps every existing device working), and a device linked to a member is that member's, whatever
  capabilities it was paired with. A removed member's devices are denied, never handed back to the owner.
  Member devices should be paired chat-only (`tolkienai pair --name NAME`, then trim to `chat`): an
  invite cannot be accepted from a device that holds the owner's `approvals` capability.
* Roles are `owner` and `member`. Only the owner invites, removes, shares bots and prunes team memory.

Plain JSON in <home>/team/team.json (mode 600), outside the repo.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets as _random
import time
import unicodedata
from pathlib import Path
from typing import Callable

from .. import paths
from ..storage import locked, read_json, write_json

OWNER_ID = "p-owner"
ROLES = ("owner", "member")
MAX_MEMBERS = 12
INVITE_TTL_S = 7 * 86400
_FAILS_ALLOWED, _FAIL_WINDOW_S = 5, 300.0
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")


class TeamError(Exception):
    """A team operation was refused. `code` is the API's machine code."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean_email(value: object) -> str:
    email = str(value or "").strip().lower()
    if not _EMAIL.match(email) or any(unicodedata.category(c)[0] == "C" for c in email):
        raise TeamError("Give a real email address, like name@example.com.")
    return email


def clean_name(value: object, fallback: str = "") -> str:
    text = " ".join(str(value or "").split())
    text = "".join(c for c in text if unicodedata.category(c)[0] != "C")[:40].strip()
    return text or fallback


def home_of(app) -> Path:
    return Path(app.crew.bots.path.parent)


class TeamStore:
    def __init__(self, home: Path, clock: Callable[[], float] = time.time):
        self.dir = Path(home) / "team"
        self.path = self.dir / "team.json"
        self._clock = clock

    # -- storage -----------------------------------------------------------
    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": 1, "note": "TolkienAI team: people and the devices linked to them. "
                                          "Invite codes are stored as SHA-256 only.",
                    "owner_name": "Owner", "members": [], "invites": [], "removed_nodes": [], "fails": []}
        for key, empty in (("members", []), ("invites", []), ("removed_nodes", []), ("fails", [])):
            data.setdefault(key, list(empty))
        data.setdefault("owner_name", "Owner")
        return data

    def _save(self, data: dict) -> None:
        paths.ensure_private_dir(self.dir)
        write_json(self.path, data)

    # -- who is who --------------------------------------------------------
    def owner(self) -> dict:
        with locked(self.path):
            name = self._load()["owner_name"]
        return {"id": OWNER_ID, "name": name, "role": "owner"}

    def people(self) -> list[dict]:
        """The owner first, then each member. Nothing else: no placeholder people."""
        with locked(self.path):
            data = self._load()
        owner = {"id": OWNER_ID, "name": data["owner_name"], "role": "owner", "joined_at": None}
        return [owner] + [{"id": m["id"], "name": m["name"], "role": "member", "joined_at": m["joined_at"]}
                          for m in data["members"]]

    def get(self, person_id: str) -> dict | None:
        return next((p for p in self.people() if p["id"] == person_id), None)

    def identity(self, node_id: str) -> tuple[str, dict | None]:
        """Who a paired device is: ("member", person), ("removed", None) or ("owner", owner person). A device
        the team does not know was paired on the machine running the service by the owner, so it is the owner's."""
        with locked(self.path):
            data = self._load()
        for member in data["members"]:
            if node_id in member["node_ids"]:
                return "member", {"id": member["id"], "name": member["name"], "role": "member"}
        if node_id in data["removed_nodes"]:
            return "removed", None
        return "owner", {"id": OWNER_ID, "name": data["owner_name"], "role": "owner"}

    def exists(self) -> bool:
        return self.path.exists()

    def view(self, *, owner_view: bool) -> dict:
        """The team for GET /api/v1/team. Emails and pending invites are the owner's to see."""
        with locked(self.path):
            data = self._load()
        now = self._clock()
        people = [{"id": OWNER_ID, "name": data["owner_name"], "role": "owner", "devices": None,
                   "joined_at": None}]
        for m in data["members"]:
            row = {"id": m["id"], "name": m["name"], "role": "member", "devices": len(m["node_ids"]),
                   "joined_at": m["joined_at"]}
            if owner_view:
                row["email"] = m["email"]
            people.append(row)
        view = {"members": people, "count": len(people)}
        if owner_view:
            view["invites"] = [{"id": i["id"], "email": i["email"], "name": i["name"],
                                "expires_at": i["expires_at"], "for_member": i.get("member_id")}
                               for i in data["invites"] if not i.get("used_at") and i["expires_epoch"] > now]
        return view

    # -- invites (the owner's side) -------------------------------------------
    def invite(self, email: object, name: object = "") -> dict:
        email = clean_email(email)
        name = clean_name(name)
        now = self._clock()
        raw = "".join(_random.choice(_ALPHABET) for _ in range(8))
        with locked(self.path):
            data = self._load()
            member = next((m for m in data["members"] if m["email"] == email), None)
            live = [i for i in data["invites"] if not i.get("used_at") and i["expires_epoch"] > now
                    and i["email"] != email]
            if member is None and len(data["members"]) + len(live) >= MAX_MEMBERS:
                raise TeamError(f"The team is full ({MAX_MEMBERS} people, counting invites). Remove someone first.",
                                "conflict")
            data["invites"] = live         # a fresh invite to the same email replaces the old one
            invite = {"id": "i-" + _random.token_hex(4), "email": email,
                      "name": member["name"] if member else name or email.split("@")[0],
                      "member_id": member["id"] if member else None, "code_sha256": _digest(raw),
                      "created_at": _iso(now), "expires_at": _iso(now + INVITE_TTL_S),
                      "expires_epoch": now + INVITE_TTL_S, "used_at": None}
            data["invites"].append(invite)
            self._save(data)
        return {"id": invite["id"], "email": email, "name": invite["name"], "code": f"{raw[:4]}-{raw[4:]}",
                "expires_at": invite["expires_at"], "adds_device_to": invite["member_id"]}

    def revoke_invite(self, invite_id: str) -> None:
        with locked(self.path):
            data = self._load()
            kept = [i for i in data["invites"] if i["id"] != invite_id]
            if len(kept) == len(data["invites"]):
                raise TeamError(f"There is no invite {invite_id!r}.", "not_found")
            data["invites"] = kept
            self._save(data)

    # -- invites (the invitee's side) --------------------------------------------
    def accept(self, code: object, email: object, *, node_id: str, node_caps: list[str]) -> dict:
        """Link this paired device to a person with the invite's one-time code and the email it was made for."""
        now = self._clock()
        with locked(self.path):
            data = self._load()
            data["fails"] = [t for t in data["fails"] if now - t < _FAIL_WINDOW_S]
            if len(data["fails"]) >= _FAILS_ALLOWED:
                raise TeamError("Too many wrong invite codes. Accepting is paused for a few minutes.",
                                "rate_limited")
            wanted = _digest(re.sub(r"[^A-Z0-9]", "", str(code or "").upper()))
            try:
                given = clean_email(email)
            except TeamError:
                given = ""
            match = None
            for entry in data["invites"]:    # every entry is looked at: no early exit to time
                if (hmac.compare_digest(entry["code_sha256"], wanted) and not entry.get("used_at")
                        and entry["expires_epoch"] > now and given and hmac.compare_digest(entry["email"], given)):
                    match = entry
            if match is None:
                data["fails"].append(now)
                self._save(data)
                raise TeamError("That invite code and email do not match a live invite. Ask the owner for a "
                                "new one.", "unauthorized")
            if "approvals" in node_caps:
                raise TeamError("This device holds the owner's `approvals` capability, so it cannot become a "
                                "member's device. Pair a chat-only device for the member instead.", "forbidden")
            if node_id in data["removed_nodes"] or any(node_id in m["node_ids"] for m in data["members"]):
                raise TeamError("This device is already linked to someone on the team.", "conflict")
            member = next((m for m in data["members"] if m["id"] == match.get("member_id")), None)
            if member is None:
                member = {"id": "p-" + _random.token_hex(4), "name": match["name"], "email": match["email"],
                          "joined_at": _iso(now), "node_ids": []}
                data["members"].append(member)
            member["node_ids"].append(node_id)
            match["used_at"] = _iso(now)
            data["invites"] = [i for i in data["invites"] if not i.get("used_at")]
            self._save(data)
        return {"id": member["id"], "name": member["name"], "role": "member"}

    def remove(self, person_id: str) -> tuple[dict, list[str]]:
        """Take a member off the team. Their devices are remembered as removed (never the owner's)."""
        if person_id == OWNER_ID:
            raise TeamError("The owner cannot be removed from their own team.", "conflict")
        with locked(self.path):
            data = self._load()
            member = next((m for m in data["members"] if m["id"] == person_id), None)
            if member is None:
                raise TeamError(f"There is no member {person_id!r}.", "not_found")
            data["members"].remove(member)
            data["removed_nodes"] = list(dict.fromkeys(data["removed_nodes"] + member["node_ids"]))
            data["invites"] = [i for i in data["invites"] if i.get("member_id") != person_id]
            self._save(data)
        return {"id": member["id"], "name": member["name"], "role": "member"}, list(member["node_ids"])
