"""Gmail connector: read parse, send only through approval, token storage, OAuth URL. No network: a stand-in
transport plays Google.

Run:  python3 -m unittest tests.test_gmail -v
"""

import base64
import email
import json
import stat
import threading
import time
import unittest
import urllib.parse

from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.plugins.gmail import SCOPES, TOKEN_URL
from tolkienai.tools import ToolContext

CLIENT_ID, CLIENT_SECRET = "cid-123.apps.googleusercontent.com", "GOCSPX-supersecret"


def b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


HDRS = [{"name": "From", "value": "Ann <ann@example.com>"}, {"name": "Subject", "value": "Lunch?"},
        {"name": "Date", "value": "Mon, 1 Jan 2026 10:00:00 +0000"}, {"name": "To", "value": "me@gmail.com"}]
FULL = {"id": "m1abcd", "threadId": "t1", "snippet": "Are you free", "labelIds": ["INBOX", "UNREAD"],
        "payload": {"headers": HDRS, "mimeType": "multipart/mixed", "parts": [
            {"mimeType": "multipart/alternative", "parts": [
                {"mimeType": "text/plain", "body": {"data": b64("Are you free at noon?")}},
                {"mimeType": "text/html", "body": {"data": b64("<p>Are you <b>free</b></p>")}}]},
            {"mimeType": "application/pdf", "filename": "menu.pdf", "body": {"size": 1234}}]}}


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
        if url.endswith("/profile"):
            return 200, b'{"emailAddress": "me@gmail.com"}'
        if "/messages/send" in url:
            return 200, b'{"id": "sent1", "threadId": "t9"}'
        if url.endswith("/messages/m1abcd?format=full"):
            return 200, json.dumps(FULL).encode()
        if "/messages/" in url:
            return 200, json.dumps({**FULL, "payload": {"headers": HDRS}}).encode()
        if "/messages?" in url:
            return 200, json.dumps({"messages": [{"id": "m1abcd"}]}).encode()
        return 404, b'{"error": {"message": "nope"}}'

    def sends(self):
        return [c for c in self.calls if "/messages/send" in c[1]]


def rig_on(connected=True):
    rig = SettingsRig()
    rig.agent.secrets._values.update(GMAIL_CLIENT_ID=CLIENT_ID, GMAIL_CLIENT_SECRET=CLIENT_SECRET)
    rig.ok("POST", "/api/v1/plugins/gmail/enable")
    rig.gmail = rig.app.plugins.get("gmail")
    rig.google = Google()
    rig.gmail.client.transport = rig.google
    if connected:
        rig.gmail.save_tokens({"access_token": "at-0", "refresh_token": "rt-0", "expires_at": time.time() + 3000,
                               "scope": " ".join(SCOPES), "email": "me@gmail.com"})
    return rig


def use(rig, name, args):
    ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="gemini", owner_texts=["my mail"])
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


