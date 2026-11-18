"""Hermes-parity Phase 3, item 17: /journey (= /learning, /memory-graph).

Owner decision (Nov 17 2026): until the memory slice, /journey shows the memory log — the change log of
what the owner wrote into each bot's memory (bots/<id>/memory/changes.json, from the bot-settings slice).

Run:  python3 -m unittest tests.test_parity_learning -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.slash import SlashContext, registry


def run(rig, text, crew=True):
    ctx = SlashContext(agent=rig.agent, session_id="web", door="web", crew=rig.crew if crew else None)
    return registry().run(text, ctx)


class JourneyTests(unittest.TestCase):
    def test_with_no_changes_it_says_so_and_writes_nothing(self):
        rig = SettingsRig()
        before = sorted(str(p) for p in rig.dir.rglob("*"))
        reply = run(rig, "/journey")
        self.assertIn("No memory changes yet", reply.text)
        self.assertEqual((reply.data["view"], reply.data["count"], reply.data["memory_built"]),
                         ("memory_log", 0, False))
        self.assertEqual(sorted(str(p) for p in rig.dir.rglob("*")), before)          # nothing was written

    def test_it_shows_every_bots_memory_changes_newest_first(self):
        rig = SettingsRig()
        rig.bot("Wren", "drafts blog posts")
        files = rig.crew.files
        files.save_memory("wren", "Likes short posts.\n", by="node:n-1", by_name="Errin's PC")
        files.save_memory("chief", "Errin is in Berlin.\n", by="owner", by_name="terminal")
        files.save_topic("wren", "style", "Plain words.\n", by="owner", by_name="terminal")
        files.save_memory("wren", "Likes short posts.\nNo emoji.\n", by="owner", by_name="terminal")
        before = sorted(str(p) for p in rig.dir.rglob("*"))
        reply = run(rig, "/journey")
        rows = reply.data["changes"]
        self.assertEqual([(r["bot"], r["summary"]) for r in rows],
                         [("wren", "edited MEMORY.md"), ("wren", "created topic style"),
                          ("chief", "created MEMORY.md"), ("wren", "created MEMORY.md")])
        self.assertEqual(rows[0]["bot_name"], "Wren")
        self.assertEqual((rows[0]["added"], rows[0]["removed"]), (1, 0))
        self.assertIn("Memory log", reply.text)
        self.assertIn("Wren: edited MEMORY.md (+1 −0) · by terminal", reply.text)
        self.assertNotIn("diff", rows[0])                                   # the list stays short
        self.assertEqual(sorted(str(p) for p in rig.dir.rglob("*")), before)   # read only
        # aliases, a count, one bot, one change in full
        self.assertEqual(run(rig, "/learning list 2").data["count"], 2)
        self.assertEqual(run(rig, "/memory-graph 1").data["count"], 1)
        self.assertEqual({r["bot"] for r in run(rig, "/journey bot wren").data["changes"]}, {"wren"})
        self.assertEqual(run(rig, "/journey bot Wren 1").data["count"], 1)
        shown = run(rig, f"/journey show {rows[0]['id']}")
        self.assertIn("+No emoji.", shown.data["change"]["diff"])
        self.assertIn("+No emoji.", shown.text)

    def test_undo_shows_up_and_marks_the_change(self):
        rig = SettingsRig()
        files = rig.crew.files
        first = files.save_memory("chief", "one\n", by="owner")
        files.undo("chief", first["id"], by="owner", by_name="terminal")
        rows = run(rig, "/journey").data["changes"]
        self.assertEqual(rows[0]["undo_of"], first["id"])
        self.assertEqual(rows[1]["undone_by"], rows[0]["id"])
        self.assertIn(f"[undone by {rows[0]['id']}]", run(rig, "/journey").text)

    def test_it_works_from_a_door_without_a_crew_object(self):
        rig = SettingsRig()
        rig.crew.files.save_memory("chief", "note\n", by="owner")
        from unittest import mock
        with mock.patch.object(SlashContext, "home", property(lambda self: rig.dir)):
            reply = run(rig, "/journey", crew=False)
        self.assertEqual(reply.data["count"], 1)

    def test_edit_and_delete_are_for_learned_entries_and_say_how_to_change_memory_today(self):
        rig = SettingsRig()
        for text in ("/journey edit x", "/memory-graph delete 3"):
            reply = run(rig, text)
            self.assertTrue(reply.text.startswith("Learned entries need the memory slice"), text)
            self.assertIn("/memory/changes/<change>/undo", reply.text)
            self.assertEqual(reply.data["needs"], "Slice 4 (memory)")

    def test_bad_input_gets_the_usage(self):
        rig = SettingsRig()
        for text in ("/journey delete", "/journey show", "/journey bot", "/journey list 0", "/journey nonsense",
                     "/journey show c-00000000", "/journey bot ghost"):
            reply = run(rig, text)
            self.assertTrue("Usage" in reply.text or "There is no" in reply.text or "No bot" in reply.text, text)

    def test_it_is_in_the_palette(self):
        rig = SettingsRig()
        names = [c["name"] for c in rig.ok("GET", "/api/v1/slash")["commands"]]
        self.assertTrue({"/journey", "/learning", "/memory-graph"} <= set(names))

    def test_it_answers_through_the_api(self):
        rig = SettingsRig()
        rig.crew.files.save_memory("chief", "note\n", by="owner")
        out = rig.ok("POST", "/api/v1/slash", {"text": "/journey", "session_id": "web"})
        self.assertEqual(out["reply"]["data"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
