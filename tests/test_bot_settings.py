"""Bot-settings slice tests: each bot's identity, soul, model, permissions, access, voice; its memory
(MEMORY.md, topic files, daily logs, changes with undo), skills (with a GitHub import), uploaded picture,
usage and history; the owner's /commands, the library, routines, and private (Q&A-only) chat.

No real brain (a scripted stand-in answers), no network (the GitHub import is handed a stub), no owner
data: everything lives in a temporary folder. Standard library only.

Run:  python3 -m unittest tests.test_bot_settings -v
"""

import base64
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from tests.support import touch_cmd, assert_private, link_to_file, link_to_dir  # noqa: E402
from unittest import mock

from tests.test_crew import CrewRig, RecordingBrain
from tolkienai import voice
from tolkienai.crew import settings as S
from tolkienai.crew.routines import RoutineStore, describe, next_run
from tolkienai.crew.settings import BotFiles, SettingsError, SkillImporter, mentions, parse_repo, parse_skill
from tolkienai.custom_commands import CustomCommands, expand
from tolkienai.prompts import system_prompt
from tolkienai.secrets import Secrets

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
SECTIONS = {"identity", "soul", "model", "permissions", "access", "voice"}


from tolkienai.crew.bots import TOOL_NAMES  # noqa: E402


class SettingsRig(CrewRig):
    """A crew rig whose commands file and GitHub are its own."""

    def __init__(self, steps=(), **kw):
        super().__init__(steps, **kw)
        self.app.commands = CustomCommands(self.dir / "commands.json")
        self.github = {}                       # url -> bytes (missing = 404)
        self.fetched = []

        def fetch(url):
            self.fetched.append(url)
            return self.github.get(url)

        self.app.skill_importer = SkillImporter(fetch=fetch)
        self.pair("Errin's PC", platform="windows")
        self.node = self.call("GET", "/api/v1/me").json()["node"]

    def ok(self, method, path, body=None, **kw):
        answer = self.call(method, path, body, **kw)
        if answer.status != 200:
            raise AssertionError(f"{method} {path} → {answer.status} {answer.body[:400]!r}")
        return answer.json()

    def err(self, method, path, body=None, **kw):
        answer = self.call(method, path, body, **kw)
        data = answer.json()
        assert set(data) == {"ok", "error", "code"}, data          # the contract's error shape, always
        return answer.status, data["code"]


def skill_md(name, description, body="Do it well."):
    return f"---\nname: {name}\ndescription: {description}\n---\n# {name}\n\n{body}\n".encode()


# ------------------------------------------------------------------ GET / PUT a bot's settings

class BotSettingsApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig(["Here is the draft."])
        self.rig.bot("Wren", "drafts blog posts", tools="files")

    def test_the_detail_carries_every_settings_section_and_keeps_its_old_shape(self):
        one = self.rig.ok("GET", "/api/v1/bots/wren")
        self.assertTrue({"ok", "bot", "tasks", "threads"} | SECTIONS <= set(one))
        self.assertEqual(one["bot"]["personality"], "")                        # the old shape is unchanged
        ident = one["identity"]
        self.assertEqual((ident["name"], ident["blurb"], ident["editable"]), ("Wren", "drafts blog posts",
                                                                              ["name", "blurb", "avatar"]))
        self.assertEqual(ident["avatar"], {"color": one["bot"]["avatar"]["color"], "glyph": "W", "style": "glyph",
                                           "shape": "circle", "body": "pebble", "expression": "calm",
                                           "features": "light", "image": None})
        self.assertEqual(ident["options"]["bodies"], list(S.BODIES))
        self.assertEqual(ident["generate"]["available"], False)                # no image provider: a hook only
        self.assertIn("No image provider", ident["generate"]["why"])
        self.assertEqual(one["soul"], {"text": "", "max_chars": 20000, "where": "added to this bot's prompt on every task"})
        self.assertEqual((one["permissions"]["tools"], one["permissions"]["ask_first"]),
                         (["list_files", "read_file", "write_file"], []))
        self.assertEqual([t["name"] for t in one["permissions"]["available"]],
                         ["list_files", "read_file", "write_file", "run_command", "web_fetch", "web_search",
                          "cli_hub_search", "network_tools"])
        self.assertEqual(one["access"]["doors"], {"app": True, "web": True})
        self.assertIsNone(one["access"]["devices"])
        self.assertFalse(one["access"]["telegram"]["available"])
        self.assertEqual((one["voice"]["read_aloud"], one["voice"]["alerts"], one["voice"]["playback"]["available"]),
                         (False, {"approval_needed": True, "task_done": True, "task_failed": True}, False))

    def test_the_model_picker_shows_what_is_missing_for_a_brain_that_cannot_answer(self):
        choices = {c["name"]: c for c in self.rig.ok("GET", "/api/v1/bots/wren")["model"]["choices"]}
        self.assertEqual(list(choices), ["gemini", "chatgpt", "radium"])
        self.assertEqual((choices["gemini"]["available"], choices["gemini"]["missing"]), (True, ""))
        self.assertEqual((choices["radium"]["available"], choices["radium"]["configured"]), (False, False))
        self.assertIn("RADIUM_API_KEY", choices["radium"]["missing"])
        self.assertIn("not configured", choices["chatgpt"]["missing"])
        status_calls = []
        real = self.rig.agent.status
        with mock.patch.object(self.rig.agent, "status", lambda: status_calls.append(1) or real()):
            self.rig.app._brains_seen = (0.0, {})
            for _ in range(3):                                                 # the app polls every 5 s
                self.rig.ok("GET", "/api/v1/bots/wren")
        self.assertEqual(len(status_calls), 1)                                 # readiness is cached, not re-run
        missing = RecordingBrain(name="chatgpt")
        missing.status = lambda: __import__("tolkienai.brains.base", fromlist=["BrainStatus"]).BrainStatus(
            "sign_in_required", "Not signed in to ChatGPT yet.", "Run: tolkienai login chatgpt")
        rig = SettingsRig(brains={"gemini": RecordingBrain(), "chatgpt": missing})
        rig.bot()
        gpt = next(c for c in rig.ok("GET", "/api/v1/bots/wren")["model"]["choices"] if c["name"] == "chatgpt")
        self.assertEqual((gpt["available"], gpt["configured"], gpt["missing"]),
                         (False, True, "Run: tolkienai login chatgpt"))

    def test_put_changes_each_section_and_says_what_changed(self):
        rig = self.rig
        done = rig.ok("PUT", "/api/v1/bots/wren", {
            "identity": {"name": "Wrenna", "blurb": "drafts and edits posts",
                         "avatar": {"color": "#7aa2d6", "glyph": "🪶", "style": "mascot", "body": "drop",
                                    "expression": "wink", "shape": "rounded", "features": "dark"}},
            "soul": {"text": "Dry wit.\nShort sentences."},
            "permissions": {"tools": ["read_file", "write_file"], "ask_first": ["write_file"]},
            "access": {"doors": {"web": False}, "devices": [rig.node["id"]]},
            "voice": {"read_aloud": True, "voice": "Microsoft Zira Desktop", "alerts": {"task_done": False}}})
        self.assertEqual(done["changed"], ["access", "avatar", "blurb", "name", "permissions", "soul", "tools", "voice"])
        self.assertEqual((done["identity"]["name"], done["identity"]["blurb"], done["bot"]["id"]),
                         ("Wrenna", "drafts and edits posts", "wren"))           # the id never moves
        self.assertEqual({k: done["identity"]["avatar"][k] for k in ("color", "glyph", "style", "body", "expression",
                                                                     "shape", "features")},
                         {"color": "#7aa2d6", "glyph": "🪶", "style": "mascot", "body": "drop", "expression": "wink",
                          "shape": "rounded", "features": "dark"})
        self.assertEqual(done["soul"]["text"], "Dry wit.\nShort sentences.")
        self.assertEqual((done["permissions"]["tools"], done["permissions"]["ask_first"]),
                         (["read_file", "write_file"], ["write_file"]))
        self.assertEqual(done["access"], {**done["access"], "doors": {"app": True, "web": False},
                                          "devices": [rig.node["id"]]})
        self.assertEqual((done["voice"]["read_aloud"], done["voice"]["voice"], done["voice"]["alerts"]["task_done"],
                          done["voice"]["alerts"]["approval_needed"]), (True, "Microsoft Zira Desktop", False, True))
        again = rig.ok("GET", "/api/v1/bots/wren")                              # it is stored, not just echoed
        self.assertEqual((again["identity"]["avatar"]["body"], again["access"]["doors"]["web"]), ("drop", False))
        card = next(c for c in rig.ok("GET", "/api/v1/bots")["bots"] if c["id"] == "wren")   # the list draws it too
        self.assertEqual(card["look"], {"style": "mascot", "shape": "rounded", "body": "drop", "expression": "wink",
                                        "features": "dark", "image": False, "image_updated_at": None})
        same = rig.ok("PUT", "/api/v1/bots/wren", {"soul": {"text": "Dry wit.\nShort sentences."}})
        self.assertEqual(same["changed"], [])
        events = [(e["event"], e.get("decided_by")) for e in rig.events() if e["event"].startswith("bot_")]
        self.assertIn(("bot_edited", f"node:{rig.node['id']}"), events)
        self.assertIn(("bot_settings_changed", f"node:{rig.node['id']}"), events)
        # turning a tool off takes its "ask first" with it
        off = rig.ok("PUT", "/api/v1/bots/wren", {"permissions": {"tools": ["read_file"]}})
        self.assertEqual((off["permissions"]["tools"], off["permissions"]["ask_first"]), (["read_file"], []))
        model = rig.ok("PUT", "/api/v1/bots/wren", {"model": {"brain": "gemini"}})
        self.assertEqual((model["model"]["brain"], model["changed"]), ("gemini", ["brain"]))
        back = rig.ok("PUT", "/api/v1/bots/wren", {"model": {"brain": None}})
        self.assertIsNone(back["model"]["brain"])

    def test_the_chief_takes_a_soul_a_look_and_the_owners_own_name_blurb_brain_and_tools(self):
        rig = self.rig
        done = rig.ok("PUT", "/api/v1/bots/chief", {"soul": {"text": "Call me Errin."},
                                                    "identity": {"avatar": {"style": "mascot", "body": "star"}},
                                                    "voice": {"alerts": {"task_failed": False}}})
        self.assertEqual(sorted(done["changed"]), ["avatar", "soul", "voice"])
        self.assertEqual((done["soul"]["text"], done["identity"]["avatar"]["body"], done["identity"]["editable"]),
                         ("Call me Errin.", "star", ["name", "blurb", "avatar"]))
        self.assertTrue(done["model"]["editable"] and done["permissions"]["editable"])
        self.assertFalse(done["access"]["editable"])                     # the doors are the service's settings
        self.assertEqual(rig.err("PUT", "/api/v1/bots/chief", {"access": {"doors": {"app": False}}}),
                         (400, "bad_request"))

    def test_the_chief_has_its_own_default_soul_until_the_owner_writes_one(self):
        rig = self.rig
        from tolkienai.crew.bots import DEFAULT_CHIEF_SOUL
        chief = rig.ok("GET", "/api/v1/bots/chief")["soul"]
        self.assertEqual((chief["text"], chief["is_default"], chief["default_text"]),
                         (DEFAULT_CHIEF_SOUL, True, DEFAULT_CHIEF_SOUL))
        self.assertTrue(chief["text"].startswith("Steward and coordinator of your team"))
        bot = rig.ok("GET", "/api/v1/bots/wren")["soul"]                     # a starter bot's soul is not the chief's
        self.assertEqual(bot["text"], "")
        self.assertNotIn("is_default", bot)
        rig.ok("PUT", "/api/v1/bots/chief", {"soul": {"text": "Call me Errin."}})
        mine = rig.ok("GET", "/api/v1/bots/chief")["soul"]
        self.assertEqual((mine["text"], mine["is_default"]), ("Call me Errin.", False))

    def test_bad_settings_are_refused_in_plain_words_and_change_nothing(self):
        rig = self.rig
        for body in ({}, {"colour": {}}, {"soul": "text"}, {"soul": {"text": 5}}, {"soul": {"words": "x"}},
                     {"identity": {"title": "x"}}, {"identity": {"avatar": {"body": "dragon"}}},
                     {"identity": {"avatar": {"style": "image"}}},                 # no picture uploaded
                     {"identity": {"avatar": {"color": "red"}}}, {"identity": {"name": ""}},
                     {"identity": {"avatar": {"url": "http://x"}}},
                     {"model": {"brain": "radium"}}, {"model": {"brain": 3}}, {"model": {}},
                     {"permissions": {"tools": ["sudo"]}}, {"permissions": {"ask_first": ["run_command"]}},
                     {"permissions": {"tools": "all"}}, {"permissions": {"approve": []}},
                     {"access": {"doors": {"telegram": True}}}, {"access": {"doors": {"pager": True}}},
                     {"access": {"doors": {"app": "yes"}}}, {"access": {"devices": ["laptop"]}},
                     {"access": {"who": "all"}}, {"voice": {"alerts": {"pager": True}}},
                     {"voice": {"read_aloud": "on"}}, {"voice": {"speed": 2}},
                     {"soul": {"text": "x" * 20_001}}):
            status, code = rig.err("PUT", "/api/v1/bots/wren", body)
            self.assertEqual((status, code), (400, "bad_request"), body)
        self.assertEqual(rig.err("PUT", "/api/v1/bots/nobody", {"soul": {"text": "x"}}), (404, "not_found"))
        one = rig.ok("GET", "/api/v1/bots/wren")
        self.assertEqual((one["soul"]["text"], one["identity"]["avatar"]["style"], one["bot"]["tools"]),
                         ("", "glyph", ["list_files", "read_file", "write_file"]))

    def test_who_may_call_what(self):
        rig = self.rig
        reads = ["/api/v1/bots/wren/usage", "/api/v1/bots/wren/history", "/api/v1/bots/wren/skills",
                 "/api/v1/bots/wren/memory", "/api/v1/bots/wren/memory/topics", "/api/v1/bots/wren/memory/logs",
                 "/api/v1/bots/wren/memory/changes", "/api/v1/commands", "/api/v1/library", "/api/v1/routines"]
        writes = [("PUT", "/api/v1/bots/wren", {"soul": {"text": "x"}}), ("PUT", "/api/v1/bots/wren/memory", {"text": "x"}),
                  ("POST", "/api/v1/bots/wren/memory/topics", {"name": "x"}),
                  ("PUT", "/api/v1/bots/wren/memory/topics/x", {"text": "x"}),
                  ("POST", "/api/v1/bots/wren/skills/import", {"repo": "a/b"}),
                  ("PUT", "/api/v1/bots/wren/avatar", {"image": "eA=="}),
                  ("POST", "/api/v1/commands", {"name": "x", "prompt": "y"}),
                  ("POST", "/api/v1/routines", {"bot": "wren", "text": "x", "schedule": {"kind": "daily", "at": "08:00"}})]
        for method, path, body in [("GET", p, None) for p in reads] + writes:
            for token in (None, "not-a-token"):
                self.assertEqual(rig.err(method, path, body, token=token), (401, "unauthorized"), (method, path))
            self.assertEqual(rig.call(method, path, body, token=None, peer="192.168.1.50").status, 403)
        chat_only = rig.pair("Kitchen tablet", capabilities=["chat"], use=False)["token"]
        for path in reads:
            self.assertEqual(rig.call("GET", path, token=chat_only).status, 200, path)
        for method, path, body in writes:
            self.assertEqual(rig.err(method, path, body, token=chat_only), (403, "forbidden"), (method, path))
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren")["soul"]["text"], "")
        for method, path in (("POST", "/api/v1/library"), ("DELETE", "/api/v1/commands"), ("PATCH", "/api/v1/routines"),
                             ("DELETE", "/api/v1/bots/wren/memory"), ("GET", "/api/v1/bots/wren/skills/import"),
                             ("POST", "/api/v1/bots/wren/usage"), ("GET", "/api/v1/bots/wren/memory/changes/c-12345678/undo")):
            self.assertEqual(rig.err(method, path, {}), (405, "bad_request"), (method, path))


