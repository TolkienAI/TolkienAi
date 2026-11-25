"""The Discord door (Hermes-parity Phase 2, item 6). Chat-only, to start.

Polling only, like the Telegram door: this service asks Discord's REST API for
new messages in the channels it is allowed to read. No gateway socket, no
webhook, no open port.

Who gets an answer:
  - In a DM: the owner (discord.owner_id) and the guests the owner listed
    (discord.guest_user_ids). Nobody else.
  - In a server: only in the allowlisted channels (discord.channel_ids), each of
    which must belong to an allowlisted server (discord.guild_ids), and only when
    the message mentions the bot or replies to it.

Two shapes, like the Telegram doors:
  owner   the owner's DM. The private `discord` door: the owner's history and
          standing context, chat-only (no tools, so no approvals).
  guest   everyone else — and the owner too inside a server channel, because
          everyone in that channel reads the answer. The public `discord_guest`
          door: its own history per person, never the owner's data, no tools,
          no approvals, at most discord.guest_turns_per_hour (≤ 30) turns an
          hour per person.

The bot token lives in ~/.tolkienai/secrets.env as DISCORD_BOT_TOKEN. Without
it the plugin reports "not configured" and does nothing. The token is only ever
sent to discord.com, in a header, and never appears in a log or an error.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .. import logs
from ..brains import BrainError
from ..safety import BrainBlocked
from ..sessions import SessionError
from ..storage import StorageError, locked, read_json, write_json
from .base import Plugin, Status, route

log = logs.get("discord")

API_BASE = "https://discord.com/api/v10"          # fixed: the token is never sent anywhere else
OWNER_DOOR, GUEST_DOOR = "discord", "discord_guest"
TOKEN_NAME = "DISCORD_BOT_TOKEN"
MAX_MESSAGE = 2000
HOUR = 3600.0
_MENTION = re.compile(r"<@!?(\d+)>")


class DiscordError(Exception):
    def __init__(self, what: str, description: str, status: int = 0, retry_after: float = 0.0):
        super().__init__(f"Discord {what} failed" + (f" ({status})" if status else "") + f": {description}")
        self.status, self.retry_after = status, retry_after


class DiscordApi:
    def __init__(self, token: str, opener: Callable[..., Any] | None = None):
        if not token:
            raise ValueError("a bot token is required")
        self._token = token
        self._open = opener or urllib.request.urlopen

    def __repr__(self) -> str:
        return "DiscordApi(token=[hidden])"

    def _clean(self, text: object) -> str:
        return str(text).replace(self._token, "[token]")[:300]

    def call(self, method: str, path: str, body: dict | None = None, query: dict | None = None) -> Any:
        url = API_BASE + path + ("?" + urllib.parse.urlencode(query) if query else "")
        request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bot {self._token}",
                                                  "User-Agent": "DiscordBot (tolkienai, 0.6)",
                                                  "Content-Type": "application/json"})
        what = f"{method} {re.sub(r'/[0-9]{5,}', '/…', path)}"
        try:
            with self._open(request, timeout=20) as answer:
                data = answer.read(4_000_000)
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read(20_000) or b"{}")
            except ValueError:
                detail = {}
            raise DiscordError(what, self._clean(detail.get("message") or exc.reason), exc.code,
                               float(detail.get("retry_after") or 0)) from None
        except (urllib.error.URLError, OSError) as exc:
            raise DiscordError(what, self._clean(getattr(exc, "reason", exc))) from None
        return json.loads(data) if data else None

    def me(self) -> dict:
        return self.call("GET", "/users/@me")

    def channel(self, channel_id: str) -> dict:
        return self.call("GET", f"/channels/{channel_id}")

    def messages(self, channel_id: str, after: str | None = None, limit: int = 50) -> list[dict]:
        query = {"limit": limit}
        if after:
            query["after"] = after
        return self.call("GET", f"/channels/{channel_id}/messages", query=query) or []

    def send(self, channel_id: str, content: str, reply_to: str | None = None) -> dict:
        body: dict = {"content": content, "allowed_mentions": {"parse": []}}   # never pings @everyone
        if reply_to:
            body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
        return self.call("POST", f"/channels/{channel_id}/messages", body)

    def dm_channel(self, user_id: str) -> dict:
        return self.call("POST", "/users/@me/channels", {"recipient_id": user_id})

    def typing(self, channel_id: str) -> None:
        self.call("POST", f"/channels/{channel_id}/typing")


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    out, rest = [], text.strip()
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        out.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        out.append(rest)
    return out


class GuestDoor:
    """Nobody here can confirm a warning or an approval."""

    def __init__(self, name: str):
        self.name = name

    def confirm(self, text: str) -> bool:
        return False

    def remind(self, text: str, switch_options: list[str]) -> str | None:
        return None


def _ids(values) -> set[str]:
    return {str(v) for v in values or []}


class DiscordDoor:
    def __init__(self, agent, api: DiscordApi, settings: dict, state_path, clock=time.time):
        self.agent, self.api, self.clock = agent, api, clock
        self.owner = str(settings["owner_id"]) if settings.get("owner_id") else None
        self.guilds = _ids(settings.get("guild_ids"))
        self.channels = _ids(settings.get("channel_ids"))
        self.guests = _ids(settings.get("guest_user_ids"))
        self.per_hour = int(settings.get("guest_turns_per_hour", 30))
        self.state_path = state_path
        self.me: str | None = None
        self.watching: list[str] = []
        self.refused_channels: dict[str, str] = {}
        self._redact = agent.secrets.redact

    # -- state: last message seen per channel, DM channels, guest turn times ----------
    def _state(self) -> dict:
        data = read_json(self.state_path, None)
        return data if isinstance(data, dict) else {"last": {}, "dm": {}, "guest_turns": {}, "warned": {}}

    def _change(self, fn) -> Any:
        with locked(self.state_path):
            data = self._state()
            out = fn(data)
            write_json(self.state_path, data)
            return out

    # -- startup ------------------------------------------------------------------
    def startup(self) -> list[str]:
        """Who am I, and which channels may I read. Returns the channel ids to watch."""
        self.me = str(self.api.me()["id"])
        watch = []
        for cid in sorted(self.channels):
            try:
                info = self.api.channel(cid)
            except DiscordError as exc:
                self.refused_channels[cid] = f"cannot be read: {exc}"
                continue
            guild = str(info.get("guild_id") or "")
            if not guild or guild not in self.guilds:
                self.refused_channels[cid] = "its server is not in discord.guild_ids"
                continue
            watch.append(cid)
        for user in sorted(({self.owner} if self.owner else set()) | self.guests):
            cached = self._state()["dm"].get(user)
            if not cached:
                try:
                    cached = str(self.api.dm_channel(user)["id"])
                    self._change(lambda d, u=user, c=cached: d["dm"].__setitem__(u, c))
                except DiscordError as exc:
                    log.warning("discord_dm_unavailable", extra={"user": user, "error": str(exc)})
                    continue
            watch.append(cached)
        self.watching = watch
        return watch

    # -- polling --------------------------------------------------------------------------
    def poll_once(self) -> int:
        """Read each watched channel once; answer what should be answered. Returns turns run."""
        if self.me is None:
            self.startup()
        self.take_handoff()
        dms = set(self._state()["dm"].values())
        answered = 0
        for cid in list(self.watching):
            last = self._state()["last"].get(cid)
            try:
                if last is None:                       # first look: start from now, never answer the backlog
                    newest = self.api.messages(cid, limit=1)
                    self._change(lambda d, c=cid, n=newest: d["last"].__setitem__(c, str(n[0]["id"]) if n else "0"))
                    continue
                batch = self.api.messages(cid, after=last if last != "0" else None)
            except DiscordError as exc:
                if exc.retry_after:
                    time.sleep(min(exc.retry_after, 10))
                log.warning("discord_poll_failed", extra={"channel": cid, "error": str(exc)})
                continue
            for msg in sorted(batch, key=lambda m: int(m["id"])):
                self._change(lambda d, c=cid, m=msg: d["last"].__setitem__(c, str(m["id"])))
                answered += self.handle(cid, msg, dm=cid in dms)
        return answered

    def _addressed(self, msg: dict) -> bool:
        if any(str(u.get("id")) == self.me for u in msg.get("mentions") or []):
            return True
        ref = msg.get("referenced_message") or {}
        return str((ref.get("author") or {}).get("id")) == self.me

    def handle(self, cid: str, msg: dict, *, dm: bool) -> int:
        author = msg.get("author") or {}
        user = str(author.get("id") or "")
        if not user or author.get("bot") or user == self.me:
            return 0
        text = _MENTION.sub(lambda m: "" if m.group(1) == self.me else m.group(0), msg.get("content") or "").strip()
        if not text:
            return 0
        if dm:
            if user == self.owner:
                if text.startswith("/") and self._slash(cid, msg["id"], text):
                    return 0
                return self._turn(cid, msg["id"], text, owner=True, user=user)
            if user in self.guests:
                return self._turn(cid, msg["id"], text, owner=False, user=user)
            log.info("discord_ignored", extra={"why": "a DM from someone not listed", "user": user})
            return 0
        if cid not in self.channels or not self._addressed(msg):
            return 0
        return self._turn(cid, msg["id"], text, owner=False, user=user)   # a server channel: guest shape

    def guest_allowed(self, user: str) -> tuple[bool, bool]:
        """(may take a turn now, should be told about the limit)."""
        now = self.clock()

        def check(d):
            turns = [t for t in d["guest_turns"].get(user, []) if now - t < HOUR]
            if len(turns) >= self.per_hour:
                d["guest_turns"][user] = turns
                warned = d["warned"].get(user, 0)
                tell = now - warned >= HOUR
                if tell:
                    d["warned"][user] = now
                return False, tell
            d["guest_turns"][user] = turns + [now]
            return True, False

        return self._change(check)

    def take_handoff(self) -> bool:
        """A conversation handed to this door (/handoff, /branch): the owner's DM carries on with it."""
        from ..handoff import HandoffInbox, arrival_text
        cid = self._state()["dm"].get(self.owner) if self.owner else None
        if not cid:                                  # the owner's DM is not known yet: the note waits
            return False
        entry = HandoffInbox(self.state_path.parent / "handoffs.json").take("discord")
        if not entry:
            return False
        self._change(lambda d: d.setdefault("session", {}).__setitem__(cid, entry["session_id"]))
        self._say(cid, arrival_text(entry), None)
        return True

    def owner_session(self, cid: str) -> str:
        return (self._state().get("session") or {}).get(cid) or f"discord-{cid}"

    def _slash(self, cid: str, message_id: str, text: str) -> bool:
        """The owner's session commands in their DM (0.6.0 feature set). False: not a command we know."""
        from ..slash import SlashContext, registry
        reply = registry().run(text, SlashContext(agent=self.agent, session_id=self.owner_session(cid),
                                                  door="discord"))
        if reply is None:
            return False
        if reply.session_id:
            self._change(lambda d: d.setdefault("session", {}).__setitem__(cid, reply.session_id))
        out = reply.text
        if reply.file is not None:
            out += "\n\n" + reply.file[1].decode("utf-8", errors="replace")[:6000]
        if reply.prefill:
            out += f"\n\nTo edit and send again:\n{reply.prefill}"
        if out.strip():
            self._say(cid, out, message_id)
        if reply.send:
            self._turn(cid, message_id, reply.send, owner=True, user=self.owner or "")
        return True

    def _say(self, cid: str, text: str, reply_to: str | None) -> None:
        for i, piece in enumerate(split_message(self._redact(text)) or ["(nothing to say)"]):
            self.api.send(cid, piece, reply_to if i == 0 else None)

    def _turn(self, cid: str, message_id: str, text: str, *, owner: bool, user: str) -> int:
        if not owner and user != self.owner:
            ok, tell = self.guest_allowed(user)
            if not ok:
                if tell:
                    self._say(cid, f"That is {self.per_hour} messages this hour — the most a guest can send. "
                                   "Try again later.", message_id)
                return 0
        door_name = OWNER_DOOR if owner else GUEST_DOOR
        session = self.owner_session(cid) if owner else f"discord-guest-{user}"
        try:
            self.api.typing(cid)
        except DiscordError:
            pass
        try:
            result = self.agent.turn(session_id=session, text=text[:4000], door=GuestDoor(door_name),
                                     door_name=door_name)
            reply = result.text
        except BrainBlocked as exc:
            reply = f"Not sent: {exc}" if owner else "I cannot answer that right now."
        except BrainError as exc:
            reply = f"The brain failed: {str(exc)[:300]}" if owner else "I cannot answer right now; try again later."
        except (SessionError, StorageError) as exc:
            reply = f"Not sent: {str(exc)[:300]}" if owner else "I cannot answer right now."
        except Exception as exc:
            log.error("discord_turn_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})
            reply = "Something went wrong inside the service."
        try:
            self._say(cid, reply, message_id)
        except DiscordError as exc:
            log.warning("discord_send_failed", extra={"channel": cid, "error": str(exc)})
        return 1


class DiscordPlugin(Plugin):
    id = "discord-door"
    name = "Discord door"
    category = "doors"
    summary = "Chat with TolkienAI on Discord: your DMs as the owner, allowlisted channels and guests on a public door."
    description = (__doc__ or "").strip()
    needs_secrets = (TOKEN_NAME,)
    has_loop = True

    def __init__(self, host):
        super().__init__(host)
        self.door: DiscordDoor | None = None
        self.api_factory: Callable[[str], DiscordApi] = DiscordApi
        self._lock = threading.Lock()

    @property
    def settings(self) -> dict:
        return self.host.cfg.get("discord") or {}

    def status(self) -> Status:
        st = super().status()
        if st.state != "ready":
            return st
        s = self.settings
        if not s.get("owner_id") and not s.get("channel_ids") and not s.get("guest_user_ids"):
            return Status("not_configured", "Nobody to answer yet: set discord.owner_id (and, for servers, "
                                            "discord.guild_ids + discord.channel_ids) in ~/.tolkienai/config.json.")
        if self.door is not None and self.door.refused_channels:
            return Status("ready", "Some channels are not used: " + "; ".join(
                f"{c} {why}" for c, why in self.door.refused_channels.items()))
        return st

    def build(self) -> DiscordDoor | None:
        with self._lock:
            if self.door is None and self.status().state == "ready":
                token = self.host.secrets.get(TOKEN_NAME)
                self.door = DiscordDoor(self.host.agent, self.api_factory(token), self.settings,
                                        self.host.home / "state" / "discord.json")
            return self.door

    def loop(self, stop, is_on) -> None:
        poll = max(2.0, float(self.settings.get("poll_s", 4)))
        while not stop.wait(poll):
            if not is_on():
                continue
            try:
                door = self.build()
                if door is not None:
                    door.poll_once()
            except DiscordError as exc:
                log.warning("discord_unavailable", extra={"error": str(exc)})
                stop.wait(30)
            except Exception as exc:
                log.error("discord_loop_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})

    def routes(self):
        return [route("GET", r"/api/v1/doors/discord", "status", _status, "the Discord door's state")]


def _status(app, req, node, match):
    plugin = app.plugins.get(DiscordPlugin.id)
    s = plugin.settings
    st = plugin.status()
    return {"door": {"state": st.state, "detail": st.detail, "token_present": app.agent.secrets.has(TOKEN_NAME),
                     "owner_set": bool(s.get("owner_id")), "servers": len(s.get("guild_ids") or []),
                     "channels": len(s.get("channel_ids") or []), "guests": len(s.get("guest_user_ids") or []),
                     "guest_turns_per_hour": s.get("guest_turns_per_hour", 30),
                     "watching": len(plugin.door.watching) if plugin.door else 0,
                     "refused_channels": plugin.door.refused_channels if plugin.door else {},
                     "how": "polling Discord's REST API; no webhook, no open port",
                     "tools": False}}
