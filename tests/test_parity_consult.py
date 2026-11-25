"""Stream A, item #1: consult-only teammate advice -- a bot answers a question with
no task created, no assignment, no `waiting` state, and nothing written into any conversation.

Run:  python3 -m unittest tests.test_parity_consult -v
"""

import unittest

from tests.test_crew import CrewRig
from tolkienai.crew import CrewError


class ConsultTests(unittest.TestCase):
    def test_consult_returns_the_answer_and_queues_no_task(self):
        rig = CrewRig(["Ship it Monday — fewer people check email on a Wednesday."])
        bot = rig.bot(name="Wren", role="marketing advice")
        answer = rig.crew.consult(bot["id"], "Monday or Wednesday for the launch post?",
                                  by="test-owner", door="test")
        self.assertEqual(answer["bot"], bot["id"])
        self.assertIn("Monday", answer["answer"])
        self.assertEqual(rig.crew.tasks.list(), [])        # nothing was queued

    def test_consult_leaves_no_session_behind(self):
        rig = CrewRig(["sure, go ahead"])
        bot = rig.bot()
        rig.crew.consult(bot["id"], "quick gut check?", by="test-owner", door="test")
        self.assertEqual([s for s in rig.agent.sessions.list(domain="private") if "consult" in s["id"]], [])

    def test_empty_question_is_refused(self):
        rig = CrewRig()
        bot = rig.bot()
        with self.assertRaises(CrewError):
            rig.crew.consult(bot["id"], "   ", by="test-owner", door="test")

    def test_too_long_question_is_refused(self):
        rig = CrewRig()
        bot = rig.bot()
        with self.assertRaises(CrewError):
            rig.crew.consult(bot["id"], "x" * 4001, by="test-owner", door="test")

    def test_unknown_bot_is_refused(self):
        rig = CrewRig()
        with self.assertRaises(Exception):
            rig.crew.consult("no-such-bot", "advice?", by="test-owner", door="test")

    def test_consult_runs_with_no_tools_offered(self):
        rig = CrewRig(["answered"])
        bot = rig.bot(tools=["web_search"])
        rig.crew.consult(bot["id"], "what's the weather angle on this?", by="test-owner", door="test")
        self.assertEqual(rig.brain.seen[-1]["tools"], [])

    def test_consult_is_refused_the_door_a_bot_does_not_take_work_through(self):
        rig = CrewRig()
        bot = rig.bot()
        rig.crew.files.save_settings(bot["id"], {"access": {"doors": {"app": False}}})
        with self.assertRaises(CrewError):
            rig.crew.consult(bot["id"], "advice?", by="test-owner", door="app")


class ConsultApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = CrewRig(["Here is my advice."])
        self.rig.pair("Pixel", platform="android")

    def test_consult_over_the_api_queues_no_task(self):
        rig = self.rig
        rig.bot()
        sent = rig.call("POST", "/api/v1/bots/wren/consult", {"question": "what do you think?"})
        self.assertEqual(sent.status, 200)
        body = sent.json()
        self.assertEqual(set(body), {"ok", "consulted"})
        self.assertEqual(body["consulted"]["bot"], "wren")
        self.assertIn("advice", body["consulted"]["answer"])
        self.assertEqual(rig.call("GET", "/api/v1/bots/wren").json()["tasks"], [])

    def test_empty_question_is_400(self):
        rig = self.rig
        rig.bot()
        resp = rig.call("POST", "/api/v1/bots/wren/consult", {"question": "  "})
        self.assertEqual(resp.status, 400)

    def test_unknown_bot_is_404(self):
        resp = self.rig.call("POST", "/api/v1/bots/nobody/consult", {"question": "advice?"})
        self.assertEqual(resp.status, 404)


class ConsultMemberAccessTests(unittest.TestCase):
    """F1 follow-up: consult is not on the team-member route allowlist, so a member's device is
    refused by default (see _member_gate in web/app.py), same as any other owner-only route."""

    def test_a_team_members_device_is_refused_on_consult(self):
        from tests.test_team_bots import TeamRig
        rig = TeamRig()
        rig.bot()
        alice = rig.member("Alice")
        refused = rig.err("POST", "/api/v1/bots/wren/consult", {"question": "what do you think?"},
                          token=alice.token)
        self.assertEqual(refused, (403, "forbidden"))


if __name__ == "__main__":
    unittest.main()
