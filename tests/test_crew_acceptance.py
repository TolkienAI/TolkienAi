"""Crew slice — the backend acceptance tests from slice-crew-spec.md, as one narrated run.

    create a bot via CLI · assign it a task · the bot completes it and the chief
    reports the result · a task needing approval surfaces in the queue and ✅/❌
    works · per-bot token buckets show the spend · a bot with chat-only tools
    cannot run a command (it asks instead) · the /api/v1/bots + /api/v1/review
    endpoints

Every step drives the real code paths — the `tolkienai` command line, the HTTP
routes over a real loopback socket, the service's crew loop, the tool gate, the
approval queue, the sandbox, the token counter — in a throwaway home. Only the
brain is a stand-in (unit tests mock the brains: no tokens are spent).

Run it and read the transcript:   python3 -m tests.test_crew_acceptance
Or as part of the suite:           python3 -m unittest discover -s tests
"""

import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

from tests.support import needs_command_sandbox
from tests.test_crew import CrewRig
from tolkienai import service
from tolkienai.usage import bot_buckets

SHOW = os.environ.get("CREW_ACCEPTANCE_SHOW") == "1"


def say(text=""):
    if SHOW:
        print(text, flush=True)


def shown(rig, *argv):
    """Run a `tolkienai` command against the rig and show it as the owner would see it."""
    code, out = rig.cli(*argv)
    say("$ tolkienai " + " ".join(f'"{a}"' if " " in a else a for a in argv))
    say("".join(f"    {line}\n" for line in out.rstrip().splitlines()) + f"    (exit {code})")
    return code, out


