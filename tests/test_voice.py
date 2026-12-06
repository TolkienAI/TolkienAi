"""Voice slice tests: the ElevenLabs text-to-speech provider (tolkienai/voice.py) -- provider
selection (key present vs absent), a mocked ElevenLabs HTTP exchange, and error fallback.

NO real ElevenLabs call is ever made: every HTTP request in this file goes to a stub server on
127.0.0.1. Keys here are made-up placeholders. Standard library only.

Run:  python3 -m unittest tests.test_voice -v
"""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tolkienai import voice
from tolkienai.secrets import Secrets

PLACEHOLDER = "placeholder-value-0001"      # not a real key; just something the secrets file can hold


def secrets_with(**values):
    folder = Path(tempfile.mkdtemp())
    path = folder / "secrets.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    path.chmod(0o600)
    return Secrets(path)


def no_secrets():
    return Secrets(Path(tempfile.mkdtemp()) / "missing.env")


class StubElevenLabs:
    """A real local HTTP server standing in for api.elevenlabs.io."""

    def __init__(self, status=200, audio=b"\xff\xfb\x90ID3-ish-not-real-mp3", header_check=None):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.last_path = self.path
                outer.last_headers = dict(self.headers)
                length = int(self.headers.get("Content-Length", 0))
                outer.last_body = json.loads(self.rfile.read(length) or b"{}")
                self.send_response(status)
                if status == 200:
                    self.send_header("Content-Type", "audio/mpeg")
                    self.end_headers()
                    self.wfile.write(audio)
                else:
                    body = json.dumps({"detail": "stub error"}).encode()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class AvailabilityTests(unittest.TestCase):
    def test_unavailable_without_a_key(self):
        self.assertFalse(voice.available(no_secrets()))

    def test_available_with_a_key(self):
        self.assertTrue(voice.available(secrets_with(ELEVENLABS_API_KEY=PLACEHOLDER)))


class SynthesizeTests(unittest.TestCase):
    def test_raises_without_a_key_and_never_touches_the_network(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(voice.VoiceError) as ctx:
                voice.synthesize(no_secrets(), "hello there")
            urlopen.assert_not_called()
        self.assertIn("no ElevenLabs key", str(ctx.exception))

    def test_raises_on_empty_text(self):
        with self.assertRaises(voice.VoiceError) as ctx:
            voice.synthesize(secrets_with(ELEVENLABS_API_KEY=PLACEHOLDER), "   ")
        self.assertIn("nothing to say", str(ctx.exception))

    def test_raises_on_text_over_the_limit(self):
        with self.assertRaises(voice.VoiceError) as ctx:
            voice.synthesize(secrets_with(ELEVENLABS_API_KEY=PLACEHOLDER), "x" * (voice.MAX_CHARS + 1))
        self.assertIn("longer than", str(ctx.exception))

    def test_success_sends_the_key_and_text_and_returns_the_audio_bytes(self):
        stub = StubElevenLabs(audio=b"AUDIO-BYTES-123")
        try:
            with mock.patch.object(voice, "API_BASE", stub.base):
                secrets = secrets_with(ELEVENLABS_API_KEY="sk-test-only-0001")
                audio = voice.synthesize(secrets, "Hello, this is a test.", voice_id="voice-abc")
            self.assertEqual(audio, b"AUDIO-BYTES-123")
            self.assertEqual(stub.last_headers.get("Xi-Api-Key"), "sk-test-only-0001")
            self.assertTrue(stub.last_path.endswith("/text-to-speech/voice-abc"), stub.last_path)
            self.assertEqual(stub.last_body["text"], "Hello, this is a test.")
        finally:
            stub.close()

    def test_falls_back_to_the_default_voice_when_none_is_given(self):
        stub = StubElevenLabs(audio=b"AUDIO")
        try:
            with mock.patch.object(voice, "API_BASE", stub.base):
                voice.synthesize(secrets_with(ELEVENLABS_API_KEY=PLACEHOLDER), "hi")
            self.assertIn(voice.DEFAULT_VOICE_ID, stub.last_path)
        finally:
            stub.close()

    def test_an_elevenlabs_error_becomes_a_plain_words_voice_error_without_the_key(self):
        stub = StubElevenLabs(status=401)
        try:
            with mock.patch.object(voice, "API_BASE", stub.base):
                secrets = secrets_with(ELEVENLABS_API_KEY="sk-should-never-appear-0001")
                with self.assertRaises(voice.VoiceError) as ctx:
                    voice.synthesize(secrets, "hi")
            self.assertIn("rejected the key", str(ctx.exception))
            self.assertNotIn("sk-should-never-appear-0001", str(ctx.exception))
        finally:
            stub.close()

    def test_a_rate_limit_error_is_reported_in_plain_words(self):
        stub = StubElevenLabs(status=429)
        try:
            with mock.patch.object(voice, "API_BASE", stub.base):
                with self.assertRaises(voice.VoiceError) as ctx:
                    voice.synthesize(secrets_with(ELEVENLABS_API_KEY=PLACEHOLDER), "hi")
            self.assertIn("rate limiting", str(ctx.exception))
        finally:
            stub.close()

    def test_never_retries_on_failure(self):
        """One failed call costs one call against the owner's finite credits."""
        stub = StubElevenLabs(status=500)
        calls = []
        try:
            with mock.patch.object(voice, "API_BASE", stub.base):
                orig = __import__("urllib.request", fromlist=["urlopen"]).urlopen

                def counting(*a, **kw):
                    calls.append(1)
                    return orig(*a, **kw)

                with mock.patch("urllib.request.urlopen", side_effect=counting):
                    with self.assertRaises(voice.VoiceError):
                        voice.synthesize(secrets_with(ELEVENLABS_API_KEY=PLACEHOLDER), "hi")
            self.assertEqual(len(calls), 1)
        finally:
            stub.close()


if __name__ == "__main__":
    unittest.main()
