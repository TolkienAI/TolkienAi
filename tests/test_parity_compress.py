"""Hermes-parity Phase 3, item 16: /compress (= /compact).

Run:  python3 -m unittest tests.test_parity_compress -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.sessions import SessionError
from tolkienai.slash import SlashContext, registry


def chatted(n, extra_steps=()):
    rig = SettingsRig([f"answer {i}" for i in range(1, n + 1)] + list(extra_steps))
    for i in range(1, n + 1):
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": f"question {i}"})
    return rig


def slash(rig, text):
    return registry().run(text, SlashContext(agent=rig.agent, session_id="web", door="web", crew=rig.crew))


class CompressTests(unittest.TestCase):
    def test_the_earlier_part_becomes_one_summary_and_the_last_turns_stay(self):
        rig = chatted(6, ["- the owner asked six questions"])
        reply = slash(rig, "/compress here 2")
        self.assertTrue(reply.data["compressed"])
        msgs = rig.agent.sessions.get("web")["messages"]
        self.assertEqual([m["text"] for m in msgs[1:]], ["question 5", "answer 5", "question 6", "answer 6"])
        self.assertEqual((msgs[0]["role"], msgs[0]["kind"]), ("user", "summary"))
        self.assertIn("the owner asked six questions", msgs[0]["text"])
        sent = rig.brain.seen[-1]
        self.assertEqual((sent["system"], sent["tools"], len(sent["texts"])),
                          ("You are TolkienAI, a personal AI assistant.", [], 1))   # private: only this
        self.assertIn("OWNER: question 1", sent["texts"][0])
        self.assertNotIn("question 5", sent["texts"][0])
        kept = rig.agent.sessions.get("web")["compressions"][-1]
        self.assertEqual((kept["replaced"], kept["messages"][0]["text"]), (8, "question 1"))
        self.assertIn("session_compressed", [r["event"] for r in rig.events()])

    def test_preview_changes_nothing_and_sends_nothing(self):
        rig = chatted(6)
        calls = rig.brain.calls
        reply = slash(rig, "/compact here 3 --dry-run")
        self.assertEqual((reply.data["messages_replaced"], reply.data["preview"]), (6, True))
        self.assertIn("Nothing was sent or changed", reply.text)
        self.assertEqual((rig.brain.calls, len(rig.agent.sessions.get("web")["messages"])), (calls, 12))

    def test_focus_is_passed_to_the_summary(self):
        rig = chatted(6, ["- budget: 2000"])
        reply = slash(rig, "/compress focus the moving budget")
        self.assertEqual(reply.data["focus"], "the moving budget")
        self.assertIn("Focus on what matters for: the moving budget", rig.brain.seen[-1]["texts"][0])
        self.assertTrue(slash(rig, "/compress focus x --preview").data["preview"])

    def test_too_little_to_compress_and_bad_options(self):
        rig = chatted(3)
        self.assertIn("Nothing to compress", slash(rig, "/compress").text)
        self.assertIn("Usage", slash(rig, "/compress sideways").text)
        self.assertIn("Usage", slash(rig, "/compress focus").text)

    def test_a_failed_summary_changes_nothing(self):
        rig = chatted(6, [""])
        self.assertIn("did not give a usable summary", slash(rig, "/compress").text)
        self.assertEqual(len(rig.agent.sessions.get("web")["messages"]), 12)

    def test_a_conversation_that_changed_meanwhile_is_not_overwritten(self):
        rig = chatted(6)
        with self.assertRaises(SessionError):
            rig.agent.sessions.compress("web", upto=4, summary="x", expected=99, note={})
        self.assertEqual(len(rig.agent.sessions.get("web")["messages"]), 12)


if __name__ == "__main__":
    unittest.main()
