"""Hermes-parity Phase 2, item 3: scheduled jobs (cron schedules; chat jobs run on their own, act jobs need
the owner's yes through the normal approval queue).

Run:  python3 -m unittest tests.test_parity_jobs -v
"""

import time
import unittest

from tests.test_bot_settings import SettingsRig
from tests.test_crew import RecordingBrain
from tolkienai.cron import Cron, CronError

T0 = time.mktime((2026, 11, 17, 10, 0, 0, 0, 0, -1))      # Tuesday 17 Nov 2026, 10:00 local


def at(y, mo, d, h, mi):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


class CronTests(unittest.TestCase):
    def test_next_runs(self):
        self.assertEqual(Cron("0 8 * * mon-fri").next_after(T0), at(2026, 11, 18, 8, 0))
        self.assertEqual(Cron("*/15 * * * *").next_after(T0), at(2026, 11, 17, 10, 15))
        self.assertEqual(Cron("30 9 1 * *").next_after(T0), at(2026, 12, 1, 9, 30))
        self.assertEqual(Cron("@weekly").next_after(T0), at(2026, 11, 22, 0, 0))           # Sunday midnight
        self.assertEqual(Cron("0 12 * jan sun").next_after(T0), at(2027, 1, 3, 12, 0))
        self.assertEqual(Cron("0 10 * * 7").next_after(T0), at(2026, 11, 22, 10, 0))      # 7 is Sunday too

    def test_both_day_fields_restricted_means_either(self):
        # the 1st of the month OR any Friday — classic cron
        self.assertEqual(Cron("0 9 1 * fri").next_after(T0), at(2026, 11, 20, 9, 0))

    def test_bad_lines_are_refused_in_plain_words(self):
        for line, words in (("", "cron line"), ("* * *", "five fields"), ("61 * * * *", "outside 0-59"),
                            ("* * * * xyz", "not a number"), ("*/0 * * * *", "positive"),
                            ("5-1 * * * *", "outside")):
            with self.assertRaises(CronError) as caught:
                Cron(line)
            self.assertIn(words, str(caught.exception))
        with self.assertRaises(CronError) as caught:
            Cron("0 0 31 2 *").next_after(T0)
        self.assertIn("never comes due", str(caught.exception))


def jobs_rig(steps=("the weather is fine",) * 5, **kw):
    rig = SettingsRig(steps, **kw)
    rig.ok("POST", "/api/v1/plugins/scheduled-jobs/enable")
    rig.now = T0
    plugin = rig.app.plugins.get("scheduled-jobs")
    plugin.clock, plugin.run_inline = rig.clock, True
    rig.jobs = plugin
    return rig


