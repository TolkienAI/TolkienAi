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

    def test_finish_and_turn_tools_on_in_one_call(self):
        """The apps' button sends {completed, tools_enabled}; the answer says tools are on and which ones."""
        rig = SettingsRig()
        before = rig.ok("GET", "/api/v1/settings/walkthrough")
        self.assertEqual((before["completed"], before["tools_enabled"], before["default_tools"]), (False, False, []))
        out = rig.ok("PUT", "/api/v1/settings/walkthrough", {"completed": True, "tools_enabled": True})
        for view in (out, out["walkthrough"]):
            self.assertEqual((view["completed"], view["tools_enabled"]), (True, True))
            self.assertTrue(view["default_tools"])
        again = rig.ok("GET", "/api/v1/settings/walkthrough")
        self.assertEqual((again["completed"], again["tools_enabled"]), (True, True))
        self.assertTrue(rig.bot(name="Wren", role="drafts blog posts")["tools"])
        self.assertEqual(rig.err("PUT", "/api/v1/settings/walkthrough", {"tools_enabled": False}), (400, "bad_request"))
        self.assertEqual(rig.err("PUT", "/api/v1/settings/walkthrough", {"tools_enabled": "yes"}), (400, "bad_request"))

    def test_tools_enabled_alone_also_finishes_it(self):
        rig = SettingsRig()
        rig.ok("PUT", "/api/v1/settings/walkthrough", {"tools_enabled": True})
        self.assertTrue(rig.ok("GET", "/api/v1/settings/walkthrough")["completed"])

    def test_post_bots_respects_the_initial_tools_and_one_click_patch_turns_one_on(self):
        """Item 13: the tools array on create is kept as given; empty or missing means OFF; PATCH is one click."""
        rig = SettingsRig()
        made = rig.ok("POST", "/api/v1/bots", {"name": "Wren", "role": "drafts", "tools": []})["bot"]
        self.assertEqual(made["tools"], [])
        self.assertEqual(rig.ok("POST", "/api/v1/bots", {"name": "Ada", "role": "x", "tools": None})["bot"]["tools"], [])
        self.assertEqual(rig.ok("POST", "/api/v1/bots", {"name": "Bo", "role": "x"})["bot"]["tools"], [])
        picked = rig.ok("POST", "/api/v1/bots", {"name": "Cy", "role": "x", "tools": ["web_search"]})["bot"]
        self.assertEqual(picked["tools"], ["web_search"])
        on = rig.ok("PATCH", "/api/v1/bots/wren", {"tools": ["web_search", "web_fetch"]})
        self.assertEqual((on["changed"], on["bot"]["tools"]), (["tools"], ["web_fetch", "web_search"]))
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren")["bot"]["abilities"], {"web_search": True, "web_fetch": True})
        off = rig.ok("PATCH", "/api/v1/bots/wren", {"tools": []})
        self.assertEqual(off["bot"]["tools"], [])
        self.assertEqual(rig.err("POST", "/api/v1/bots", {"name": "Di", "role": "x", "tools": "web"}), (400, "bad_request"))
        rig.ok("PUT", "/api/v1/settings/walkthrough", {"completed": True, "tools_enabled": True})
        self.assertEqual(rig.ok("POST", "/api/v1/bots", {"name": "Ed", "role": "x", "tools": []})["bot"]["tools"], [])
        self.assertTrue(rig.ok("POST", "/api/v1/bots", {"name": "Flo", "role": "x"})["bot"]["tools"])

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