class ReviewFixTests(unittest.TestCase):
    """Things a review of this slice found, each pinned by a test."""

    def test_a_skill_can_never_be_named_like_the_skill_index(self):
        rig = SettingsRig(["ok"])
        rig.bot()
        rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "keep me"})
        skill, _ = rig.crew.files.add_skill("wren", "index.json", "# x\n\nbody", source="github:a/b")
        self.assertEqual(skill["name"], "index-json")
        self.assertTrue((rig.crew.files.root / "wren" / "skills" / "index.json").is_file())
        self.assertEqual([s["name"] for s in rig.ok("GET", "/api/v1/bots/wren/skills")["skills"]], ["index-json"])
        self.assertEqual(rig.crew.files.prompt_context("wren", "hello")["memory"], "keep me")

    def test_one_damaged_part_never_drops_the_rest_of_a_turns_notes(self):
        rig = SettingsRig(["ok"])
        rig.ok("PUT", "/api/v1/bots/chief", {"soul": {"text": "Call me Errin."}})
        rig.ok("PUT", "/api/v1/bots/chief/memory", {"text": "keep me"})
        (rig.crew.files.root / "chief" / "skills").mkdir()
        (rig.crew.files.root / "chief" / "skills" / "index.json").write_text("{not json")
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-d", "text": "hi"})
        system = rig.brain.seen[-1]["system"]
        self.assertIn("Call me Errin.", system)
        self.assertIn("keep me", system)

    def test_notes_are_limited_by_characters_not_bytes(self):
        rig = SettingsRig(["ok"])
        rig.bot()
        text = "日本語のメモ。" * 1287 + "END"                                    # 9,012 characters, ~27 KB
        rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": text})
        self.assertEqual(rig.crew.files.prompt_context("wren", "x")["memory"], text)

    def test_a_removed_bots_files_and_routines_are_set_aside(self):
        rig = SettingsRig()
        rig.now = time.mktime((2026, 11, 16, 7, 0, 0, 0, 0, -1))
        rig.bot()
        rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "old wren"})
        rig.ok("PUT", "/api/v1/bots/wren", {"access": {"doors": {"app": False}}})
        rig.ok("POST", "/api/v1/routines", {"bot": "wren", "text": "x", "schedule": {"kind": "daily", "at": "08:00"}})
        rig.crew.remove_bot("wren", by="test-owner")
        self.assertEqual(rig.ok("GET", "/api/v1/routines")["routines"], [])
        self.assertTrue(any(p.name.startswith(".removed-wren-") for p in rig.crew.files.root.iterdir()))
        rig.bot()                                                                # a new Wren starts clean
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren/memory")["text"], "")
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren")["access"]["doors"]["app"], True)
        self.assertIn("bot_files_retired", [e["event"] for e in rig.events()])

    def test_a_settings_save_builds_on_whatever_another_device_saved_meanwhile(self):
        rig = SettingsRig()
        rig.bot()
        files = rig.crew.files
        files.save_settings("wren", {"voice": dict(files.settings("wren")["voice"], voice="Zira")})
        after = files.save_settings("wren", lambda now: {"access": dict(now["access"], devices=["n-00000001"])})
        self.assertEqual((after["voice"]["voice"], after["access"]["devices"]), ("Zira", ["n-00000001"]))

    def test_letting_the_chief_pick_skips_a_bot_that_would_refuse(self):
        rig = SettingsRig()
        rig.bot("Ada", "android builds")
        rig.ok("PUT", "/api/v1/bots/ada", {"access": {"doors": {"app": False}}})
        picked = rig.ok("POST", "/api/v1/bots/chief/tasks", {"text": "fix the android build", "delegate": True})
        self.assertEqual(picked["task"]["bot"], "chief")                        # Ada takes no app work: the chief keeps it

    def test_ask_first_never_asks_about_what_would_be_refused_anyway(self):
        rig = SettingsRig([[("web_fetch", {"url": "http://127.0.0.1:8787/api/status"})], "Refused."])
        rig.bot("Ada", "reads pages", tools=["web_fetch"])
        rig.ok("PUT", "/api/v1/bots/ada", {"permissions": {"ask_first": ["web_fetch"]}})
        task, _ = rig.do("read http://127.0.0.1:8787/api/status", bot="ada")
        self.assertEqual(task["tools_used"][0]["status"], "refused")
        self.assertEqual(rig.queue.list(include_closed=True), [])               # no approval was asked for

    def test_chatgpt_keeps_the_owners_notes_off_the_command_line(self):
        from tolkienai.brains.chatgpt_codex import ChatGPTCodexBrain
        from tolkienai.prompts import standing_prompt
        system = system_prompt("Errin Tolkien") + "\n\n" + standing_prompt("Errin Tolkien", {"memory": "my bank is X"},
                                                                            "Call me Errin.")
        rules, notes = ChatGPTCodexBrain.split_system(system)
        self.assertEqual(rules, system_prompt("Errin Tolkien"))
        self.assertIn("my bank is X", notes)
        self.assertIn("Call me Errin.", notes)
        brain = ChatGPTCodexBrain.__new__(ChatGPTCodexBrain)
        brain.cfg = {}
        brain._base_overrides = lambda: []
        args = brain.command("codex", system, SettingsRig().dir)
        self.assertFalse(any("my bank is X" in a or "Call me Errin." in a for a in args))
        sent = next(json.loads(a.split("=", 1)[1]) for a in args if a.startswith("developer_instructions="))
        self.assertTrue(sent.startswith(system_prompt("Errin Tolkien")))         # the rules still go where they went


