"""Hermes-parity Phase 3, item 15: /handoff, /branch (= /fork), and the doors picking a conversation up.

Run:  python3 -m unittest tests.test_parity_handoff -v
"""

import unittest

from tests import test_slice1 as tg
from tests.test_bot_settings import SettingsRig
from tests.test_parity_discord import OWNER, OWNER_DM, door_rig
from tolkienai.handoff import HandoffInbox
from tolkienai.slash import SlashContext, registry


def rig_with_chat():
    rig = SettingsRig(["the plan is ready"])
    rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "plan the move"})
    rig.agent.sessions.set_title("web", "Moving house")
    return rig


def slash(rig, text, **kw):
    kw.setdefault("crew", rig.crew)
    kw.setdefault("plugins", rig.app.plugins)
    return registry().run(text, SlashContext(agent=rig.agent, session_id="web", door="web", **kw))


def inbox(rig):
    return HandoffInbox(rig.crew.bots.path.parent / "state" / "handoffs.json")


class HandoffCommandTests(unittest.TestCase):
    def test_a_door_that_is_not_set_up_is_refused_in_plain_words(self):
        rig = rig_with_chat()
        self.assertIn("TELEGRAM_BOT_TOKEN", slash(rig, "/handoff telegram").text)
        self.assertIn("plugin is switched off", slash(rig, "/handoff discord").text)
        self.assertIn("no slack door", slash(rig, "/handoff slack").text)
        self.assertIn("Usage", slash(rig, "/handoff").text)
        self.assertIn("already on", registry().run("/handoff telegram", SlashContext(
            agent=rig.agent, session_id="web", door="telegram")).text)

    def test_handoff_leaves_a_note_for_the_door_and_changes_nothing_here(self):
        rig = rig_with_chat()
        rig.agent.secrets._values["TELEGRAM_BOT_TOKEN"] = "123:abc"
        reply = slash(rig, "/handoff telegram")
        self.assertEqual(reply.data, {"door": "telegram", "session_id": "web"})
        self.assertIsNone(reply.session_id)
        note = inbox(rig).take("telegram")
        self.assertEqual((note["session_id"], note["title"], note["last"]), ("web", "Moving house", "the plan is ready"))
        self.assertIn("session_handed_off", [r["event"] for r in rig.events()])

    def test_branch_here_switches_to_a_copy_and_branch_elsewhere_sends_it(self):
        rig = rig_with_chat()
        here = slash(rig, "/branch --here cheaper option")
        copy = rig.agent.sessions.get(here.session_id)
        self.assertEqual((copy["title"], len(copy["messages"])), ("cheaper option", 2))
        self.assertEqual(copy["forked_from"]["session"], "web")
        self.assertIn("no messaging door", slash(rig, "/fork").text)
        rig.agent.secrets._values["TELEGRAM_BOT_TOKEN"] = "123:abc"
        away = slash(rig, "/fork other plan")
        self.assertIsNone(away.session_id)                                   # you stay in the original
        self.assertEqual(inbox(rig).take("telegram")["session_id"], away.data["branch"])
        self.assertIn("nothing in this conversation", registry().run(
            "/branch --here", SlashContext(agent=rig.agent, session_id="empty", door="web")).text)


class DoorPickupTests(unittest.TestCase):
    def test_telegram_picks_the_conversation_up_and_says_so(self):
        rig = tg.Rig(["carried on"])
        rig.agent.sessions.append_note("web-moving", door="web", domain="private", text="earlier answer")
        rig.agent.sessions.set_title("web-moving", "Moving house")
        HandoffInbox(rig.dir / "handoffs.json").put("telegram", "web-moving", title="Moving house",
                                                    last="earlier answer")
        self.assertTrue(rig.bot.watch_handoffs_once())
        self.assertIn("Continuing “Moving house” here.", rig.api.texts()[-1])
        rig.send("and the boxes?")
        self.assertEqual(rig.agent.sessions.get("web-moving")["messages"][-1]["text"], "carried on")
        self.assertFalse(rig.bot.watch_handoffs_once())                     # taken once

    def test_discord_picks_it_up_in_the_owners_dm(self):
        rig = door_rig(steps=["carried on"])
        rig.agent.sessions.append_note("web-moving", door="web", domain="private", text="earlier answer")
        HandoffInbox(rig.dir / "state" / "handoffs.json").put("discord", "web-moving", title="Moving house")
        rig.door.poll_once()
        self.assertIn("Continuing “Moving house” here.", rig.discord.sent[-1][1])
        rig.discord.post(OWNER_DM, OWNER, "and the boxes?")
        rig.door.poll_once()
        self.assertEqual(rig.agent.sessions.get("web-moving")["messages"][-1]["text"], "carried on")

    def test_a_stale_note_is_dropped(self):
        rig = SettingsRig()
        box = HandoffInbox(rig.dir / "h.json", clock=lambda: 1000.0)
        box.put("telegram", "web")
        self.assertIsNone(HandoffInbox(rig.dir / "h.json", clock=lambda: 1000.0 + 3601).take("telegram"))


if __name__ == "__main__":
    unittest.main()