class ChatJobTests(unittest.TestCase):
    def test_a_chat_job_runs_on_its_schedule_with_no_tools_and_no_approval(self):
        rig = jobs_rig()
        job = rig.ok("POST", "/api/v1/jobs", {"prompt": "What is the weather?", "schedule": "0 8 * * *",
                                              "title": "Morning weather"})["job"]
        self.assertEqual((job["kind"], job["state"], job["approval_id"], job["needs_approval"]),
                         ("chat", "active", None, False))
        self.assertTrue(job["next_run_at"].startswith("2026-11-18T08:00"))
        self.assertEqual(rig.jobs.tick(), [])                                   # not due yet
        rig.now = at(2026, 11, 18, 8, 0)
        self.assertEqual(rig.jobs.tick(), [job["id"]])
        self.assertEqual(rig.jobs.tick(), [])                                   # never twice for the same time
        done = rig.ok("GET", f"/api/v1/jobs/{job['id']}")["job"]
        self.assertEqual((done["runs"], done["history"][-1]["status"], done["last_result"]),
                         (1, "done", "the weather is fine"))
        self.assertEqual(rig.brain.seen[-1]["tools"], [])                       # the jobs door has no tools
        session = rig.agent.sessions.load(f"job-{job['id']}", door="jobs", domain="private")
        self.assertEqual([m["role"] for m in session["messages"]], ["user", "assistant"])
        self.assertTrue(done["next_run_at"].startswith("2026-11-19T08:00"))
        self.assertEqual([r["event"] for r in rig.events() if r["event"].startswith("job_")],
                         ["job_created", "job_ran"])

    def test_a_failing_run_is_recorded_not_raised(self):
        rig = jobs_rig()
        job = rig.ok("POST", "/api/v1/jobs", {"prompt": "hi", "schedule": "@daily"})["job"]
        rig.agent.cfg["doors"]["jobs"]["enabled"] = False
        rig.now = at(2026, 11, 18, 0, 0)
        rig.jobs.tick()
        done = rig.ok("GET", f"/api/v1/jobs/{job['id']}")["job"]
        self.assertEqual(done["history"][-1]["status"], "failed")
        self.assertIn("not enabled", done["last_error"])
        self.assertFalse(done["running"])

    def test_refusals(self):
        rig = jobs_rig(brains={"gemini": RecordingBrain(), "wild": RecordingBrain(name="wild", kind="abliterated")})
        for body, words in (({"prompt": "x", "schedule": "* * * * *"}, "every 5 minutes"),
                            ({"prompt": "x", "schedule": "nope"}, "five fields"),
                            ({"prompt": "", "schedule": "@daily"}, "prompt"),
                            ({"prompt": "x", "schedule": "@daily", "kind": "maybe"}, "chat"),
                            ({"prompt": "x", "schedule": "@daily", "brain": "wild"}, "abliterated"),
                            ({"prompt": "x", "schedule": "@daily", "kind": "act", "brain": "gemini"}, "bot's brain")):
            answer = rig.call("POST", "/api/v1/jobs", body)
            self.assertEqual(answer.status, 400, body)
            self.assertIn(words, answer.json()["error"])
        self.assertEqual(rig.err("POST", "/api/v1/jobs", {"prompt": "x", "schedule": "@daily", "bot": "ghost"}),
                         (404, "not_found"))

    def test_switch_off_on_delete_run_now_and_the_plugin_switch(self):
        rig = jobs_rig()
        job = rig.ok("POST", "/api/v1/jobs", {"prompt": "hi", "schedule": "@daily"})["job"]
        off = rig.ok("POST", f"/api/v1/jobs/{job['id']}/disable")["job"]
        self.assertEqual((off["enabled"], off["next_run_at"]), (False, None))
        rig.now = at(2026, 11, 20, 0, 0)
        self.assertEqual(rig.jobs.tick(), [])
        on = rig.ok("POST", f"/api/v1/jobs/{job['id']}/enable")["job"]
        self.assertTrue(on["next_run_at"].startswith("2026-11-21T00:00"))      # from now on, no catching up
        ran = rig.ok("POST", f"/api/v1/jobs/{job['id']}/run")["run"]
        self.assertEqual(ran["status"], "done")
        self.assertEqual(rig.ok("DELETE", f"/api/v1/jobs/{job['id']}")["deleted"], job["id"])
        self.assertEqual(rig.err("GET", f"/api/v1/jobs/{job['id']}"), (404, "not_found"))
        rig.ok("POST", "/api/v1/plugins/scheduled-jobs/disable")
        self.assertEqual(rig.err("GET", "/api/v1/jobs"), (409, "conflict"))
        rig.pair("Viewer", capabilities=["chat"])
        rig.ok("GET", "/api/v1/plugins")
        self.assertEqual(rig.err("POST", "/api/v1/plugins/scheduled-jobs/enable"), (403, "forbidden"))