class RealSocketTests(unittest.TestCase):
    def test_put_and_a_picture_work_through_the_real_socket(self):
        import threading
        import urllib.request
        from tolkienai import service
        rig = SettingsRig()
        rig.bot()
        rig.cfg["service"]["port"] = 0
        httpd = service.make_server(rig.agent)
        httpd.RequestHandlerClass.app = rig.app
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}/api/v1/bots/wren"

        def send(method, path, body=None):
            request = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                             headers={"Authorization": f"Bearer {rig.token}", "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.headers.get("Content-Type"), response.read()

        try:
            _, raw = send("PUT", "", {"soul": {"text": "Through the socket."}})
            self.assertEqual(json.loads(raw)["soul"]["text"], "Through the socket.")
            send("PUT", "/avatar", {"image": base64.b64encode(PNG).decode()})
            kind, raw = send("GET", "/avatar")
            self.assertEqual((kind, raw), ("image/png", PNG))
            _, raw = send("DELETE", "/avatar")
            self.assertIsNone(json.loads(raw)["identity"]["avatar"]["image"])
        finally:
            httpd.shutdown()
            httpd.server_close()


# ------------------------------------------------------------------ the soul, memory and skills reach the brain

class StandingContextTests(unittest.TestCase):
    def test_the_chiefs_soul_and_memory_join_every_chat_turn_and_nothing_changes_without_them(self):
        rig = SettingsRig(["one", "two"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-a", "text": "hello"})
        self.assertEqual(rig.brain.seen[-1]["system"], system_prompt("Errin Tolkien", tools=True))   # unchanged
        rig.ok("PUT", "/api/v1/bots/chief", {"soul": {"text": "Call me Errin. {Braces} are fine."}})
        rig.ok("PUT", "/api/v1/bots/chief/memory", {"text": "- The Dell is the test PC."})
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-a", "text": "hello again"})
        system = rig.brain.seen[-1]["system"]
        self.assertTrue(system.startswith(system_prompt("Errin Tolkien", tools=True)))
        self.assertIn("Standing instructions from Errin Tolkien", system)
        self.assertIn("Call me Errin. {Braces} are fine.", system)
        self.assertIn("never override the rules above", system)
        self.assertIn("- The Dell is the test PC.", system)
        self.assertIn("you cannot change them yourself", system)

    def test_a_bots_memory_topics_and_skills_join_its_task_but_its_logs_never_do(self):
        rig = SettingsRig(["first", "second", "third"])
        rig.bot("Ada", "android stuff", personality="Plain words.")
        rig.ok("PUT", "/api/v1/bots/ada/memory", {"text": "Errin's phone is a Pixel."})
        rig.ok("POST", "/api/v1/bots/ada/memory/topics", {"name": "wifi", "text": "The router is in the hall."})
        rig.ok("POST", "/api/v1/bots/ada/memory/topics", {"name": "bench-device", "text": "Bench phone: test only."})
        rig.crew.files.add_skill("ada", "android-build", skill_md("android-build", "Building Android apps with Gradle",
                                                                  "Run ./gradlew assembleDebug.").decode(),
                                 source="github:x/y")
        rig.crew.files.add_skill("ada", "edl", skill_md("edl", "Qualcomm device work with firehose loaders").decode(),
                                 source="github:x/y")
        rig.do("fix the android build please", bot="ada")
        system = rig.brain.seen[-1]["system"]
        self.assertIn("Plain words.", system)                                  # its soul (personality), as before
        self.assertIn("Errin's phone is a Pixel.", system)
        self.assertIn("Topic notes on file: bench-device, wifi.", system)
        self.assertNotIn("The router is in the hall.", system)                 # not about the wifi: name only
        self.assertIn("- android-build: Building Android apps with Gradle", system)
        self.assertIn("Run ./gradlew assembleDebug.", system)                  # about the build: the whole skill
        self.assertNotIn("firehose", system.split("Skills Errin Tolkien installed")[1].split("- edl")[0])
        self.assertNotIn("Standing instructions from", system)                 # a bot's soul is its own paragraph
        rig.do("the wifi keeps dropping", bot="ada")
        self.assertIn("The router is in the hall.", rig.brain.seen[-1]["system"])
        rig.ok("PUT", "/api/v1/bots/ada/skills/android-build", {"enabled": False})
        rig.do("the android build again", bot="ada")
        system = rig.brain.seen[-1]["system"]
        self.assertNotIn("android-build", system)                              # off = never used
        logs = rig.ok("GET", "/api/v1/bots/ada/memory/logs")["logs"]
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["lines"], 3)
        self.assertIn("“fix the android build please” → complete · gemini · 110 tok", logs[0]["text"])
        self.assertNotIn("fix the android build please", system)               # a log is never in a prompt

    def test_private_mode_sends_the_message_alone_and_keeps_nothing(self):
        rig = SettingsRig(["remembered", "q&a answer", "after"])
        rig.ok("PUT", "/api/v1/bots/chief", {"soul": {"text": "Call me Errin."}})
        rig.ok("PUT", "/api/v1/bots/chief/memory", {"text": "secret plans"})
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-p", "text": "remember the plan"})
        rig.bot()
        answer = rig.ok("POST", "/api/v1/chat", {"session_id": "windows-p", "text": "ask Wren what 2+2 is",
                                                 "private": True})
        self.assertEqual((answer["private"], answer["text"], answer["brain"]), (True, "q&a answer", "gemini"))
        self.assertNotIn("task", answer)                                       # no hand-over: Q&A only
        seen = rig.brain.seen[-1]
        self.assertEqual((seen["system"], seen["tools"], seen["texts"]),
                          ("You are TolkienAI, a personal AI assistant.", [], ["ask Wren what 2+2 is"]))
        self.assertNotIn("Errin", seen["system"])                              # no owner name in private mode
        self.assertEqual(answer["counter"]["turn"]["total_tokens"], 110)        # still counted
        history = rig.ok("GET", "/api/v1/chat/history?session_id=windows-p")["messages"]
        self.assertEqual([m["text"] for m in history], ["remember the plan", "remembered"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-p", "text": "and now?"})
        self.assertNotIn("2+2", " ".join(rig.brain.seen[-1]["texts"]))          # it never becomes context
        log = rig.ok("GET", "/api/v1/bots/chief/memory/logs")["logs"][0]["text"]
        self.assertIn("private Q&A (app) — not kept", log)
        self.assertNotIn("2+2", log)
        self.assertEqual(rig.err("POST", "/api/v1/chat", {"session_id": "w", "text": "x", "private": "yes"}),
                         (400, "bad_request"))

    # Gemini with no system prompt at all: tests/test_slice0.py, test_a_private_turn_sends_no_system_instruction_at_all


# ------------------------------------------------------------------ memory: MEMORY.md, topics, logs, changes, undo

class MemoryApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.rig.bot()

    def test_memory_md_is_read_and_saved_and_each_save_is_a_change(self):
        rig = self.rig
        empty = rig.ok("GET", "/api/v1/bots/wren/memory")
        self.assertEqual((empty["file"], empty["text"], empty["max_chars"], empty["updated_at"]),
                         ("MEMORY.md", "", 20000, None))
        saved = rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "one\ntwo\r\n"})
        self.assertEqual((saved["text"], saved["change"]["action"], saved["change"]["added"]), ("one\ntwo\n", "created", 2))
        self.assertEqual((saved["change"]["by"], saved["change"]["by_name"]), (f"node:{rig.node['id']}", "Errin's PC"))
        same = rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "one\ntwo\n"})
        self.assertIsNone(same["change"])
        edited = rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "one\nthree\n"})["change"]
        self.assertEqual((edited["action"], edited["added"], edited["removed"]), ("edited", 1, 1))
        self.assertIn("-two", edited["diff"])
        self.assertIn("+three", edited["diff"])
        self.assertEqual([c["action"] for c in rig.ok("GET", "/api/v1/bots/wren/memory/changes")["changes"]],
                         ["edited", "created"])                                   # newest first
        for body in ({"text": "x" * 20_001}, {"words": "x"}, {"text": 3}, {}):
            self.assertEqual(rig.err("PUT", "/api/v1/bots/wren/memory", body), (400, "bad_request"), body)
        self.assertEqual(rig.err("GET", "/api/v1/bots/nobody/memory"), (404, "not_found"))
        self.assertIn("memory_changed", [e["event"] for e in rig.events()])

    def test_topic_files_are_listed_created_edited_and_deleted(self):
        rig = self.rig
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren/memory/topics")["topics"], [])
        made = rig.ok("POST", "/api/v1/bots/wren/memory/topics", {"name": "My Clients.md", "text": "Acme"})
        self.assertEqual((made["topic"]["name"], made["topic"]["text"], made["change"]["file"]),
                         ("my-clients", "Acme", "topics/my-clients.md"))
        self.assertEqual(rig.err("POST", "/api/v1/bots/wren/memory/topics", {"name": "my clients"}), (409, "conflict"))
        blank = rig.ok("POST", "/api/v1/bots/wren/memory/topics", {"name": "wifi"})
        self.assertEqual((blank["topic"]["text"], blank["change"]["action"]), ("", "created"))
        listed = rig.ok("GET", "/api/v1/bots/wren/memory/topics")["topics"]
        self.assertEqual([(t["name"], t["bytes"]) for t in listed], [("my-clients", 4), ("wifi", 0)])
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren/memory/topics/my-clients")["topic"]["text"], "Acme")
        edited = rig.ok("PUT", "/api/v1/bots/wren/memory/topics/my-clients", {"text": "Acme\nGlobex"})
        self.assertEqual((edited["topic"]["text"], edited["change"]["added"]), ("Acme\nGlobex", 1))
        put_new = rig.ok("PUT", "/api/v1/bots/wren/memory/topics/garden", {"text": "roses"})   # PUT can create too
        self.assertEqual(put_new["change"]["action"], "created")
        gone = rig.ok("DELETE", "/api/v1/bots/wren/memory/topics/wifi")
        self.assertEqual((gone["change"]["action"], [t["name"] for t in gone["topics"]]),
                         ("deleted", ["garden", "my-clients"]))
        for method, path, body, want in (("GET", "/api/v1/bots/wren/memory/topics/wifi", None, (404, "not_found")),
                                         ("DELETE", "/api/v1/bots/wren/memory/topics/wifi", None, (404, "not_found")),
                                         ("POST", "/api/v1/bots/wren/memory/topics", {"name": "!!!"}, (400, "bad_request")),
                                         ("POST", "/api/v1/bots/wren/memory/topics", {"text": "x"}, (400, "bad_request")),
                                         ("PUT", "/api/v1/bots/wren/memory/topics/a", {"text": "x" * 50_001},
                                          (400, "bad_request")),
                                         ("GET", "/api/v1/bots/wren/memory/topics/..", None, (404, "not_found"))):
            self.assertEqual(rig.err(method, path, body), want, (method, path))

    def test_undo_puts_a_file_back_as_it_was_before_that_change(self):
        rig = self.rig
        first = rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "v1"})["change"]
        second = rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "v2"})["change"]
        undone = rig.ok("POST", f"/api/v1/bots/wren/memory/changes/{second['id']}/undo")
        self.assertEqual((undone["change"]["action"], undone["change"]["undo_of"]), ("undone", second["id"]))
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren/memory")["text"], "v1")
        marked = {c["id"]: c for c in undone["changes"]}
        self.assertEqual(marked[second["id"]]["undone_by"], undone["change"]["id"])
        self.assertEqual(rig.err("POST", f"/api/v1/bots/wren/memory/changes/{second['id']}/undo"), (409, "conflict"))
        redo = rig.ok("POST", f"/api/v1/bots/wren/memory/changes/{undone['change']['id']}/undo")   # undo the undo
        self.assertEqual((rig.ok("GET", "/api/v1/bots/wren/memory")["text"], redo["change"]["action"]), ("v2", "undone"))
        # the first change has later ones on top: undoing it would lose them, so it asks first
        self.assertEqual(rig.err("POST", f"/api/v1/bots/wren/memory/changes/{first['id']}/undo"), (409, "conflict"))
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren/memory")["text"], "v2")
        rig.ok("POST", f"/api/v1/bots/wren/memory/changes/{first['id']}/undo", {"force": True})   # before the first: no file
        self.assertFalse((rig.crew.files.root / "wren" / "MEMORY.md").exists())
        self.assertEqual(rig.err("POST", f"/api/v1/bots/wren/memory/changes/{first['id']}/undo", {"force": "yes"}),
                         (400, "bad_request"))
        made = rig.ok("POST", "/api/v1/bots/wren/memory/topics", {"name": "wifi", "text": "hall"})["change"]
        deleted = rig.ok("DELETE", "/api/v1/bots/wren/memory/topics/wifi")["change"]
        rig.ok("POST", f"/api/v1/bots/wren/memory/changes/{deleted['id']}/undo")
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren/memory/topics/wifi")["topic"]["text"], "hall")
        rig.ok("POST", f"/api/v1/bots/wren/memory/changes/{made['id']}/undo")
        self.assertEqual(rig.err("GET", "/api/v1/bots/wren/memory/topics/wifi"), (404, "not_found"))
        self.assertEqual(rig.err("POST", "/api/v1/bots/wren/memory/changes/c-00000000/undo"), (404, "not_found"))
        self.assertIn("memory_change_undone", [e["event"] for e in rig.events()])

    def test_undo_refuses_a_damaged_record(self):
        rig = self.rig
        change = rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "v1"})["change"]
        snap = rig.crew.files.root / "wren" / "memory" / "history" / f"{change['id']}.json"
        snap.write_text(json.dumps({"file": "../../bots.json", "before": "x", "after": "v1"}))
        self.assertEqual(rig.err("POST", f"/api/v1/bots/wren/memory/changes/{change['id']}/undo"), (409, "conflict"))
        snap.unlink()
        self.assertEqual(rig.err("POST", f"/api/v1/bots/wren/memory/changes/{change['id']}/undo"), (409, "conflict"))
        self.assertEqual(rig.ok("GET", "/api/v1/bots/wren/memory")["text"], "v1")

    def test_daily_logs_list_with_their_text_newest_first(self):
        rig = self.rig
        files = rig.crew.files
        files.append_log("wren", "older day", when=time.mktime((2026, 11, 13, 9, 5, 0, 0, 0, -1)))
        files.append_log("wren", "newer   day\nwith a break", when=time.mktime((2026, 11, 14, 22, 40, 0, 0, 0, -1)))
        logs = rig.ok("GET", "/api/v1/bots/wren/memory/logs")
        self.assertEqual([(l["date"], l["text"], l["lines"]) for l in logs["logs"]],
                         [("2026-11-14", "- 22:40 · newer day with a break\n", 1),
                          ("2026-11-13", "- 09:05 · older day\n", 1)])
        self.assertIn("Never added to a conversation", logs["how"])
        self.assertEqual(rig.ok("GET", "/api/v1/bots/chief/memory/logs")["logs"], [])


# ------------------------------------------------------------------ skills

class SkillsApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.rig.bot("Ada", "android stuff")
        gh = self.rig.github
        gh["https://api.github.com/repos/someone/one-skill/contents/"] = json.dumps(
            [{"name": "SKILL.md", "type": "file", "path": "SKILL.md"}, {"name": "run.sh", "type": "file"}]).encode()
        gh["https://raw.githubusercontent.com/someone/one-skill/HEAD/SKILL.md"] = skill_md(
            "Fastboot Helper", "Fastboot operations for Android devices")
        gh["https://api.github.com/repos/someone/pack/contents/"] = json.dumps(
            [{"name": "README.md", "type": "file"}, {"name": "skills", "type": "dir", "path": "skills"}]).encode()
        gh["https://api.github.com/repos/someone/pack/contents/skills"] = json.dumps(
            [{"name": "edl", "type": "dir", "path": "skills/edl"}, {"name": "adb", "type": "dir", "path": "skills/adb"},
             {"name": "notes", "type": "dir", "path": "skills/notes"}]).encode()
        gh["https://raw.githubusercontent.com/someone/pack/HEAD/skills/edl/SKILL.md"] = skill_md(
            "edl", "Qualcomm EDL work with firehose loaders")
        gh["https://raw.githubusercontent.com/someone/pack/HEAD/skills/adb/SKILL.md"] = b"# adb\n\nWorking over ADB.\n"

    def test_import_from_github_list_switch_read_and_delete(self):
        rig = self.rig
        self.assertEqual(rig.ok("GET", "/api/v1/bots/ada/skills")["skills"], [])
        one = rig.ok("POST", "/api/v1/bots/ada/skills/import", {"repo": "someone/one-skill"})
        self.assertEqual((one["repo"], [s["name"] for s in one["imported"]], one["updated"]),
                         ("someone/one-skill", ["fastboot-helper"], []))
        skill = one["imported"][0]
        self.assertEqual((skill["description"], skill["source"], skill["enabled"]),
                         ("Fastboot operations for Android devices", "github:someone/one-skill", True))
        pack = rig.ok("POST", "/api/v1/bots/ada/skills/import", {"repo": "https://github.com/someone/pack"})
        self.assertEqual(sorted(s["name"] for s in pack["imported"]), ["adb", "edl"])   # notes/ has no SKILL.md
        self.assertEqual(next(s for s in pack["imported"] if s["name"] == "adb")["description"], "Working over ADB.")
        self.assertEqual(sum(1 for url in rig.fetched if "api.github.com" in url), 3)    # two listings for the pack
        again = rig.ok("POST", "/api/v1/bots/ada/skills/import", {"repo": "someone/one-skill"})
        self.assertEqual(([s["name"] for s in again["updated"]], again["imported"]), (["fastboot-helper"], []))
        names = [s["name"] for s in rig.ok("GET", "/api/v1/bots/ada/skills")["skills"]]
        self.assertEqual(names, ["adb", "edl", "fastboot-helper"])
        off = rig.ok("PUT", "/api/v1/bots/ada/skills/edl", {"enabled": False})["skill"]
        self.assertEqual(off["enabled"], False)
        full = rig.ok("GET", "/api/v1/bots/ada/skills/edl")["skill"]
        self.assertIn("firehose loaders", full["text"])
        gone = rig.ok("DELETE", "/api/v1/bots/ada/skills/edl")
        self.assertEqual((gone["deleted"], [s["name"] for s in gone["skills"]]), ("edl", ["adb", "fastboot-helper"]))
        self.assertFalse((rig.crew.files.root / "ada" / "skills" / "edl").exists())
        events = [e["event"] for e in rig.events()]
        self.assertTrue({"skills_imported", "skill_switched", "skill_deleted"} <= set(events))

    def test_import_refusals(self):
        rig = self.rig
        for body, want in (({"repo": "nobody/nothing"}, (404, "not_found")),
                           ({"repo": "someone"}, (400, "bad_request")),
                           ({"repo": "https://gitlab.com/a/b"}, (400, "bad_request")),
                           ({"repo": "a/../b"}, (400, "bad_request")),
                           ({"repo": 5}, (400, "bad_request")),
                           ({"repo": "a/b", "branch": "x"}, (400, "bad_request"))):
            self.assertEqual(rig.err("POST", "/api/v1/bots/ada/skills/import", body), want, body)
        rig.github["https://api.github.com/repos/someone/empty/contents/"] = b"[]"
        self.assertEqual(rig.err("POST", "/api/v1/bots/ada/skills/import", {"repo": "someone/empty"}), (404, "not_found"))
        for method, path, body in (("PUT", "/api/v1/bots/ada/skills/nope", {"enabled": True}),
                                   ("DELETE", "/api/v1/bots/ada/skills/nope", None),
                                   ("GET", "/api/v1/bots/ada/skills/nope", None)):
            self.assertEqual(rig.err(method, path, body), (404, "not_found"), (method, path))
        rig.ok("POST", "/api/v1/bots/ada/skills/import", {"repo": "someone/one-skill"})
        self.assertEqual(rig.err("PUT", "/api/v1/bots/ada/skills/fastboot-helper", {"enabled": "no"}), (400, "bad_request"))

    def test_repository_names_and_skill_files_are_read_strictly(self):
        self.assertEqual(parse_repo("someone/pack"), ("someone", "pack", "", ""))
        self.assertEqual(parse_repo("https://github.com/someone/pack/tree/main/skills/edl"),
                         ("someone", "pack", "main", "skills/edl"))
        self.assertEqual(parse_repo("someone/pack/skills/edl/SKILL.md"), ("someone", "pack", "", "skills/edl"))
        self.assertEqual(parse_repo("https://github.com/someone/pack.git"), ("someone", "pack", "", ""))
        for bad in ("", "x", "http://github.com/a/b", "https://evil.example/a/b", "a/b/../c", "-a/b", "a/..", "a/."):
            with self.assertRaises(SettingsError, msg=bad):
                parse_repo(bad)
        self.assertEqual(parse_skill("---\nname: 'A B'\ndescription: >\n---\n# Title\nFirst line.\n"),
                         ("A B", "First line."))
        with self.assertRaises(SettingsError):
            S.https_get("https://example.com/x")                                # only GitHub is ever fetched

    def test_a_skill_or_topic_is_about_a_message_by_its_name_or_its_words(self):
        self.assertTrue(mentions("fix the Android build", "android-build"))
        self.assertTrue(mentions("analyse this installer", "windows-installer-analysis"))
        self.assertTrue(mentions("my wifi is down", "wifi"))
        self.assertFalse(mentions("wifi-ish", "wi"))
        self.assertFalse(mentions("hello there", "android-build", "Building Android apps"))
        self.assertTrue(mentions("flash the firmware with the loader", "edl", "Qualcomm firmware loader flashing"))


# ------------------------------------------------------------------ the uploaded picture

class AvatarApiTests(unittest.TestCase):
    def test_upload_show_and_remove_a_picture(self):
        rig = SettingsRig()
        rig.bot()
        self.assertEqual(rig.err("GET", "/api/v1/bots/wren/avatar"), (404, "not_found"))
        done = rig.ok("PUT", "/api/v1/bots/wren/avatar", {"image": base64.b64encode(PNG).decode()})
        image = done["identity"]["avatar"]["image"]
        self.assertEqual((image["type"], image["bytes"], image["url"], done["identity"]["avatar"]["style"]),
                         ("image/png", len(PNG), "/api/v1/bots/wren/avatar", "image"))
        shown = rig.call("GET", "/api/v1/bots/wren/avatar")
        self.assertEqual((shown.status, shown.content_type, shown.body), (200, "image/png", PNG))
        assert_private(self, rig.crew.files.root / "wren" / "avatar.png")
        for body in ({"image": "not base64!"}, {"image": base64.b64encode(b"GIF8 nope").decode()},
                     {"image": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * S.IMAGE_MAX).decode()}, {"img": "x"}):
            self.assertEqual(rig.err("PUT", "/api/v1/bots/wren/avatar", body)[0], 400 if len(json.dumps(body)) < 262_000
                             else 413, str(body)[:40])
        removed = rig.ok("DELETE", "/api/v1/bots/wren/avatar")
        self.assertEqual((removed["identity"]["avatar"]["image"], removed["identity"]["avatar"]["style"]),
                         (None, "mascot"))
        self.assertEqual(rig.err("GET", "/api/v1/bots/wren/avatar"), (404, "not_found"))
        self.assertEqual([e["event"] for e in rig.events() if e["event"].startswith("bot_avatar")],
                         ["bot_avatar_uploaded", "bot_avatar_removed"])


# ------------------------------------------------------------------ voice (ElevenLabs text-to-speech)

def _give_elevenlabs_key(rig, key="sk-test-only-0001"):
    path = Path(tempfile.mkdtemp()) / "secrets.env"
    path.write_text(f"ELEVENLABS_API_KEY={key}\n")
    path.chmod(0o600)
    rig.agent.secrets = Secrets(path)


