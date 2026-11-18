"""Hermes-parity Phase 2, item 7: ElevenLabs Music (key-gated; no network — a stand-in plays ElevenLabs).

Run:  python3 -m unittest tests.test_parity_music -v
"""

import io
import json
import unittest
import urllib.error

from tests.test_bot_settings import SettingsRig
from tolkienai.plugins.music import API_URL, MusicClient

KEY = "el-test-key-123456"


class FakeAnswer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def rig_on(key=True, audio=b"ID3fake-mp3-bytes"):
    rig = SettingsRig()
    for plugin in ("elevenlabs-music", "artifacts"):
        rig.ok("POST", f"/api/v1/plugins/{plugin}/enable")
    if key:
        rig.agent.secrets._values["ELEVENLABS_API_KEY"] = KEY
    rig.sent = []

    def opener(request, timeout):
        rig.sent.append({"url": request.full_url, "headers": dict(request.header_items()),
                         "body": json.loads(request.data)})
        if isinstance(audio, Exception):
            raise audio
        return FakeAnswer(audio)

    music = rig.app.plugins.get("elevenlabs-music")
    music.client_factory = lambda key: MusicClient(key, opener=opener)
    return rig


class MusicTests(unittest.TestCase):
    def test_without_a_key_it_is_not_configured_and_nothing_is_sent(self):
        rig = rig_on(key=False)
        state = rig.ok("GET", "/api/v1/music")
        self.assertEqual(state["state"], "not_configured")
        self.assertIn("ELEVENLABS_API_KEY", state["detail"])
        self.assertEqual(rig.err("POST", "/api/v1/music", {"prompt": "calm piano"}), (409, "conflict"))
        self.assertEqual(rig.sent, [])
        listed = next(p for p in rig.ok("GET", "/api/v1/plugins")["plugins"] if p["id"] == "elevenlabs-music")
        self.assertEqual((listed["state"], listed["secrets_present"]), ("not_configured", []))

    def test_a_piece_is_made_written_to_the_workspace_and_recorded(self):
        rig = rig_on()
        made = rig.ok("POST", "/api/v1/music", {"prompt": "Calm piano, rain!", "seconds": 45,
                                                "instrumental": True})["music"]
        self.assertTrue(made["path"].startswith("music/") and made["path"].endswith("-calm-piano-rain.mp3"))
        self.assertEqual((rig.ws / made["path"]).read_bytes(), b"ID3fake-mp3-bytes")
        sent = rig.sent[0]
        self.assertTrue(sent["url"].startswith(API_URL))
        self.assertEqual(sent["headers"]["Xi-api-key"], KEY)
        self.assertEqual(sent["body"], {"prompt": "Calm piano, rain!", "music_length_ms": 45000,
                                        "model_id": "music_v1", "force_instrumental": True})
        self.assertEqual((made["artifact"]["kind"], made["artifact"]["created_by"]["source"]), ("audio", "music"))
        again = rig.ok("POST", "/api/v1/music", {"prompt": "Calm piano, rain!", "seconds": 45})["music"]
        self.assertNotEqual(again["path"], made["path"])                        # never overwrites
        self.assertEqual(len(rig.ok("GET", "/api/v1/music")["made_today"]), 2)
        self.assertNotIn(KEY, json.dumps([r for r in rig.events()]))
        self.assertIn("music_made", [r["event"] for r in rig.events()])

    def test_limits_and_refusals(self):
        rig = rig_on()
        for body in ({}, {"prompt": "x", "seconds": 5}, {"prompt": "x", "seconds": 301}, {"prompt": "x" * 2001},
                     {"prompt": "x", "seconds": "30"}):
            self.assertEqual(rig.err("POST", "/api/v1/music", body), (400, "bad_request"), body)
        rig.agent.cfg["music"] = {"max_per_day": 1}
        rig.ok("POST", "/api/v1/music", {"prompt": "one"})
        self.assertEqual(rig.err("POST", "/api/v1/music", {"prompt": "two"}), (429, "rate_limited"))
        rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(rig.err("POST", "/api/v1/music", {"prompt": "x"}), (403, "forbidden"))

    def test_an_elevenlabs_refusal_is_reported_without_the_key(self):
        error = urllib.error.HTTPError(API_URL, 401, "Unauthorized", {},
                                       io.BytesIO(json.dumps({"detail": {"message": f"bad key {KEY}"}}).encode()))
        rig = rig_on(audio=error)
        answer = rig.call("POST", "/api/v1/music", {"prompt": "x"})
        self.assertEqual((answer.status, answer.json()["code"]), (502, "brain_error"))
        self.assertNotIn(KEY, answer.json()["error"])
        self.assertFalse((rig.ws / "music").exists() and any((rig.ws / "music").iterdir()))


if __name__ == "__main__":
    unittest.main()