class Live:
    """The rig's service on a real loopback socket, with the crew loop running."""

    def __init__(self, rig):
        self.rig = rig
        rig.cfg["service"]["port"] = 0
        rig.cfg["crew"]["poll_s"] = 0.2
        rig.crew.cfg = rig.cfg["crew"]
        self.httpd = service.make_server(rig.agent)
        self.httpd.RequestHandlerClass.app = rig.app
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.stop = threading.Event()

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        threading.Thread(target=self.rig.crew.serve, args=(self.stop,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.rig.crew._wake.set()
        self.httpd.shutdown()
        self.httpd.server_close()

    def http(self, method, path, body=None, token="default", show=None):
        token = self.rig.token if token == "default" else token
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(self.base + path, method=method, headers=headers,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                status, data = response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            status, data = exc.code, json.load(exc)
        say(f"> {method} {path}" + (f"  {json.dumps(body, ensure_ascii=False)}" if body is not None else ""))
        say(f"< {status}  " + json.dumps(show(data) if (show and status == 200) else data, ensure_ascii=False))
        return status, data

    def until(self, check, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = check()
            if found:
                return found
            time.sleep(0.05)
        raise AssertionError("did not happen in time")


class CrewAcceptance(unittest.TestCase):
    def setUp(self):
        say(f"\n=== {self.shortDescription()} ===")

    def test_1_create_a_bot_via_cli(self):
        """1. Create a bot via the CLI (tolkienai bot add / list / edit / remove)"""
        rig = CrewRig()
        code, out = shown(rig, "bot", "add", "Wren", "--role", "drafts blog posts", "--personality",
                          "Dry wit. Short sentences.", "--color", "#d98c5f", "--glyph", "W")
        self.assertEqual(code, 0)
        code, out = shown(rig, "bot", "add", "Ada", "--role", "android stuff", "--tools", "commands", "--brain", "gemini")
        self.assertEqual(code, 0)
        code, out = shown(rig, "bot", "edit", "wren", "--group", "writing")
        self.assertEqual(code, 0)
        code, out = shown(rig, "bot", "list")
        self.assertEqual(code, 0)
        self.assertLess(out.index("TolkienAI  (the chief)"), out.index("Wren"))      # the chief is the first card
        stored = json.loads(rig.crew.bots.path.read_text())["bots"]
        self.assertEqual([(b["id"], b["name"], b["role"], b["avatar"], b["personality"], b["brain"], b["tools"])
                          for b in stored],
                         [("wren", "Wren", "drafts blog posts", {"color": "#d98c5f", "glyph": "W"},
                           "Dry wit. Short sentences.", None, []),
                          ("ada", "Ada", "android stuff", {"color": "#7aa2d6", "glyph": "A"}, "", "gemini",
                           ["run_command"])])
        say(f"bots file: {rig.crew.bots.path.name} (mode {oct(rig.crew.bots.path.stat().st_mode & 0o777)}) holds: "
            + ", ".join(b["name"] for b in stored))
        code, out = shown(rig, "bot", "remove", "ada", "--yes")
        self.assertEqual((code, [b["id"] for b in rig.crew.bots.list()]), (0, ["chief", "wren"]))

    def test_2_assign_a_task_and_the_chief_reports_the_result(self):
        """2. Assign it a task; the bot completes it and the chief reports the result"""
        rig = CrewRig(["Owls are quiet. They do not explain themselves. Neither will this post.",
                       "Build fixed: the gradle wrapper was stale."])
        rig.bot(personality="Dry wit. Short sentences.")
        rig.bot("Ada", "android stuff")
        say("-- explicit assignment (the owner names the bot):")
        code, out = shown(rig, "task", "assign", "--bot", "wren", "--run", "draft a post about owls")
        self.assertEqual(code, 0)
        self.assertIn("TolkienAI> Handing this to Wren (drafts blog posts).", out)
        self.assertIn("TolkienAI> Wren (drafts blog posts) finished task", out)
        self.assertIn("Owls are quiet.", out)
        say("-- no bot named (the chief picks by role match, and says which one):")
        code, out = shown(rig, "task", "assign", "--run", "fix the android build")
        self.assertEqual(code, 0)
        self.assertIn('I picked Ada (android stuff) for this: its role ("android stuff") matches "android".', out)
        self.assertIn("TolkienAI> Ada (android stuff) finished task", out)
        code, out = shown(rig, "task", "list", "--all")
        self.assertEqual([t["status"] for t in rig.crew.tasks.list()], ["done", "done"])
        self.assertIn("You are Wren", rig.brain.seen[0]["system"])
        self.assertIn("Dry wit. Short sentences.", rig.brain.seen[0]["system"])
        self.assertEqual(rig.brain.calls, 2)                    # one brain call per task; routing and reporting cost none

    @needs_command_sandbox
    def test_3_a_task_needing_approval_surfaces_in_the_queue_and_yes_no_works(self):
        """3. A task needing approval surfaces in the queue, and ✅ / ❌ works"""
        rig = CrewRig([[("run_command", {"command": "touch built.txt", "reason": "you asked for the marker file"})],
                       "Made built.txt.",
                       [("run_command", {"command": "rm -rf build", "reason": "to clean up"})],
                       "You said no, so nothing was removed.",
                       [("run_command", {"command": "touch third.txt", "reason": "you asked"})],
                       "You said no, so nothing was made."])
        rig.pair("Pixel", platform="android")
        rig.bot("Ada", "android stuff", tools="commands")
        with Live(rig) as live:
            say("-- ✅ from a paired device (the app's tap; the HTTP route every door shares):")
            _, sent = live.http("POST", "/api/v1/bots/ada/tasks", {"text": "make the marker file built.txt"},
                                show=lambda d: {"chief": d["chief"], "task": {k: d["task"][k] for k in ("id", "status")}})
            task_id = sent["task"]["id"]
            review = live.until(lambda: live.rig.crew.review())
            _, seen = live.http("GET", "/api/v1/review", show=lambda d: {"count": d["count"], "review": [
                {k: r[k] for k in ("id", "status", "kind", "action", "why_asked", "agent_reason")}
                | {"bot": r["bot"]["name"], "task": r["task"]} for r in d["review"]]})
            self.assertEqual((seen["count"], seen["review"][0]["action"], seen["review"][0]["bot"]["name"],
                              seen["review"][0]["task"]["status"]), (1, "touch built.txt", "Ada", "waiting-review"))
            self.assertFalse((rig.ws / "built.txt").exists())                 # nothing ran while it waited
            status, yes = live.http("POST", f"/api/v1/approvals/{review[0]['id']}/approve", {"note": ""},
                                    show=lambda d: {k: d["approval"][k] for k in ("id", "status", "decided_by", "action")})
            self.assertEqual((status, yes["approval"]["status"]), (200, "approved"))
            done = live.until(lambda: (t := rig.crew.tasks.get(task_id))["status"] == "done" and t)
            self.assertTrue((rig.ws / "built.txt").exists())                  # it ran — once
            self.assertEqual(rig.queue.get(review[0]["id"])["status"], "done")
            say(f"   built.txt exists: {(rig.ws / 'built.txt').exists()} · approval {review[0]['id']} is now "
                f"{rig.queue.get(review[0]['id'])['status']} (spent) · task {task_id} is {done['status']}")
            again, _ = live.http("POST", f"/api/v1/approvals/{review[0]['id']}/approve", {"note": ""})
            self.assertEqual(again, 409)                                      # one yes, one action, once

            say("-- ❌ from the terminal (tolkienai deny):")
            _, sent = live.http("POST", "/api/v1/bots/ada/tasks", {"text": "clean up the build folder"},
                                show=lambda d: {"chief": d["chief"]})
            review = live.until(lambda: live.rig.crew.review())
            (rig.ws / "build").mkdir()
            shown(rig, "approvals")
            shown(rig, "task", "list")
            code, out = shown(rig, "deny", review[0]["id"])
            self.assertEqual(code, 0)
            done = live.until(lambda: (t := rig.crew.tasks.get(sent["task"]["id"]))["status"] == "done" and t)
            self.assertTrue((rig.ws / "build").exists())                      # nothing ran
            self.assertEqual(done["tools_used"][0]["status"], "denied")
            shown(rig, "task", "show", done["id"])

            say("-- ❌ through the queue itself — ApprovalQueue.decide(), the one call every door's button makes.")
            say("   (The Telegram door is Slice 1 and is not in this branch, so a real Telegram tap could NOT be run.)")
            _, sent = live.http("POST", "/api/v1/bots/ada/tasks", {"text": "make third.txt"}, show=lambda d: d["chief"])
            review = live.until(lambda: live.rig.crew.review())
            decided = rig.queue.decide(review[0]["id"], False, by="telegram:simulated-in-test")
            say(f"   decide({review[0]['id']}, approve=False) -> {decided['status']} by {decided['decided_by']}")
            done = live.until(lambda: (t := rig.crew.tasks.get(sent["task"]["id"]))["status"] == "done" and t)
            self.assertFalse((rig.ws / "third.txt").exists())
        decisions = [(e["decision"], e["decided_by"].split(":")[0]) for e in rig.events("approval_decided")]
        self.assertEqual(decisions, [("approved", "node"), ("denied", "cli"), ("denied", "telegram")])
        say(f"audit log: approvals decided = {decisions} · chain: {rig.audit.verify()[1]}")

    def test_4_per_bot_token_buckets_show_the_spend(self):
        """4. Per-bot token buckets show the spend"""
        rig = CrewRig(["one", "two", "three", "the chief's own answer"])
        rig.bot()
        rig.bot("Ada", "android stuff")
        rig.do("draft a post", bot="wren")
        rig.do("draft another", bot="wren")
        rig.do("fix the build", bot="ada")
        rig.agent.turn(session_id="chat", text="hello chief")
        code, out = shown(rig, "usage")
        self.assertIn("wren: in 200 · out 20 · total 220 · 2 turn(s)", out)
        self.assertIn("ada: in 100 · out 10 · total 110 · 1 turn(s)", out)
        self.assertIn("chief: in 100 · out 10 · total 110 · 1 turn(s)", out)
        snap = rig.agent.ledger.snapshot()
        buckets = bot_buckets(snap["since_reset"])
        self.assertEqual(sum(b["total_tokens"] for b in buckets.values()), snap["since_reset"]["total"]["total_tokens"])
        say("counter file, since_reset.bots: " + json.dumps(
            {k: v["total"]["total_tokens"] for k, v in snap["since_reset"]["bots"].items()})
            + f" · all bots + chief = {sum(b['total_tokens'] for b in buckets.values())} = the total "
            f"{snap['since_reset']['total']['total_tokens']}")
        shown(rig, "bot", "show", "wren")

    def test_5_a_chat_only_bot_cannot_run_a_command_it_asks_instead(self):
        """5. A bot with chat-only tools cannot run a command (it asks instead)"""
        rig = CrewRig([[("run_command", {"command": "touch draft.txt", "reason": "to save the draft"})],
                       "I can't run commands — I'm chat-only. To save the draft I'd need this run:  touch draft.txt\n"
                       "Allow me the commands tool, or have the chief do it?"])
        rig.bot()
        say("The stand-in brain is scripted to ask for run_command anyway — the worst case. Wren was offered no tools:")
        code, out = shown(rig, "task", "assign", "--bot", "wren", "--run", "save the draft to draft.txt")
        self.assertEqual(code, 0)
        self.assertEqual(rig.brain.seen[0]["tools"], [])                       # it was never offered the tool
        self.assertFalse((rig.ws / "draft.txt").exists())                      # and the gate refused the ask
        self.assertEqual(rig.queue.list(include_closed=True), [])              # the owner was not even bothered
        refused = rig.events("tool_result")[0]
        self.assertEqual((refused["status"], refused["bot"], refused["not_allowed_for_bot"]), ("refused", "wren", True))
        self.assertIn("is not allowed to use", out)
        self.assertIn("Allow me the commands tool, or have the chief do it?", out)
        say(f"draft.txt exists: {(rig.ws / 'draft.txt').exists()} · approval requests filed: "
            f"{len(rig.queue.list(include_closed=True))} · audit: tool_result status={refused['status']} "
            f"bot={refused['bot']} not_allowed_for_bot={refused['not_allowed_for_bot']}")

    def test_6_the_bots_and_review_endpoints(self):
        """6. The /api/v1/bots + /api/v1/review endpoints, over a real socket, with the crew loop running"""
        rig = CrewRig(["Owls are quiet. Here is your post."])
        rig.pair("Pixel", platform="android")
        card = lambda b: {k: b[k] for k in ("id", "name", "role", "avatar", "status", "thread_count")} | {
            "last_activity": b["last_activity"] and b["last_activity"]["preview"]}
        with Live(rig) as live:
            status, _ = live.http("GET", "/api/v1/bots", token=None)
            self.assertEqual(status, 401)
            status, made = live.http("POST", "/api/v1/bots", {"name": "Wren", "role": "drafts blog posts",
                                                              "personality": "Dry wit.",
                                                              "avatar": {"color": "#d98c5f", "glyph": "W"}},
                                     show=lambda d: {k: d["bot"][k] for k in ("id", "name", "role", "avatar",
                                                                              "personality", "brain", "tools")})
            self.assertEqual((status, made["bot"]["id"]), (200, "wren"))
            status, edited = live.http("PATCH", "/api/v1/bots/wren", {"group": "writing", "tools": ["read_file"]},
                                       show=lambda d: {"changed": d["changed"], "tools": d["bot"]["tools"],
                                                       "group": d["bot"]["group"]})
            self.assertEqual((status, sorted(edited["changed"])), (200, ["group", "tools"]))
            status, sent = live.http("POST", "/api/v1/bots/wren/tasks",
                                     {"text": "draft a post about owls", "session_id": "android-main"},
                                     show=lambda d: {"chief": d["chief"], "task": {k: d["task"][k] for k in
                                                                                   ("id", "status", "bot", "thread")}})
            self.assertEqual((status, sent["task"]["status"]), (200, "queued"))
            live.until(lambda: rig.crew.tasks.get(sent["task"]["id"])["status"] == "done")   # the crew loop ran it
            status, listing = live.http("GET", "/api/v1/bots",
                                        show=lambda d: {"bots": [card(b) for b in d["bots"]],
                                                        "review_count": d["review_count"]})
            self.assertEqual([(b["id"], b["thread_count"]) for b in listing["bots"]], [("chief", 0), ("wren", 1)])
            status, one = live.http("GET", "/api/v1/bots/wren", show=lambda d: {
                "bot": card(d["bot"]), "threads": d["threads"],
                "tasks": [{k: t[k] for k in ("id", "status", "title", "result", "total_tokens")} for t in d["tasks"]]})
            self.assertEqual((one["tasks"][0]["status"], one["tasks"][0]["result"]),
                             ("done", "Owls are quiet. Here is your post."))
            status, history = live.http("GET", "/api/v1/chat/history?session_id=android-main",
                                        show=lambda d: [{k: m.get(k) for k in ("role", "kind", "bot", "text")}
                                                        for m in d["messages"]])
            self.assertEqual(history["messages"][0]["kind"], "crew_report")   # the chief reported on the door that asked
            status, review = live.http("GET", "/api/v1/review")
            self.assertEqual((status, review), (200, {"ok": True, "count": 0, "review": []}))
            status, missing = live.http("GET", "/api/v1/bots/nobody")
            self.assertEqual((status, missing["code"]), (404, "not_found"))


if __name__ == "__main__":
    os.environ["CREW_ACCEPTANCE_SHOW"] = "1"
    SHOW = True
    unittest.main(argv=[sys.argv[0], "-v"] + sys.argv[1:])
