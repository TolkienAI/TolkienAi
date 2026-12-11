"""The B2 alerts contract (lin-contracts-dec11, piece 1): a bot's own notifications override
(GET/PUT /api/v1/bots/<id>/notifications, falling back to the owner's /api/v1/settings/notifications)
and the cursor poll (GET /api/v1/alerts) that reads the audit log for Android's background notifications.

Run:  python3 -m unittest tests.test_alerts -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.crew.settings import BOT_ALERTS


class BotNotificationsTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.rig.bot("Wren", "drafts blog posts", tools="files")

    def test_unset_follows_the_owner_default_message_defaults_on(self):
        got = self.rig.ok("GET", "/api/v1/bots/wren/notifications")
        self.assertEqual(set(got["alerts"]), set(BOT_ALERTS))
        self.assertEqual(got["notifications"], {"mute_interface_sounds": None, "completion_sound": None,
                                                 "alerts": {name: None for name in BOT_ALERTS}})
        self.assertEqual(got["resolved"]["mute_interface_sounds"], False)
        self.assertEqual(got["resolved"]["completion_sound"], "soft-chime")
        self.assertEqual(got["resolved"]["alerts"],
                         {"approval_needed": True, "task_done": True, "task_failed": True, "turn_done": False,
                          "job_done": True, "message": True})

    def test_owner_default_change_is_seen_through_an_unset_bot_override(self):
        self.rig.ok("PUT", "/api/v1/settings/notifications", {"alerts": {"turn_done": True}})
        got = self.rig.ok("GET", "/api/v1/bots/wren/notifications")
        self.assertTrue(got["resolved"]["alerts"]["turn_done"])

    def test_bot_override_wins_over_the_owner_default(self):
        saved = self.rig.ok("PUT", "/api/v1/bots/wren/notifications",
                            {"mute_interface_sounds": True, "alerts": {"message": False, "task_done": False}})
        self.assertEqual(saved["notifications"]["alerts"]["message"], False)
        self.assertEqual(saved["resolved"]["alerts"], {"approval_needed": True, "task_done": False,
                                                        "task_failed": True, "turn_done": False, "job_done": True,
                                                        "message": False})
        self.assertTrue(saved["resolved"]["mute_interface_sounds"])
        again = self.rig.ok("GET", "/api/v1/bots/wren/notifications")
        self.assertEqual(again["notifications"], saved["notifications"])

    def test_null_puts_a_field_back_to_following_the_owner_default(self):
        self.rig.ok("PUT", "/api/v1/bots/wren/notifications", {"completion_sound": "bell"})
        back = self.rig.ok("PUT", "/api/v1/bots/wren/notifications", {"completion_sound": None})
        self.assertIsNone(back["notifications"]["completion_sound"])
        self.assertEqual(back["resolved"]["completion_sound"], "soft-chime")

    def test_bad_requests_are_refused_and_change_nothing(self):
        for bad in ({"completion_sound": "airhorn"}, {"mute_interface_sounds": "yes"},
                    {"alerts": {"everything": True}}, {"alerts": {"message": "soon"}}, {"volume": 3}):
            self.assertEqual(self.rig.err("PUT", "/api/v1/bots/wren/notifications", bad), (400, "bad_request"), bad)
        self.assertNotIn("bot_notifications_changed", [r["event"] for r in self.rig.events()])
        self.rig.ok("PUT", "/api/v1/bots/wren/notifications", {"completion_sound": "pop"})
        self.assertIn("bot_notifications_changed", [r["event"] for r in self.rig.events()])

    def test_chat_only_can_read_but_not_write(self):
        self.rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(self.rig.call("GET", "/api/v1/bots/wren/notifications").status, 200)
        self.assertEqual(self.rig.err("PUT", "/api/v1/bots/wren/notifications", {"completion_sound": "pop"}),
                         (403, "forbidden"))


class AlertsPollTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.rig.bot("Wren", "drafts blog posts", tools="files")
        self.rig.bot("Sable", "security", tools="files")

    def test_poll_maps_events_filters_by_prefs_and_advances_the_cursor(self):
        self.rig.ok("PUT", "/api/v1/bots/sable/notifications", {"alerts": {"approval_needed": False}})
        self.rig.audit.write("approval_requested", approval_id="ap-1", bot="wren", action="run uname -a")
        self.rig.audit.write("approval_requested", approval_id="ap-2", bot="sable", action="run id -u")
        self.rig.audit.write("task_finished", task_id="t-1", bot="wren", status="done", title="Draft done")
        self.rig.audit.write("task_finished", task_id="t-2", bot="wren", status="failed", error="brain timed out")
        self.rig.audit.write("room_message_routed", answered_by="wren", how="mention", why="named")
        self.rig.audit.write("job_ran", job="j-1", kind="daily", status="done")   # no bot: never surfaces

        first = self.rig.ok("GET", "/api/v1/alerts?since=0")
        kinds = {(a["bot"], a["event"]) for a in first["alerts"]}
        self.assertEqual(kinds, {("wren", "approval_needed"), ("wren", "task_done"), ("wren", "task_failed"),
                                 ("wren", "message")})
        self.assertNotIn(("sable", "approval_needed"), kinds)       # sable muted that kind
        self.assertTrue(all(a["event"] != "job_done" for a in first["alerts"]))
        one = next(a for a in first["alerts"] if a["event"] == "task_failed")
        self.assertEqual((one["task_id"], one["body"]), ("t-2", "brain timed out"))

        caught_up = self.rig.ok(f"GET", f"/api/v1/alerts?since={first['next_since']}")
        self.assertEqual(caught_up["alerts"], [])
        self.assertEqual(caught_up["next_since"], first["next_since"])

    def test_bot_filter_narrows_the_feed(self):
        self.rig.audit.write("approval_requested", approval_id="ap-1", bot="wren", action="x")
        self.rig.audit.write("approval_requested", approval_id="ap-2", bot="sable", action="y")
        got = self.rig.ok("GET", "/api/v1/alerts?since=0&bot=sable")
        self.assertEqual([a["bot"] for a in got["alerts"]], ["sable"])


if __name__ == "__main__":
    unittest.main()
