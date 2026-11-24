"""Hermes-parity Phase 3, item 21: the settings APIs — notifications/sounds, safety (only ever tighter), the
workspace (read-only), web access, and sessions (list / close).

Run:  python3 -m unittest tests.test_parity_settings -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.tools import ToolContext
from tolkienai.tools.commands import Form


def rig_with_forms():
    rig = SettingsRig(["ok"] * 5)
    rig.gate.allowlist.forms = [Form(id="L01", command="uname -a", tokens=["uname", "-a"], exe="/usr/bin/uname",
                                     net="none", purpose="kernel"),
                                Form(id="L02", command="id -u", tokens=["id", "-u"], exe="/usr/bin/id", net="none",
                                     purpose="user id")]
    return rig


class NotificationTests(unittest.TestCase):
    def test_store_the_sound_choices_for_the_apps(self):
        rig = SettingsRig()
        got = rig.ok("GET", "/api/v1/settings/notifications")
        self.assertEqual((got["notifications"]["mute_interface_sounds"], got["notifications"]["completion_sound"]),
                         (False, "soft-chime"))
        self.assertIn("three-note", got["sound_presets"])
        saved = rig.ok("PUT", "/api/v1/settings/notifications",
                       {"mute_interface_sounds": True, "completion_sound": "bell", "alerts": {"turn_done": True}})
        self.assertEqual((saved["notifications"]["completion_sound"], saved["notifications"]["alerts"]["turn_done"],
                          saved["notifications"]["alerts"]["task_done"]), ("bell", True, True))
        for bad in ({"completion_sound": "airhorn"}, {"mute_interface_sounds": "yes"}, {"volume": 3},
                    {"alerts": {"everything": True}}, {}):
            self.assertEqual(rig.err("PUT", "/api/v1/settings/notifications", bad), (400, "bad_request"), bad)
        self.assertIn("settings_changed", [r["event"] for r in rig.events()])
        rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(rig.call("GET", "/api/v1/settings/notifications").status, 200)
        self.assertEqual(rig.err("PUT", "/api/v1/settings/notifications", {"completion_sound": "pop"}),
                         (403, "forbidden"))


class SafetyTests(unittest.TestCase):
    def test_the_view_says_what_is_fixed(self):
        rig = rig_with_forms()
        safety = rig.ok("GET", "/api/v1/settings/safety")["safety"]
        self.assertEqual((safety["policy"], safety["approval_timeout_s"], safety["approval_timeout_max_s"]),
                         ("STRICT", 600, 600))
        self.assertIn("never", safety["auto_approve"])
        self.assertEqual([(f["id"], f["on"]) for f in safety["allowlist"]["forms"]], [("L01", True), ("L02", True)])

    def test_forms_can_be_switched_off_and_then_ask_first_but_never_added(self):
        rig = rig_with_forms()
        self.assertEqual(rig.gate.allowlist.match("uname -a").id, "L01")
        safety = rig.ok("PUT", "/api/v1/settings/safety", {"forms_off": ["L01"]})["safety"]
        self.assertEqual({f["id"]: f["on"] for f in safety["allowlist"]["forms"]}, {"L01": False, "L02": True})
        self.assertIsNone(rig.gate.allowlist.match("uname -a"))                 # now it asks first
        self.assertEqual(rig.agent.policy.decide("uname -a")[0], "approval_required")
        self.assertEqual(rig.err("PUT", "/api/v1/settings/safety", {"forms_off": ["X99"]}), (400, "bad_request"))
        rig.ok("PUT", "/api/v1/settings/safety", {"forms_off": []})
        self.assertEqual(rig.gate.allowlist.match("uname -a").id, "L01")
        for bad in ({"add_forms": ["rm -rf /"]}, {"auto_approve": True}, {"unknown_commands": "run"}):
            self.assertEqual(rig.err("PUT", "/api/v1/settings/safety", bad), (400, "bad_request"), bad)

    def test_commands_off_and_a_shorter_deadline_never_a_longer_one(self):
        rig = rig_with_forms()
        rig.ok("PUT", "/api/v1/settings/safety", {"commands_enabled": False, "approval_timeout_s": 120})
        self.assertEqual((rig.gate.commands_enabled, rig.gate.approval_timeout_s), (False, 120.0))
        self.assertEqual(rig.agent.policy.decide("uname -a")[0], "blocked")
        self.assertEqual(rig.err("PUT", "/api/v1/settings/safety", {"approval_timeout_s": 900}), (400, "bad_request"))
        self.assertEqual(rig.err("PUT", "/api/v1/settings/safety", {"approval_timeout_s": 5}), (400, "bad_request"))
        rig.ok("PUT", "/api/v1/settings/safety", {"commands_enabled": True, "approval_timeout_s": None})
        self.assertEqual((rig.gate.commands_enabled, rig.gate.approval_timeout_s), (True, 600.0))

    def test_settings_cannot_switch_commands_on_past_the_configuration(self):
        rig = SettingsRig(cfg_patch={"policy": {"command_execution_enabled": False}})
        self.assertEqual(rig.err("PUT", "/api/v1/settings/safety", {"commands_enabled": True}), (400, "bad_request"))

    def test_saved_settings_are_in_force_after_a_restart(self):
        rig = rig_with_forms()
        rig.ok("PUT", "/api/v1/settings/safety", {"forms_off": ["L02"], "approval_timeout_s": 60})
        rig.gate.allowlist.switched_off, rig.gate.approval_timeout_s = set(), 600.0      # as if freshly started
        from tolkienai.owner_settings import OwnerSettings, apply
        apply(OwnerSettings(rig.crew.bots.path.parent).all(), rig.agent)
        self.assertEqual((rig.gate.allowlist.switched_off, rig.gate.approval_timeout_s), ({"L02"}, 60.0))


class WorkspaceAndWebTests(unittest.TestCase):
    def test_the_workspace_is_read_only_here(self):
        rig = SettingsRig()
        ws = rig.ok("GET", "/api/v1/settings/workspace")["workspace"]
        self.assertEqual((ws["root"], ws["fixed"]), (str(rig.gate.workspace.root), True))
        self.assertTrue(any("cannot delete" in r for r in ws["rules"]))
        self.assertEqual(rig.err("PUT", "/api/v1/settings/workspace", {"root": "/"}), (405, "bad_request"))

    def test_web_fetch_can_be_switched_off_and_is_then_not_offered_or_run(self):
        rig = SettingsRig()
        self.assertTrue(rig.ok("GET", "/api/v1/settings/web")["web"]["web_fetch"])
        web = rig.ok("PUT", "/api/v1/settings/web", {"web_fetch": False})["web"]
        self.assertEqual((web["web_fetch"], web["owner_linked_only"]), (False, True))
        self.assertNotIn("web_fetch", [s.name for s in rig.gate.specs()])
        result = rig.gate.execute(ToolCall("c", "web_fetch", {"url": "https://example.com"}),
                                  ToolContext(session_id="s", turn_id="t", door_name="web", brain="gemini",
                                              owner_texts=["https://example.com"]))
        self.assertEqual(result.status, "refused")
        self.assertIn("switched off in the owner's settings", result.content["error"])
        self.assertEqual(rig.err("PUT", "/api/v1/settings/web", {"owner_linked_only": False}), (400, "bad_request"))
        rig.ok("PUT", "/api/v1/settings/web", {"web_fetch": True})
        self.assertIn("web_fetch", [s.name for s in rig.gate.specs()])

    def test_the_overview_names_the_client_half(self):
        rig = SettingsRig()
        everything = rig.ok("GET", "/api/v1/settings")
        self.assertIn("keyboard shortcuts", everything["client_half"])
        self.assertEqual(set(everything["settings"]),
                         {"notifications", "safety", "web", "backup_model", "decision", "walkthrough",
                          "second_look", "reasoning", "standing_preferences"})


class SessionTests(unittest.TestCase):
    def test_list_and_close_conversations(self):
        rig = SettingsRig(["a", "b", "c"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "web-one", "text": "first"})
        rig.ok("POST", "/api/v1/chat", {"session_id": "web-two", "text": "second"})
        rig.ok("POST", "/api/v1/slash", {"session_id": "web-two", "text": "/q later"})
        rig.agent.steer("web-two", "pending steer")
        rig.queue.request(kind="web_fetch", action="GET https://x.example", why="test", session="web-two")
        listed = [s["id"] for s in rig.ok("GET", "/api/v1/sessions")["sessions"]]
        self.assertEqual(set(listed), {"web-one", "web-two"})
        closed = rig.ok("POST", "/api/v1/sessions/web-two/close")
        self.assertEqual(closed["approvals_abandoned"], 1)
        self.assertEqual([s["id"] for s in rig.ok("GET", "/api/v1/sessions")["sessions"]], ["web-one"])
        self.assertIn("web-two", [s["id"] for s in rig.ok("GET", "/api/v1/sessions?include_closed=1")["sessions"]])
        self.assertEqual(rig.agent.take_steer("web-two"), [])
        self.assertEqual(rig.ok("POST", "/api/v1/slash", {"session_id": "web-two", "text": "/queue"})["reply"]["data"],
                         {"queue": []})
        self.assertEqual(len(rig.ok("GET", "/api/v1/chat/history?session_id=web-two")["messages"]), 2)   # kept
        self.assertEqual(rig.err("POST", "/api/v1/sessions/nope/close"), (404, "not_found"))


if __name__ == "__main__":
    unittest.main()
