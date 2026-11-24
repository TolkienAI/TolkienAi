"""Phone/Relay connector: SMS and calls bridged to a paired Android device through a detached-approval
job queue. No real phone: the relay's own HTTP calls stand in for it.

Run:  python3 -m unittest tests.test_relay -v
"""

import threading
import time
import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.tools import ToolContext


def rig_on():
    rig = SettingsRig()
    rig.ok("POST", "/api/v1/plugins/phone/enable")
    rig.phone = rig.app.plugins.get("phone")
    rig.owner_token = rig.token                              # the paired owner device from SettingsRig.__init__
    return rig


def relay_token(rig, name="Pixel relay"):
    return rig.pair(name, platform="android", capabilities=["relay"], use=False)["token"]


def use_in_background(rig, name, args):
    """Runs a write tool (which blocks on the owner's decision) on its own thread."""
    box = {}

    def work():
        ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="gemini", owner_texts=["phone"])
        result = rig.gate.execute(ToolCall("c1", name, args), ctx)
        box["status"], box["content"] = result.status, result.content

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread, box


def decide_when_asked(rig, approve, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        pending = rig.queue.list()
        if pending:
            rig.queue.decide(pending[0]["id"], approve, by="test-owner")
            return pending[0]
        time.sleep(0.02)
    raise AssertionError("no approval request appeared")


class RelayTests(unittest.TestCase):
    def test_the_tools_are_offered_only_when_the_plugin_is_on(self):
        rig = SettingsRig()
        self.assertNotIn("send_sms", [s.name for s in rig.gate.specs()])
        rig.ok("POST", "/api/v1/plugins/phone/enable")
        names = [s.name for s in rig.gate.specs()]
        self.assertTrue({"list_messages", "send_sms", "place_call"} <= set(names))

    def test_send_sms_queues_a_job_only_after_a_yes_and_the_relay_delivers_it(self):
        rig = rig_on()
        thread, box = use_in_background(rig, "send_sms", {"to": "+15555550123", "body": "On my way."})
        asked = decide_when_asked(rig, True)
        for part in ("+15555550123", "On my way."):
            self.assertIn(part, asked["action"])
        thread.join(5)
        self.assertEqual(box["status"], "ok", box.get("content"))
        job_id = box["content"]["job_id"]

        token = relay_token(rig)
        pending = rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"]
        self.assertEqual(len(pending), 1)
        self.assertEqual((pending[0]["job_id"], pending[0]["to"], pending[0]["body"]),
                         (job_id, "+15555550123", "On my way."))
        approval_id = pending[0]["approval_id"]
        done = rig.ok("POST", f"/relay/v1/jobs/{job_id}/result",
                      {"approval_id": approval_id, "status": "sent"}, token=token)
        self.assertEqual(done["status"], "acknowledged")
        self.assertEqual(rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"], [])

    def test_a_denied_send_queues_no_job_and_the_relay_sees_nothing(self):
        rig = rig_on()
        thread, box = use_in_background(rig, "send_sms", {"to": "+15555550123", "body": "secret"})
        decide_when_asked(rig, False)
        thread.join(5)
        self.assertEqual(box["status"], "denied")
        token = relay_token(rig)
        self.assertEqual(rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"], [])

    def test_an_unanswered_send_times_out_and_queues_no_job(self):
        rig = rig_on()
        ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="g", owner_texts=[],
                          approval_timeout_s=1)
        result = rig.gate.execute(ToolCall("c1", "send_sms", {"to": "+15555550123", "body": "x"}), ctx)
        self.assertNotEqual(result.status, "ok")
        token = relay_token(rig)
        self.assertEqual(rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"], [])

    def test_a_result_with_the_wrong_approval_id_is_refused(self):
        rig = rig_on()
        thread, box = use_in_background(rig, "send_sms", {"to": "+15555550123", "body": "hi"})
        decide_when_asked(rig, True)
        thread.join(5)
        job_id = box["content"]["job_id"]
        token = relay_token(rig)
        self.assertEqual(rig.err("POST", f"/relay/v1/jobs/{job_id}/result",
                                 {"approval_id": "a-forged000000000000000000", "status": "sent"}, token=token),
                         (409, "approval_mismatch"))
        # the job must still be pending for the real approval id
        pending = rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"]
        self.assertEqual(len(pending), 1)

    def test_a_replayed_result_cannot_flip_an_already_finalized_job(self):
        rig = rig_on()
        thread, box = use_in_background(rig, "send_sms", {"to": "+15555550123", "body": "hi"})
        decide_when_asked(rig, True)
        thread.join(5)
        job_id = box["content"]["job_id"]
        token = relay_token(rig)
        approval_id = rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"][0]["approval_id"]
        first = rig.ok("POST", f"/relay/v1/jobs/{job_id}/result",
                       {"approval_id": approval_id, "status": "sent"}, token=token)
        self.assertEqual(first["status"], "acknowledged")
        # an identical replay is idempotent
        again = rig.ok("POST", f"/relay/v1/jobs/{job_id}/result",
                       {"approval_id": approval_id, "status": "sent"}, token=token)
        self.assertEqual(again["status"], "acknowledged")
        # but trying to flip the same already-finalized job to a different outcome is refused
        self.assertEqual(rig.err("POST", f"/relay/v1/jobs/{job_id}/result",
                                 {"approval_id": approval_id, "status": "failed"}, token=token),
                         (409, "approval_mismatch"))

    def test_the_relay_route_refuses_an_unpaired_or_wrongly_capable_caller(self):
        rig = rig_on()
        self.assertEqual(rig.err("GET", "/relay/v1/sms/pending", token=None), (401, "unauthorized"))
        self.assertEqual(rig.err("GET", "/relay/v1/sms/pending", token="not-a-real-token"), (401, "unauthorized"))
        # the owner's own paired device has chat/approvals/status, never relay
        self.assertEqual(rig.err("GET", "/relay/v1/sms/pending", token=rig.owner_token), (403, "forbidden"))

    def test_a_fresh_pairing_code_never_grants_relay_by_default(self):
        rig = rig_on()
        made = rig.pair("Some other device", platform="web", use=False)
        nodes = rig.ok("GET", "/api/v1/nodes", token=rig.owner_token)["nodes"]
        mine = next(n for n in nodes if n["name"] == "Some other device")
        self.assertNotIn("relay", mine["capabilities"])

    def test_calls_log_accepts_with_relay_auth_and_refuses_without_it(self):
        rig = rig_on()
        token = relay_token(rig)
        payload = {"entries": [{"device_call_id": "c-1", "number": "+15555550123",
                                 "direction": "outgoing", "duration_seconds": 42, "at": "2026-11-23T00:00:00Z"}]}
        done = rig.ok("POST", "/relay/v1/calls/log", payload, token=token)
        self.assertEqual(done["accepted"], 1)
        self.assertEqual(rig.err("POST", "/relay/v1/calls/log", payload, token=None), (401, "unauthorized"))
        self.assertEqual(rig.err("POST", "/relay/v1/calls/log", payload, token="not-a-real-token"),
                         (401, "unauthorized"))

    def test_everything_is_refused_while_the_plugin_is_off(self):
        rig = rig_on()
        token = relay_token(rig)
        rig.ok("POST", "/api/v1/plugins/phone/disable")
        self.assertEqual(rig.err("GET", "/api/v1/phone"), (409, "conflict"))
        self.assertEqual(rig.err("GET", "/relay/v1/sms/pending", token=token), (409, "conflict"))
        self.assertNotIn("send_sms", [s.name for s in rig.gate.specs()])

    def test_inbound_sms_is_idempotent_on_the_device_message_id(self):
        rig = rig_on()
        token = relay_token(rig)
        payload = {"from": "+15555550199", "body": "running late", "device_message_id": "dev-abc123"}
        first = rig.ok("POST", "/relay/v1/sms/inbound", payload, token=token)
        again = rig.ok("POST", "/relay/v1/sms/inbound", payload, token=token)
        self.assertEqual(first["message_id"], again["message_id"])
        events = [r for r in rig.audit.records() if r["event"] == "phone_sms_inbound"]
        self.assertEqual(len(events), 1)
        self.assertNotIn("running late", str(events[0]))
        self.assertNotIn("+15555550199", str(events[0]))

    def test_sms_bodies_and_numbers_never_reach_the_audit_log(self):
        """The full flow — request, approve, relay fetch, result — then EVERY audit record
        produced along the way (tool_call, approval_requested, approval_decided, tool_result,
        approval_consumed, the plugin's own phone_* events) is scanned for the leak."""
        rig = rig_on()
        thread, box = use_in_background(rig, "send_sms", {"to": "+15555550123", "body": "a very private body"})
        decide_when_asked(rig, True)
        thread.join(5)
        self.assertEqual(box["status"], "ok", box.get("content"))
        job_id = box["content"]["job_id"]
        token = relay_token(rig)
        approval_id = rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"][0]["approval_id"]
        rig.ok("POST", f"/relay/v1/jobs/{job_id}/result", {"approval_id": approval_id, "status": "sent"},
              token=token)
        blob = str(rig.audit.records())
        self.assertNotIn("+15555550123", blob)
        self.assertNotIn("a very private body", blob)

    def test_an_approved_job_past_its_time_limit_is_expired_and_never_dispatched(self):
        rig = rig_on()
        thread, box = use_in_background(rig, "send_sms", {"to": "+15555550123", "body": "hi"})
        asked = decide_when_asked(rig, True)
        thread.join(5)
        job_id, approval_id = box["content"]["job_id"], asked["id"]
        rig.phone.clock = lambda: time.time() + rig.phone.sms_expiry_s + 1
        token = relay_token(rig)
        self.assertEqual(rig.ok("GET", "/relay/v1/sms/pending", token=token)["jobs"], [])
        job = next(j for j in rig.phone._jobs() if j["job_id"] == job_id)
        self.assertEqual(job["status"], "expired")
        self.assertEqual(rig.err("POST", f"/relay/v1/jobs/{job_id}/result",
                                 {"approval_id": approval_id, "status": "sent"}, token=token),
                         (409, "approval_mismatch"))

    def test_a_job_is_dispatched_only_once_and_a_result_from_another_node_is_refused(self):
        rig = rig_on()
        thread, box = use_in_background(rig, "send_sms", {"to": "+15555550123", "body": "hi"})
        decide_when_asked(rig, True)
        thread.join(5)
        job_id = box["content"]["job_id"]
        token_a = relay_token(rig, name="phone A")
        first = rig.ok("GET", "/relay/v1/sms/pending", token=token_a)["jobs"]
        self.assertEqual(len(first), 1)
        second = rig.ok("GET", "/relay/v1/sms/pending", token=token_a)["jobs"]
        self.assertEqual(second, [])          # the second fetch never sees the already-dispatched job again
        approval_id = first[0]["approval_id"]
        token_b = relay_token(rig, name="phone B")
        self.assertEqual(rig.err("POST", f"/relay/v1/jobs/{job_id}/result",
                                 {"approval_id": approval_id, "status": "sent"}, token=token_b),
                         (409, "approval_mismatch"))
        done = rig.ok("POST", f"/relay/v1/jobs/{job_id}/result",
                      {"approval_id": approval_id, "status": "sent"}, token=token_a)
        self.assertEqual(done["status"], "acknowledged")


if __name__ == "__main__":
    unittest.main()