class ActJobTests(unittest.TestCase):
    def make(self, rig, **extra):
        body = {"prompt": "tidy the notes folder", "schedule": "0 7 * * *", "kind": "act", **extra}
        return rig.ok("POST", "/api/v1/jobs", body)["job"]

    def test_an_act_job_waits_for_the_owners_yes_in_the_normal_queue(self):
        rig = jobs_rig()
        job = self.make(rig, schedule="*/5 * * * *")                            # due at 10:05, 10:10, ...
        self.assertEqual(job["state"], "awaiting_approval")
        card = next(a for a in rig.ok("GET", "/api/v1/approvals")["approvals"] if a["id"] == job["approval_id"])
        self.assertEqual(card["kind"], "scheduled_job")
        self.assertIn("tidy the notes folder", card["action"])
        rig.now = at(2026, 11, 17, 10, 5)
        self.assertEqual(rig.jobs.tick(), [])                                    # due, but no yes: no run
        rig.now = at(2026, 11, 17, 10, 6)
        rig.ok("POST", f"/api/v1/approvals/{job['approval_id']}/approve")
        active = rig.ok("GET", f"/api/v1/jobs/{job['id']}")["job"]
        self.assertEqual(active["state"], "active")
        self.assertTrue(active["next_run_at"].startswith("2026-11-17T10:10"))   # no catching up on the missed run
        rig.now = at(2026, 11, 17, 10, 10)
        self.assertEqual(rig.jobs.tick(), [job["id"]])
        done = rig.ok("GET", f"/api/v1/jobs/{job['id']}")["job"]
        self.assertEqual(done["history"][-1]["status"], "handed")
        task = rig.crew.tasks.get(done["history"][-1]["task_id"])
        self.assertEqual((task["bot"], task["by"], task["how"], task["door"]),
                         ("chief", f"job:{job['id']}", "job", "job"))
        self.assertEqual(rig.agent.tools.approvals.get(job["approval_id"])["status"], "done")   # consumed once

    def test_no_or_no_answer_refuses_and_it_can_ask_again(self):
        rig = jobs_rig()
        job = self.make(rig)
        rig.ok("POST", f"/api/v1/approvals/{job['approval_id']}/deny")
        self.assertEqual(rig.ok("GET", f"/api/v1/jobs/{job['id']}")["job"]["state"], "refused")
        again = rig.ok("POST", f"/api/v1/jobs/{job['id']}/ask-again")["job"]
        self.assertEqual(again["state"], "awaiting_approval")
        self.assertNotEqual(again["approval_id"], job["approval_id"])
        rig.now = T0 + 601                                                       # ten minutes, no answer
        self.assertEqual(rig.ok("GET", f"/api/v1/jobs/{job['id']}")["job"]["state"], "refused")
        self.assertEqual(rig.err("POST", f"/api/v1/jobs/{job['id']}/run"), (409, "conflict"))

    def test_changing_what_an_act_job_does_needs_a_new_yes(self):
        rig = jobs_rig()
        job = self.make(rig)
        rig.ok("POST", f"/api/v1/approvals/{job['approval_id']}/approve")
        rig.jobs.sync_approvals()
        renamed = rig.ok("PUT", f"/api/v1/jobs/{job['id']}", {"title": "Notes tidy"})["job"]
        self.assertEqual(renamed["state"], "active")                             # a new title is not a new action
        changed = rig.ok("PUT", f"/api/v1/jobs/{job['id']}", {"prompt": "delete the notes folder"})["job"]
        self.assertEqual(changed["state"], "awaiting_approval")
        self.assertNotEqual(changed["approval_id"], job["approval_id"])
        self.assertEqual(rig.err("PUT", f"/api/v1/jobs/{job['id']}", {"kind": "chat"}), (400, "bad_request"))

    def test_a_bot_job_goes_to_that_bot(self):
        rig = jobs_rig()
        rig.bot("Wren", "keeps notes", tools="files")
        job = self.make(rig, bot="wren")
        rig.ok("POST", f"/api/v1/approvals/{job['approval_id']}/approve")
        ran = rig.ok("POST", f"/api/v1/jobs/{job['id']}/run")["run"]
        self.assertEqual(rig.crew.tasks.get(ran["task_id"])["bot"], "wren")


if __name__ == "__main__":
    unittest.main()
