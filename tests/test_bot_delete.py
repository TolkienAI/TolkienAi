"""Bot delete: DELETE /api/v1/bots/<id> — the chief is undeletable, an unknown id is 404, a bot with an
open task is 409, and deleting a team bot removes it (and it is gone from GET /api/v1/bots after).

Run:  python3 -m unittest tests.test_bot_delete -v
"""

import unittest

from tests.test_bot_settings import SettingsRig


class BotDeleteTests(unittest.TestCase):
    def test_delete_a_team_bot_removes_it(self):
        rig = SettingsRig()
        rig.bot(name="Wren", role="drafts blog posts")
        before = rig.ok("GET", "/api/v1/bots")["bots"]
        self.assertIn("wren", [b["id"] for b in before])
        out = rig.ok("DELETE", "/api/v1/bots/wren")
        self.assertEqual(out["deleted"], "wren")
        after = rig.ok("GET", "/api/v1/bots")["bots"]
        self.assertNotIn("wren", [b["id"] for b in after])
        self.assertEqual(rig.err("GET", "/api/v1/bots/wren"), (404, "not_found"))

    def test_the_chief_cannot_be_deleted(self):
        rig = SettingsRig()
        self.assertEqual(rig.err("DELETE", "/api/v1/bots/chief"), (403, "forbidden"))
        rig.ok("GET", "/api/v1/bots/chief")                        # still there

    def test_unknown_bot_is_404(self):
        rig = SettingsRig()
        self.assertEqual(rig.err("DELETE", "/api/v1/bots/nobody"), (404, "not_found"))

    def test_a_bot_with_an_open_task_is_409(self):
        rig = SettingsRig(["an answer"])
        rig.bot(name="Wren", role="drafts blog posts")
        rig.crew.assign("draft a post", bot="wren", by="test-owner", door="test")
        self.assertEqual(rig.err("DELETE", "/api/v1/bots/wren"), (409, "conflict"))
        rig.ok("GET", "/api/v1/bots/wren")                         # still there: refusing the delete is the point

    def test_delete_is_audit_logged_without_content(self):
        rig = SettingsRig()
        rig.bot(name="Wren", role="drafts blog posts")
        rig.ok("DELETE", "/api/v1/bots/wren")
        events = [e for e in rig.events("bot_removed")]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["bot"], "wren")
        self.assertNotIn("soul", events[0])
        self.assertNotIn("memory", events[0])


if __name__ == "__main__":
    unittest.main()