class VoiceSpeakApiTests(unittest.TestCase):
    def test_playback_is_unavailable_without_a_key_and_speak_falls_back(self):
        rig = SettingsRig()
        rig.bot()
        playback = rig.ok("GET", "/api/v1/bots/wren")["voice"]["playback"]
        self.assertEqual((playback["available"], playback["provider"]), (False, None))
        self.assertEqual(rig.err("POST", "/api/v1/bots/wren/speak", {"text": "hello"}),
                         (503, "voice_unavailable"))

    def test_playback_is_available_once_a_key_is_configured(self):
        rig = SettingsRig()
        rig.bot()
        _give_elevenlabs_key(rig)
        playback = rig.ok("GET", "/api/v1/bots/wren")["voice"]["playback"]
        self.assertEqual((playback["available"], playback["provider"]), (True, "elevenlabs"))

    def test_speak_returns_audio_bytes_from_the_configured_provider(self):
        rig = SettingsRig()
        rig.bot()
        _give_elevenlabs_key(rig)
        with mock.patch.object(voice, "synthesize", return_value=b"FAKE-MP3-BYTES") as synth:
            answer = rig.call("POST", "/api/v1/bots/wren/speak", {"text": "hello there"})
        self.assertEqual((answer.status, answer.content_type, answer.body), (200, "audio/mpeg", b"FAKE-MP3-BYTES"))
        synth.assert_called_once()
        self.assertEqual(synth.call_args.kwargs.get("voice_id"), "")

    def test_speak_uses_the_bots_own_voice_id_when_set(self):
        rig = SettingsRig()
        rig.bot()
        _give_elevenlabs_key(rig)
        rig.ok("PUT", "/api/v1/bots/wren", {"voice": {"voice": "custom-voice-id"}})
        with mock.patch.object(voice, "synthesize", return_value=b"X") as synth:
            rig.call("POST", "/api/v1/bots/wren/speak", {"text": "hi"})
        _, kwargs = synth.call_args
        self.assertEqual(kwargs.get("voice_id"), "custom-voice-id")

    def test_speak_rejects_empty_text_before_calling_the_provider(self):
        rig = SettingsRig()
        rig.bot()
        _give_elevenlabs_key(rig)
        with mock.patch.object(voice, "synthesize") as synth:
            self.assertEqual(rig.err("POST", "/api/v1/bots/wren/speak", {"text": "  "}), (400, "bad_request"))
        synth.assert_not_called()

    def test_an_elevenlabs_failure_falls_back_cleanly_and_never_breaks_the_route(self):
        rig = SettingsRig()
        rig.bot()
        _give_elevenlabs_key(rig)
        with mock.patch.object(voice, "synthesize", side_effect=voice.VoiceError("ElevenLabs rejected the key")):
            self.assertEqual(rig.err("POST", "/api/v1/bots/wren/speak", {"text": "hi"}), (502, "voice_failed"))

    def test_speak_404s_for_a_bot_that_does_not_exist(self):
        rig = SettingsRig()
        _give_elevenlabs_key(rig)
        self.assertEqual(rig.err("POST", "/api/v1/bots/ghost/speak", {"text": "hi"}), (404, "not_found"))


# ------------------------------------------------------------------ usage and history

class UsageHistoryApiTests(unittest.TestCase):
    def test_a_bots_usage_is_its_own_bucket_and_the_chiefs_is_the_rest(self):
        rig = SettingsRig(["chief answer", "bot answer"])
        rig.bot()
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-u", "text": "hi"})
        rig.do("draft it", bot="wren")
        wren = rig.ok("GET", "/api/v1/bots/wren/usage")
        self.assertEqual((wren["bot"], wren["all_time"]["total_tokens"], wren["since_reset"]["turns"]), ("wren", 110, 1))
        self.assertEqual(wren["all_time_by_brain"]["gemini"]["total_tokens"], 110)
        self.assertEqual([(t["brain"], t["total_tokens"]) for t in wren["recent"]], [("gemini", 110)])
        self.assertTrue(wren["recent"][0]["session"].startswith("crew-wren-"))
        chief = rig.ok("GET", "/api/v1/bots/chief/usage")
        self.assertEqual((chief["all_time"]["total_tokens"], chief["all_time_by_brain"]["gemini"]["total_tokens"]),
                         (110, 110))
        self.assertEqual([t["session"] for t in chief["recent"]], ["windows-u"])

    def test_history_lists_conversations_and_tasks(self):
        rig = SettingsRig(["a", "b"])
        rig.bot()
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-h", "text": "hello there"})
        task, _ = rig.do("draft it", bot="wren")
        chief = rig.ok("GET", "/api/v1/bots/chief/history")
        self.assertEqual([(c["id"], c["messages"], c["preview"]) for c in chief["conversations"]],
                         [("windows-h", 2, "a")])                               # bot threads are not the chief's
        wren = rig.ok("GET", "/api/v1/bots/wren/history")
        self.assertEqual((wren["conversations"], [t["id"] for t in wren["tasks"]], wren["tasks"][0]["status"]),
                         ([], [task["id"]], "done"))


# ------------------------------------------------------------------ custom commands

class CommandsApiTests(unittest.TestCase):
    def test_create_replace_list_and_delete(self):
        rig = SettingsRig()
        self.assertEqual(rig.ok("GET", "/api/v1/commands")["commands"], [])
        made = rig.ok("POST", "/api/v1/commands", {"name": "/Tldr", "description": "Sum it up",
                                                   "prompt": "Summarise in three lines:\n{input}"})
        self.assertEqual((made["created"], made["command"]["name"], made["command"]["prompt"]),
                         (True, "tldr", "Summarise in three lines:\n{input}"))
        again = rig.ok("POST", "/api/v1/commands", {"name": "tldr", "description": "Shorter", "prompt": "One line: {input}"})
        self.assertEqual((again["created"], [c["description"] for c in again["commands"]]), (False, ["Shorter"]))
        self.assertEqual(again["command"]["created_at"], made["command"]["created_at"])
        for body in ({"name": "task", "prompt": "x"}, {"name": "two words", "prompt": "x"}, {"name": "x", "prompt": " "},
                     {"name": "x", "prompt": "y", "description": "d" * 121}, {"name": "x", "prompt": "y", "bot": "w"},
                     {"name": "x", "prompt": 5}):
            self.assertEqual(rig.err("POST", "/api/v1/commands", body), (400, "bad_request"), body)
        self.assertEqual(rig.ok("DELETE", "/api/v1/commands/tldr")["deleted"], "tldr")
        self.assertEqual(rig.err("DELETE", "/api/v1/commands/tldr"), (404, "not_found"))
        self.assertEqual([e["event"] for e in rig.events() if e["event"].startswith("command_")],
                         ["command_saved", "command_saved", "command_deleted"])
        assert_private(self, rig.dir / "commands.json")

    def test_expanding_a_command(self):
        self.assertEqual(expand("Summarise: {input}", "  the post "), "Summarise: the post")
        self.assertEqual(expand("Check spelling.", "my draft"), "Check spelling.\n\nmy draft")
        self.assertEqual(expand("Check spelling.", ""), "Check spelling.")


# ------------------------------------------------------------------ the library (the workspace folder)

class LibraryApiTests(unittest.TestCase):
    def test_list_and_view_workspace_files_inside_the_jail_only(self):
        rig = SettingsRig()
        (rig.ws / "notes").mkdir()
        (rig.ws / "notes" / "todo.md").write_text("- milk\n")
        (rig.ws / "readme.txt").write_text("hello")
        (rig.ws / "blob.bin").write_bytes(b"\x00\x01")
        (rig.dir / "outside.txt").write_text("secret")
        link_to_file(rig.dir / "outside.txt", rig.ws / "link.txt")
        listing = rig.ok("GET", "/api/v1/library")
        self.assertEqual(sorted((f["path"], f["bytes"]) for f in listing["files"]),
                         [("blob.bin", 2), ("notes/todo.md", 7), ("readme.txt", 5)])     # the link is not followed
        self.assertEqual((listing["folders"], listing["truncated"]), (["notes"], False))
        self.assertTrue(all(f["updated_at"] for f in listing["files"]))
        one = rig.ok("GET", "/api/v1/library/file?path=notes/todo.md")
        self.assertEqual((one["path"], one["text"], one["readable"]), ("notes/todo.md", "- milk\n", True))
        binary = rig.ok("GET", "/api/v1/library/file?path=blob.bin")
        self.assertEqual((binary["readable"], binary["text"]), (False, None))
        for path, want in (("missing.txt", (404, "not_found")), ("../outside.txt", (400, "bad_request")),
                           ("link.txt", (400, "bad_request")), ("", (400, "bad_request")), ("notes", (400, "bad_request"))):
            self.assertEqual(rig.err("GET", f"/api/v1/library/file?path={path}"), want, path)


# ------------------------------------------------------------------ routines

class RoutinesApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig(["morning summary"])
        self.rig.bot()
        self.rig.now = time.mktime((2026, 11, 16, 7, 0, 0, 0, 0, -1))         # a Monday, 07:00

    def test_create_list_switch_and_delete(self):
        rig = self.rig
        made = rig.ok("POST", "/api/v1/routines", {"bot": "wren", "text": "Summarise my inbox",
                                                   "schedule": {"kind": "daily", "at": "8:30"},
                                                   "session_id": "windows-r"})
        routine = made["routine"]
        self.assertEqual((routine["bot"], routine["title"], routine["when"], routine["enabled"], routine["runs"]),
                         ("wren", "Summarise my inbox", "every day at 08:30", True, 0))
        self.assertTrue(routine["next_run_at"].startswith("2026-11-16T08:30:00"))
        self.assertTrue(made["engine"]["running"])
        listed = rig.ok("GET", "/api/v1/routines")["routines"]
        self.assertEqual([r["id"] for r in listed], [routine["id"]])
        self.assertEqual(rig.ok("GET", "/api/v1/routines?bot=chief")["routines"], [])
        off = rig.ok("PUT", f"/api/v1/routines/{routine['id']}", {"enabled": False})["routine"]
        self.assertEqual((off["enabled"], off["next_run_at"]), (False, None))
        self.assertEqual(rig.ok("GET", f"/api/v1/routines/{routine['id']}")["routine"]["enabled"], False)
        self.assertEqual(rig.ok("DELETE", f"/api/v1/routines/{routine['id']}")["deleted"], routine["id"])
        self.assertEqual(rig.err("DELETE", f"/api/v1/routines/{routine['id']}"), (404, "not_found"))
        self.assertEqual([e["event"] for e in rig.events() if e["event"].startswith("routine_")],
                         ["routine_added", "routine_switched", "routine_deleted"])

    def test_bad_routines_are_refused(self):
        rig = self.rig
        for body, want in (({"bot": "nobody", "text": "x", "schedule": {"kind": "daily", "at": "08:00"}}, (404, "not_found")),
                           ({"bot": "wren", "text": " ", "schedule": {"kind": "daily", "at": "08:00"}}, (400, "bad_request")),
                           ({"bot": "wren", "text": "x", "schedule": {"kind": "daily", "at": "25:00"}}, (400, "bad_request")),
                           ({"bot": "wren", "text": "x", "schedule": {"kind": "weekly", "at": "08:00"}}, (400, "bad_request")),
                           ({"bot": "wren", "text": "x", "schedule": {"kind": "hourly", "hours": 0}}, (400, "bad_request")),
                           ({"bot": "wren", "text": "x", "schedule": "daily"}, (400, "bad_request")),
                           ({"bot": "wren", "text": "x", "schedule": {"kind": "daily", "at": "08:00"}, "cron": "* *"},
                            (400, "bad_request")),
                           ({"bot": "wren", "text": "x", "schedule": {"kind": "daily", "at": "08:00"},
                             "session_id": "../x"}, (400, "bad_request"))):
            self.assertEqual(rig.err("POST", "/api/v1/routines", body), want, body)
        self.assertEqual(rig.err("PUT", "/api/v1/routines/r-00000000", {"enabled": True}), (404, "not_found"))

    def test_the_crew_loop_hands_a_due_routine_to_its_bot_once(self):
        rig = self.rig
        routine = rig.ok("POST", "/api/v1/routines", {"bot": "wren", "text": "Summarise my inbox",
                                                      "schedule": {"kind": "daily", "at": "08:30"},
                                                      "session_id": "windows-r"})["routine"]
        self.assertEqual(rig.crew.fire_routines(), 0)                          # not yet
        rig.now += 2 * 3600                                                    # 09:00
        self.assertEqual(rig.crew.fire_routines(), 1)
        self.assertEqual(rig.crew.fire_routines(), 0)                          # never twice for the same time
        task = rig.crew.tasks.list(bot="wren")[-1]
        self.assertEqual((task["text"], task["how"], task["door"], task["by"], task["origin_session"]),
                         ("Summarise my inbox", "routine", "routine", f"routine:{routine['id']}", "windows-r"))
        rig.crew.run(task["id"])
        seen = rig.ok("GET", f"/api/v1/routines/{routine['id']}")["routine"]
        self.assertEqual((seen["runs"], seen["last_task_id"], seen["last_error"]), (1, task["id"], None))
        self.assertTrue(seen["next_run_at"].startswith("2026-11-17T08:30:00"))
        report = rig.ok("GET", "/api/v1/chat/history?session_id=windows-r")["messages"][-1]
        self.assertEqual((report["kind"], report["task_id"]), ("crew_report", task["id"]))

    def test_a_routine_never_confirms_an_abliterated_brain_and_a_switched_off_one_never_runs(self):
        wild = RecordingBrain(["x"], name="wild", kind="abliterated")
        rig = SettingsRig(brains={"gemini": RecordingBrain(), "wild": wild})
        rig.now = time.mktime((2026, 11, 16, 7, 0, 0, 0, 0, -1))
        rig.bot("Wild", "risky", brain="wild")
        rig.bot("Calm", "safe")
        bad = rig.ok("POST", "/api/v1/routines", {"bot": "wild", "text": "go", "schedule": {"kind": "hourly", "hours": 1}})
        off = rig.ok("POST", "/api/v1/routines", {"bot": "calm", "text": "go", "enabled": False,
                                                  "schedule": {"kind": "hourly", "hours": 1}})
        rig.now += 3700
        self.assertEqual(rig.crew.fire_routines(), 0)
        self.assertIn("abliterated", rig.ok("GET", f"/api/v1/routines/{bad['routine']['id']}")["routine"]["last_error"])
        self.assertEqual(rig.ok("GET", f"/api/v1/routines/{off['routine']['id']}")["routine"]["runs"], 0)
        self.assertEqual(rig.crew.tasks.list(), [])

    def test_schedules(self):
        monday_7 = time.mktime((2026, 11, 16, 7, 0, 0, 0, 0, -1))
        self.assertEqual(time.localtime(next_run({"kind": "daily", "at": "06:00"}, monday_7))[:5], (2026, 11, 17, 6, 0))
        weekly = {"kind": "weekly", "at": "09:15", "days": ["wed", "fri"]}
        self.assertEqual(time.localtime(next_run(weekly, monday_7))[:5], (2026, 11, 18, 9, 15))
        self.assertEqual(next_run({"kind": "hourly", "hours": 3}, monday_7), monday_7 + 3 * 3600)
        self.assertEqual(describe({"kind": "weekly", "at": "09:00", "days": ["mon", "tue", "wed", "thu", "fri"]}),
                         "weekdays at 09:00")
        self.assertEqual(describe({"kind": "hourly", "hours": 1}), "every hour")
        store = RoutineStore(SettingsRig().dir / "r.json", clock=lambda: monday_7)
        self.assertEqual(store.add(bot="wren", text="x", schedule=weekly)["when"], "Wed, Fri at 09:15")


# ------------------------------------------------------------------ access and "ask me first"

class AccessAndPermissionTests(unittest.TestCase):
    def test_a_bots_access_settings_decide_which_doors_and_devices_can_give_it_work(self):
        rig = SettingsRig(["ok"] * 4)
        rig.bot()
        rig.ok("PUT", "/api/v1/bots/wren", {"access": {"doors": {"app": False}}})
        self.assertEqual(rig.err("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}), (403, "forbidden"))
        browser = rig.pair("Browser", platform="web", use=False)["token"]
        self.assertEqual(rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}, token=browser).status, 200)
        rig.ok("PUT", "/api/v1/bots/wren", {"access": {"doors": {"app": True, "web": False}}})
        routed = rig.call("POST", "/api/v1/chat", {"session_id": "web-1", "text": "ask Wren to draft it"}, token=browser)
        self.assertEqual((routed.status, routed.json()["code"]), (403, "forbidden"))
        self.assertIn("web door", routed.json()["error"])
        rig.ok("PUT", "/api/v1/bots/wren", {"access": {"devices": ["n-00000000"]}})
        self.assertEqual(rig.err("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}), (403, "forbidden"))
        rig.ok("PUT", "/api/v1/bots/wren", {"access": {"devices": [rig.node["id"]]}})
        self.assertEqual(rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}).status, 200)
        task, _ = rig.crew.assign("from the terminal", bot="wren", by="cli:errin", door="cli")
        self.assertEqual(task["status"], "queued")                              # the owner at the terminal always can

    def test_ask_first_puts_an_allowed_tool_in_front_of_the_owner_every_time(self):
        rig = SettingsRig([[("read_file", {"path": "plan.txt"})], "Read it.", [("read_file", {"path": "plan.txt"})],
                           "Was told no."])
        (rig.ws / "plan.txt").write_text("the plan")
        rig.bot("Ada", "reads things", tools=["read_file"])
        rig.ok("PUT", "/api/v1/bots/ada", {"permissions": {"ask_first": ["read_file"]}})
        task = rig.ok("POST", "/api/v1/bots/ada/tasks", {"text": "read plan.txt"})["task"]
        worker = rig.in_background(task["id"])
        waiting = rig.wait_review()
        self.assertEqual(waiting[0]["kind"], "read_file")
        self.assertTrue(waiting[0]["action"].startswith("read file ")
                        and waiting[0]["action"].endswith(("/plan.txt", "\\plan.txt")))      # native path on Windows
        self.assertIn("approve every use of read_file", waiting[0]["why_asked"])
        rig.ok("POST", f"/api/v1/approvals/{waiting[0]['id']}/approve")
        worker.join(20)
        done = rig.crew.tasks.get(task["id"])
        self.assertEqual((done["status"], done["tools_used"][0]["status"]), ("done", "ok"))
        task = rig.ok("POST", "/api/v1/bots/ada/tasks", {"text": "read plan.txt again"})["task"]
        worker = rig.in_background(task["id"])
        waiting = rig.wait_review()
        rig.ok("POST", f"/api/v1/approvals/{waiting[0]['id']}/deny")
        worker.join(20)
        self.assertEqual(rig.crew.tasks.get(task["id"])["tools_used"][0]["status"], "denied")

    def test_a_command_the_policy_already_asks_about_is_asked_once(self):
        rig = SettingsRig([[("run_command", {"command": touch_cmd("probe.txt"), "reason": "asked"})], "Denied."])
        rig.bot("Ada", "commands", tools=["run_command"])
        rig.ok("PUT", "/api/v1/bots/ada", {"permissions": {"ask_first": ["run_command"]}})
        task = rig.ok("POST", "/api/v1/bots/ada/tasks", {"text": "make probe.txt"})["task"]
        worker = rig.in_background(task["id"])
        waiting = rig.wait_review()
        self.assertEqual((len(waiting), waiting[0]["kind"], waiting[0]["action"]), (1, "command", touch_cmd("probe.txt")))
        self.assertNotIn("approve every use", waiting[0]["why_asked"])          # the policy's own question
        rig.ok("POST", f"/api/v1/approvals/{waiting[0]['id']}/deny")
        worker.join(20)
        self.assertFalse((rig.ws / "probe.txt").exists())


