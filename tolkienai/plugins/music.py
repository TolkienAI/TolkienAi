"""ElevenLabs Music: make a piece of music from a prompt (Hermes-parity Phase 2, item 7).

Key-gated. The key is ELEVENLABS_API_KEY in ~/.tolkienai/secrets.env. Without
it the plugin says "not configured" and every route answers 409 saying so — it
never errors the service, and nothing is ever sent anywhere.

Generating spends the owner's ElevenLabs credits, so it is the owner's action
(a device with the `approvals` capability), not a tool the agent can call by
itself. Each piece is at most 5 minutes, and at most `music.max_per_day`
pieces (default 10) are made in a day. The audio is written into the workspace
under music/ (a new file every time; nothing is overwritten) and, when the
Artifacts plugin is on, recorded there as an audio artifact.

The key is sent only to api.elevenlabs.io, in a header, and never appears in a
log, an error or the API.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .. import hostos, logs
from ..storage import locked, read_json, write_json
from .base import Plugin, PluginError, route

log = logs.get("music")

API_URL = "https://api.elevenlabs.io/v1/music"     # fixed: the key is never sent anywhere else
KEY_NAME = "ELEVENLABS_API_KEY"
MIN_S, MAX_S = 10, 300
PROMPT_MAX = 2000
MAX_AUDIO_BYTES = 50 * 1024 * 1024
DAY = 86400


class MusicClient:
    def __init__(self, key: str, opener: Callable[..., Any] | None = None):
        self._key = key
        self._open = opener or urllib.request.urlopen

    def __repr__(self) -> str:
        return "MusicClient(key=[hidden])"

    def compose(self, prompt: str, seconds: int, instrumental: bool) -> bytes:
        body = {"prompt": prompt, "music_length_ms": seconds * 1000, "model_id": "music_v1",
                "force_instrumental": instrumental}
        request = urllib.request.Request(API_URL + "?output_format=mp3_44100_128", method="POST",
                                         data=json.dumps(body).encode(),
                                         headers={"xi-api-key": self._key, "Content-Type": "application/json",
                                                  "Accept": "audio/mpeg"})
        try:
            with self._open(request, timeout=300) as answer:
                data = answer.read(MAX_AUDIO_BYTES + 1)
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read(20_000) or b"{}").get("detail")
            except ValueError:
                detail = None
            words = detail.get("message") if isinstance(detail, dict) else detail
            raise PluginError(f"ElevenLabs refused it ({exc.code}): "
                              f"{str(words or exc.reason).replace(self._key, '[key]')[:300]}", "brain_error") from None
        except (urllib.error.URLError, OSError) as exc:
            raise PluginError(f"ElevenLabs could not be reached: {str(getattr(exc, 'reason', exc))[:200]}",
                              "brain_error") from None
        if len(data) > MAX_AUDIO_BYTES:
            raise PluginError("ElevenLabs sent more audio than this service keeps (50 MB).", "brain_error")
        if not data:
            raise PluginError("ElevenLabs sent no audio.", "brain_error")
        return data


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "music"


class Music(Plugin):
    id = "elevenlabs-music"
    name = "ElevenLabs Music"
    category = "media"
    summary = "Make music from a prompt with your own ElevenLabs account (needs ELEVENLABS_API_KEY)."
    description = (__doc__ or "").strip()
    needs_secrets = (KEY_NAME,)

    def __init__(self, host):
        super().__init__(host)
        self.client_factory: Callable[[str], MusicClient] = MusicClient
        self.clock = time.time

    @property
    def per_day(self) -> int:
        return max(0, min(50, int((self.host.cfg.get("music") or {}).get("max_per_day", 10))))

    @property
    def ledger(self) -> Path:
        return self.host.home / "state" / "music.json"

    def made_today(self) -> list[dict]:
        data = read_json(self.ledger, None) or {}
        return [m for m in data.get("made", []) if self.clock() - m.get("epoch", 0) < DAY]

    def compose(self, body: dict, *, by: str) -> dict:
        st = self.status()
        if st.state != "ready":
            raise PluginError(st.detail, "conflict")
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise PluginError("Describe the music: `prompt`.")
        if len(prompt) > PROMPT_MAX:
            raise PluginError(f"The prompt is too long (at most {PROMPT_MAX:,} characters).")
        seconds = body.get("seconds", 30)
        if not isinstance(seconds, int) or isinstance(seconds, bool) or not MIN_S <= seconds <= MAX_S:
            raise PluginError(f"`seconds` is a whole number from {MIN_S} to {MAX_S}.")
        instrumental = body.get("instrumental", False) is True
        if len(self.made_today()) >= self.per_day:
            raise PluginError(f"That is {self.per_day} pieces in the last 24 hours, the most this service makes "
                              "(music.max_per_day).", "rate_limited")
        audio = self.client_factory(self.host.secrets.get(KEY_NAME)).compose(prompt.strip(), seconds, instrumental)
        root = Path(os.path.abspath(self.host.agent.tools.workspace.root))
        folder = root / "music"
        if hostos.is_link(folder):
            raise PluginError("workspace/music is a link; nothing was written.", "forbidden")
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(self.clock()))}-{_slug(prompt)}.mp3"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        n = 1
        while True:
            try:
                fd = os.open(folder / name, flags, 0o600)
                break
            except FileExistsError:
                n += 1
                name = re.sub(r"(-\d+)?\.mp3$", f"-{n}.mp3", name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(audio)
        relative = f"music/{name}"
        record = {"epoch": self.clock(), "path": relative, "seconds": seconds, "bytes": len(audio), "by": by}
        with locked(self.ledger):
            data = read_json(self.ledger, None) or {"made": []}
            data["made"] = (data.get("made", []) + [record])[-500:]
            write_json(self.ledger, data)
        artifact = None
        arts = self.host.plugins.builtin("artifacts")
        if arts is not None and arts.enabled:
            artifact = arts.record_file(relative, source="music", note=prompt.strip()[:200])
        self.host.audit.write("music_made", path=relative, seconds=seconds, bytes=len(audio), decided_by=by,
                              instrumental=instrumental, artifact=(artifact or {}).get("id"))
        return {"path": relative, "seconds": seconds, "bytes": len(audio), "artifact": artifact,
                "left_today": self.per_day - len(self.made_today())}

    def routes(self):
        return [route("GET", r"/api/v1/music", "chat", _get, "state and what was made"),
                route("POST", r"/api/v1/music", "approvals", _post, "make a piece")]


def _get(app, req, node, match):
    plugin = app.plugins.get(Music.id)
    st = plugin.status()
    return {"state": st.state, "detail": st.detail, "made_today": plugin.made_today(),
            "max_per_day": plugin.per_day, "seconds": {"min": MIN_S, "max": MAX_S}}


def _post(app, req, node, match):
    return {"music": app.plugins.get(Music.id).compose(app._body(req), by=f"node:{node['id']}")}
