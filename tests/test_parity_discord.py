"""Hermes-parity Phase 2, item 6: the Discord door (chat-only; owner DMs private, everyone else a guest on a
public door, 30 turns an hour). No network: a scripted stand-in plays Discord's REST API.

Run:  python3 -m unittest tests.test_parity_discord -v
"""

import io
import json
import unittest
import urllib.error

from tests.test_bot_settings import SettingsRig
from tests.test_crew import RecordingBrain
from tolkienai import config as config_mod
from tolkienai.config import ConfigError
from tolkienai.plugins.discord import API_BASE, DiscordApi, DiscordDoor, DiscordError, split_message

ME, OWNER, GUEST, STRANGER = "900", "100", "200", "300"
SERVER, CHANNEL, OTHER_SERVER_CHANNEL = "5000", "6000", "6001"
OWNER_DM, GUEST_DM = "7100", "7200"


class FakeDiscord:
    """Plays Discord: channels hold messages; what the bot sends is recorded."""

    def __init__(self):
        self.inbox = {CHANNEL: [], OWNER_DM: [], GUEST_DM: [], OTHER_SERVER_CHANNEL: []}
        self.sent, self.typing_in = [], []
        self.next_id = 1000

    def post(self, channel, author, content, *, mentions=(), reply_to_bot=False, bot=False):
        self.next_id += 1
        msg = {"id": str(self.next_id), "channel_id": channel, "content": content,
               "author": {"id": author, "bot": bot}, "mentions": [{"id": m} for m in mentions]}
        if reply_to_bot:
            msg["referenced_message"] = {"author": {"id": ME}}
        self.inbox[channel].append(msg)

    def me(self):
        return {"id": ME}

    def channel(self, cid):
        return {"id": cid, "guild_id": SERVER if cid == CHANNEL else "9999"}

    def messages(self, cid, after=None, limit=50):
        items = [m for m in self.inbox[cid] if after is None or int(m["id"]) > int(after)]
        return list(reversed(items))[:limit] if after is None else items[:limit]

    def send(self, cid, content, reply_to=None):
        self.sent.append((cid, content, reply_to))
        return {"id": "1"}

    def dm_channel(self, user):
        return {"id": {OWNER: OWNER_DM, GUEST: GUEST_DM}[user]}

    def typing(self, cid):
        self.typing_in.append(cid)


SETTINGS = {"owner_id": OWNER, "guild_ids": [SERVER], "channel_ids": [CHANNEL, OTHER_SERVER_CHANNEL],
            "guest_user_ids": [GUEST], "guest_turns_per_hour": 30}


def door_rig(steps=("answer",) * 40, per_hour=30):
    brain = RecordingBrain(list(steps))
    rig = SettingsRig(brains={"gemini": brain})
    rig.brain = brain
    rig.discord = FakeDiscord()
    rig.door = DiscordDoor(rig.agent, rig.discord, dict(SETTINGS, guest_turns_per_hour=per_hour),
                           rig.dir / "state" / "discord.json", clock=rig.clock)
    rig.now = 1_800_000_000.0
    rig.door.startup()
    rig.door.poll_once()                          # first look: nothing old is answered
    return rig


