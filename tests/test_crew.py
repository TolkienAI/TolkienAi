"""Crew slice tests: bots, tasks, the chief's routing, the crew API and CLI.

No real brain (a scripted stand-in answers), no real network, no owner data:
everything lives in a temporary folder. Standard library only.

Run:  python3 -m unittest tests.test_crew -v
"""

import contextlib
import io
import json
import os
import stat
import threading
import time
import unittest
import urllib.request
from unittest import mock

from tests.support import needs_command_sandbox, touch_cmd, assert_private, FREE_CMD  # noqa: E402
from tests.test_slice3 import FakeBrain, Rig  # also sets a throwaway TOLKIENAI_HOME
from tolkienai import cli, config as config_mod, paths, service
from tolkienai.audit import AuditError
from tolkienai.brains import BrainError, Completed, Delta, ToolCall, Usage
from tolkienai.crew import BotError, BotStore, Crew, CrewError, TaskError, TaskStore, WarningNeeded, parse_tools
from tolkienai.crew import commands as crew_commands
from tolkienai.crew import tasks as T
from tolkienai.crew.bots import CHIEF_NAME, MAX_BOTS, PALETTE, TOOL_NAMES
from tolkienai.prompts import bot_system_prompt, system_prompt
from tolkienai.usage import UsageLedger, bot_buckets

BUCKET = {"turns", "input_tokens", "output_tokens", "total_tokens", "est_cost_usd", "turns_usage_unknown"}


class RecordingBrain(FakeBrain):
    """A scripted brain that also remembers what it was sent."""

    def __init__(self, steps=(), name="gemini", kind="standard", pricing=None):
        super().__init__(steps, name=name, kind=kind)
        self.pricing = pricing or {}
        self.seen = []      # one dict per call: system prompt, offered tool names, the messages

    def send(self, messages, system, tools=None, *, reasoning="medium", fast=False):
        self.seen.append({"system": system, "tools": [t.name for t in (tools or [])],
                          "texts": [m.text for m in messages], "roles": [m.role for m in messages],
                          "reasoning": reasoning, "fast": fast})
        yield from super().send(messages, system, tools, reasoning=reasoning, fast=fast)


class HeldBrain(RecordingBrain):
    """Answers only when released — to watch tasks while they are running."""

    def __init__(self, steps=(), name="gemini"):
        super().__init__(steps, name=name)
        self.started = threading.Semaphore(0)
        self.release = threading.Event()

    def send(self, messages, system, tools=None, *, reasoning="medium", fast=False):
        self.started.release()
        if not self.release.wait(10):
            raise BrainError("the test never released the brain")
        yield from super().send(messages, system, tools, reasoning=reasoning, fast=fast)


