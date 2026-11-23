"""Calendar connector: read parse, writes only through approval, token storage, OAuth URL. No network: a
stand-in transport plays Google.

Run:  python3 -m unittest tests.test_calendar -v
"""

import json
import stat
import threading
import time
import unittest
import urllib.parse

from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.plugins.calendar import SCOPES, TOKEN_URL
from tolkienai.plugins.gmail import ID_NAME, SECRET_NAME
from tolkienai.tools import ToolContext

CLIENT_ID, CLIENT_SECRET = "cid-123.apps.googleusercontent.com", "GOCSPX-supersecret"

EVENT = {"id": "ev1", "summary": "Standup", "start": {"dateTime": "2026-01-05T09:00:00Z"},
         "end": {"dateTime": "2026-01-05T09:30:00Z"}, "location": "", "description": "", "status": "confirmed"}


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
        if method == "POST" and "/events" in url and "?" not in url.split("/events")[1][:1]:
            return 200, json.dumps(EVENT).encode()
        if method == "PATCH":
            return 200, json.dumps(EVENT).encode()
        if method == "DELETE":
            return 204, b""
        if "/events?" in url or url.endswith("/events"):
            return 200, json.dumps({"items": [EVENT]}).encode()
        return 404, b'{"error": {"message": "nope"}}'

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PATCH", "DELETE") and "/events" in c[1]]


def rig_on(connected=True):
    rig = SettingsRig()
    rig.agent.secrets._values.update({ID_NAME: CLIENT_ID, SECRET_NAME: CLIENT_SECRET})
    rig.ok("POST", "/api/v1/plugins/calendar/enable")
    rig.calendar = rig.app.plugins.get("calendar")
    rig.google = Google()
    rig.calendar.client.transport = rig.google
    if connected:
        rig.calendar.save_tokens({"access_token": "at-0", "refresh_token": "rt-0",
                                  "expires_at": time.time() + 3000, "scope": " ".join(SCOPES)})
    return rig


def use(rig, name, args):
    ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="gemini", owner_texts=["my calendar"])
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


class CalendarTests(unittest.TestCase):
    def test_without_the_client_secrets_it_is_not_configured(self):
        rig = SettingsRig()
        rig.ok("POST", "/api/v1/plugins/calendar/enable")
        self.assertEqual(rig.ok("GET", "/api/v1/calendar")["state"], "not_configured")
        self.assertEqual(rig.err("POST", "/api/v1/calendar/authorize", {}), (409, "conflict"))

    def test_the_auth_url_asks_for_calendar_scopes_only_and_hides_the_secret(self):
        rig = rig_on(connected=False)
        url = rig.ok("POST", "/api/v1/calendar/authorize", {})["auth_url"]
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(sorted(q["scope"][0].split()), sorted(SCOPES))
        self.assertNotIn(CLIENT_SECRET, url)

    def test_complete_stores_tokens_with_mode_600_and_checks_scopes(self):
        rig = rig_on(connected=False)
        url = rig.ok("POST", "/api/v1/calendar/authorize", {})["auth_url"]
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        done = rig.ok("POST", "/api/v1/calendar/complete",
                      {"code": f"http://localhost:8765/calendar/callback?code=abc&state={state}"})["calendar"]
        self.assertTrue(done["connected"])
        self.assertEqual(stat.S_IMODE(rig.calendar.token_file.stat().st_mode), 0o600)
        self.assertNotIn(CLIENT_SECRET, rig.calendar.token_file.read_text())
        rig2 = rig_on(connected=False)
        rig2.google.granted = SCOPES[0]           # missing calendar.events
        rig2.ok("POST", "/api/v1/calendar/authorize", {})
        self.assertEqual(rig2.err("POST", "/api/v1/calendar/complete", {"code": "abc"})[0], 400)
        self.assertFalse(rig2.calendar.token_file.exists())

    def test_the_tools_are_offered_only_when_on_and_connected(self):
        self.assertNotIn("create_event", [s.name for s in rig_on(connected=False).gate.specs()])
        names = [s.name for s in rig_on().gate.specs()]
        self.assertTrue({"list_events", "search_events", "create_event", "update_event", "delete_event"} <= set(names))

    def test_list_and_search_parse_events(self):
        rig = rig_on()
        status, found = use(rig, "list_events", {})
        self.assertEqual(status, "ok")
        self.assertEqual(found["events"][0]["summary"], "Standup")
        self.assertIn("untrusted", found["note"])
        status, found = use(rig, "search_events", {"query": "standup"})
        self.assertEqual(status, "ok")
        self.assertEqual(found["count"], 1)
        self.assertEqual(rig.google.writes(), [])

    def test_create_asks_with_the_whole_event_and_writes_once_on_a_yes(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, True, box)
        status, content = use(rig, "create_event",
                              {"summary": "Standup", "start": "2026-01-05T09:00:00Z", "end": "2026-01-05T09:30:00Z"})
        thread.join(5)
        self.assertEqual(status, "ok", content)
        card = box["asked"]["action"]
        for part in ("Standup", "2026-01-05T09:00:00Z", "2026-01-05T09:30:00Z"):
            self.assertIn(part, card)
        self.assertEqual(len(rig.google.writes()), 1)

    def test_a_denied_create_writes_nothing(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, False, box)
        status, _ = use(rig, "create_event",
                        {"summary": "Standup", "start": "2026-01-05T09:00:00Z", "end": "2026-01-05T09:30:00Z"})
        thread.join(5)
        self.assertEqual(status, "denied")
        self.assertEqual(rig.google.writes(), [])

    def test_writes_are_refused_outright_while_the_plugin_is_off(self):
        rig = rig_on()
        rig.ok("POST", "/api/v1/plugins/calendar/disable")
        self.assertEqual(rig.err("GET", "/api/v1/calendar"), (409, "conflict"))
        self.assertNotIn("create_event", [s.name for s in rig.gate.specs()])
        self.assertEqual(rig.queue.list(), [])
        self.assertEqual(rig.google.writes(), [])

    def test_disconnect_forgets_the_tokens(self):
        rig = rig_on()
        self.assertFalse(rig.ok("POST", "/api/v1/calendar/disconnect", {})["calendar"]["connected"])
        self.assertFalse(rig.calendar.token_file.exists())


if __name__ == "__main__":
    unittest.main()
