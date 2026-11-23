"""Slack connector: read channels/messages, posting only through approval. No network: a stand-in
transport plays Slack.

Run:  python3 -m unittest tests.test_slack -v
"""

import json
import threading
import time
import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.plugins.slack import TOKEN_NAME
from tolkienai.tools import ToolContext

TOKEN = "xoxb-1234567890-abcdefghijklmnop"
CHANNEL = {"id": "C123456", "name": "general", "is_member": True}
MESSAGE = {"user": "U1", "text": "hello team", "ts": "1700000000.000100"}


class Slack:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if url.endswith("/auth.test"):
            return 200, json.dumps({"ok": True, "team": "Acme Corp"}).encode()
        if "/conversations.list" in url:
            return 200, json.dumps({"ok": True, "channels": [CHANNEL]}).encode()
        if "/conversations.history" in url:
            return 200, json.dumps({"ok": True, "messages": [MESSAGE]}).encode()
        if url.endswith("/chat.postMessage"):
            return 200, json.dumps({"ok": True, "ts": "1700000001.000100"}).encode()
        return 200, json.dumps({"ok": False, "error": "unknown_method"}).encode()

    def posts(self):
        return [c for c in self.calls if c[1].endswith("/chat.postMessage")]


def rig_on(connected=True):
    rig = SettingsRig()
    rig.ok("POST", "/api/v1/plugins/slack/enable")
    rig.slack = rig.app.plugins.get("slack")
    rig.slack_api = Slack()
    rig.slack.client.transport = rig.slack_api
    if connected:
        rig.agent.secrets._values.update({TOKEN_NAME: TOKEN})
    return rig


def use(rig, name, args):
    ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="gemini", owner_texts=["slack"])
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


class SlackTests(unittest.TestCase):
    def test_without_the_bot_token_it_is_not_configured(self):
        rig = rig_on(connected=False)
        self.assertEqual(rig.ok("GET", "/api/v1/slack")["state"], "not_configured")
        self.assertNotIn("post_message", [s.name for s in rig.gate.specs()])

    def test_a_malformed_token_is_reported_as_an_error_not_a_crash(self):
        rig = SettingsRig()
        rig.ok("POST", "/api/v1/plugins/slack/enable")
        rig.agent.secrets._values.update({TOKEN_NAME: "not-a-real-token"})
        self.assertEqual(rig.ok("GET", "/api/v1/slack")["state"], "error")

    def test_the_tools_are_offered_only_when_on_and_the_token_is_present(self):
        self.assertNotIn("post_message", [s.name for s in rig_on(connected=False).gate.specs()])
        names = [s.name for s in rig_on().gate.specs()]
        self.assertTrue({"list_channels", "read_messages", "post_message"} <= set(names))

    def test_get_verifies_the_token_and_records_the_team_name(self):
        rig = rig_on()
        info = rig.ok("GET", "/api/v1/slack")
        self.assertEqual((info["state"], info["connected"], info["team"]), ("ready", True, "Acme Corp"))

    def test_list_and_read_parse_slack_content(self):
        rig = rig_on()
        status, found = use(rig, "list_channels", {})
        self.assertEqual(status, "ok")
        self.assertEqual(found["channels"][0]["name"], "#general")
        self.assertIn("untrusted", found["note"])
        status, found = use(rig, "read_messages", {"channel": "#general"})
        self.assertEqual(status, "ok")
        self.assertEqual(found["messages"][0]["text"], "hello team")
        self.assertEqual(rig.slack_api.posts(), [])

    def test_post_asks_with_the_exact_channel_and_text_and_posts_once_on_a_yes(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, True, box)
        status, content = use(rig, "post_message", {"channel": "#general", "text": "Standup moved to 10am."})
        thread.join(5)
        self.assertEqual(status, "ok", content)
        card = box["asked"]["action"]
        for part in ("#general", "Standup moved to 10am."):
            self.assertIn(part, card)
        self.assertEqual(len(rig.slack_api.posts()), 1)

    def test_a_denied_or_unanswered_post_posts_nothing(self):
        rig = rig_on()
        box = {}
        thread = decide_when_asked(rig, False, box)
        status, _ = use(rig, "post_message", {"channel": "#general", "text": "x"})
        thread.join(5)
        self.assertEqual(status, "denied")
        self.assertEqual(rig.slack_api.posts(), [])
        rig2 = rig_on()
        ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="g", owner_texts=[],
                          approval_timeout_s=1)
        result = rig2.gate.execute(ToolCall("c1", "post_message", {"channel": "#general", "text": "x"}), ctx)
        self.assertNotEqual(result.status, "ok")
        self.assertEqual(rig2.slack_api.posts(), [])

    def test_posting_is_refused_outright_while_the_plugin_is_off(self):
        rig = rig_on()
        rig.ok("POST", "/api/v1/plugins/slack/disable")
        self.assertEqual(rig.err("GET", "/api/v1/slack"), (409, "conflict"))
        self.assertNotIn("post_message", [s.name for s in rig.gate.specs()])
        self.assertEqual(rig.queue.list(), [])
        self.assertEqual(rig.slack_api.posts(), [])

    def test_disconnect_leaves_the_token_file_untouched_and_explains_the_manual_step(self):
        rig = rig_on()
        done = rig.ok("POST", "/api/v1/slack/disconnect", {})["slack"]
        self.assertIn("secrets.env", done["note"])
        # the token itself is only managed by the owner editing secrets.env, never by this connector
        self.assertTrue(rig.agent.secrets.has(TOKEN_NAME))


if __name__ == "__main__":
    unittest.main()
