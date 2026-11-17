"""Hermes-parity Phase 3, item 14: /bg, /stop, /agents (= /tasks).

Run:  python3 -m unittest tests.test_parity_background -v
"""

import time
import unittest

from tests.test_bot_settings import SettingsRig
from tests.test_crew import HeldBrain
from tolkienai.slash import SlashContext, background, registry


def slash(rig, text, **kw):
    kw.setdefault("crew", rig.crew)
    return registry().run(text, SlashContext(agent=rig.agent, session_id="web", door="web", **kw))


def wait_for(check, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.02)
    raise AssertionError("it never happened")


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        background._JOBS.clear()

    def test_bg_runs_in_its_own_conversation_and_reports_back(self):
        rig = SettingsRig(["the background answer"])
        reply = slash(rig, "/bg summarise the week")                  # asked from a conversation not yet saved
        job = reply.data["job"]
        wait_for(lambda: background.jobs()[0]["status"] == "done")
        side = rig.agent.sessions.get(reply.data["session_id"])
        self.assertEqual([m["text"] for m in side["messages"]], ["summarise the week", "the background answer"])
        origin = rig.agent.sessions.get("web")
        self.assertIn(f"Background job {job}", origin["messages"][-1]["text"])
        self.assertIn("the background answer", origin["messages"][-1]["text"])
        self.assertIn("Usage", slash(rig, "/bg").text)

    def test_agents_shows_the_crew_tasks_background_and_approvals(self):
        brain = HeldBrain(["slow answer"])
        rig = SettingsRig(brains={"gemini": brain})
        rig.bot("Wren", "drafts blog posts")
        rig.crew.assign("draft a post", bot="wren", by="test", door="test")
        slash(rig, "/bg think hard")
        brain.started.acquire(timeout=5)
        reply = slash(rig, "/tasks")
        self.assertEqual([c["name"] for c in reply.data["crew"]][1], "Wren")
        self.assertEqual(reply.data["tasks"][0]["status"], "queued")
        self.assertEqual([j["status"] for j in reply.data["background"]], ["running"])
        self.assertIn("Background turns: 1 running", reply.text)
        brain.release.set()
        wait_for(lambda: background.jobs()[0]["status"] == "done")

    def test_stop_releases_a_job_waiting_on_an_approval_and_drops_its_answer(self):
        rig = SettingsRig([[("web_fetch", {"url": "https://example.com/report"})], "fetched it"])
        reply = slash(rig, "/bg read https://example.org/other then report")
        wait_for(lambda: rig.queue.list())
        asked = rig.queue.list()[0]
        self.assertEqual(asked["session"], reply.data["session_id"])
        stopped = slash(rig, "/stop")
        self.assertEqual((stopped.data["stopped"], stopped.data["approvals_abandoned"]), ([reply.data["job"]], 1))
        self.assertEqual(rig.queue.get(asked["id"])["status"], "abandoned")
        wait_for(lambda: not background._JOBS[reply.data["job"]]["thread"].is_alive())
        self.assertEqual(background.jobs()[0]["status"], "stopped")
        try:
            notes = rig.agent.sessions.get("web")["messages"]
        except Exception:
            notes = []
        self.assertFalse([m for m in notes if "Background job" in m.get("text", "")])
        self.assertIn("background_stopped", [r["event"] for r in rig.events()])

    def test_at_most_three_at_once_and_stop_is_owner_only(self):
        brain = HeldBrain(["a", "b", "c"])
        rig = SettingsRig(brains={"gemini": brain})
        for i in range(3):
            slash(rig, f"/bg job {i}")
        self.assertIn("already running", slash(rig, "/bg one more").text)
        self.assertIn("approvals", slash(rig, "/stop", capabilities=("chat",)).text)
        slash(rig, "/stop")
        brain.release.set()


if __name__ == "__main__":
    unittest.main()
