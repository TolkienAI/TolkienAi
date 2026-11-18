"""Hermes-parity Phase 3, items 10 + 18: the session commands (/new /reset /clear /history /save /retry /title
/undo /rewind), /redraw, the slash API, and the session commands on the terminal, Telegram and Discord.

Run:  python3 -m unittest tests.test_parity_session_cmds -v
"""

import base64
import builtins
import json
import unittest
from unittest import mock

from tests import test_slice1 as tg
from tests.test_bot_settings import SettingsRig
from tolkienai import paths
from tolkienai.exporting import export, redactor
from tolkienai.sessions import SessionError, new_session_id
from tolkienai.slash import SlashContext, registry


def chatted(*texts, steps=None):
    rig = SettingsRig(list(steps or [f"answer {i}" for i in range(1, 10)]))
    for text in texts:
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": text})
    return rig


def slash(rig, text, session="web", door="web", **kw):
    return registry().run(text, SlashContext(agent=rig.agent, session_id=session, door=door, **kw))


class StoreTests(unittest.TestCase):
    def test_list_title_truncate_fork(self):
        rig = chatted("first", "second")
        store = rig.agent.sessions
        listed = {s["id"]: s for s in store.list()}
        self.assertEqual((listed["web"]["user_turns"], listed["web"]["preview"]), (2, "first"))
        store.set_title("web", "  My   chat ")
        self.assertEqual(store.get("web")["title"], "My chat")
        gone = store.truncate("web", 2)
        self.assertEqual([m["text"] for m in gone], ["second", "answer 2"])
        self.assertEqual(store.get("web")["rewinds"][-1]["messages"][0]["text"], "second")    # kept, not lost
        copy = store.fork("web", "web-copy", upto_index=1)
        self.assertEqual((len(copy["messages"]), copy["forked_from"]), (1, {"session": "web", "messages": 1}))
        with self.assertRaises(SessionError):
            store.fork("web", "web-copy")
        with self.assertRaises(SessionError):
            store.get("nope")

    def test_new_ids_are_valid_and_unique(self):
        ids = {new_session_id("web", "My plan!") for _ in range(20)}
        self.assertEqual(len(ids), 20)
        self.assertTrue(all(i.startswith("web-My-plan-") for i in ids))


