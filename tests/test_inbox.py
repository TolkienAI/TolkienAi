"""The B2 Inbox contract (lin-contracts-dec11, piece 2): GET /api/v1/inbox, the owner's single
at-a-glance list -- open approvals (needs_you), tasks running/queued (working), finished tasks not yet
opened (to_review, keyed off the new `seen_at` task field), and the existing routines list (routines).

Run:  python3 -m unittest tests.test_inbox -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.crew import tasks as T


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.bot = self.rig.bot("Wren", "drafts blog posts", tools="files")

    def test_empty_inbox_has_the_whole_shape(self):
        got = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual(set(got), {"ok", "needs_you", "working", "to_review", "routines"})
        self.assertEqual((got["needs_you"], got["working"], got["to_review"], got["routines"]), ([], [], [], []))

    def test_open_approval_shows_in_needs_you(self):
        req = self.rig.queue.request(kind="run_command", action="rm -rf /tmp/x", why="not on the allowlist")
        got = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual([a["id"] for a in got["needs_you"]], [req["id"]])
        self.assertEqual(got["needs_you"][0]["action"], "rm -rf /tmp/x")

    def test_decided_approval_does_not_show(self):
        req = self.rig.queue.request(kind="run_command", action="ls", why="not on the allowlist")
        self.rig.queue.decide(req["id"], True, by="test-owner", note="")
        got = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual(got["needs_you"], [])

    def test_running_and_queued_tasks_show_in_working(self):
        task = self.rig.crew.tasks.add(bot=self.bot, text="draft a post", by="owner")
        got = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual([t["id"] for t in got["working"]], [task["id"]])
        self.assertEqual(got["working"][0]["status"], T.QUEUED)
        self.rig.crew.tasks.claim(task_id=task["id"])
        got = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual(got["working"][0]["status"], T.RUNNING)

    def test_finished_unseen_task_shows_in_to_review_until_the_bot_page_is_read(self):
        task = self.rig.crew.tasks.add(bot=self.bot, text="draft a post", by="owner")
        self.rig.crew.tasks.claim(task_id=task["id"])
        self.rig.crew.tasks.finish(task["id"], T.DONE, result="Here is the draft.")

        got = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual([t["id"] for t in got["to_review"]], [task["id"]])
        self.assertIsNone(got["to_review"][0]["seen_at"])

        self.rig.ok("GET", "/api/v1/bots/wren")                 # reading the bot's own history opens it
        again = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual(again["to_review"], [])

    def test_failed_task_does_not_show_in_to_review(self):
        task = self.rig.crew.tasks.add(bot=self.bot, text="draft a post", by="owner")
        self.rig.crew.tasks.claim(task_id=task["id"])
        self.rig.crew.tasks.finish(task["id"], T.FAILED, error="brain timed out")
        got = self.rig.ok("GET", "/api/v1/inbox")
        self.assertEqual(got["to_review"], [])

    def test_routines_reuse_the_existing_list(self):
        self.rig.ok("POST", "/api/v1/routines", {"bot": "wren", "text": "check the inbox",
                                                   "schedule": {"kind": "daily", "at": "09:00"}})
        got = self.rig.ok("GET", "/api/v1/inbox")
        direct = self.rig.ok("GET", "/api/v1/routines")
        self.assertEqual(got["routines"], direct["routines"])

    def test_chat_capability_is_enough_approvals_is_not_required(self):
        self.rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(self.rig.call("GET", "/api/v1/inbox").status, 200)

    def test_capability_without_chat_is_refused(self):
        self.rig.pair("Guest", capabilities=["status"])
        self.assertEqual(self.rig.err("GET", "/api/v1/inbox"), (403, "forbidden"))


if __name__ == "__main__":
    unittest.main()
