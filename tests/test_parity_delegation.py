"""Hermes-parity Phase 2, item 2: Advanced Delegation (model routes + profile routes).

Run:  python3 -m unittest tests.test_parity_delegation -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tests.test_crew import RecordingBrain
from tolkienai.plugins import PluginError
from tolkienai.plugins.delegation import default_settings, plan, validate

SETTINGS = {
    "model_routes": {"enabled": True, "default": "fast", "routes": {
        "fast": {"brain": "gemini", "label": "quick answers", "when": ["quick", "short"]},
        "deep": {"brain": "chatgpt", "label": "careful work", "when": ["analyse", "careful review"]}}},
    "profile_routes": {"enabled": True, "profiles": {
        "reviewer": {"instructions": "Point out problems only.", "tools": ["read_file"], "route": "deep",
                     "when": ["proofread"]}}}}


def rig_with_brains():
    gem, gpt = RecordingBrain(["gemini answer"] * 5), RecordingBrain(["chatgpt answer"] * 5, name="chatgpt")
    rig = SettingsRig(brains={"gemini": gem, "chatgpt": gpt, "wild": RecordingBrain(name="wild", kind="abliterated")})
    rig.gem, rig.gpt = gem, gpt
    rig.ok("POST", "/api/v1/plugins/advanced-delegation/enable")
    return rig


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.s = validate(SETTINGS, rig_with_brains().agent.brains)
        self.bot = {"id": "wren", "is_chief": False}

    def test_nothing_applies_when_both_modes_are_off(self):
        self.assertIsNone(plan(default_settings(), "analyse this", self.bot))

    def test_when_words_pick_a_route_else_the_default(self):
        self.assertEqual(plan(self.s, "please analyse the logs", self.bot)["route"], "deep")
        got = plan(self.s, "hello", self.bot)
        self.assertEqual((got["route"], got["brain"], got["route_why"]), ("fast", "gemini", "the default route"))

    def test_an_explicit_tag_wins_and_is_taken_off_the_task(self):
        got = plan(self.s, "#deep: say hello", self.bot)
        self.assertEqual((got["route"], got["route_why"], got["text"]), ("deep", "you named it", "say hello"))
        got = plan(self.s, "#reviewer check my essay", self.bot)
        self.assertEqual((got["profile"], got["route"], got["tools"]), ("reviewer", "deep", ["read_file"]))
        self.assertEqual(got["route_why"], "the reviewer profile uses it")

    def test_the_chief_is_never_given_a_profile(self):
        got = plan(self.s, "#reviewer check it", {"id": "chief", "is_chief": True})
        self.assertNotIn("profile", got or {})

    def test_bad_settings_are_refused_in_plain_words(self):
        brains = rig_with_brains().agent.brains
        for bad, words in (
                ({"x": 1}, "Unknown settings"),
                ({"model_routes": {"routes": {"Fast!": {"brain": "gemini"}}}}, "lower-case"),
                ({"model_routes": {"routes": {"fast": {"brain": "nope"}}}}, "no 'nope' brain"),
                ({"model_routes": {"routes": {"wild": {"brain": "wild"}}}}, "abliterated"),
                ({"model_routes": {"enabled": True}}, "none is defined"),
                ({"model_routes": {"default": "x", "routes": {}}}, "default must name"),
                ({"profile_routes": {"profiles": {"p": {"tools": ["rm_rf"]}}}}, "`tools` is a list"),
                ({"profile_routes": {"profiles": {"p": {"route": "zzz"}}}}, "must name a model route")):
            with self.assertRaises(PluginError) as caught:
                validate(bad, brains)
            self.assertIn(words, str(caught.exception))


class DelegationRunTests(unittest.TestCase):
    def test_word_match_routing_is_unchanged_while_the_modes_are_off(self):
        rig = rig_with_brains()
        rig.bot("Wren", "drafts blog posts")
        task, said = rig.do("analyse the post", bot="wren")
        self.assertEqual((task["brain"], task.get("delegation")), ("gemini", None))
        self.assertNotIn("route", said.lower())

    def test_a_task_runs_on_its_routes_brain_and_the_chief_says_so(self):
        rig = rig_with_brains()
        rig.ok("PUT", "/api/v1/delegation", SETTINGS)
        rig.bot("Wren", "drafts blog posts")
        task, said = rig.do("analyse the post carefully", bot="wren")
        self.assertEqual((task["brain"], task["result"]), ("chatgpt", "chatgpt answer"))
        self.assertEqual(task["delegation"]["route"], "deep")
        self.assertIn("Model route: deep (the chatgpt brain)", said)
        started = [r for r in rig.events() if r["event"] == "task_started"][-1]
        self.assertEqual(started["route"], "deep")

    def test_a_profile_only_narrows_tools_and_adds_its_instructions(self):
        rig = rig_with_brains()
        rig.ok("PUT", "/api/v1/delegation", SETTINGS)
        rig.bot("Wren", "drafts blog posts", tools="files")
        task, said = rig.do("#reviewer look over draft.md", bot="wren")
        self.assertEqual((task["text"], task["delegation"]["profile"]), ("look over draft.md", "reviewer"))
        seen = rig.gpt.seen[-1]
        self.assertEqual(seen["tools"], ["read_file"])                       # files AND [read_file]
        self.assertIn("work as the reviewer profile: Point out problems only.", seen["system"])
        self.assertIn("Profile: reviewer", said)
        rig.bot("Ada", "chats", tools="none")
        rig.do("#reviewer look again", bot="ada")
        self.assertEqual(rig.gpt.seen[-1]["tools"], [])                     # never widened past the bot's own

    def test_a_route_whose_brain_is_gone_stays_on_the_bots_brain_and_says_so(self):
        rig = rig_with_brains()
        rig.ok("PUT", "/api/v1/delegation", SETTINGS)
        rig.bot("Wren", "drafts blog posts")
        del rig.agent.brains["chatgpt"]
        task, _ = rig.do("analyse it", bot="wren")
        self.assertEqual(task["brain"], "gemini")
        self.assertTrue(any("not available" in p["note"] for p in task["progress"]))

    def test_switching_the_plugin_off_restores_plain_routing(self):
        rig = rig_with_brains()
        rig.ok("PUT", "/api/v1/delegation", SETTINGS)
        rig.ok("POST", "/api/v1/plugins/advanced-delegation/disable")
        rig.bot("Wren", "drafts blog posts")
        task, _ = rig.do("analyse it", bot="wren")
        self.assertEqual((task["brain"], task.get("delegation")), ("gemini", None))

    def test_a_bot_on_an_abliterated_brain_is_never_rerouted(self):
        rig = rig_with_brains()
        rig.ok("PUT", "/api/v1/delegation", SETTINGS)
        rig.bot("Wild", "edgy jokes", brain="wild")
        task, _ = rig.crew.assign("analyse it", bot="wild", by="test", door="test", confirm_warning=True)
        self.assertIsNone(task.get("delegation"))


class DelegationApiTests(unittest.TestCase):
    def test_get_put_preview_and_capabilities(self):
        rig = rig_with_brains()
        got = rig.ok("GET", "/api/v1/delegation")
        self.assertEqual(got["settings"], default_settings())
        self.assertEqual({b["name"]: b["routable"] for b in got["brains"]},
                         {"gemini": True, "chatgpt": True, "wild": False})
        saved = rig.ok("PUT", "/api/v1/delegation", SETTINGS)["settings"]
        self.assertEqual(saved["model_routes"]["default"], "fast")
        self.assertIn("delegation_saved", [r["event"] for r in rig.events()])
        rig.bot("Wren", "drafts blog posts")
        prev = rig.ok("POST", "/api/v1/delegation/preview", {"text": "drafts: analyse the blog post"})
        self.assertEqual((prev["bot"], prev["plan"]["route"]), ("wren", "deep"))
        self.assertEqual(rig.err("PUT", "/api/v1/delegation", {"model_routes": {"routes": {"x": {}}}}),
                         (400, "bad_request"))
        self.assertEqual(rig.err("POST", "/api/v1/delegation/preview", {}), (400, "bad_request"))
        rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(rig.err("PUT", "/api/v1/delegation", SETTINGS), (403, "forbidden"))


if __name__ == "__main__":
    unittest.main()
