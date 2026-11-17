"""Hermes-parity Phase 3, item 17: /journey (= /learning, /memory-graph) — a stub until the memory slice.

Run:  python3 -m unittest tests.test_parity_learning -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.slash import SlashContext, registry


class JourneyTests(unittest.TestCase):
    def test_it_says_memory_is_not_built_and_invents_nothing(self):
        rig = SettingsRig()
        before = sorted(str(p) for p in rig.dir.rglob("*"))
        for text in ("/journey", "/learning list", "/memory-graph delete 3", "/journey edit x"):
            reply = registry().run(text, SlashContext(agent=rig.agent, session_id="web", door="web"))
            self.assertTrue(reply.text.startswith("Memory is not built yet"), text)
            self.assertEqual((reply.data["memory_built"], reply.data["needs"]), (False, "Slice 4 (memory)"))
        reply = registry().run("/journey delete", SlashContext(agent=rig.agent, session_id="web", door="web"))
        self.assertIn("Usage", reply.text)
        self.assertEqual(sorted(str(p) for p in rig.dir.rglob("*")), before)          # nothing was written

    def test_it_is_in_the_palette(self):
        rig = SettingsRig()
        names = [c["name"] for c in rig.ok("GET", "/api/v1/slash")["commands"]]
        self.assertTrue({"/journey", "/learning", "/memory-graph"} <= set(names))


if __name__ == "__main__":
    unittest.main()