class CommandTests(unittest.TestCase):
    def test_new_and_reset_and_clear(self):
        rig = chatted("hi")
        reply = slash(rig, "/new Garden plans")
        self.assertTrue(reply.session_id.startswith("web-Garden-plans-"))
        self.assertEqual(rig.agent.sessions.get(reply.session_id)["title"], "Garden plans")
        self.assertEqual(reply.data["previous"], "web")
        self.assertTrue(slash(rig, "/reset").session_id.startswith("web-"))
        cleared = slash(rig, "/clear")
        self.assertTrue(cleared.clear_screen and cleared.session_id)
        self.assertEqual(len(rig.agent.sessions.get("web")["messages"]), 2)      # the old one is kept

    def test_history(self):
        rig = chatted("one", "two", "three")
        reply = slash(rig, "/history 2")
        self.assertEqual([m["text"] for m in reply.data["messages"]], ["three", "answer 3"])
        self.assertIn("showing the last 2", reply.text)
        self.assertEqual(len(slash(rig, "/history all").data["messages"]), 6)
        self.assertIn("Nothing in this conversation", slash(rig, "/history", session="empty").text)
        self.assertIn("whole number", slash(rig, "/history zero").text)

    def test_retry_drops_the_last_answer_and_resends(self):
        rig = chatted("one", "two")
        reply = slash(rig, "/retry")
        self.assertEqual(reply.send, "two")
        self.assertEqual([m["text"] for m in rig.agent.sessions.get("web")["messages"]], ["one", "answer 1"])
        self.assertIn("no earlier message", slash(rig, "/retry", session="empty").text)

    def test_undo_backs_up_n_turns_and_prefills(self):
        rig = chatted("one", "two", "three")
        reply = slash(rig, "/undo 2")
        self.assertEqual(reply.prefill, "two")
        self.assertEqual(len(rig.agent.sessions.get("web")["messages"]), 2)
        self.assertIn("only 1", slash(rig, "/undo 5").text)

    def test_rewind_lists_edits_or_forks(self):
        rig = chatted("one", "two", "three")
        listing = slash(rig, "/rewind")
        self.assertEqual(listing.data["prompts"], ["one", "two", "three"])
        forked = slash(rig, "/rewind fork 2")
        self.assertEqual(forked.prefill, "two")
        self.assertEqual([m["text"] for m in rig.agent.sessions.get(forked.session_id)["messages"]],
                         ["one", "answer 1"])
        self.assertEqual(len(rig.agent.sessions.get("web")["messages"]), 6)       # the original is unchanged
        edited = slash(rig, "/rewind 3")
        self.assertEqual((edited.prefill, edited.session_id), ("three", None))
        self.assertEqual(len(rig.agent.sessions.get("web")["messages"]), 4)
        self.assertIn("Usage", slash(rig, "/rewind 9").text)

    def test_title(self):
        rig = chatted("hi")
        self.assertIn("no title", slash(rig, "/title").text)
        self.assertEqual(slash(rig, "/title Trip to Oslo").data["title"], "Trip to Oslo")
        self.assertIn("Trip to Oslo", slash(rig, "/title").text)

    def test_save_formats_and_redaction(self):
        rig = chatted("mail me at errin@example.com, key sk-abcdefghijklmnop12", "<b>bold</b>",
                      steps=["call +1 555 123 4567", "ok"])
        self.assertIn("Usage: /save", slash(rig, "/save").text)
        md = slash(rig, "/save md")
        name, body, ctype = md.file
        self.assertTrue(name.endswith(".md") and ctype.startswith("text/markdown"))
        self.assertIn("errin@example.com", body.decode())
        red = slash(rig, "/save json notes redact")
        self.assertEqual(red.file[0], "notes.json")
        data = json.loads(red.file[1])
        self.assertTrue(data["redacted"])
        text = json.dumps(data)
        for leaked in ("errin@example.com", "sk-abcdefghijklmnop12", "555 123 4567"):
            self.assertNotIn(leaked, text)
        page = slash(rig, "/save html").file[1].decode()
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", page)
        self.assertNotIn("<b>bold</b>", page)
        self.assertIn("Nothing to save", slash(rig, "/save md", session="empty").text)

    def test_the_services_own_secrets_never_leave_even_unredacted(self):
        rig = chatted("x", steps=["the value is supersecret-value-1"])
        rig.agent.secrets._values["X"] = "supersecret-value-1"
        self.assertNotIn(b"supersecret-value-1", slash(rig, "/save md").file[1])

    def test_unknown_and_wrong_door(self):
        rig = chatted("hi")
        self.assertIsNone(slash(rig, "/nope"))
        self.assertIsNone(slash(rig, "hello"))
        self.assertIn("not available here", slash(rig, "/redraw").text)
        self.assertTrue(slash(rig, "/redraw", door="cli").redraw)

    def test_redactor_patterns(self):
        clean = redactor()
        self.assertEqual(clean("card 4111 1111 1111 1111 ok"), "card [number] ok")
        self.assertEqual(clean("Authorization: Bearer abcdefghijklmnop"), "Authorization: Bearer [token]")
        body, _ = export({"id": "s", "messages": [{"role": "user", "text": "hi"}]}, "json")
        self.assertFalse(json.loads(body)["redacted"])