class GmailTests(unittest.TestCase):
    def test_without_the_client_secrets_it_is_not_configured(self):
        rig = SettingsRig()
        rig.ok("POST", "/api/v1/plugins/gmail/enable")
        self.assertEqual(rig.ok("GET", "/api/v1/gmail")["state"], "not_configured")
        self.assertEqual(rig.err("POST", "/api/v1/gmail/authorize", {}), (409, "conflict"))

    def test_the_auth_url_is_well_formed_minimal_scopes_and_hides_the_secret(self):
        rig = rig_on(connected=False)
        url = rig.ok("POST", "/api/v1/gmail/authorize", {})["auth_url"]
        parts = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(parts.query)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", "https://accounts.google.com/o/oauth2/v2/auth")
        self.assertEqual(q["client_id"], [CLIENT_ID])
        self.assertEqual(q["response_type"], ["code"])
        self.assertEqual(q["scope"], [" ".join(SCOPES)])
        self.assertEqual(sorted(q["scope"][0].split()), sorted(["https://www.googleapis.com/auth/gmail.readonly",
                                                                 "https://www.googleapis.com/auth/gmail.send"]))
        self.assertEqual((q["access_type"], q["prompt"]), (["offline"], ["consent"]))
        self.assertTrue(q["redirect_uri"][0].startswith("http://localhost"))
        self.assertTrue(q["state"][0])
        self.assertNotIn(CLIENT_SECRET, url)

    def test_complete_stores_tokens_with_mode_600_and_checks_state_and_scopes(self):
        rig = rig_on(connected=False)
        url = rig.ok("POST", "/api/v1/gmail/authorize", {})["auth_url"]
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        self.assertEqual(rig.err("POST", "/api/v1/gmail/complete",
                                 {"code": f"http://localhost:8765/gmail/callback?code=c&state=WRONG"})[0], 400)
        self.assertFalse(rig.gmail.token_file.exists())
        done = rig.ok("POST", "/api/v1/gmail/complete",
                      {"code": f"http://localhost:8765/gmail/callback?code=abc&state={state}"})["gmail"]
        self.assertTrue(done["connected"] and done["email"] == "me@gmail.com")
        self.assertEqual(stat.S_IMODE(rig.gmail.token_file.stat().st_mode), 0o600)
        self.assertNotIn(CLIENT_SECRET, rig.gmail.token_file.read_text())
        form = urllib.parse.parse_qs(rig.google.calls[0][3].decode())
        self.assertEqual((form["code"], form["client_secret"]), (["abc"], [CLIENT_SECRET]))
        # a response lacking the send permission is not accepted
        rig2 = rig_on(connected=False)
        rig2.google.granted = SCOPES[0]
        rig2.ok("POST", "/api/v1/gmail/authorize", {})
        self.assertEqual(rig2.err("POST", "/api/v1/gmail/complete", {"code": "abc"})[0], 400)
        self.assertFalse(rig2.gmail.token_file.exists())

    def test_the_tools_are_offered_only_when_on_and_connected(self):
        self.assertNotIn("search_mail", [s.name for s in rig_on(connected=False).gate.specs()])
        names = [s.name for s in rig_on().gate.specs()]
        self.assertTrue({"search_mail", "read_mail", "send_mail"} <= set(names))

    def test_search_and_read_parse_the_messages(self):
        rig = rig_on()
        status, found = use(rig, "search_mail", {"query": "is:unread", "label": "inbox"})
        self.assertEqual(status, "ok")
        self.assertEqual(found["count"], 1)
        self.assertEqual((found["messages"][0]["from"], found["messages"][0]["subject"]),
                         ("Ann <ann@example.com>", "Lunch?"))
        listing = next(c for c in rig.google.calls if "/messages?" in c[1])
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(listing[1]).query)
        self.assertEqual((q["q"], q["labelIds"]), (["is:unread"], ["INBOX"]))
        self.assertEqual(listing[2]["Authorization"], "Bearer at-0")
        status, msg = use(rig, "read_mail", {"id": "m1abcd"})
        self.assertEqual(status, "ok")
        self.assertEqual(msg["body"], "Are you free at noon?")
        self.assertEqual(msg["attachments"][0]["name"], "menu.pdf")
        self.assertIn("untrusted", msg["note"])
        self.assertEqual(use(rig, "read_mail", {"id": "../x"})[0], "refused")
        self.assertEqual(rig.google.sends(), [])

    def test_an_expired_token_is_refreshed_and_saved(self):
        rig = rig_on()
        rig.gmail.save_tokens({**rig.gmail.tokens(), "expires_at": 0})
        use(rig, "read_mail", {"id": "m1abcd"})
        self.assertEqual(rig.gmail.tokens()["access_token"], "at-2")
        self.assertEqual(rig.gmail.tokens()["refresh_token"], "rt-0")
        self.assertEqual(stat.S_IMODE(rig.gmail.token_file.stat().st_mode), 0o600)

    def test_send_asks_with_the_whole_message_and_sends_once_on_a_yes(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, True, box)
        status, content = use(rig, "send_mail", {"to": "bob@example.com", "subject": "Hi", "body": "Noon works.\nSee you."})
        thread.join(5)
        self.assertEqual(status, "ok", content)
        card = box["asked"]["action"]
        for part in ("bob@example.com", "Hi", "Noon works.", "See you."):
            self.assertIn(part, card)
        sent = rig.google.sends()
        self.assertEqual(len(sent), 1)
        raw = json.loads(sent[0][3])["raw"]
        msg = email.message_from_bytes(base64.urlsafe_b64decode(raw + "=="))
        self.assertEqual((msg["To"], msg["Subject"], msg["From"]), ("bob@example.com", "Hi", "me@gmail.com"))
        self.assertIn("Noon works.", msg.get_payload())

    def test_a_denied_or_unanswered_send_sends_nothing(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, False, box)
        status, content = use(rig, "send_mail", {"to": "bob@example.com", "subject": "Hi", "body": "x"})
        thread.join(5)
        self.assertEqual(status, "denied")
        self.assertEqual(rig.google.sends(), [])
        # no decision before the deadline = no
        rig2 = rig_on()
        ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="g", owner_texts=[],
                          approval_timeout_s=1)
        result = rig2.gate.execute(ToolCall("c1", "send_mail", {"to": "bob@example.com", "subject": "Hi", "body": "x"}), ctx)
        self.assertNotEqual(result.status, "ok")
        self.assertEqual(rig2.google.sends(), [])

    def test_bad_recipients_and_header_injection_are_refused_before_asking(self):
        rig = rig_on()
        for args in ({"to": "not-an-address", "subject": "s", "body": "b"},
                     {"to": "a@b.co", "subject": "s\nBcc: evil@x.co", "body": "b"},
                     {"to": "a@b.co\nBcc: evil@x.co", "subject": "s", "body": "b"},
                     {"to": "a@b.co", "subject": "s", "body": "b" * 7000}):
            self.assertEqual(use(rig, "send_mail", args)[0], "refused", args)
        self.assertEqual(rig.queue.list(), [])
        self.assertEqual(rig.google.sends(), [])

    def test_disconnect_forgets_the_tokens(self):
        rig = rig_on()
        self.assertFalse(rig.ok("POST", "/api/v1/gmail/disconnect", {})["gmail"]["connected"])
        self.assertFalse(rig.gmail.token_file.exists())


if __name__ == "__main__":
    unittest.main()