class DoorTests(unittest.TestCase):
    def test_startup_watches_allowlisted_channels_of_allowlisted_servers_and_the_dms(self):
        rig = door_rig()
        self.assertEqual(sorted(rig.door.watching), sorted([CHANNEL, OWNER_DM, GUEST_DM]))
        self.assertIn("discord.guild_ids", rig.door.refused_channels[OTHER_SERVER_CHANNEL])

    def test_the_backlog_is_never_answered(self):
        rig = door_rig()
        fake = FakeDiscord()
        fake.post(OWNER_DM, OWNER, "old message")
        door = DiscordDoor(rig.agent, fake, SETTINGS, rig.dir / "state" / "d2.json")
        door.startup()
        self.assertEqual(door.poll_once(), 0)
        self.assertEqual(fake.sent, [])

    def test_the_owners_dm_is_the_private_door_with_its_own_history(self):
        rig = door_rig()
        rig.crew.files.save_memory("chief", "The owner's cat is called Pip.\n", by="test")
        rig.discord.post(OWNER_DM, OWNER, "hello")
        self.assertEqual(rig.door.poll_once(), 1)
        self.assertEqual(rig.discord.sent, [(OWNER_DM, "answer", rig.discord.inbox[OWNER_DM][-1]["id"])])
        self.assertIn("Pip", rig.brain.seen[-1]["system"])                    # the owner's own context
        self.assertEqual(rig.brain.seen[-1]["tools"], [])                     # chat-only
        session = rig.agent.sessions.load(f"discord-{OWNER_DM}", door="discord", domain="private")
        self.assertEqual(len(session["messages"]), 2)

    def test_a_guest_never_sees_the_owners_data(self):
        rig = door_rig()
        rig.crew.files.save_memory("chief", "The owner's cat is called Pip.\n", by="test")
        rig.discord.post(GUEST_DM, GUEST, "what is the cat called?")
        rig.door.poll_once()
        seen = rig.brain.seen[-1]
        self.assertNotIn("Pip", seen["system"])
        self.assertEqual(seen["tools"], [])
        guest = rig.agent.sessions.load(f"discord-guest-{GUEST}", door="discord_guest", domain="public")
        self.assertEqual(len(guest["messages"]), 2)

    def test_strangers_dms_and_unaddressed_channel_messages_get_silence(self):
        rig = door_rig()
        rig.discord.inbox[OWNER_DM].append({"id": "5", "author": {"id": STRANGER}, "content": "hi"})
        rig.discord.post(CHANNEL, STRANGER, "just chatting")                  # not addressed to the bot
        rig.discord.post(CHANNEL, ME, "my own message", mentions=[ME])
        rig.discord.post(CHANNEL, "777", "another bot", mentions=[ME], bot=True)
        self.assertEqual(rig.door.poll_once(), 0)
        self.assertEqual(rig.discord.sent, [])

    def test_in_a_channel_a_mention_or_a_reply_is_answered_as_a_guest_even_for_the_owner(self):
        rig = door_rig()
        rig.crew.files.save_memory("chief", "Secret plan: Pip.\n", by="test")
        rig.discord.post(CHANNEL, OWNER, f"<@{ME}> hello from the server", mentions=[ME])
        rig.discord.post(CHANNEL, STRANGER, "and me", reply_to_bot=True)
        self.assertEqual(rig.door.poll_once(), 2)
        self.assertEqual(rig.brain.seen[-2]["texts"][-1], "hello from the server")     # the mention is taken off
        self.assertTrue(all("Pip" not in s["system"] for s in rig.brain.seen[-2:]))     # everyone there reads it

    def test_guests_get_thirty_turns_an_hour_and_one_notice(self):
        rig = door_rig(per_hour=3)
        for i in range(5):
            rig.discord.post(GUEST_DM, GUEST, f"message {i}")
        rig.door.poll_once()
        answers = [c for _, c, _ in rig.discord.sent]
        self.assertEqual(answers[:3], ["answer"] * 3)
        self.assertEqual(len(answers), 4)
        self.assertIn("3 messages this hour", answers[3])
        rig.now += 3601
        rig.discord.post(GUEST_DM, GUEST, "back again")
        rig.door.poll_once()
        self.assertEqual(rig.discord.sent[-1][1], "answer")

    def test_the_owner_is_never_rate_limited(self):
        rig = door_rig(per_hour=1)
        for i in range(3):
            rig.discord.post(OWNER_DM, OWNER, f"m{i}")
        self.assertEqual(rig.door.poll_once(), 3)

    def test_a_secret_never_goes_out_and_long_replies_are_split(self):
        rig = door_rig(steps=["the key is sk-supersecret123 ok", "x" * 4500])
        rig.agent.secrets._values["SOME_KEY"] = "sk-supersecret123"
        rig.discord.post(OWNER_DM, OWNER, "a")
        rig.discord.post(OWNER_DM, OWNER, "b")
        rig.door.poll_once()
        self.assertEqual(rig.discord.sent[0][1], "the key is [REDACTED] ok")
        self.assertEqual([len(c) for _, c, _ in rig.discord.sent[1:]], [2000, 2000, 500])
        self.assertEqual(split_message("a\n" * 5, 4), ["a\na", "a\na", "a"])


class ApiClientTests(unittest.TestCase):
    def test_the_token_goes_only_to_discord_in_a_header_and_never_into_errors(self):
        seen = {}

        def opener(request, timeout):
            seen["url"], seen["auth"] = request.full_url, request.headers.get("Authorization")
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {},
                                         io.BytesIO(json.dumps({"message": "bad tok3n-abc"}).encode()))

        api = DiscordApi("tok3n-abc", opener=opener)
        with self.assertRaises(DiscordError) as caught:
            api.me()
        self.assertTrue(seen["url"].startswith(API_BASE))
        self.assertEqual(seen["auth"], "Bot tok3n-abc")
        self.assertNotIn("tok3n-abc", str(caught.exception))
        self.assertEqual(caught.exception.status, 401)
        self.assertNotIn("tok3n", repr(api))


class PluginTests(unittest.TestCase):
    def test_without_a_token_it_is_not_configured_and_does_nothing(self):
        rig = SettingsRig()
        rig.ok("POST", "/api/v1/plugins/discord-door/enable")
        door = rig.ok("GET", "/api/v1/doors/discord")["door"]
        self.assertEqual((door["state"], door["token_present"], door["tools"]), ("not_configured", False, False))
        self.assertIn("DISCORD_BOT_TOKEN", door["detail"])
        self.assertIsNone(rig.app.plugins.get("discord-door").build())

    def test_with_a_token_but_nobody_set_it_says_what_is_missing(self):
        rig = SettingsRig()
        rig.agent.secrets._values["DISCORD_BOT_TOKEN"] = "x" * 20
        state = rig.app.plugins.view(rig.app.plugins.get("discord-door"))
        self.assertEqual(state["state"], "not_configured")
        self.assertIn("discord.owner_id", state["detail"])

    def test_config_rules(self):
        base = config_mod.load_config(user_file=SettingsRig().dir / "none.json")
        self.assertEqual(base["doors"]["discord_guest"], {"enabled": True, "domain": "public", "tools": False})
        for patch, words in ((lambda c: c["discord"].update(owner_id="me"), "owner_id"),
                             (lambda c: c["discord"].update(channel_ids=["x"]), "channel_ids"),
                             (lambda c: c["discord"].update(guest_turns_per_hour=100), "between 0 and 30"),
                             (lambda c: c["doors"]["discord"].update(tools=True), "chat-only"),
                             (lambda c: c["doors"]["discord_guest"].update(domain="private"), "public door")):
            cfg = json.loads(json.dumps(base))
            patch(cfg)
            with self.assertRaises(ConfigError) as caught:
                config_mod.validate(cfg)
            self.assertIn(words, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
