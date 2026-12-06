"""ElevenLabs text-to-speech -- the only TTS provider wired into TolkienAI so far.

Speech synthesis is opt-in and silent until a key exists: `available()` is false whenever
ELEVENLABS_API_KEY is absent from secrets, and every caller treats that as "fall back to the
client's own local voice", never as an error. The key is read from secrets by name, sent in an
`xi-api-key` header, and never logged, printed, or put in an exception message. No retries --
one failed call costs one call against the owner's finite credits. Standard library only.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.elevenlabs.io/v1"
DEFAULT_MODEL_ID = "eleven_turbo_v2_5"
DEFAULT_VOICE_ID = "21m00Tcm4TlvDq8ikWAM"      # ElevenLabs' own stock "Rachel" voice: a sensible
                                               # default until the owner picks one, in config or per bot
MAX_CHARS = 2_000                             # one spoken line, not a document
_TIMEOUT_S = 20


class VoiceError(Exception):
    """A plain-words reason, safe to show or log -- never contains the key."""


def available(secrets) -> bool:
    return secrets.has("ELEVENLABS_API_KEY")


def _http_error_words(code: int) -> str:
    if code in (401, 403):
        return "ElevenLabs rejected the key"
    if code == 404:
        return "ElevenLabs does not know that voice"
    if code == 422:
        return "ElevenLabs rejected the request (bad text or voice id)"
    if code == 429:
        return "ElevenLabs is rate limiting this key or it is out of credit"
    if code >= 500:
        return f"ElevenLabs is having trouble (HTTP {code})"
    return f"ElevenLabs refused the request (HTTP {code})"


def synthesize(secrets, text: str, voice_id: str = "", model_id: str = DEFAULT_MODEL_ID) -> bytes:
    """One MP3 clip of `text` spoken in `voice_id` (or DEFAULT_VOICE_ID). Raises VoiceError."""
    key = secrets.get("ELEVENLABS_API_KEY")
    if not key:
        raise VoiceError("no ElevenLabs key is configured")
    text = (text or "").strip()
    if not text:
        raise VoiceError("nothing to say")
    if len(text) > MAX_CHARS:
        raise VoiceError(f"that is longer than {MAX_CHARS:,} characters for one spoken line")
    voice = (voice_id or "").strip() or DEFAULT_VOICE_ID
    body = json.dumps({"text": text, "model_id": model_id,
                       "voice_settings": {"stability": 0.5, "similarity_boost": 0.75}}).encode("utf-8")
    url = f"{API_BASE}/text-to-speech/{urllib.parse.quote(voice, safe='')}"
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"xi-api-key": key, "Content-Type": "application/json",
                                          "Accept": "audio/mpeg"})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise VoiceError(_http_error_words(exc.code)) from None
    except urllib.error.URLError as exc:
        raise VoiceError(f"could not reach ElevenLabs ({exc.reason})") from None