class SlashApiTests(unittest.TestCase):
    def test_palette_and_run_with_effects(self):
        rig = chatted("one", "two")
        palette = rig.ok("GET", "/api/v1/slash")
        names = [c["name"] for c in palette["commands"]]
        for name in ("/new", "/history", "/save", "/retry", "/title", "/undo", "/rewind", "/clear"):
            self.assertIn(name, names)
        self.assertNotIn("/redraw", names)                                       # a terminal-only command
        done = rig.ok("POST", "/api/v1/slash", {"session_id": "web", "text": "/retry"})
        self.assertEqual((done["reply"]["send"], done["session_id"]), ("two", "web"))
        saved = rig.ok("POST", "/api/v1/slash", {"session_id": "web", "text": "/save md"})["reply"]["file"]
        self.assertIn(b"# web", base64.b64decode(saved["content_base64"]))
        new = rig.ok("POST", "/api/v1/slash", {"session_id": "web", "text": "/new"})
        self.assertNotEqual(new["session_id"], "web")
        self.assertIn("slash_command", [r["event"] for r in rig.events()])

    def test_refusals(self):
        rig = chatted("one")
        self.assertEqual(rig.err("POST", "/api/v1/slash", {"session_id": "web", "text": "/nope"}), (404, "not_found"))
        self.assertEqual(rig.err("POST", "/api/v1/slash", {"session_id": "web", "text": "hello"}),
                         (400, "bad_request"))
        self.assertEqual(rig.err("POST", "/api/v1/slash", {"session_id": "crew-wren-x", "text": "/history"}),
                         (400, "bad_request"))
        self.assertEqual(rig.err("POST", "/api/v1/slash", {"text": "/history"}), (400, "bad_request"))
        self.assertEqual(rig.err("GET", "/api/v1/slash", token=None), (401, "unauthorized"))


class TerminalTests(unittest.TestCase):
    def test_the_terminal_switches_session_resends_and_writes_saves(self):
        rig = chatted(steps=["a1", "a2", "a3", "a4"])
        lines = iter(["hello", "/new Plans", "in the new one", "/retry", "/save md mine", "/redraw", "/quit"])
        with mock.patch.object(builtins, "input", lambda prompt="": next(lines)):
            code, out = rig.cli("test-chat", "--session", "cli-test")
        self.assertEqual(code, 0)
        new = next(s for s in rig.agent.sessions.list() if s["title"] == "Plans")
        self.assertEqual([m["text"] for m in rig.agent.sessions.get(new["id"])["messages"]],
                         ["in the new one", "a3"])                                 # /retry: a2 dropped, resent
        self.assertEqual(len(rig.agent.sessions.get("cli-test")["messages"]), 2)
        saved = paths.home_dir() / "exports" / "mine.md"
        self.assertIn("in the new one", saved.read_text(encoding="utf-8"))
        self.assertIn("\033[2J", out)


class TelegramTests(unittest.TestCase):
    def test_the_session_commands_on_telegram(self):
        rig = tg.Rig(["first answer", "second answer", "third answer"])
        rig.send("hello")
        rig.send("/title Errands")
        rig.send("/history")
        self.assertIn("Errands", rig.api.texts()[-1])
        self.assertIn("you: hello", rig.api.texts()[-1])
        rig.send("/retry")
        self.assertEqual(rig.agent.sessions.get(f"telegram-{tg.OWNER}")["messages"][-1]["text"], "second answer")
        rig.send("/save md")
        self.assertTrue(rig.api.texts()[-1].startswith("# Errands"))
        rig.send("/clear")
        rig.send("fresh")
        current = rig.bot.session_id(tg.OWNER)
        self.assertNotEqual(current, f"telegram-{tg.OWNER}")
        self.assertEqual(rig.agent.sessions.get(current)["messages"][0]["text"], "fresh")
        rig.send("/new")
        self.assertEqual(rig.bot.session_id(tg.OWNER), f"telegram-{tg.OWNER}-1")
        rig.send("/nonsense")
        self.assertIn("I don't know that command", rig.api.texts()[-1])


class DiscordTests(unittest.TestCase):
    def test_the_owners_dm_has_the_session_commands_and_guests_do_not(self):
        from tests.test_parity_discord import GUEST, GUEST_DM, OWNER, OWNER_DM, door_rig
        rig = door_rig(steps=["one", "two", "three"])
        rig.discord.post(OWNER_DM, OWNER, "hello")
        rig.discord.post(OWNER_DM, OWNER, "/title DM chat")
        rig.discord.post(OWNER_DM, OWNER, "/retry")
        rig.door.poll_once()
        session = rig.agent.sessions.get(f"discord-{OWNER_DM}")
        self.assertEqual((session["title"], session["messages"][-1]["text"]), ("DM chat", "two"))
        rig.discord.post(GUEST_DM, GUEST, "/history")
        rig.door.poll_once()
        self.assertEqual(rig.discord.sent[-1][1], "three")                       # a guest's /history is just chat


if __name__ == "__main__":
    unittest.main()
