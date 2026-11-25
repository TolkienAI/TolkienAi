"""Stream A, item #2 (per-conversation notes) and item #4 (standing preferences for
every bot): facts kept for one chat only, and one preference text folded into every bot's private-door
system prompt.

Run:  python3 -m unittest tests.test_parity_notes_prefs -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.prompts import conversation_notes_prompt, standing_preferences_prompt
from tolkienai.sessions import notes_block


class ConversationNotesPromptTests(unittest.TestCase):
    def test_empty_notes_add_nothing(self):
        self.assertEqual(conversation_notes_prompt("Errin", ""), "")
        self.assertEqual(notes_block([]), "")

    def test_notes_render_newest_last(self):
        block = notes_block([{"text": "older"}, {"text": "newer"}])
        self.assertEqual(block, "- older\n- newer")

    def test_notes_block_cuts_to_fit(self):
        items = [{"text": f"note {i}"} for i in range(20)]
        block = notes_block(items, limit_chars=20)
        self.assertLessEqual(len(block), 20)
        self.assertTrue(block.endswith("note 19"))

    def test_prompt_wraps_the_block(self):
        text = conversation_notes_prompt("Errin", "- a fact")
        self.assertIn("Errin", text)
        self.assertIn("this conversation only", text)
        self.assertIn("- a fact", text)


class StandingPreferencesPromptTests(unittest.TestCase):
    def test_empty_text_adds_nothing(self):
        self.assertEqual(standing_preferences_prompt("Errin", ""), "")
        self.assertEqual(standing_preferences_prompt("Errin", "   "), "")

    def test_prompt_names_the_owner_and_carries_the_text(self):
        text = standing_preferences_prompt("Errin", "always use metric units")
        self.assertIn("Errin", text)
        self.assertIn("always use metric units", text)
        self.assertIn("every bot", text)


class ConversationNotesApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig(["an answer"])
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})     # creates the session

    def test_add_list_and_prune_a_note(self):
        added = self.rig.ok("POST", "/api/v1/sessions/s1/notes", {"text": "the client prefers email over calls"})
        self.assertTrue(added["note"]["id"].startswith("cn-"))
        self.assertEqual(added["note"]["text"], "the client prefers email over calls")
        listed = self.rig.ok("GET", "/api/v1/sessions/s1/notes")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["notes"][0]["id"], added["note"]["id"])
        pruned = self.rig.ok("DELETE", f"/api/v1/sessions/s1/notes/{added['note']['id']}")
        self.assertEqual(pruned["pruned"], added["note"]["id"])
        self.assertEqual(self.rig.ok("GET", "/api/v1/sessions/s1/notes")["count"], 0)

    def test_a_note_is_scoped_to_its_own_conversation_only(self):
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "s2", "text": "hi"})
        self.rig.ok("POST", "/api/v1/sessions/s1/notes", {"text": "only for s1"})
        self.assertEqual(self.rig.ok("GET", "/api/v1/sessions/s2/notes")["count"], 0)

    def test_notes_reach_the_system_prompt_on_a_private_door(self):
        self.rig.ok("POST", "/api/v1/sessions/s1/notes", {"text": "call them Captain"})
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi again"})
        self.assertIn("call them Captain", self.rig.brain.seen[-1]["system"])

    def test_rejects_too_short_too_long_and_duplicate_notes(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/sessions/s1/notes", {"text": "hi"}), (400, "bad_request"))
        self.assertEqual(self.rig.err("POST", "/api/v1/sessions/s1/notes", {"text": "x" * 501}), (400, "bad_request"))
        self.rig.ok("POST", "/api/v1/sessions/s1/notes", {"text": "a repeatable fact"})
        self.assertEqual(self.rig.err("POST", "/api/v1/sessions/s1/notes", {"text": "a repeatable fact"}),
                         (400, "bad_request"))

    def test_notes_cannot_smuggle_chat_message_fields(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/sessions/s1/notes",
                                      {"text": "fine", "transcript": ["x"]}), (400, "bad_request"))

    def test_an_unused_session_id_simply_has_no_notes_yet(self):
        self.assertEqual(self.rig.ok("GET", "/api/v1/sessions/never-used/notes"), {"ok": True, "notes": [], "count": 0})


class StandingPreferencesApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig(["an answer"])

    def test_default_is_empty_and_in_the_settings_index(self):
        got = self.rig.ok("GET", "/api/v1/settings/standing-preferences")
        self.assertEqual(got["standing_preferences"]["text"], "")
        self.assertIn("standing_preferences", self.rig.ok("GET", "/api/v1/settings")["sections"])

    def test_owner_can_set_it_and_it_is_in_force_without_a_restart(self):
        saved = self.rig.ok("PUT", "/api/v1/settings/standing-preferences", {"text": "prefer concise replies"})
        self.assertEqual(saved["standing_preferences"]["text"], "prefer concise replies")
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        self.assertIn("prefer concise replies", self.rig.brain.seen[-1]["system"])

    def test_too_long_is_rejected(self):
        self.assertEqual(self.rig.err("PUT", "/api/v1/settings/standing-preferences", {"text": "x" * 2001}),
                         (400, "bad_request"))

    def test_a_viewer_cannot_change_it(self):
        self.rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(self.rig.err("PUT", "/api/v1/settings/standing-preferences", {"text": "nope"}),
                         (403, "forbidden"))


class NotesMemberAccessTests(unittest.TestCase):
    """F1 follow-up: a team member's device is owner-linked data's default deny, same as any other
    route not on the member allowlist (see _member_gate in web/app.py)."""

    def test_a_team_members_device_is_refused_on_conversation_notes(self):
        from tests.test_team_bots import TeamRig
        rig = TeamRig()
        alice = rig.member("Alice")
        self.assertEqual(rig.err("GET", "/api/v1/sessions/s1/notes", token=alice.token), (403, "forbidden"))
        self.assertEqual(rig.err("POST", "/api/v1/sessions/s1/notes", {"text": "a repeatable fact"},
                                 token=alice.token), (403, "forbidden"))


class NotesAndPreferencesStayOffPublicDoors(unittest.TestCase):
    """F1 follow-up: conversation notes and standing preferences are owner-linked data, gated to
    private doors only in agent.py; a guest on a public door (Discord, say) never sees either."""

    def test_notes_and_preferences_never_reach_a_bot_on_a_public_channel(self):
        from tests.test_parity_discord import GUEST, GUEST_DM, door_rig
        rig = door_rig()
        rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        rig.ok("POST", "/api/v1/sessions/s1/notes", {"text": "call them Captain"})
        rig.ok("PUT", "/api/v1/settings/standing-preferences", {"text": "prefer concise replies"})
        rig.discord.post(GUEST_DM, GUEST, "hello")
        rig.door.poll_once()
        seen = rig.brain.seen[-1]["system"]
        self.assertNotIn("Captain", seen)
        self.assertNotIn("concise", seen)


if __name__ == "__main__":
    unittest.main()