# ------------------------------------------------------------------ the files themselves

class BotFilesTests(unittest.TestCase):
    def test_everything_stays_in_the_bots_own_private_folder(self):
        rig = SettingsRig()
        rig.bot()
        files = rig.crew.files
        self.assertEqual(files.root, rig.dir / "bots")
        rig.ok("PUT", "/api/v1/bots/wren/memory", {"text": "x"})
        rig.ok("POST", "/api/v1/bots/wren/memory/topics", {"name": "../../escape", "text": "y"})
        self.assertFalse((rig.dir / "escape.md").exists())
        self.assertTrue((files.root / "wren" / "memory" / "topics" / "escape.md").exists())
        for folder in (files.root, files.root / "wren", files.root / "wren" / "memory",
                       files.root / "wren" / "memory" / "topics"):
            assert_private(self, folder, directory=True)
        for path in (files.root / "wren" / "MEMORY.md", files.root / "wren" / "memory" / "changes.json"):
            assert_private(self, path)
        for bad in ("../x", "a/b", "", "."):
            with self.assertRaises(SettingsError):
                files._path("wren", bad)
        with self.assertRaises(SettingsError):
            files._path("../chief")
        (rig.dir / "elsewhere").mkdir()
        link_to_dir(rig.dir / "elsewhere", files.root / "wren" / "skills")
        with self.assertRaises(SettingsError):
            files.add_skill("wren", "x", "# x", source="test")
        self.assertEqual(rig.err("GET", "/api/v1/bots/wren/skills"), (403, "forbidden"))
        self.assertEqual(list((rig.dir / "elsewhere").iterdir()), [])

    def test_in_the_service_the_files_live_under_the_private_data_folder(self):
        from tolkienai import paths
        self.assertEqual(paths.bot_data_dir(), paths.home_dir() / "bots")
        self.assertEqual(paths.commands_file(), paths.home_dir() / "commands.json")
        self.assertEqual(paths.routines_file(), paths.home_dir() / "routines.json")
        self.assertEqual(BotFiles().root, paths.home_dir() / "bots")
        self.assertNotIn(str(paths.REPO_ROOT), str(paths.bot_data_dir()))

    def test_a_settings_file_that_cannot_be_read_never_stops_the_chief(self):
        rig = SettingsRig(["fine"])
        (rig.crew.files.root / "chief").mkdir(parents=True)
        (rig.crew.files.root / "chief" / "MEMORY.md").mkdir()                  # not a file: unreadable
        answer = rig.ok("POST", "/api/v1/chat", {"session_id": "windows-x", "text": "still there?"})
        self.assertEqual(answer["text"], "fine")


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------ the owner edits the chief

class ChiefOwnerEditTests(unittest.TestCase):
    """Chief-edit slice: name, blurb, default brain and permissions are the owner's to change, and the
    chief really answers by them, through every door."""

    def setUp(self):
        from tests.test_crew import RecordingBrain
        self.alt = RecordingBrain(["on alt"] * 6, name="alt")
        self.main = RecordingBrain(["on main"] * 6)
        self.rig = SettingsRig(brains={"gemini": self.main, "alt": self.alt})

    def chat(self, text="hi", **extra):
        return self.rig.ok("POST", "/api/v1/chat", {"session_id": "windows-d", "text": text, **extra})

    def test_name_and_blurb_change_show_everywhere_and_are_audited(self):
        rig = self.rig
        done = rig.ok("PUT", "/api/v1/bots/chief", {"identity": {"name": "Boss", "blurb": "runs the crew"}})
        self.assertEqual(sorted(done["changed"]), ["blurb", "name"])
        self.assertEqual((done["identity"]["name"], done["identity"]["blurb"], done["bot"]["is_chief"]),
                         ("Boss", "runs the crew", True))
        roster = rig.ok("GET", "/api/v1/bots")["bots"]
        self.assertEqual((roster[0]["id"], roster[0]["name"], roster[0]["role"]), ("chief", "Boss", "runs the crew"))
        audit = (rig.dir / "audit" / "audit.jsonl").read_text(encoding="utf-8")
        self.assertIn("bot_edited", audit)
        # nobody else may take the name; the chief may not take a bot's
        rig.bot("Wren", "drafts")
        self.assertEqual(rig.err("POST", "/api/v1/bots", {"name": "Boss"})[1], "bad_request")
        self.assertEqual(rig.err("PUT", "/api/v1/bots/chief", {"identity": {"name": "Wren"}})[0], 409)
        for bad in ({"name": ""}, {"name": "everyone"}, {"name": 5}, {"blurb": 5}):
            self.assertEqual(rig.err("PUT", "/api/v1/bots/chief", {"identity": bad})[0], 400, bad)
        # the chief answers to its new name
        self.chat()
        self.assertIn("The owner calls you Boss.", self.main.seen[-1]["system"])
        # and back to what ships
        back = rig.ok("PUT", "/api/v1/bots/chief", {"identity": {"name": "TolkienAI"}})
        self.assertEqual(back["identity"]["name"], "TolkienAI")

    def test_the_chiefs_default_brain_is_the_one_it_answers_on_through_the_door(self):
        rig = self.rig
        done = rig.ok("PUT", "/api/v1/bots/chief", {"model": {"brain": "alt"}})
        self.assertEqual((done["changed"], done["model"]["brain"], done["model"]["effective"]),
                         (["brain"], "alt", "alt"))
        self.assertEqual(self.chat()["brain"], "alt")                       # no brain asked for: the chief's own
        self.assertEqual(self.chat(brain="gemini")["brain"], "gemini")      # a chat that picks one still wins
        back = rig.ok("PUT", "/api/v1/bots/chief", {"model": {"brain": None}})
        self.assertEqual((back["model"]["brain"], self.chat()["brain"]), (None, "gemini"))
        self.assertEqual(rig.err("PUT", "/api/v1/bots/chief", {"model": {"brain": "radium"}}), (400, "bad_request"))

    def test_a_chosen_brain_that_went_away_is_said_not_silent(self):
        rig = self.rig
        rig.ok("PUT", "/api/v1/bots/chief", {"model": {"brain": "alt"}})
        del rig.agent.brains["alt"]
        answered = self.chat()
        self.assertEqual(answered["brain"], "gemini")
        self.assertIn("chief's chosen brain (alt) is not available", answered["note"])

    def test_the_tools_the_owner_leaves_on_are_the_only_ones_offered_and_the_gate_refuses_the_rest(self):
        rig = self.rig
        self.main.steps = [[("write_file", {"path": "x.txt", "content": "no"})], "I could not."]
        done = rig.ok("PUT", "/api/v1/bots/chief", {"permissions": {"tools": ["read_file"]}})
        self.assertEqual((done["changed"], done["permissions"]["tools"]), (["tools"], ["read_file"]))
        answered = self.chat("write x")
        self.assertEqual(self.main.seen[0]["tools"], ["read_file"])
        self.assertEqual([u["status"] for u in answered["tools_used"]], ["refused"])
        self.assertFalse((rig.ws / "x.txt").exists())
        # chat-only: no tools offered at all
        rig.ok("PUT", "/api/v1/bots/chief", {"permissions": {"tools": []}})
        self.main.steps = ["just words"]
        self.chat("again")
        self.assertEqual(self.main.seen[-1]["tools"], [])
        # every tool back: nothing is stored, so the chief follows the full set again
        rig.ok("PUT", "/api/v1/bots/chief", {"permissions": {"tools": list(TOOL_NAMES)}})
        raw = json.loads(rig.crew.bots.path.read_text(encoding="utf-8"))["chief"]
        self.assertNotIn("tools", raw)
        self.assertIsNone(rig.crew.chief_prefs()["tools"])
        self.assertEqual(rig.err("PUT", "/api/v1/bots/chief", {"permissions": {"tools": ["teleport"]}}),
                         (400, "bad_request"))

    def test_ask_first_for_the_chief_is_kept_and_only_covers_tools_that_are_on(self):
        rig = self.rig
        done = rig.ok("PUT", "/api/v1/bots/chief", {"permissions": {"ask_first": ["write_file"]}})
        self.assertEqual(done["permissions"]["ask_first"], ["write_file"])
        self.assertEqual(rig.crew.chief_prefs()["ask_first"], frozenset({"write_file"}))
        rig.ok("PUT", "/api/v1/bots/chief", {"permissions": {"tools": ["read_file"]}})     # write_file off: dropped
        self.assertEqual(rig.crew.chief_prefs()["ask_first"], frozenset())
        self.assertEqual(rig.ok("GET", "/api/v1/bots/chief")["permissions"]["ask_first"], [])

    def test_a_crew_bots_turn_never_reads_the_chiefs_choices(self):
        rig = self.rig
        rig.bot("Wren", "drafts", tools="files")
        rig.ok("PUT", "/api/v1/bots/chief", {"model": {"brain": "alt"}, "permissions": {"tools": []}})
        self.main.steps = ["draft done"]
        task, _ = rig.crew.assign("write something", bot=rig.crew.bots.get("wren"), by="test-owner", door="test")
        rig.crew.run(task["id"])
        self.assertEqual(self.alt.seen, [])                       # the bot's own default (gemini) answered
        self.assertEqual(sorted(self.main.seen[-1]["tools"]), ["list_files", "read_file", "write_file"])
