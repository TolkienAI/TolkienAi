"""#53 interactive tools: the walkthrough flag gates new-bot tool defaults, is one-way, and the new
network-discovery allowlist form matches.

Run:  python3 -m unittest tests.test_walkthrough_and_defaults -v
"""

import unittest

from tests.test_bot_settings import SettingsRig


class WalkthroughTests(unittest.TestCase):
    def test_default_is_not_completed_and_new_bots_are_chat_only(self):
        rig = SettingsRig()
        out = rig.ok("GET", "/api/v1/settings/walkthrough")
        self.assertEqual(out["walkthrough"]["completed"], False)
        bot = rig.bot(name="Wren", role="drafts blog posts")
        self.assertEqual(bot["tools"], [])

    def test_completing_it_turns_on_basic_abilities_for_new_bots(self):
        rig = SettingsRig()
        rig.ok("PUT", "/api/v1/settings/walkthrough", {"completed": True})
        self.assertEqual(rig.ok("GET", "/api/v1/settings/walkthrough")["walkthrough"]["completed"], True)
        bot = rig.bot(name="Wren", role="drafts blog posts")
        self.assertTrue(bot["tools"])            # basic (web family) abilities are on

    def test_explicit_tools_on_create_are_not_overridden(self):
        rig = SettingsRig()
        rig.ok("PUT", "/api/v1/settings/walkthrough", {"completed": True})
        bot = rig.bot(name="Wren", role="drafts blog posts", tools=[])
        self.assertEqual(bot["tools"], [])

    def test_it_only_goes_one_way(self):
        rig = SettingsRig()
        rig.ok("PUT", "/api/v1/settings/walkthrough", {"completed": True})
        self.assertEqual(rig.err("PUT", "/api/v1/settings/walkthrough", {"completed": False}), (400, "bad_request"))
        self.assertEqual(rig.ok("GET", "/api/v1/settings/walkthrough")["walkthrough"]["completed"], True)


class AllowlistTests(unittest.TestCase):
    def test_ip_neigh_show_is_allowlisted_host_view(self):
        import json
        data = json.load(open("policy/allowlist.v1.json", encoding="utf-8"))
        form = next((f for f in data["forms"] if f["id"] == "L15"), None)
        self.assertIsNotNone(form)
        self.assertEqual(form["command"], "ip neigh show")
        self.assertEqual(form["net"], "host-view")


if __name__ == "__main__":
    unittest.main()
