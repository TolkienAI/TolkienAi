"""Drive connector: read parse, upload only through approval, token storage, OAuth URL. No network: a
stand-in transport plays Google.

Run:  python3 -m unittest tests.test_drive -v
"""

import json
import stat
import threading
import time
import unittest
import urllib.parse

from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.plugins.drive import SCOPES, TOKEN_URL
from tolkienai.plugins.gmail import ID_NAME, SECRET_NAME
from tolkienai.tools import ToolContext

CLIENT_ID, CLIENT_SECRET = "cid-123.apps.googleusercontent.com", "GOCSPX-supersecret"

FILE = {"id": "f1", "name": "notes.txt", "mimeType": "text/plain", "size": "12", "modifiedTime": "2026-01-01T00:00:00Z"}


class Google:
    def __init__(self):
        self.calls = []
        self.granted = " ".join(SCOPES)

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if url == TOKEN_URL:
            form = urllib.parse.parse_qs(body.decode())
            if form["grant_type"] == ["authorization_code"]:
                return 200, json.dumps({"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600,
                                        "scope": self.granted}).encode()
            return 200, json.dumps({"access_token": "at-2", "expires_in": 3600}).encode()
        if "uploadType=multipart" in url:
            return 200, json.dumps(FILE).encode()
        if url.endswith("?alt=media"):
            return 200, b"hello from drive"
        if "/files/" in url and url.endswith("fields=id,name,mimeType,size,modifiedTime"):
            return 200, json.dumps(FILE).encode()
        if "/files?" in url:
            return 200, json.dumps({"files": [FILE]}).encode()
        return 404, b'{"error": {"message": "nope"}}'

    def uploads(self):
        return [c for c in self.calls if "uploadType=multipart" in c[1]]


def rig_on(connected=True):
    rig = SettingsRig()
    rig.agent.secrets._values.update({ID_NAME: CLIENT_ID, SECRET_NAME: CLIENT_SECRET})
    rig.ok("POST", "/api/v1/plugins/drive/enable")
    rig.drive = rig.app.plugins.get("drive")
    rig.google = Google()
    rig.drive.client.transport = rig.google
    if connected:
        rig.drive.save_tokens({"access_token": "at-0", "refresh_token": "rt-0",
                               "expires_at": time.time() + 3000, "scope": " ".join(SCOPES)})
    return rig


def use(rig, name, args):
    ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="gemini", owner_texts=["my drive"])
    result = rig.gate.execute(ToolCall("c1", name, args), ctx)
    return result.status, result.content


def decide_when_asked(rig, approve, box):
    def work():
        deadline = time.time() + 10
        while time.time() < deadline:
            pending = rig.queue.list()
            if pending:
                box["asked"] = pending[0]
                rig.queue.decide(pending[0]["id"], approve, by="test-owner")
                return
            time.sleep(0.02)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


class DriveTests(unittest.TestCase):
    def test_without_the_client_secrets_it_is_not_configured(self):
        rig = SettingsRig()
        rig.ok("POST", "/api/v1/plugins/drive/enable")
        self.assertEqual(rig.ok("GET", "/api/v1/drive")["state"], "not_configured")
        self.assertEqual(rig.err("POST", "/api/v1/drive/authorize", {}), (409, "conflict"))

    def test_the_auth_url_asks_for_drive_scopes_only_and_hides_the_secret(self):
        rig = rig_on(connected=False)
        url = rig.ok("POST", "/api/v1/drive/authorize", {})["auth_url"]
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(sorted(q["scope"][0].split()), sorted(SCOPES))
        self.assertNotIn(CLIENT_SECRET, url)

    def test_complete_stores_tokens_with_mode_600_and_checks_scopes(self):
        rig = rig_on(connected=False)
        url = rig.ok("POST", "/api/v1/drive/authorize", {})["auth_url"]
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        done = rig.ok("POST", "/api/v1/drive/complete",
                      {"code": f"http://localhost:8765/drive/callback?code=abc&state={state}"})["drive"]
        self.assertTrue(done["connected"])
        self.assertEqual(stat.S_IMODE(rig.drive.token_file.stat().st_mode), 0o600)
        self.assertNotIn(CLIENT_SECRET, rig.drive.token_file.read_text())
        rig2 = rig_on(connected=False)
        rig2.google.granted = SCOPES[0]           # missing drive.file
        rig2.ok("POST", "/api/v1/drive/authorize", {})
        self.assertEqual(rig2.err("POST", "/api/v1/drive/complete", {"code": "abc"})[0], 400)
        self.assertFalse(rig2.drive.token_file.exists())

    def test_the_tools_are_offered_only_when_on_and_connected(self):
        self.assertNotIn("upload_file", [s.name for s in rig_on(connected=False).gate.specs()])
        names = [s.name for s in rig_on().gate.specs()]
        self.assertTrue({"drive_list_files", "search_files", "drive_read_file", "upload_file"} <= set(names))

    def test_list_search_and_read_parse_files(self):
        rig = rig_on()
        status, found = use(rig, "drive_list_files", {})
        self.assertEqual(status, "ok")
        self.assertEqual(found["files"][0]["name"], "notes.txt")
        self.assertIn("untrusted", found["note"])
        status, found = use(rig, "search_files", {"query": "notes"})
        self.assertEqual(status, "ok")
        self.assertEqual(found["count"], 1)
        status, content = use(rig, "drive_read_file", {"id": "f1"})
        self.assertEqual(status, "ok")
        self.assertEqual(content["content"], "hello from drive")
        self.assertEqual(use(rig, "drive_read_file", {"id": "../x"})[0], "refused")
        self.assertEqual(rig.google.uploads(), [])

    def test_upload_asks_with_the_whole_content_and_writes_once_on_a_yes(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, True, box)
        status, content = use(rig, "upload_file", {"name": "report.txt", "content": "Q1 numbers look fine."})
        thread.join(5)
        self.assertEqual(status, "ok", content)
        card = box["asked"]["action"]
        for part in ("report.txt", "Q1 numbers look fine."):
            self.assertIn(part, card)
        self.assertEqual(len(rig.google.uploads()), 1)

    def test_a_denied_upload_writes_nothing(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, False, box)
        status, _ = use(rig, "upload_file", {"name": "report.txt", "content": "secret stuff"})
        thread.join(5)
        self.assertEqual(status, "denied")
        self.assertEqual(rig.google.uploads(), [])

    def test_writes_are_refused_outright_while_the_plugin_is_off(self):
        rig = rig_on()
        rig.ok("POST", "/api/v1/plugins/drive/disable")
        self.assertEqual(rig.err("GET", "/api/v1/drive"), (409, "conflict"))
        self.assertNotIn("upload_file", [s.name for s in rig.gate.specs()])
        self.assertEqual(rig.queue.list(), [])
        self.assertEqual(rig.google.uploads(), [])

    def test_disconnect_forgets_the_tokens(self):
        rig = rig_on()
        self.assertFalse(rig.ok("POST", "/api/v1/drive/disconnect", {})["drive"]["connected"])
        self.assertFalse(rig.drive.token_file.exists())


if __name__ == "__main__":
    unittest.main()
