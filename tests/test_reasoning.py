"""#0 "Reasoning levels": how hard a brain thinks before it answers. Four layers, closest-to-the-turn
wins -- a conversation's own override, then a bot's own setting, then the owner's global default; a
crew task's own level narrows a bot's own setting the same way. `fast` means "answer quickly",
separate from (and on top of) whatever level says.

Run:  python3 -m unittest tests.test_reasoning -v
"""

import unittest

from tests.test_bot_settings import SettingsRig


class ReasoningLevelTests(unittest.TestCase):
    def test_nothing_set_anywhere_resolves_to_medium(self):
        rig = SettingsRig(["an answer"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        self.assertEqual(rig.brain.seen[-1]["reasoning"], "medium")
        self.assertFalse(rig.brain.seen[-1]["fast"])

    def test_a_bots_own_level_is_used_with_no_session_or_task_override(self):
        rig = SettingsRig(["an answer"])
        bot = rig.bot(name="Wren")
        rig.crew.edit_bot(bot["id"], {"reasoning_level": "high"}, by="test-owner")
        rig.do("write something", bot=bot["id"])
        self.assertEqual(rig.brain.seen[-1]["reasoning"], "high")

    def test_a_sessions_level_overrides_the_owner_default(self):
        rig = SettingsRig(["first", "second"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})          # creates the session
        rig.ok("PUT", "/api/v1/sessions/s1/reasoning", {"level": "high"})
        rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi again"})
        self.assertEqual(rig.brain.seen[-1]["reasoning"], "high")

    def test_a_tasks_own_level_overrides_the_bots_own_default(self):
        rig = SettingsRig(["an answer"])
        bot = rig.bot(name="Wren")
        rig.crew.edit_bot(bot["id"], {"reasoning_level": "low"}, by="test-owner")
        rig.do("write something", bot=bot["id"], reasoning_level="high")
        self.assertEqual(rig.brain.seen[-1]["reasoning"], "high")

    def test_fast_mode_from_a_session_reaches_the_brains_send_call(self):
        rig = SettingsRig(["first", "second"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})          # creates the session
        rig.ok("PUT", "/api/v1/sessions/s1/reasoning", {"fast_mode": True})
        rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi again"})
        self.assertTrue(rig.brain.seen[-1]["fast"])


if __name__ == "__main__":
    unittest.main()