class CrewRig(Rig):
    """A whole service in a throwaway folder, with its own crew files."""

    def __init__(self, steps=(), brains=None, cfg_patch=None):
        brain = RecordingBrain(steps)
        super().__init__(brains=brains or {"gemini": brain}, cfg_patch=cfg_patch)
        self.brain = (brains or {"gemini": brain}).get("gemini", brain)
        self.crew = Crew(self.agent, bots=BotStore(self.dir / "bots.json", brains=list(self.agent.brains)),
                         tasks=TaskStore(self.dir / "state" / "tasks.json", clock=self.clock))
        self.app.crew = self.crew
        # WebApp.webhooks/templates were bound to its own throwaway crew at construction, before this
        # rig's real crew replaced it above; re-point them so webhook/template tests are isolated per rig.
        from tolkienai.webhooks import WebhookStore
        from tolkienai.crew.templates import TemplateStore
        self.app.webhooks = WebhookStore(self.dir / "webhooks.json")
        self.app.templates = TemplateStore(user_dir=self.dir / "templates")
        self.heard = []
        self.crew.listeners.append(lambda event, task, text: self.heard.append((event, task["id"], text)))

    def bot(self, name="Wren", role="drafts blog posts", **fields):
        return self.crew.add_bot(by="test-owner", name=name, role=role, **fields)

    def do(self, text, bot=None, **kw):
        """Assign a task and work it to its end in this thread."""
        task, said = self.crew.assign(text, bot=bot, by="test-owner", door="test", **kw)
        return self.crew.run(task["id"]), said

    def in_background(self, task_id):
        thread = threading.Thread(target=self.crew.run, args=(task_id,), daemon=True)
        thread.start()
        return thread

    def wait_review(self, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            waiting = self.crew.review()
            # The card is visible a moment before its task is marked waiting-review: wait for both, or a
            # slower machine (Windows) catches it in between.
            if waiting and all(w["task"] is None or w["task"]["status"] == "waiting-review" for w in waiting):
                return waiting
            time.sleep(0.02)
        raise AssertionError("nothing appeared for review")

    def cli(self, *argv, stdin_tty=False):
        """Run `tolkienai <argv>` against this rig; returns (exit code, what it printed)."""
        out = io.StringIO()
        with mock.patch.object(crew_commands, "crew_for", lambda agent: self.crew), \
                mock.patch.object(cli, "_agent", lambda: self.agent), \
                mock.patch.object(cli, "_queue", lambda: (self.queue, self.audit)), \
                mock.patch("sys.stdin.isatty", lambda: stdin_tty), contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()


# ---------------------------------------------------------------- bots

class BotStoreTests(unittest.TestCase):
    def setUp(self):
        self.rig = CrewRig()
        self.bots = self.rig.crew.bots

    def test_the_chief_is_first_and_there_are_no_starter_bots(self):
        roster = self.bots.list()
        self.assertEqual([(b["id"], b["name"], b["is_chief"]) for b in roster], [("chief", CHIEF_NAME, True)])
        self.assertEqual(roster[0]["tools"], list(TOOL_NAMES))
        self.assertFalse(self.bots.path.exists())                 # nothing is written until the owner makes a bot

    def test_a_new_bot_is_chat_only_on_the_default_brain_with_a_drawn_avatar(self):
        bot = self.bots.add(name="Wren", role="drafts  posts\n")
        self.assertEqual((bot["id"], bot["name"], bot["role"]), ("wren", "Wren", "drafts posts"))
        self.assertEqual((bot["tools"], bot["brain"], bot["personality"], bot["group"]), ([], None, "", ""))
        self.assertEqual(bot["avatar"], {"color": PALETTE[1], "glyph": "W"})     # sage is the chief's
        second = self.bots.add(name="ada byte", role="android stuff", avatar={"glyph": "🤖"}, group="apps")
        self.assertEqual((second["id"], second["avatar"]), ("ada-byte", {"color": PALETTE[2], "glyph": "🤖"}))
        self.assertEqual([b["name"] for b in self.bots.list()], [CHIEF_NAME, "Wren", "ada byte"])

    def test_the_file_is_owner_data_outside_the_repo_and_private(self):
        self.bots.add(name="Wren")
        assert_private(self, self.bots.path)
        self.assertEqual(paths.bots_file(), paths.home_dir() / "bots.json")
        self.assertNotIn(str(paths.REPO_ROOT), str(paths.bots_file()))
        saved = json.loads(self.bots.path.read_text())
        self.assertEqual([b["id"] for b in saved["bots"]], ["wren"])       # the chief is never stored

    def test_bad_bots_are_refused_in_plain_words(self):
        self.bots.add(name="Wren")
        for fields, word in (({"name": ""}, "needs a name"), ({"name": "!!!"}, "needs a name"),
                             ({"name": "wren"}, "already a bot"), ({"name": "WREN"}, "already a bot"),
                             ({"name": "TolkienAI"}, "belongs to the chief"), ({"name": "chief"}, "belongs to"),
                             ({"name": "everyone"}, "belongs to"), ({"name": "x" * 33}, "too long"),
                             ({"name": "Ada", "role": "r" * 121}, "too long"),
                             ({"name": "Ada", "personality": "p" * 20_001}, "too long"),   # a soul: room for a document
                             ({"name": "Ada", "avatar": {"color": "red"}}, "colour"),
                             ({"name": "Ada", "avatar": {"glyph": "ABCDE"}}, "glyph"),
                             ({"name": "Ada", "avatar": "blue"}, "avatar is an object"),
                             ({"name": "Ada", "tools": "sudo"}, "Unknown tool"),
                             ({"name": "Ada", "brain": "claude-sub"}, "Unknown brain")):
            with self.assertRaises(BotError, msg=fields) as caught:
                self.bots.add(**fields)
            self.assertIn(word, str(caught.exception))
        self.assertEqual(len(self.bots.list()), 2)

    def test_tools_are_named_by_family_or_exactly_and_default_to_none(self):
        self.assertEqual(parse_tools(None), [])
        self.assertEqual(parse_tools("none"), [])
        self.assertEqual(parse_tools("chat-only"), [])
        self.assertEqual(parse_tools("files"), ["list_files", "read_file", "write_file"])
        self.assertEqual(parse_tools("web, commands"), ["run_command", "web_fetch", "web_search"])
        self.assertEqual(parse_tools(["read_file", "web"]), ["read_file", "web_fetch", "web_search"])
        self.assertEqual(parse_tools("all"), list(TOOL_NAMES))
        with self.assertRaises(BotError):
            parse_tools(["read_file", 7])

    def test_a_bot_with_network_tools_saves_and_an_unknown_tool_still_fails(self):
        # Regression: the Windows client's "Network tools" ability sends exactly "network_tools" (Crew.cs);
        # the service used to reject it as unknown because no matching tool existed server-side.
        self.assertIn("network_tools", TOOL_NAMES)
        bot = self.bots.add(name="Watchman", tools=["network_tools"])
        self.assertEqual(bot["tools"], ["network_tools"])
        self.assertEqual(parse_tools("network_tools"), ["network_tools"])
        with self.assertRaises(BotError) as caught:
            parse_tools(["network_tools", "sudo"])
        self.assertIn("Unknown tool", str(caught.exception))

    def test_edit_changes_fields_and_the_id_never_moves(self):
        self.bots.add(name="Wren", role="drafts posts")
        bot, changed = self.bots.edit("WREN", {"name": "Wrenna", "role": "edits posts", "tools": "files",
                                               "avatar": {"color": "#FF8800"}, "personality": "Dry wit.",
                                               "group": "writing", "brain": "gemini"})
        self.assertEqual(sorted(changed), ["avatar", "brain", "group", "name", "personality", "role", "tools"])
        self.assertEqual((bot["id"], bot["name"], bot["avatar"]), ("wren", "Wrenna", {"color": "#ff8800", "glyph": "W"}))
        self.assertEqual(self.bots.get("wren")["name"], "Wrenna")          # found by id …
        self.assertEqual(self.bots.get("@wrenna")["id"], "wren")           # … and by its new name
        self.assertEqual(self.bots.edit("wren", {"brain": "default"})[0]["brain"], None)
        self.assertEqual(self.bots.edit("wren", {"role": "edits posts"})[1], [])
        with self.assertRaises(BotError):
            self.bots.edit("wren", {"id": "other"})
        with self.assertRaises(BotError) as caught:
            self.bots.edit("nobody", {"role": "x"})
        self.assertEqual(caught.exception.code, "not_found")

    def test_the_owner_can_rename_and_narrow_the_chief_but_never_remove_it(self):
        # Chief-edit slice: name, blurb, brain and tools are the owner's to set; the chief itself stays.
        chief, changed = self.bots.edit("chief", {"name": "Boss", "role": "runs the crew", "tools": "files"})
        self.assertEqual((chief["name"], chief["role"], chief["tools"], sorted(changed)),
                         ("Boss", "runs the crew", ["list_files", "read_file", "write_file"],
                          ["name", "role", "tools"]))
        self.assertEqual(self.bots.list()[0]["name"], "Boss")
        self.assertEqual(self.bots.find("boss")["id"], "chief")                    # found by its new name too
        for ref in ("Boss", "chief", "TolkienAI"):
            with self.assertRaises(BotError, msg=ref):
                self.bots.remove(ref)
        # Nobody else may take either name: the shipped one or the owner's.
        for name in ("Boss", "boss", "TolkienAI"):
            with self.assertRaises(BotError, msg=name):
                self.bots.add(name=name)
        # Back to what ships: the overrides go, and the chief follows the defaults again.
        chief, changed = self.bots.edit("Boss", {"name": CHIEF_NAME, "role": "", "tools": "all"})
        self.assertEqual((chief["name"], chief["tools"], sorted(changed)),
                         (CHIEF_NAME, list(TOOL_NAMES), ["name", "role", "tools"]))
        self.assertEqual(self.bots.list()[0]["role"], "the chief — talks with you, hands out the work, reports back")
        raw = json.loads(self.bots.path.read_text(encoding="utf-8"))["chief"]
        self.assertNotIn("name", raw)
        self.assertNotIn("tools", raw)
        # Bad names are refused and change nothing.
        self.bots.add(name="Wren")
        for changes in ({"name": ""}, {"name": "Wren"}, {"name": "everyone"}, {"tools": "teleport"}, {"brain": "nope"}):
            with self.assertRaises(BotError, msg=changes):
                self.bots.edit("chief", changes)
        self.assertEqual(self.bots.list()[0]["name"], CHIEF_NAME)
        chief, changed = self.bots.edit("chief", {"avatar": {"glyph": "★"}, "group": "home"})
        self.assertEqual((chief["avatar"]["glyph"], chief["group"], changed), ("★", "home", ["avatar", "group"]))
        self.assertEqual(self.bots.list()[0]["avatar"], {"color": PALETTE[0], "glyph": "★"})
        # bot-settings slice: the chief has a soul too — the owner's standing instructions
        chief, changed = self.bots.edit("chief", {"personality": "Answer in short paragraphs."})
        self.assertEqual((chief["personality"], changed), ("Answer in short paragraphs.", ["personality"]))
        self.assertEqual(self.bots.list()[0]["personality"], "Answer in short paragraphs.")

    def test_remove_and_the_crew_size_limit(self):
        for index in range(MAX_BOTS):
            self.bots.add(name=f"Bot {index}")
        with self.assertRaises(BotError) as caught:
            self.bots.add(name="One too many")
        self.assertEqual(caught.exception.code, "conflict")
        self.assertEqual(self.bots.remove("bot-0")["name"], "Bot 0")
        self.assertIsNone(self.bots.find("bot-0"))
        self.assertEqual(self.bots.add(name="Fits now")["id"], "fits-now")


# ---------------------------------------------------------------- tasks

class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.rig = CrewRig()
        self.tasks = self.rig.crew.tasks
        self.wren = self.rig.bot()
        self.ada = self.rig.bot("Ada", "android stuff")

    def test_a_task_has_one_bot_a_status_and_a_thread(self):
        task = self.tasks.add(bot=self.wren, text="  draft the post  ", door="app")
        self.assertEqual((task["status"], task["bot"], task["bot_name"], task["text"], task["title"]),
                         ("queued", "wren", "Wren", "draft the post", "draft the post"))
        self.assertEqual(task["thread"], f"crew-wren-{task['id']}")
        self.assertEqual(T.STATUSES, ("queued", "running", "waiting-review", "done", "failed", "needs-rework"))
        for bad in ("", "   ", "x" * 32_001):
            with self.assertRaises(TaskError):
                self.tasks.add(bot=self.wren, text=bad)

    def test_one_task_at_a_time_per_bot_in_the_order_given(self):
        first = self.tasks.add(bot=self.wren, text="one")
        second = self.tasks.add(bot=self.wren, text="two")
        other = self.tasks.add(bot=self.ada, text="three")
        self.assertIsNone(self.tasks.claim(task_id=second["id"]))          # not before the one ahead of it
        self.assertEqual(self.tasks.claim()["id"], first["id"])
        self.assertEqual(self.tasks.claim()["id"], other["id"])            # Wren is busy; Ada is free
        self.assertIsNone(self.tasks.claim())                              # Wren's second task waits
        self.assertIsNone(self.tasks.claim(bot_id="wren"))
        self.assertEqual(self.tasks.get(second["id"])["status"], "queued")
        self.tasks.waiting(first["id"], "a-12345678", "rm x")
        self.assertEqual(self.tasks.get(first["id"])["status"], "waiting-review")
        self.assertIsNone(self.tasks.claim(bot_id="wren"))                 # waiting on the owner is still busy
        self.tasks.resumed(first["id"], "a-12345678", "denied")
        self.assertEqual(self.tasks.get(first["id"])["status"], "running")
        self.assertEqual(self.tasks.finish(first["id"], "done", result="ok")["status"], "done")
        self.assertEqual(self.tasks.claim()["id"], second["id"])

    def test_a_task_whose_worker_died_fails_and_is_never_rerun(self):
        task = self.tasks.add(bot=self.wren, text="one")
        self.tasks.claim()
        data = json.loads(self.tasks.path.read_text())
        data["tasks"][0]["runner"] = {"pid": 2 ** 22 + 12345, "start": "1"}    # no such process
        self.tasks.path.write_text(json.dumps(data))
        lost = self.tasks.sweep()
        self.assertEqual([t["id"] for t in lost], [task["id"]])
        closed = self.tasks.get(task["id"])
        self.assertEqual(closed["status"], "failed")
        self.assertIn("will not be run again on its own", closed["error"])
        self.assertIsNone(self.tasks.claim())

    def test_only_a_queued_task_can_be_reassigned_or_cancelled(self):
        task = self.tasks.add(bot=self.wren, text="one")
        moved = self.tasks.reassign(task["id"], self.ada)
        self.assertEqual((moved["bot"], moved["bot_name"], moved["thread"]), ("ada", "Ada", f"crew-ada-{task['id']}"))
        with self.assertRaises(TaskError):
            self.tasks.reassign(task["id"], self.ada)                      # already hers
        self.tasks.claim()
        for attempt in (lambda: self.tasks.reassign(task["id"], self.wren), lambda: self.tasks.cancel(task["id"])):
            with self.assertRaises(TaskError) as caught:
                attempt()
            self.assertEqual(caught.exception.code, "conflict")
        queued = self.tasks.add(bot=self.wren, text="two")
        cancelled = self.tasks.cancel(queued["id"])
        self.assertEqual(cancelled["status"], "failed")
        self.assertIn("Cancelled", cancelled["error"])
        with self.assertRaises(TaskError) as caught:
            self.tasks.get("t-nope")
        self.assertEqual(caught.exception.code, "not_found")

    def test_a_task_can_only_be_reopened_from_needs_rework(self):
        task = self.tasks.add(bot=self.wren, text="one", done_condition="covers X")
        self.assertEqual(task["done_condition"], "covers X")
        with self.assertRaises(TaskError):               # still queued, nothing to rework yet
            self.tasks.reopen(task["id"], self.wren)
        self.tasks.claim()
        self.tasks.finish(task["id"], "needs-rework", result="half an answer", rework_reason="missed X")
        closed = self.tasks.get(task["id"])
        self.assertEqual(closed["status"], "needs-rework")
        self.assertIn("needs rework: missed X", [p["note"] for p in closed["progress"]])
        fresh = self.tasks.reopen(task["id"], self.wren)
        self.assertEqual(fresh["status"], "queued")
        self.assertEqual(fresh["reopened_from"], task["id"])
        self.assertEqual(fresh["done_condition"], "covers X")
        self.assertIn("missed X", fresh["text"])
        self.assertIn("half an answer", fresh["text"])
        self.assertEqual(self.tasks.get(task["id"])["reopened_as"], fresh["id"])
        with self.assertRaises(TaskError):                # not reopened twice
            self.tasks.reopen(task["id"], self.wren)
        with self.assertRaises(TaskError):                # a done task can't be "reworked" either
            done = self.tasks.add(bot=self.wren, text="two")
            self.tasks.claim()
            self.tasks.finish(done["id"], "done", result="ok")
            self.tasks.reopen(done["id"], self.wren)

    def test_a_report_is_recorded_once_and_a_queue_has_a_limit(self):
        task = self.tasks.add(bot=self.wren, text="one")
        self.assertFalse(self.tasks.mark_reported(task["id"], "too early"))    # still open
        self.tasks.claim()
        self.tasks.finish(task["id"], "done", result="ok")
        self.assertEqual([t["id"] for t in self.tasks.unreported()], [task["id"]])
        self.assertTrue(self.tasks.mark_reported(task["id"], "the report"))
        self.assertFalse(self.tasks.mark_reported(task["id"], "again"))
        self.assertEqual(self.tasks.get(task["id"])["report"], "the report")
        for index in range(T.MAX_QUEUED_PER_BOT):
            self.tasks.add(bot=self.ada, text=f"task {index}")
        with self.assertRaises(TaskError) as caught:
            self.tasks.add(bot=self.ada, text="one too many")
        self.assertEqual(caught.exception.code, "conflict")


# ---------------------------------------------------------------- routing

class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.rig = CrewRig()
        self.crew = self.rig.crew
        self.rig.bot("Wren", "drafts blog posts and essays")
        self.rig.bot("Ada Byte", "android stuff and app builds", group="apps")

    def test_naming_a_bot_is_an_explicit_assignment(self):
        for message, bot, job in (
                ("ask Wren to draft the post", "wren", "draft the post"),
                ("Please ask wren to draft the post", "wren", "draft the post"),
                ("tell Ada Byte to fix the build", "ada-byte", "fix the build"),
                ("have ada-byte fix the build", "ada-byte", "fix the build"),
                ("ask @Wren what rhymes with orange", "wren", "what rhymes with orange"),
                ("@wren draft the post", "wren", "draft the post"),
                ("Wren, draft the post", "wren", "draft the post"),
                ("Wren: draft the post\nand keep it short", "wren", "draft the post\nand keep it short")):
            routed = self.crew.parse(message)
            self.assertIsNotNone(routed, message)
            self.assertEqual((routed.bot["id"], routed.text, routed.how), (bot, job, "explicit"), message)

    def test_ordinary_messages_stay_with_the_chief(self):
        for message in ("what is 2+2?", "Wren is a nice name for a bird", "ask Mom to call me", "tell me a story",
                        "ask Wrenfield to draft it", "wrens are small", "ask Wren", "@nobody do it", "",
                        "ask TolkienAI to draft the post", "I should ask Wren to draft the post tomorrow"):
            self.assertIsNone(self.crew.parse(message), message)

    def test_no_name_means_the_chief_picks_by_role_and_says_which_and_why(self):
        bot, why = self.crew.pick("fix the Android build")
        self.assertEqual(bot["id"], "ada-byte")
        self.assertIn('"android"', why)
        self.assertIn("android stuff and app builds", why)
        self.assertEqual(self.crew.pick("draft an essay about owls")[0]["id"], "wren")
        self.assertEqual(self.crew.pick("drafting two posts")[0]["id"], "wren")        # word forms still match
        chief, why = self.crew.pick("bake a cake")
        self.assertTrue(chief["is_chief"])
        self.assertIn("no bot's role matches", why)
        for message in ("/task fix the android build", "assign: fix the android build",
                        "Delegate this: fix the android build"):
            routed = self.crew.parse(message)
            self.assertEqual((routed.bot["id"], routed.text, routed.how),
                             ("ada-byte", "fix the android build", "role-match"), message)

    def test_a_tie_goes_to_the_bot_with_less_on_its_plate(self):
        self.rig.bot("Finch", "drafts blog posts and essays")
        self.assertEqual(self.crew.pick("draft a blog post")[0]["id"], "wren")        # equal: the earlier bot
        self.crew.assign("something else", bot="wren")
        self.assertEqual(self.crew.pick("draft a blog post")[0]["id"], "finch")

    def test_the_chief_always_names_the_bot_it_handed_the_task_to(self):
        task, said = self.crew.assign("draft the post", bot="wren", by="test-owner")
        self.assertIn("Handing this to Wren", said)
        self.assertIn(task["id"], said)
        self.assertEqual((task["how"], task["routing"], task["by"], task["owner"]),
                         ("explicit", "you named it", "test-owner", "owner"))
        task, said = self.crew.assign("fix the android build")
        self.assertIn("I picked Ada Byte for this", said)
        self.assertEqual((task["bot"], task["how"], task["owner"]), ("ada-byte", "role-match", "chief"))
        task, said = self.crew.assign("fix another android build")
        self.assertIn("Ada Byte has 1 task(s) ahead of it, and works one at a time", said)
        task, said = self.crew.assign("bake a cake")
        self.assertIn("I am keeping this one myself", said)
        self.assertEqual(task["bot"], "chief")
        with self.assertRaises(BotError):
            self.crew.assign("x", bot="nobody")

    def test_the_owner_can_move_a_queued_task_to_another_bot(self):
        task, _ = self.crew.assign("draft the post", bot="wren")
        moved, said = self.crew.reassign(task["id"], "Ada Byte", by="test-owner")
        self.assertEqual(moved["bot"], "ada-byte")
        self.assertIn("from Wren to Ada Byte", said)
        self.assertEqual(self.rig.events("task_reassigned")[0]["from_bot"], "wren")
        done = self.crew.run(task["id"])
        self.assertEqual((done["status"], done["bot_name"]), ("done", "Ada Byte"))
        with self.assertRaises(TaskError):
            self.crew.reassign(task["id"], "wren", by="test-owner")           # it is finished

    def test_the_crew_can_be_switched_off(self):
        rig = CrewRig(cfg_patch={"crew": {"enabled": False}})
        rig.bot()
        self.assertIsNone(rig.crew.parse("ask Wren to draft the post"))
        with self.assertRaises(CrewError):
            rig.crew.assign("draft the post", bot="wren")


# ---------------------------------------------------------------- limit_reset wiring

class LimitActiveTests(unittest.TestCase):
    """Crew._limit_active, wired into the RoutineStore it builds, reads the router's real cooldown."""

    def setUp(self):
        # The router's cooldown state lives at a fixed path (paths.state_dir()), shared by the whole
        # test process -- clear it so an earlier test's note_failure() can't leak into this one.
        (paths.state_dir() / "router.json").unlink(missing_ok=True)

    def test_the_default_brain_s_limit_is_the_engine_s_own_limit(self):
        rig = CrewRig()
        default = rig.agent.default_brain
        self.assertFalse(rig.crew._limit_active(None))
        rig.agent.router.note_failure(default)
        self.assertTrue(rig.crew._limit_active(None))
        self.assertFalse(rig.crew._limit_active("some-other-brain"))

    def test_a_named_brain_s_limit_is_checked_on_its_own(self):
        claude = RecordingBrain([], name="claude")
        rig = CrewRig(brains={"gemini": RecordingBrain([], name="gemini"), "claude": claude})
        self.assertFalse(rig.crew._limit_active("claude"))
        rig.agent.router.note_failure("claude")
        self.assertTrue(rig.crew._limit_active("claude"))
        self.assertFalse(rig.crew._limit_active(None))               # the default brain is unaffected

    def test_an_injected_routines_store_is_left_alone(self):
        from tolkienai.crew.routines import RoutineStore
        sentinel = RoutineStore(CrewRig().dir / "elsewhere.json", clock=time.time)
        rig = CrewRig()
        rig.crew = Crew(rig.agent, bots=rig.crew.bots, tasks=rig.crew.tasks, routines=sentinel)
        self.assertIs(rig.crew.routines, sentinel)


# ---------------------------------------------------------------- a bot at work

class BotAtWorkTests(unittest.TestCase):
    def test_a_bot_completes_a_task_and_the_chief_reports_the_result(self):
        rig = CrewRig(["Here is the draft: owls are quiet."])
        rig.bot(personality="Dry wit. Short sentences.")
        done, said = rig.do("draft a post about owls", bot="wren", origin_session="web-main")
        self.assertEqual((done["status"], done["result"], done["brain"], done["total_tokens"]),
                         ("done", "Here is the draft: owls are quiet.", "gemini", 110))
        report = done["report"]
        self.assertTrue(report.startswith(f"Wren (drafts blog posts) finished task {done['id']} — “draft a post about owls”:"))
        self.assertIn("Here is the draft: owls are quiet.", report)          # the bot's words, passed on as they are
        self.assertIn("[Wren · gemini · 110 tokens]", report)
        self.assertEqual(rig.brain.calls, 1)                                  # the report itself calls no brain
        # the bot's own thread holds the conversation …
        thread = rig.agent.sessions.load(done["thread"], door="crew", domain="private")
        self.assertEqual([(m["role"], m["text"]) for m in thread["messages"]],
                         [("user", "draft a post about owls"), ("assistant", "Here is the draft: owls are quiet.")])
        # … and the conversation that asked gets the chief's report
        asked = rig.agent.sessions.load("web-main", door="test", domain="private")
        self.assertEqual([(m["role"], m.get("kind"), m.get("task_id"), m.get("bot")) for m in asked["messages"]],
                         [("assistant", "crew_report", done["id"], "wren")])
        self.assertEqual(asked["messages"][0]["text"], report)
        self.assertEqual([e for e, _, _ in rig.heard], ["started", "report"])
        self.assertEqual([p["note"] for p in done["progress"]], ["queued for Wren", "Wren started", "finished"])
        self.assertFalse(rig.crew.report(done))                               # a report is delivered once

    def test_a_done_condition_that_fails_lands_as_needs_rework_and_can_be_reworked(self):
        rig = CrewRig(["Here is the draft: owls are quiet.\nDONE-CONDITION: FAIL — missed the pun"])
        rig.bot(personality="Dry wit.")
        task, _ = rig.crew.assign("draft a post about owls", bot="wren", by="test-owner", door="test",
                                  done_condition="the post has an owl pun")
        done = rig.crew.run(task["id"])
        self.assertEqual(done["status"], "needs-rework")
        self.assertEqual(done["rework_reason"], "missed the pun")
        self.assertEqual(done["result"], "Here is the draft: owls are quiet.\nDONE-CONDITION: FAIL — missed the pun")
        self.assertIn("didn't meet the done-condition", done["report"])
        self.assertIn("missed the pun", done["report"])
        sent = rig.brain.seen[0]["texts"][0]
        self.assertIn("the post has an owl pun", sent)
        self.assertIn("DONE-CONDITION: PASS", sent)

        rig.brain.steps = ["A hoot of a post about owls.\nDONE-CONDITION: PASS"]
        reworked, said = rig.crew.rework(done["id"], by="test-owner")
        self.assertEqual(reworked["status"], "queued")
        self.assertIn(f"Reopened task {done['id']} as {reworked['id']}", said)
        finished = rig.crew.run(reworked["id"])
        self.assertEqual(finished["status"], "done")
        self.assertIn("missed the pun", finished["text"])             # prior reason carried as context
        with self.assertRaises(TaskError):
            rig.crew.rework(done["id"], by="test-owner")              # already reopened once

    def test_a_missing_done_condition_line_also_needs_rework(self):
        rig = CrewRig(["Here is the draft, no attestation line."])
        rig.bot(personality="Dry wit.")
        task, _ = rig.crew.assign("draft a post", bot="wren", by="test-owner", door="test",
                                  done_condition="mentions owls")
        done = rig.crew.run(task["id"])
        self.assertEqual(done["status"], "needs-rework")
        self.assertEqual(done["rework_reason"], "the answer had no DONE-CONDITION line to check")

    def test_a_bot_speaks_with_its_own_role_and_personality_under_the_same_rails(self):
        rig = CrewRig(["ok"])
        rig.bot(personality="Dry wit. Short sentences. {braces} are fine.")
        rig.do("draft a post", bot="wren")
        system = rig.brain.seen[0]["system"]
        self.assertIn("You are Wren, one of the bots on Errin Tolkien's TolkienAI crew", system)
        self.assertIn("drafts blog posts", system)
        self.assertIn("Dry wit. Short sentences. {braces} are fine.", system)
        self.assertIn("never the rules below", system)                       # a personality is a voice, not a rule
        self.assertIn("say plainly that it is unclear and ask", system)       # no confident invention
        self.assertIn("Never refuse a piece of writing", system)              # the owner is never refused on scope
        self.assertIn("switched off for you right now", system)
        self.assertIn("one click", system)
        self.assertIn("your bot settings", system)
        self.assertNotIn("no tools", system)
        self.assertNotEqual(system, system_prompt("Errin Tolkien"))
        self.assertNotIn("{owner}", system)
        self.assertNotIn("{missing}", bot_system_prompt("O", name="A", role="r", offered_tools=["read_file"]))

    def test_a_bots_refusal_for_an_un_enabled_ability_points_at_settings_not_nonexistence(self):
        # Item 12/13: a bot with web_search OFF (the default) must never be told its tools don't
        # exist at all — it must be told the ability is not enabled, and where to enable it.
        rig = CrewRig(["no web for me"])
        rig.bot("H4XoR", "a bottle")                      # no tools given: chat-only, every ability off
        rig.do("search the web for something", bot="h4xor")
        system = rig.brain.seen[0]["system"]
        self.assertNotIn("I do not have a web search tool", system)
        self.assertIn("switched off for you right now", system)
        self.assertIn("your bot settings", system)
        from tolkienai.crew.bots import BASIC_ABILITIES, abilities_state
        self.assertIn("web_search", BASIC_ABILITIES)
        self.assertEqual(abilities_state([])["web_search"], False)

    def test_a_directly_messaged_bot_with_web_search_turned_on_gets_it_offered(self):
        rig = CrewRig(["searched"])
        rig.bot("H4XoR", "a bottle", tools="web")          # the owner switched the web family on
        rig.do("search the web for something", bot="h4xor")
        self.assertIn("web_search", rig.brain.seen[0]["tools"])
        from tolkienai.crew.bots import abilities_state
        self.assertEqual(abilities_state(["web_search", "web_fetch"])["web_search"], True)

    def test_the_abilities_toggle_is_one_call_and_shows_on_the_bots_card(self):
        rig = CrewRig(["ok"])
        rig.bot("H4XoR", "a bottle")
        before = rig.crew.card("h4xor")
        self.assertEqual(before["abilities"], {"web_search": False, "web_fetch": False})
        self.assertTrue(before["first_run"])
        rig.crew.edit_bot("h4xor", {"tools": ["web_search"]}, by="test-owner")   # one call turns it on
        after = rig.crew.card("h4xor")
        self.assertEqual(after["abilities"], {"web_search": True, "web_fetch": False})
        rig.do("hi", bot="h4xor")
        self.assertFalse(rig.crew.card("h4xor")["first_run"])          # a bot that has run once is past first-run

    def test_a_bot_is_offered_only_the_tools_it_was_given(self):
        rig = CrewRig(["a", "b", "c", "d"])
        rig.bot("Chat", "talks")
        rig.bot("Filer", "files things", tools="files")
        rig.bot("Runner", "runs things", tools="commands,web")
        for name in ("chat", "filer", "runner", "chief"):
            rig.do("do it", bot=name)
        offered = [sorted(seen["tools"]) for seen in rig.brain.seen]
        self.assertEqual(offered, [[], ["list_files", "read_file", "write_file"], ["run_command", "web_fetch", "web_search"],
                                   sorted(TOOL_NAMES)])
        self.assertIn("Not enabled for you yet: running commands, reading web pages", rig.brain.seen[1]["system"])
        self.assertIn("Not enabled for you yet: files in the workspace folder", rig.brain.seen[2]["system"])
        self.assertEqual(rig.brain.seen[3]["system"], system_prompt("Errin Tolkien", tools=True))   # the chief, unchanged

    def test_a_chat_only_bot_cannot_run_a_command_it_asks_instead(self):
        rig = CrewRig([[("run_command", {"command": touch_cmd("made-by-wren.txt"), "reason": "to save the draft"})],
                       f"I cannot run commands. To save the draft I would need: {touch_cmd('made-by-wren.txt')} — "
                       "may I have that tool, or should the chief do it?"])
        rig.bot()
        done, _ = rig.do("save the draft to a file", bot="wren")
        self.assertFalse((rig.ws / "made-by-wren.txt").exists())             # nothing ran
        self.assertEqual(rig.queue.list(include_closed=True), [])            # and nothing was even asked of the owner
        self.assertEqual(done["tools_used"], [{"tool": "run_command", "status": "refused",
                                               "action": f"run command: {touch_cmd('made-by-wren.txt')}"}])
        refused = rig.events("tool_result")[0]
        self.assertEqual((refused["status"], refused["bot"], refused["task_id"], refused["not_allowed_for_bot"]),
                         ("refused", "wren", done["id"], True))
        self.assertIn("not allowed to use run_command", refused["error"])
        told = rig.brain.seen[1]                                              # the refusal went back to the bot
        self.assertEqual(told["roles"][-1], "tool")
        self.assertEqual(done["status"], "done")
        self.assertIn("may I have that tool", done["report"])                 # it asked instead
        self.assertIn("Wren asked for run_command, which it is not allowed to use (its tools: chat-only) — so "
                      "nothing ran.", done["report"])
        self.assertIn("tolkienai bot edit wren --tools commands", done["report"])

    def test_web_search_reaches_a_bot_that_has_it_and_a_bot_without_it_is_told_it_is_switched_off(self):
        # Item 12: a direct message to a bot offers web_search when it is enabled for that bot, and the
        # prompt and the refusal say search is switched off for the bot (one click in Bot Settings) -- never
        # that no search tool exists.
        rig = CrewRig(["a", "b", "c", [("web_search", {"query": "walla walla weather"})], "d"])
        rig.bot("Both", "does both", tools="web")
        rig.bot("Reader", "reads pages", tools="web_fetch")
        rig.bot("Searcher", "searches", tools="web_search")
        rig.bot("Quiet", "chat only")
        for name in ("both", "reader", "searcher"):
            rig.do("look it up", bot=name)
        self.assertEqual([sorted(seen["tools"]) for seen in rig.brain.seen],
                         [["web_fetch", "web_search"], ["web_fetch"], ["web_search"]])
        both, reader, searcher = (seen["system"] for seen in rig.brain.seen)
        self.assertIn("you can search the public web", both)
        self.assertNotIn("switched off for you", both)
        self.assertIn("Web search is switched off for you", reader)
        self.assertIn("one-click switch-on", reader)
        self.assertIn("Bot Settings", reader)
        self.assertIn("Reading a web page is switched off for you", searcher)
        for text in (both, reader, searcher):
            self.assertNotIn("no search tool", text)
            self.assertNotIn("{owner}", text)
        done, _ = rig.do("search the web", bot="quiet")             # asks for a search it was never given
        refused = rig.events("tool_result")[-1]
        self.assertEqual((refused["status"], refused["not_allowed_for_bot"]), ("refused", True))
        self.assertIn("Web search is switched off for this bot", refused["error"])
        self.assertIn("one click in your Bot Settings", refused["error"])
        self.assertNotIn("no tool", refused["error"])

    def test_a_bot_cannot_reach_past_its_tools_even_with_some(self):
        rig = CrewRig([[("read_file", {"path": "notes.txt"}), ("run_command", {"command": FREE_CMD, "reason": "x"}),
                        ("web_fetch", {"url": "https://example.com/"})], "done"])
        (rig.ws / "notes.txt").write_text("hello")
        rig.bot("Filer", "files things", tools="files")
        done, _ = rig.do("read notes.txt, then run uname -a", bot="filer")
        self.assertEqual([(t["tool"], t["status"]) for t in done["tools_used"]],
                         [("read_file", "ok"), ("run_command", "refused"), ("web_fetch", "refused")])
        self.assertEqual(rig.events("approval_requested"), [])
        self.assertIn("tolkienai bot edit filer --tools files, commands, web", done["report"])

    def test_a_denied_approval_runs_nothing_and_the_task_shows_waiting_review_meanwhile(self):
        rig = CrewRig([[("run_command", {"command": touch_cmd("denied.txt"), "reason": "you asked"})],
                       "You said no, so nothing was made."])
        rig.bot("Ada", "android stuff", tools="commands")
        task, _ = rig.crew.assign("make denied.txt", bot="ada", by="test-owner")
        worker = rig.in_background(task["id"])
        waiting = rig.wait_review()
        self.assertEqual(len(waiting), 1)
        card = waiting[0]
        self.assertEqual((card["action"], card["kind"], card["status"], card["door"]),
                         (touch_cmd("denied.txt"), "command", "pending", "crew"))
        self.assertEqual((card["bot"]["id"], card["bot"]["name"], card["bot"]["avatar"]["glyph"]), ("ada", "Ada", "A"))
        asked = rig.events("approval_requested")[0]
        self.assertEqual((asked["bot"], asked["task_id"], asked["action"]), ("ada", task["id"], touch_cmd("denied.txt")))
        self.assertEqual(card["task"], {"id": task["id"], "title": "make denied.txt", "status": "waiting-review"})
        held = rig.crew.tasks.get(task["id"])
        self.assertEqual((held["status"], held["approval_id"]), ("waiting-review", card["id"]))
        self.assertEqual(rig.crew.card("ada")["status"], "waiting-review")
        rig.queue.decide(card["id"], False, by="test-owner")                  # the same call every door makes
        worker.join(20)
        done = rig.crew.tasks.get(task["id"])
        self.assertEqual((done["status"], done["approval_id"], done["approvals"]), ("done", None, [card["id"]]))
        self.assertFalse((rig.ws / "denied.txt").exists())
        self.assertEqual(done["tools_used"][0]["status"], "denied")
        self.assertIn(f"[tool] denied   run command: {touch_cmd('denied.txt')}", done["report"])
        self.assertEqual(rig.crew.review(), [])
        self.assertIn("waiting-review", [e for e, _, _ in rig.heard])
        notes = [p["note"] for p in done["progress"]]
        self.assertTrue(any(n.startswith(f"waiting for your yes/no ({card['id']}): {touch_cmd('denied.txt')}") for n in notes))
        self.assertTrue(any("denied — nothing ran" in n for n in notes))

    @needs_command_sandbox
    def test_an_approved_action_runs_exactly_once_and_the_allowlist_still_runs_free(self):
        rig = CrewRig([[("run_command", {"command": FREE_CMD, "reason": "which system"})],
                       [("run_command", {"command": touch_cmd("approved.txt"), "reason": "you asked"})], "Made it."])
        rig.bot("Ada", "android stuff", tools="commands")
        task, _ = rig.crew.assign("make approved.txt", bot="ada", by="test-owner")
        worker = rig.in_background(task["id"])
        card = rig.wait_review()[0]
        self.assertEqual(card["action"], touch_cmd("approved.txt"))               # uname -a is allowlisted: it did not ask
        self.assertFalse((rig.ws / "approved.txt").exists())
        rig.queue.decide(card["id"], True, by="test-owner")
        worker.join(30)
        done = rig.crew.tasks.get(task["id"])
        self.assertEqual((done["status"], [t["status"] for t in done["tools_used"]]), ("done", ["ok", "ok"]))
        self.assertTrue((rig.ws / "approved.txt").exists())
        self.assertEqual(rig.queue.get(card["id"])["status"], "done")        # the yes is spent
        self.assertEqual(len(rig.events("approval_requested")), 1)

    def test_no_answer_in_time_is_a_no(self):
        rig = CrewRig([[("run_command", {"command": touch_cmd("late.txt"), "reason": "x"})], "No answer, so nothing ran."],
                      cfg_patch={"policy": {"command_approval_timeout_s": 1}})
        rig.bot("Ada", "android stuff", tools="commands")
        done, _ = rig.do("make late.txt", bot="ada")
        self.assertEqual((done["status"], done["tools_used"][0]["status"]), ("done", "expired"))
        self.assertFalse((rig.ws / "late.txt").exists())

    def test_each_bot_has_its_own_bucket_in_the_token_counter(self):
        rig = CrewRig(["a", "b", "c", "the chief's own answer", "d"])
        rig.bot()
        rig.bot("Ada", "android stuff")
        rig.do("one", bot="wren")
        rig.do("two", bot="wren")
        rig.do("three", bot="ada")
        rig.agent.turn(session_id="chat", text="hello chief")                # an ordinary chief turn
        rig.do("four", bot="chief")                                          # the chief working a task itself
        snap = rig.agent.ledger.snapshot()
        self.assertEqual(set(snap["all_time"]["bots"]), {"wren", "ada"})
        self.assertEqual(set(snap["all_time"]["bots"]["wren"]["total"]), BUCKET)
        buckets = bot_buckets(snap["all_time"])
        self.assertEqual({k: (v["turns"], v["total_tokens"]) for k, v in buckets.items()},
                         {"chief": (2, 220), "wren": (2, 220), "ada": (1, 110)})
        self.assertEqual(sum(b["total_tokens"] for b in buckets.values()), snap["all_time"]["total"]["total_tokens"])
        self.assertEqual(snap["all_time"]["bots"]["wren"]["brains"]["gemini"]["total_tokens"], 220)
        turns = [t for s in snap["sessions"].values() for t in s["turns"]]
        self.assertEqual(sorted(t.get("bot", "-") for t in turns), ["-", "-", "ada", "wren", "wren"])
        cards = {c["id"]: c for c in rig.crew.roster()}
        self.assertEqual(cards["wren"]["usage"]["since_reset"]["total_tokens"], 220)
        self.assertEqual(cards["chief"]["usage"]["all_time"]["total_tokens"], 220)
        rig.agent.ledger.reset()                                              # the owner's manual button
        after = rig.agent.ledger.snapshot()
        self.assertEqual(bot_buckets(after["since_reset"]), {"chief": dict(after["since_reset"]["total"])})
        self.assertEqual(bot_buckets(after["all_time"])["wren"]["total_tokens"], 220)   # history is kept

    def test_a_counter_file_from_before_the_crew_still_reads(self):
        rig = CrewRig(["a"])
        rig.agent.turn(session_id="chat", text="hello")
        data = json.loads(rig.agent.ledger.path.read_text())
        self.assertNotIn("bots", data["all_time"])                            # the old shape: no bots yet
        self.assertEqual(bot_buckets(data["all_time"]), {"chief": data["all_time"]["total"]})
        rig.bot()
        self.assertEqual(rig.crew.card("wren")["usage"]["all_time"]["total_tokens"], 0)

    def test_a_bots_preferred_brain_is_used_and_never_silently_swapped(self):
        other = RecordingBrain(["from chatgpt"], name="chatgpt")
        main = RecordingBrain(["from gemini"])
        rig = CrewRig(brains={"gemini": main, "chatgpt": other})
        rig.bot(brain="chatgpt")
        done, _ = rig.do("draft it", bot="wren")
        self.assertEqual((done["brain"], done["result"], other.calls, main.calls), ("chatgpt", "from chatgpt", 1, 0))
        self.assertEqual(rig.agent.ledger.snapshot()["all_time"]["bots"]["wren"]["brains"]["chatgpt"]["turns"], 1)
        with self.assertRaises(BotError):
            rig.crew.edit_bot("wren", {"brain": "nanogpt"}, by="test-owner")  # not a configured brain
        del rig.agent.brains["chatgpt"]                                       # the brain is switched off later
        with self.assertRaises(CrewError) as caught:
            rig.crew.assign("draft it again", bot="wren")
        self.assertIn("prefers the 'chatgpt' brain, which is not available", str(caught.exception))
        self.assertEqual(main.calls, 0)

    def test_an_abliterated_bot_needs_the_warning_confirmed_for_every_task(self):
        wild = RecordingBrain(["one", "two"], name="wild", kind="abliterated")
        rig = CrewRig(brains={"gemini": RecordingBrain(), "wild": wild})
        rig.bot(brain="wild")
        for _ in range(2):                                                    # every task, not once per bot
            with self.assertRaises(WarningNeeded) as caught:
                rig.crew.assign("draft it", bot="wren")
            self.assertEqual(caught.exception.warning, rig.cfg["abliterated_warning"]["full_text"])
            self.assertEqual((rig.crew.tasks.list(statuses=T.OPEN), wild.calls % 1), ([], 0))
            done, _ = rig.do("draft it", bot="wren", confirm_warning=True)
            self.assertEqual(done["status"], "done")
        self.assertEqual(wild.calls, 2)
        # a task that reaches the worker unconfirmed is refused by the gate itself
        task = rig.crew.tasks.add(bot=rig.crew.bots.get("wren"), text="slipped through")
        done = rig.crew.run(task["id"])
        self.assertEqual((done["status"], wild.calls), ("failed", 2))
        self.assertIn("not confirmed", done["error"])

    def test_a_metered_brain_is_called_out_when_the_task_is_handed_over(self):
        paid = RecordingBrain(["x"], name="paid", pricing={"input_per_mtok_usd": 3.0, "output_per_mtok_usd": 15.0})
        rig = CrewRig(brains={"gemini": RecordingBrain(), "paid": paid})
        rig.bot(brain="paid")
        done, said = rig.do("draft it", bot="wren")
        self.assertIn("the paid brain is metered — this task costs money", said)
        self.assertIn("est. cost $", rig.crew.report_text(dict(done, est_cost_usd=0.02)))

    def test_a_failed_task_says_why_counts_what_it_spent_and_is_reported(self):
        rig = CrewRig([[("read_file", {"path": "a.txt"})], BrainError("Gemini free tier is busy", "Wait a minute.")])
        rig.bot("Filer", "files things", tools="files")
        done, _ = rig.do("read a.txt", bot="filer", origin_session="web-main")
        self.assertEqual(done["status"], "failed")
        self.assertIn("Gemini free tier is busy", done["error"])
        self.assertIn("What to do: Wait a minute.", done["error"])
        self.assertIn(f"Filer (files things) could not finish task {done['id']}", done["report"])
        self.assertIn("Nothing more ran.", done["report"])
        self.assertEqual(rig.agent.ledger.snapshot()["all_time"]["bots"]["filer"]["total"]["total_tokens"], 110)
        asked = rig.agent.sessions.load("web-main", door="test", domain="private")
        self.assertEqual(asked["messages"][-1]["text"], done["report"])
        self.assertEqual(rig.events("task_finished")[0]["status"], "failed")

    def test_a_crashing_task_ends_the_task_not_the_worker(self):
        rig = CrewRig([RuntimeError("boom"), "fine"])
        rig.bot()
        first, _ = rig.do("one", bot="wren")
        self.assertEqual(first["status"], "failed")
        self.assertIn("internal error (RuntimeError)", first["error"])
        self.assertNotIn("boom", first["report"])
        self.assertEqual(rig.do("two", bot="wren")[0]["status"], "done")

    def test_a_follow_up_in_the_same_thread_sees_what_came_before(self):
        rig = CrewRig(["Draft one.", "Shorter draft."])
        rig.bot()
        first, _ = rig.do("draft a post", bot="wren")
        second, _ = rig.do("make it shorter", bot="wren", thread=first["thread"])
        self.assertEqual(second["thread"], first["thread"])
        self.assertEqual(rig.brain.seen[1]["texts"], ["draft a post", "Draft one.", "make it shorter"])
        self.assertEqual(rig.crew.card("wren")["thread_count"], 1)
        with self.assertRaises(CrewError):
            rig.crew.assign("x", bot="wren", thread="crew-ada-t-00000000")    # not this bot's thread

    def test_everything_the_crew_does_is_in_the_audit_log(self):
        rig = CrewRig(["PURPLE-OWL"])
        rig.bot()
        rig.crew.edit_bot("wren", {"tools": "files"}, by="test-owner")
        done, _ = rig.do("draft it", bot="wren")
        rig.crew.remove_bot("wren", by="test-owner")
        events = [(r["event"], r.get("bot"), r.get("decided_by")) for r in rig.events()]
        self.assertEqual(events, [("bot_created", "wren", "test-owner"), ("bot_edited", "wren", "test-owner"),
                                  ("task_assigned", "wren", "test-owner"), ("task_started", "wren", None),
                                  ("task_finished", "wren", None), ("task_reported", "wren", None),
                                  ("bot_removed", "wren", "test-owner"),
                                  # bot-settings slice: its own folder (the daily log of that task) is set aside
                                  ("bot_files_retired", "wren", "test-owner")])
        edited = rig.events("bot_edited")[0]
        self.assertEqual((edited["tools_before"], edited["tools"]), ([], ["list_files", "read_file", "write_file"]))
        assigned = rig.events("task_assigned")[0]
        self.assertEqual((assigned["task_id"], assigned["how"], assigned["title"]), (done["id"], "explicit", "draft it"))
        self.assertTrue(rig.audit.verify()[0])
        self.assertEqual(done["result"], "PURPLE-OWL")
        self.assertNotIn("PURPLE-OWL", json.dumps(rig.events()))              # what happened, never what was said

    def test_nothing_about_a_bot_changes_if_the_audit_log_cannot_be_written(self):
        rig = CrewRig()
        rig.bot()
        with mock.patch.object(rig.audit, "write", side_effect=AuditError("disk full")):
            with self.assertRaises(AuditError):
                rig.crew.add_bot(by="x", name="Ada")
            with self.assertRaises(AuditError):
                rig.crew.edit_bot("wren", {"tools": "all"}, by="x")
            with self.assertRaises(AuditError):
                rig.crew.remove_bot("wren", by="x")
            with self.assertRaises(AuditError):
                rig.crew.assign("draft it", bot="wren")
        self.assertEqual([(b["id"], b["tools"]) for b in rig.crew.bots.list()[1:]], [("wren", [])])
        self.assertEqual(rig.crew.tasks.list(statuses=T.OPEN), [])

    def test_a_bot_with_work_waiting_cannot_be_removed(self):
        rig = CrewRig(["ok"])
        rig.bot()
        task, _ = rig.crew.assign("draft it", bot="wren")
        with self.assertRaises(CrewError) as caught:
            rig.crew.remove_bot("wren", by="test-owner")
        self.assertEqual(caught.exception.code, "conflict")
        rig.crew.cancel(task["id"], by="test-owner")
        cancelled = rig.crew.tasks.get(task["id"])
        self.assertIn("Cancelled", cancelled["report"])
        self.assertEqual(rig.crew.remove_bot("wren", by="test-owner")["id"], "wren")
        self.assertIn("Wren could not finish", rig.crew.report_text(cancelled))    # history outlives the bot


# ---------------------------------------------------------------- the service's crew loop

class CrewLoopTests(unittest.TestCase):
    def wait(self, check, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if check():
                return
            time.sleep(0.02)
        raise AssertionError("did not happen in time")

    def test_one_task_per_bot_and_a_small_number_at_once(self):
        brain = HeldBrain(["w1", "a1", "w2", "f1"])
        rig = CrewRig(brains={"gemini": brain})
        rig.bot()
        rig.bot("Ada", "android stuff")
        rig.bot("Finch", "numbers")
        ids = [rig.crew.assign(text, bot=bot)[0]["id"] for text, bot in
               (("one", "wren"), ("two", "ada"), ("three", "wren"), ("four", "finch"))]
        self.assertEqual(rig.crew.tick(), 2)                                  # crew.max_tasks_running is 2
        self.assertTrue(brain.started.acquire(timeout=5) and brain.started.acquire(timeout=5))
        self.assertEqual([rig.crew.tasks.get(i)["status"] for i in ids], ["running", "running", "queued", "queued"])
        self.assertEqual(rig.crew.tick(), 0)                                  # full: nothing more starts
        self.assertEqual({c["id"]: c["status"] for c in rig.crew.roster()},
                         {"chief": "idle", "wren": "working", "ada": "working", "finch": "queued"})
        brain.release.set()
        self.wait(lambda: rig.crew.running_here() == 0)
        self.assertEqual(rig.crew.tick(), 2)
        self.wait(lambda: all(rig.crew.tasks.get(i)["status"] == "done" for i in ids))
        # A task is marked done a moment before its worker reports it: wait for the reports, not just the status.
        self.wait(lambda: sum(1 for e, _, _ in rig.heard if e == "report") >= 4)
        self.assertEqual(sorted(e for e, _, _ in rig.heard if e == "report"), ["report"] * 4)
        self.assertEqual(config_mod.load_config(user_file=rig.dir / "none.json")["crew"]["max_tasks_running"], 2)

    def test_the_loop_reports_a_task_whose_worker_died(self):
        rig = CrewRig()
        rig.bot()
        task, _ = rig.crew.assign("draft it", bot="wren", origin_session="web-main")
        rig.crew.tasks.claim()
        data = json.loads(rig.crew.tasks.path.read_text())
        data["tasks"][0]["runner"] = {"pid": 2 ** 22 + 12345, "start": "1"}
        rig.crew.tasks.path.write_text(json.dumps(data))
        rig.now = time.time()
        rig.crew.tick()                                                       # closes it as failed …
        self.assertIsNone(rig.crew.tasks.get(task["id"])["report"])
        rig.now += 10                                                         # … and, its worker being gone,
        rig.crew.tick()                                                       # the loop delivers the report
        lost = rig.crew.tasks.get(task["id"])
        self.assertEqual(lost["status"], "failed")
        self.assertIn("could not finish", lost["report"])
        self.assertEqual(rig.agent.sessions.load("web-main", door="x", domain="private")["messages"][-1]["task_id"],
                         task["id"])
        self.assertEqual(rig.brain.calls, 0)                                  # it was not run again

    def test_the_loop_survives_a_bad_pass_and_stops_when_told(self):
        rig = CrewRig(["ok"], cfg_patch={"crew": {"poll_s": 0.2}})
        rig.crew.cfg = rig.cfg["crew"]
        rig.bot()
        stop = threading.Event()
        real_tick, calls = rig.crew.tick, []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("one bad pass")
            return real_tick()

        with mock.patch.object(rig.crew, "tick", flaky):
            loop = threading.Thread(target=rig.crew.serve, args=(stop,), daemon=True)
            loop.start()
            task, _ = rig.crew.assign("draft it", bot="wren")                # assigning wakes the loop
            self.wait(lambda: rig.crew.tasks.get(task["id"])["status"] == "done")
            stop.set()
            rig.crew._wake.set()
            loop.join(5)
        self.assertFalse(loop.is_alive())

    def test_config_keeps_the_crew_small_and_private(self):
        for patch in ({"crew": {"max_tasks_running": 9}}, {"crew": {"max_tasks_running": 0}},
                      {"doors": {"crew": {"domain": "public", "tools": False}}}):
            f = rig_file = CrewRig().dir / "config.json"
            rig_file.write_text(json.dumps(patch))
            with self.assertRaises(config_mod.ConfigError, msg=patch):
                config_mod.load_config(user_file=f)


# ---------------------------------------------------------------- the API

class CrewApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = CrewRig(["Here is the draft."])
        self.rig.pair("Pixel", platform="android")

    def test_list_create_edit_and_read_a_bot(self):
        rig = self.rig
        empty = rig.call("GET", "/api/v1/bots").json()
        self.assertEqual((empty["ok"], [b["name"] for b in empty["bots"]], empty["review_count"]),
                         (True, ["TolkienAI"], 0))
        made = rig.call("POST", "/api/v1/bots", {"name": "Wren", "role": "drafts posts", "personality": "Dry wit.",
                                                 "avatar": {"color": "#d98c5f", "glyph": "W"}, "group": "writing"})
        self.assertEqual(made.status, 200)
        bot = made.json()["bot"]
        self.assertEqual((bot["id"], bot["name"], bot["role"], bot["tools"], bot["brain"], bot["brain_effective"],
                          bot["personality"], bot["group"]),
                         ("wren", "Wren", "drafts posts", [], None, "gemini", "Dry wit.", "writing"))
        listing = rig.call("GET", "/api/v1/bots").json()["bots"]
        self.assertEqual([b["id"] for b in listing], ["chief", "wren"])       # the chief is the first card
        card = listing[1]
        self.assertTrue({"id", "name", "role", "avatar", "status", "last_activity", "thread_count", "group", "brain",
                         "brain_effective", "tools", "tasks", "usage", "is_chief"} <= set(card))
        self.assertNotIn("personality", card)                                 # the list is cards, not souls
        self.assertEqual((card["avatar"], card["status"], card["last_activity"], card["thread_count"]),
                         ({"color": "#d98c5f", "glyph": "W"}, "idle", None, 0))
        self.assertEqual(set(card["usage"]["since_reset"]), BUCKET)
        edited = rig.call("PATCH", "/api/v1/bots/wren", {"name": "Wrenna", "tools": ["read_file", "list_files"],
                                                         "avatar": {"glyph": "🪶"}, "brain": "gemini"}).json()
        self.assertEqual(sorted(edited["changed"]), ["avatar", "brain", "name", "tools"])
        self.assertEqual((edited["bot"]["id"], edited["bot"]["name"], edited["bot"]["tools"], edited["bot"]["avatar"]),
                         ("wren", "Wrenna", ["list_files", "read_file"], {"color": "#d98c5f", "glyph": "🪶"}))
        one = rig.call("GET", "/api/v1/bots/wren").json()
        self.assertEqual((one["bot"]["name"], one["bot"]["personality"], one["tasks"], one["threads"]),
                         ("Wrenna", "Dry wit.", [], []))
        node = rig.call("GET", "/api/v1/me").json()["node"]["id"]
        self.assertEqual([(e["event"], e["decided_by"]) for e in rig.events() if e["event"].startswith("bot_")],
                         [("bot_created", f"node:{node}"), ("bot_edited", f"node:{node}")])

    def test_task_events_stream_pushes_progress_then_closes_when_done(self):
        # Item #47: a real SSE push now, modeled on the dispatch bridge's job-events stream.
        rig = self.rig
        rig.bot()
        sent = rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft the post", "session_id": "android-main"})
        task_id = sent.json()["task"]["id"]
        resp = rig.call("GET", f"/api/v1/tasks/{task_id}/events")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "text/event-stream; charset=utf-8")
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        gen = resp.stream()
        frames = [next(gen)]                             # the queued snapshot, sent the moment the stream opens
        rig.in_background(task_id)                       # the crew loop claims and finishes it concurrently
        for _ in range(200):
            try:
                frames.append(next(gen))
            except StopIteration:
                break
        else:
            self.fail("the task-events stream never closed")
        events = [json.loads(f.split(b"data: ", 1)[1]) for f in frames if f.startswith(b"event: task\n")]
        self.assertEqual(events[0]["status"], "queued")
        self.assertEqual(events[-1]["status"], "done")
        self.assertEqual(events[-1]["result"], "Here is the draft.")

    def test_task_events_404s_for_no_such_task_before_the_stream_opens(self):
        rig = self.rig
        resp = rig.call("GET", "/api/v1/tasks/no-such-task/events")
        self.assertEqual(resp.status, 404)
        self.assertEqual(resp.json()["code"], "not_found")

    def test_task_events_refuses_a_device_without_the_chat_capability(self):
        rig = self.rig
        rig.bot()
        sent = rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft the post", "session_id": "android-main"})
        task_id = sent.json()["task"]["id"]
        rig.pair("status-only device", capabilities=["status"])
        resp = rig.call("GET", f"/api/v1/tasks/{task_id}/events")
        self.assertEqual(resp.status, 403)
        self.assertEqual(resp.json()["code"], "forbidden")

    def test_assign_a_task_from_the_app_end_to_end(self):
        rig = self.rig
        rig.bot()
        sent = rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft the post", "session_id": "android-main"})
        self.assertEqual(sent.status, 200)
        body = sent.json()
        self.assertEqual(set(body), {"ok", "task", "chief", "bot"})
        task = body["task"]
        self.assertEqual((task["status"], task["bot"], task["title"], task["door"], task["how"]),
                         ("queued", "wren", "draft the post", "app", "explicit"))
        self.assertIn("Handing this to Wren", body["chief"])
        self.assertNotIn("runner", task)
        self.assertEqual(rig.brain.calls, 0)                                  # the call returned at once
        self.assertEqual(rig.call("GET", "/api/status").json()["crew"],
                         {"enabled": True, "bots": 1, "tasks": {"queued": 1, "running": 0, "waiting-review": 0}})
        rig.crew.run(task["id"])                                              # the service's crew loop does this
        seen = rig.call("GET", "/api/v1/bots/wren").json()
        self.assertEqual((seen["bot"]["status"], seen["bot"]["thread_count"], seen["bot"]["tasks"]["done"]),
                         ("idle", 1, 1))
        self.assertEqual((seen["tasks"][0]["status"], seen["tasks"][0]["result"]), ("done", "Here is the draft."))
        self.assertIn("Wren (drafts blog posts) finished task", seen["tasks"][0]["report"])
        self.assertEqual([(t["id"], t["task_count"], t["status"], t["preview"]) for t in seen["threads"]],
                         [(task["thread"], 1, "done", "Here is the draft.")])
        self.assertIn("Here is the draft.", seen["bot"]["last_activity"]["preview"])
        # tap the thread: the bot's conversation; and the chief's report is in the chat that asked
        thread = rig.call("GET", f"/api/v1/chat/history?session_id={task['thread']}").json()["messages"]
        self.assertEqual([(m["role"], m["text"]) for m in thread],
                         [("user", "draft the post"), ("assistant", "Here is the draft.")])
        main = rig.call("GET", "/api/v1/chat/history?session_id=android-main").json()["messages"]
        self.assertEqual([(m["role"], m["kind"], m["task_id"], m["bot"]) for m in main],
                         [("assistant", "crew_report", task["id"], "wren")])
        usage = rig.call("GET", "/api/v1/usage").json()["bots"]
        self.assertEqual((usage["all_time"]["wren"]["total_tokens"], usage["all_time"]["chief"]["total_tokens"]),
                         (110, 0))
        self.assertEqual(set(usage["since_reset"]["wren"]), BUCKET)

    def test_the_chief_can_be_asked_to_pick_the_bot(self):
        rig = self.rig
        rig.bot("Ada", "android stuff")
        picked = rig.call("POST", "/api/v1/bots/chief/tasks", {"text": "fix the android build", "delegate": True}).json()
        self.assertEqual((picked["task"]["bot"], picked["task"]["how"], picked["bot"]["name"]),
                         ("ada", "role-match", "Ada"))
        self.assertIn("I picked Ada for this", picked["chief"])
        kept = rig.call("POST", "/api/v1/bots/chief/tasks", {"text": "summarise my day"}).json()
        self.assertEqual((kept["task"]["bot"], kept["task"]["how"]), ("chief", "explicit"))
        wrong = rig.call("POST", "/api/v1/bots/ada/tasks", {"text": "x", "delegate": True})
        self.assertEqual((wrong.status, wrong.json()["code"]), (400, "bad_request"))

    def test_review_shows_pending_approvals_across_the_team_and_the_tap_decides(self):
        rig = CrewRig([[("run_command", {"command": touch_cmd("from-ada.txt"), "reason": "you asked"})], "Denied."])
        rig.pair("Pixel", platform="android")
        rig.bot("Ada", "android stuff", tools="commands")
        self.assertEqual(rig.call("GET", "/api/v1/review").json(), {"ok": True, "count": 0, "review": []})
        task = rig.call("POST", "/api/v1/bots/ada/tasks", {"text": "make from-ada.txt"}).json()["task"]
        worker = rig.in_background(task["id"])
        rig.wait_review()
        chiefs = rig.queue.request(kind="command", action="df -i", why="not allowlisted", detached=True)
        review = rig.call("GET", "/api/v1/review").json()
        self.assertEqual((review["count"], [r["bot"]["id"] for r in review["review"]]), (2, ["ada", "chief"]))
        card = review["review"][0]
        self.assertTrue({"id", "status", "kind", "action", "why_asked", "agent_reason", "expires_at", "expires_epoch",
                         "bot", "task"} <= set(card))
        self.assertEqual((card["action"], card["bot"]["name"], card["task"]["id"], card["task"]["status"]),
                         (touch_cmd("from-ada.txt"), "Ada", task["id"], "waiting-review"))
        self.assertIsNone(review["review"][1]["task"])
        self.assertEqual(review["review"][1]["bot"]["is_chief"], True)
        self.assertNotIn("requester", card)
        self.assertEqual(rig.call("GET", "/api/v1/bots").json()["review_count"], 2)
        listed = rig.call("GET", "/api/v1/approvals").json()["approvals"][0]   # the plain queue names the bot too
        self.assertEqual((listed["bot"], listed["task_id"]), ("ada", task["id"]))
        self.assertEqual(rig.call("GET", "/api/v1/bots/ada").json()["bot"]["status"], "waiting-review")
        no = rig.call("POST", f"/api/v1/approvals/{card['id']}/deny", {"note": "not now"}).json()
        self.assertEqual(no["approval"]["status"], "denied")
        worker.join(20)
        self.assertFalse((rig.ws / "from-ada.txt").exists())
        self.assertEqual(rig.call("GET", "/api/v1/review").json()["count"], 1)
        rig.queue.decide(chiefs["id"], False, by="test-owner")
        self.assertEqual(rig.call("GET", f"/api/v1/bots/ada").json()["tasks"][0]["tools_used"][0]["status"], "denied")

    def test_asking_the_chief_in_chat_to_hand_work_to_a_bot(self):
        rig = self.rig
        rig.bot()
        reply = rig.call("POST", "/api/v1/chat", {"session_id": "android-main", "text": "ask Wren to draft the post"})
        body = reply.json()
        self.assertEqual(reply.status, 200)
        self.assertTrue({"ok", "turn_id", "session_id", "brain", "model", "text", "status", "note", "tools_used",
                         "counter", "task", "bot"} <= set(body))
        self.assertEqual((body["brain"], body["status"], body["tools_used"], body["task"]["bot"],
                          body["task"]["text"], body["task"]["origin_session"]),
                         ("chief", "complete", [], "wren", "draft the post", "android-main"))
        self.assertIn("Handing this to Wren", body["text"])
        self.assertEqual((body["counter"]["turn"]["total_tokens"], set(body["counter"]["session"])), (0, BUCKET))
        self.assertEqual(rig.brain.calls, 0)                                  # handing over spends nothing
        rig.crew.run(body["task"]["id"])
        history = rig.call("GET", "/api/v1/chat/history?session_id=android-main").json()["messages"]
        self.assertEqual([m["role"] for m in history], ["user", "assistant", "assistant"])
        self.assertEqual(history[0]["text"], "@Wren draft the post")
        self.assertEqual((history[2]["kind"], history[2]["task_id"]), ("crew_report", body["task"]["id"]))
        self.assertIn("Here is the draft.", history[2]["text"])
        # the next ordinary message goes to the chief's brain, which sees a tidy alternating history
        rig.brain.steps.append("Glad it helped.")
        plain = rig.call("POST", "/api/v1/chat", {"session_id": "android-main", "text": "thanks"}).json()
        self.assertEqual((plain["brain"], plain["text"]), ("gemini", "Glad it helped."))
        self.assertEqual(rig.brain.seen[-1]["roles"], ["user", "assistant", "user"])
        self.assertNotIn("task", plain)
        # a bot's thread is continued through the bot, never as plain chat with the chief
        stray = rig.call("POST", "/api/v1/chat", {"session_id": body["task"]["thread"], "text": "make it shorter"})
        self.assertEqual((stray.status, stray.json()["code"], rig.brain.calls), (400, "bad_request", 2))
        off = CrewRig(["plain answer"], cfg_patch={"crew": {"chat_routing": False}})
        off.pair()
        off.bot()
        same = off.call("POST", "/api/v1/chat", {"session_id": "web", "text": "ask Wren to draft the post"}).json()
        self.assertEqual((same["brain"], same["text"]), ("gemini", "plain answer"))

    def test_an_abliterated_bot_uses_the_same_confirm_handshake_as_chat(self):
        wild = RecordingBrain(["ok"], name="wild", kind="abliterated")
        rig = CrewRig(brains={"gemini": RecordingBrain(), "wild": wild})
        rig.pair()
        rig.bot(brain="wild")
        first = rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft it"})
        self.assertEqual((first.status, first.json()["code"], first.json()["needs_confirmation"]),
                         (503, "brain_blocked", True))
        self.assertEqual(first.json()["warning"], rig.cfg["abliterated_warning"]["full_text"])
        self.assertEqual(rig.crew.tasks.list(), [])
        for not_a_tap in ("true", 1, "yes"):
            self.assertEqual(rig.call("POST", "/api/v1/bots/wren/tasks",
                                      {"text": "draft it", "confirm_warning": not_a_tap}).status, 503)
        ok = rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft it", "confirm_warning": True})
        self.assertEqual(ok.status, 200)
        self.assertEqual(rig.crew.run(ok.json()["task"]["id"])["status"], "done")
        self.assertEqual(rig.call("GET", "/api/v1/bots/wren").json()["bot"]["brain_kind"], "abliterated")

    def test_who_may_call_what(self):
        rig = CrewRig()
        rig.bot()
        for method, path in (("GET", "/api/v1/bots"), ("GET", "/api/v1/bots/wren"), ("POST", "/api/v1/bots"),
                             ("PATCH", "/api/v1/bots/wren"), ("POST", "/api/v1/bots/wren/tasks"),
                             ("GET", "/api/v1/review")):
            for token in (None, "not-a-token"):
                answer = rig.call(method, path, {"text": "x", "name": "y"}, token=token)
                self.assertEqual((answer.status, answer.json()["code"]), (401, "unauthorized"), (method, path))
            stranger = rig.call(method, path, {"text": "x", "name": "y"}, token=None, peer="192.168.1.50")
            self.assertEqual(stranger.status, 403, (method, path))
        chat_only = rig.pair("Kitchen tablet", capabilities=["chat"], use=False)["token"]
        self.assertEqual(rig.call("GET", "/api/v1/bots", token=chat_only).status, 200)
        self.assertEqual(rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}, token=chat_only).status, 200)
        for method, path, body in (("POST", "/api/v1/bots", {"name": "Ada"}),
                                   ("PATCH", "/api/v1/bots/wren", {"tools": ["run_command"]}),
                                   ("GET", "/api/v1/review", None)):
            refused = rig.call(method, path, body, token=chat_only)
            self.assertEqual((refused.status, refused.json()["code"]), (403, "forbidden"), (method, path))
        self.assertEqual(rig.crew.bots.get("wren")["tools"], [])
        status_only = rig.pair("Wall display", capabilities=["status"], use=False)["token"]
        self.assertEqual(rig.call("GET", "/api/v1/bots", token=status_only).status, 403)

    def test_errors_keep_the_contracts_shape(self):
        rig = self.rig
        rig.bot()
        for method, path, body, status, code in (
                ("GET", "/api/v1/bots/nobody", None, 404, "not_found"),
                ("PATCH", "/api/v1/bots/nobody", {"role": "x"}, 404, "not_found"),
                ("POST", "/api/v1/bots/nobody/tasks", {"text": "x"}, 404, "not_found"),
                ("POST", "/api/v1/bots", {"name": "wren"}, 409, "conflict"),
                ("POST", "/api/v1/bots", {"role": "nameless"}, 400, "bad_request"),
                ("POST", "/api/v1/bots", {"name": "Ada", "tools": ["sudo"]}, 400, "bad_request"),
                ("POST", "/api/v1/bots", {"name": "Ada", "tools": "all"}, 400, "bad_request"),
                ("POST", "/api/v1/bots", {"name": "Ada", "id": "x"}, 400, "bad_request"),
                ("POST", "/api/v1/bots", {"name": "Ada", "brain": "claude-sub"}, 400, "bad_request"),
                ("PATCH", "/api/v1/bots/wren", {}, 400, "bad_request"),
                ("PATCH", "/api/v1/bots/wren", {"avatar": {"color": "red"}}, 400, "bad_request"),
                ("PATCH", "/api/v1/bots/chief", {"tools": ["sudo"]}, 400, "bad_request"),
                ("POST", "/api/v1/bots/wren/tasks", {"text": "  "}, 400, "bad_request"),
                ("POST", "/api/v1/bots/wren/tasks", {"text": "x" * 32_001}, 400, "bad_request"),
                ("POST", "/api/v1/bots/wren/tasks", {"text": "x", "session_id": "../etc"}, 400, "bad_request"),
                ("POST", "/api/v1/bots/wren/tasks", {"text": "x", "thread": "crew-ada-t-1"}, 404, "not_found"),
                ("DELETE", "/api/v1/bots/chief", None, 403, "forbidden"),
                ("DELETE", "/api/v1/bots/nobody", None, 404, "not_found"),
                ("PUT", "/api/v1/bots", None, 405, "bad_request"),
                ("POST", "/api/v1/review", {}, 405, "bad_request"),
                ("GET", "/api/v1/bots/Wren", None, 404, "not_found"),
                ("GET", "/api/v1/bots/wren/threads", None, 404, "not_found")):
            answer = rig.call(method, path, body)
            self.assertEqual((answer.status, answer.json()["code"]), (status, code), (method, path, body))
            self.assertEqual(set(answer.json()), {"ok", "error", "code"}, (method, path, body))
        self.assertEqual([b["id"] for b in rig.crew.bots.list()], ["chief", "wren"])
        self.assertEqual(rig.crew.tasks.list(), [])

    def test_patch_works_through_the_real_socket(self):
        rig = self.rig
        rig.bot()
        rig.cfg["service"]["port"] = 0
        httpd = service.make_server(rig.agent)
        httpd.RequestHandlerClass.app = rig.app
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{httpd.server_address[1]}/api/v1/bots/wren"
            request = urllib.request.Request(url, data=json.dumps({"role": "edits posts"}).encode(), method="PATCH",
                                             headers={"Authorization": f"Bearer {rig.token}",
                                                      "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=10) as response:
                body = json.load(response)
            self.assertEqual((body["changed"], body["bot"]["role"]), (["role"], "edits posts"))
        finally:
            httpd.shutdown()
            httpd.server_close()


# ---------------------------------------------------------------- the CLI

class CrewCliTests(unittest.TestCase):
    def test_bot_add_list_edit_remove(self):
        rig = CrewRig()
        code, out = rig.cli("bot", "list")
        self.assertEqual(code, 0)
        self.assertIn("TolkienAI  (the chief)", out)
        self.assertIn("No bots yet.", out)
        code, out = rig.cli("bot", "add", "Wren", "--role", "drafts posts", "--personality", "Dry wit.",
                            "--color", "#d98c5f", "--glyph", "W", "--group", "writing")
        self.assertEqual(code, 0)
        self.assertIn("Added Wren to the crew.", out)
        self.assertIn("tools  : chat-only", out)
        self.assertIn("it will ask you instead", out)
        code, out = rig.cli("bot", "add", "Ada", "--role", "android stuff", "--tools", "commands,files",
                            "--brain", "gemini")
        self.assertIn("tools  : files, commands", out)
        self.assertIn("on the chief's leash", out)
        code, out = rig.cli("bot", "edit", "wren", "--name", "Wrenna", "--tools", "web", "--brain", "default")
        self.assertEqual(code, 0)
        self.assertIn("Changed Wrenna: name, tools.", out)
        self.assertEqual(rig.crew.bots.get("wren")["tools"], ["web_fetch", "web_search"])
        code, out = rig.cli("bot", "list")
        self.assertLess(out.index("TolkienAI"), out.index("Wrenna"))
        self.assertLess(out.index("Wrenna"), out.index("Ada"))
        code, out = rig.cli("bot", "show", "Ada", "--json")
        self.assertEqual(json.loads(out)["tools"], ["list_files", "read_file", "write_file", "run_command"])
        self.assertEqual(json.loads(rig.cli("bot", "list", "--json")[1])[0]["id"], "chief")
        for argv, word in ((("bot", "add", "wrenna"), "already a bot"), (("bot", "edit", "ada"), "Nothing to change"),
                           (("bot", "edit", "chief", "--name", "Wrenna"), "already a bot"),
                           (("bot", "edit", "ada", "--brain", "claude-sub"), "Unknown brain"),
                           (("bot", "remove", "chief", "--yes"), "cannot be removed"),
                           (("bot", "remove", "ada"), "Not removed"),           # no terminal to confirm on
                           (("bot", "show", "nobody"), "no bot called")):
            code, out = rig.cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn(word, out, argv)
        code, out = rig.cli("bot", "remove", "ada", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Removed Ada from the crew.", out)
        self.assertEqual([b["id"] for b in rig.crew.bots.list()], ["chief", "wren"])
        self.assertEqual([e["decided_by"] for e in rig.events("bot_created")][0].split(":")[0], "cli")

    def test_task_assign_run_and_the_per_bot_counter(self):
        rig = CrewRig(["Here is the draft.", "Fixed."])
        rig.bot()
        rig.bot("Ada", "android stuff")
        code, out = rig.cli("task", "assign", "--bot", "wren", "--run", "draft", "the", "post")
        self.assertEqual(code, 0)
        self.assertIn("TolkienAI> Handing this to Wren.", out)
        self.assertIn("Wren started on the gemini brain", out)                # progress, not silence
        self.assertIn("TolkienAI> Wren (drafts blog posts) finished task", out)
        self.assertIn("Here is the draft.", out)
        code, out = rig.cli("task", "assign", "fix the android build")
        self.assertEqual(code, 0)
        self.assertIn("I picked Ada for this", out)
        self.assertIn("Queued as t-", out)
        task_id = rig.crew.tasks.list(statuses=("queued",))[0]["id"]
        self.assertIn("queued", rig.cli("task", "list")[1])
        code, out = rig.cli("task", "reassign", task_id, "wren")
        self.assertIn("from Ada to Wren", out)
        code, out = rig.cli("task", "run")
        self.assertEqual(code, 0)
        self.assertIn("Fixed.", out)
        self.assertEqual(rig.cli("task", "run")[1].strip(), "Nothing queued.")
        code, out = rig.cli("task", "show", task_id)
        self.assertIn("reassigned from Ada to Wren", out)
        self.assertIn("TolkienAI> Wren (drafts blog posts) finished task", out)
        self.assertEqual(len(json.loads(rig.cli("task", "list", "--all", "--json")[1])), 2)
        code, out = rig.cli("usage")
        self.assertIn("Per bot since last reset", out)
        self.assertIn("wren: in 200 · out 20 · total 220 · 2 turn(s)", out)
        self.assertIn("chief: in 0 · out 0 · total 0", out)
        code, out = rig.cli("bot", "show", "wren")
        self.assertIn("220 tokens over 2 turn(s)", out)
        self.assertIn("2 done", out)
        for argv, word in ((("task", "show", "t-nope"), "No task"), (("task", "cancel", task_id), "only a queued"),
                           (("task", "assign", "--bot", "nobody", "x"), "no bot called")):
            code, out = rig.cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn(word, out, argv)

    def test_a_task_waiting_for_approval_is_decided_with_the_usual_commands(self):
        rig = CrewRig([[("run_command", {"command": touch_cmd("cli.txt"), "reason": "you asked"})], "Denied, nothing made."])
        rig.bot("Ada", "android stuff", tools="commands")
        task, _ = rig.crew.assign("make cli.txt", bot="ada", by="test-owner")
        worker = rig.in_background(task["id"])
        card = rig.wait_review()[0]
        code, out = rig.cli("approvals")
        self.assertIn(touch_cmd("cli.txt"), out)
        self.assertIn(f"asked by bot : ada · task {task['id']}", out)
        self.assertIn("waiting-review", rig.cli("task", "list")[1])
        self.assertIn(f"waiting on {card['id']}", rig.cli("task", "show", task["id"])[1])
        code, out = rig.cli("deny", card["id"])
        self.assertEqual(code, 0)
        self.assertIn("DENIED", out)
        worker.join(20)
        self.assertFalse((rig.ws / "cli.txt").exists())
        self.assertEqual(rig.crew.tasks.get(task["id"])["status"], "done")

    def test_test_chat_hands_a_named_bot_its_task_and_prints_the_report(self):
        rig = CrewRig(["Here is the draft.", "The chief's own answer."])
        rig.bot()
        code, out = rig.cli("test-chat", "-s", "term", "-m", "ask Wren to draft the post", "-m", "what is 2+2?")
        self.assertEqual(code, 0)
        self.assertIn("TolkienAI> Handing this to Wren", out)
        self.assertIn("TolkienAI> Wren (drafts blog posts) finished task", out)
        self.assertIn("gemini> The chief's own answer.", out)
        history = rig.agent.sessions.load("term", door="test_chat", domain="private")["messages"]
        self.assertEqual([(m["role"], m.get("kind")) for m in history],
                         [("user", None), ("assistant", None), ("assistant", "crew_report"),
                          ("user", None), ("assistant", None)])


if __name__ == "__main__":
    unittest.main()

