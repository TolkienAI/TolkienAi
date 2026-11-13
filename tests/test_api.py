"""Client API tests: the HTTP contract the Android and Windows apps were written against.

Each test plays a client: it only uses what docs/API-CONTRACT.md promises, over
one of the two tailnet transports — `tailscale serve` (the caller is loopback
plus forwarding headers) or a direct tailnet address. Standard library only.

Run:  python3 -m unittest tests.test_api -v
"""

import re
import time
import unittest

from tests.test_slice3 import FakeBrain, Rig, TAILNET_PEER  # also sets a throwaway TOLKIENAI_HOME
from tolkienai import paths

BUCKET = {"turns", "input_tokens", "output_tokens", "total_tokens", "est_cost_usd", "turns_usage_unknown"}
CODES = {"unauthorized", "forbidden", "not_found", "conflict", "rate_limited", "brain_blocked", "brain_error",
         "bad_request", "internal_error"}
TS_HOST = "example-server.tailnet.ts.net"
VIA_SERVE = {"peer": "127.0.0.1", "host": TS_HOST,
             "headers": {"x-forwarded-for": TAILNET_PEER, "x-forwarded-proto": "https",
                         "tailscale-user-login": "owner@example.invalid"}}
DIRECT = {"peer": TAILNET_PEER, "host": "203.0.113.10:8787"}


class ClientWalkthrough(unittest.TestCase):
    def walk(self, platform, how):
        rig = Rig(["Hello from TolkienAI.", "Second."])
        health = rig.call("GET", "/api/health", token=None, **how).json()
        self.assertEqual(set(health), {"ok", "name", "version", "pid", "uptime_s"})
        self.assertEqual(rig.call("GET", "/api/status", token=None, **how).status, 401)   # never open on the tailnet

        code = rig.nodes.new_code("Pixel 9")["code"]
        paired = rig.call("POST", "/api/v1/pair", {"code": code, "device_name": "Pixel 9", "platform": platform},
                          token=None, **how)
        body = paired.json()
        self.assertEqual(paired.status, 200)
        self.assertEqual(set(body), {"ok", "node_id", "token", "name", "capabilities"})
        self.assertEqual(body["capabilities"], ["chat", "approvals", "status"])
        token = body["token"]

        status = rig.call("GET", "/api/status", token=token, **how).json()
        self.assertTrue({"ok", "version", "pid", "started_at", "brains", "default_brain", "policy", "tools",
                         "approvals_pending", "audit_file", "doors", "paired_nodes", "usage"} <= set(status))
        self.assertEqual(set(status["brains"]["gemini"]), {"label", "kind", "model", "state", "detail", "owner_action"})
        self.assertEqual(set(status["policy"]), {"command_policy", "command_execution_enabled", "allowlist_version",
                                                 "allowlisted_forms", "allowlist_problem"})
        self.assertEqual(set(status["usage"]), {"file", "all_time", "since_reset", "sessions"})
        self.assertEqual(set(status["usage"]["all_time"]["total"]), BUCKET)
        self.assertEqual((status["paired_nodes"], status["doors"]["app"], status["doors"]["web"]), (1, True, True))

        session = f"{platform}-1a2b3c4d"
        chat = rig.call("POST", "/api/v1/chat", {"session_id": session, "text": "hello", "brain": "gemini"},
                        token=token, **how)
        reply = chat.json()
        self.assertEqual(chat.status, 200)
        self.assertTrue({"ok", "turn_id", "session_id", "brain", "text", "note", "tools_used", "counter"} <= set(reply))
        self.assertEqual((reply["session_id"], reply["brain"], reply["text"], reply["note"]),
                         (session, "gemini", "Hello from TolkienAI.", ""))
        self.assertTrue({"turn", "session"} <= set(reply["counter"]))
        self.assertEqual(set(reply["counter"]["session"]), BUCKET)
        self.assertEqual(reply["counter"]["turn"]["total_tokens"], 110)

        history = rig.call("GET", f"/api/v1/chat/history?session_id={session}&limit=10", token=token, **how).json()
        self.assertEqual([(m["role"], m["text"]) for m in history["messages"]],
                         [("user", "hello"), ("assistant", "Hello from TolkienAI.")])
        self.assertTrue(all({"role", "text", "at"} <= set(m) for m in history["messages"]))

        waiting = rig.queue.request(kind="command", action="systemctl --user restart syncthing",
                                    why="not one of the approved exact command forms", agent_reason="you asked",
                                    effects="in a sandbox", session=session, door="app", brain="gemini", detached=True)
        inbox = rig.call("GET", "/api/v1/approvals?include_closed=false", token=token, **how).json()
        self.assertEqual(len(inbox["approvals"]), 1)
        card = inbox["approvals"][0]
        self.assertTrue({"id", "status", "kind", "action", "why_asked", "agent_reason", "effects", "created_at",
                         "expires_at", "expires_epoch", "session", "door", "brain"} <= set(card))
        self.assertEqual((card["id"], card["status"], card["action"]),
                         (waiting["id"], "pending", "systemctl --user restart syncthing"))
        self.assertLessEqual(card["expires_epoch"] - time.time(), 600)
        yes = rig.call("POST", f"/api/v1/approvals/{card['id']}/approve", {"note": ""}, token=token, **how).json()
        self.assertEqual(set(yes), {"ok", "approval"})
        self.assertEqual((yes["approval"]["status"], yes["approval"]["decided_by"]),
                         ("approved", f"node:{body['node_id']}"))
        again = rig.call("POST", f"/api/v1/approvals/{card['id']}/deny", {"note": ""}, token=token, **how)
        self.assertEqual((again.status, again.json()["code"]), (409, "conflict"))
        self.assertIn("nothing changed", again.json()["error"])

        self.assertEqual(rig.call("DELETE", "/api/v1/pair", token=token, **how).json(), {"ok": True})
        gone = rig.call("POST", "/api/v1/chat", {"session_id": session, "text": "still there?"}, token=token, **how)
        self.assertEqual((gone.status, gone.json()["code"]), (401, "unauthorized"))
        self.assertEqual(rig.brain.calls, 1)
        self.assertEqual(rig.agent.sessions.load(session, door="app", domain="private")["door"], "app")

    def test_android_through_tailscale_serve(self):
        self.walk("android", VIA_SERVE)

    def test_windows_on_a_direct_tailnet_address(self):
        self.walk("windows", DIRECT)


class Contract(unittest.TestCase):
    def test_every_error_has_the_same_three_fields_and_a_known_code(self):
        rig = Rig([])
        rig.pair("Pixel", platform="android")
        seen = set()
        for method, path, body, kw in (
                ("GET", "/api/v1/usage", None, {"token": None}),
                ("GET", "/api/v1/usage", None, {"token": "nope"}),
                ("GET", "/api/health", None, {"peer": "203.0.113.9"}),
                ("GET", "/api/health", None, {"host": "evil.example"}),
                ("GET", "/api/v1/nope", None, {}),
                ("PATCH", "/api/v1/chat", {}, {}),
                ("POST", "/api/v1/chat", {"session_id": "s", "text": ""}, {}),
                ("POST", "/api/v1/chat", None, {"raw": b"{"}),
                ("POST", "/api/v1/approvals/a-deadbeef/approve", {}, {}),
                ("GET", "/api/v1/builds/build-20261113-none", None, {}),
                ("POST", "/api/v1/pair", {"code": "NOPE-NOPE", "platform": "android"}, {"token": None}),
                ("POST", "/api/v1/usage/reset", {}, {})):
            answer = rig.call(method, path, body, **kw)
            data = answer.json()
            self.assertGreaterEqual(answer.status, 400, path)
            self.assertEqual((data["ok"], set(data)), (False, {"ok", "error", "code"}), path)
            self.assertIn(data["code"], CODES, path)
            self.assertTrue(isinstance(data["error"], str) and len(data["error"]) > 10, path)
            seen.add((answer.status, data["code"]))
        self.assertTrue({(401, "unauthorized"), (403, "forbidden"), (404, "not_found"), (400, "bad_request"),
                         (405, "bad_request")} <= seen)

    def test_the_written_contract_names_every_route_the_service_answers(self):
        doc = (paths.REPO_ROOT / "docs" / "API-CONTRACT.md").read_text(encoding="utf-8")
        rig = Rig(["ok"])
        rig.pair()
        routes = (("GET", "/api/health"), ("GET", "/api/status"), ("POST", "/api/v1/pair"), ("DELETE", "/api/v1/pair"),
                  ("GET", "/api/v1/me"), ("POST", "/api/v1/chat"), ("GET", "/api/v1/chat/history"),
                  ("GET", "/api/v1/approvals"), ("GET", "/api/v1/usage"), ("POST", "/api/v1/usage/reset"),
                  ("GET", "/api/v1/audit"), ("GET", "/api/v1/nodes"), ("GET", "/api/v1/builds"))
        for method, path in routes:
            self.assertRegex(doc, re.escape(f"`{method} {path}") + r"[`?]", f"{method} {path} is not in the contract")
            answer = rig.call(method, path + ("?session_id=web" if path.endswith("history") else ""),
                              {"session_id": "web", "text": "hi", "code": "x", "platform": "web"})
            self.assertNotIn(answer.status, (404, 405, 500), f"{method} {path}")
            rig.pair()                                     # DELETE /pair unpaired us; pair again for the next route
        self.assertIn("/api/v1/approvals/{id}/approve", doc)
        self.assertIn("/api/v1/builds/{id}", doc)
        for code in CODES:
            self.assertIn(f"`{code}`", doc)

    def test_a_turn_waiting_on_an_approval_is_decided_from_another_device(self):
        """The phone asks; the owner's yes or no can come from any paired device or the terminal."""
        rig = Rig([[("run_command", {"command": "rm -rf notes", "reason": "clean"})], "Left alone."])
        phone = rig.pair("Pixel", platform="android", use=False)
        desk = rig.pair("Dell app", platform="windows", use=False)
        rig.token = phone["token"]
        thread, box = rig.chat_in_background("delete my notes", session="android-1")
        rig.token = desk["token"]
        card = rig.wait_pending()[0]
        self.assertEqual((card["door"], card["session"], card["action"]), ("app", "android-1", "rm -rf notes"))
        rig.call("POST", f"/api/v1/approvals/{card['id']}/deny", {"note": "from the desk"})
        thread.join(15)
        reply = box["response"].json()
        self.assertEqual((reply["tools_used"][0]["status"], reply["text"]), ("denied", "Left alone."))
        self.assertEqual(rig.events("approval_decided")[0]["decided_by"], f"node:{desk['node_id']}")

    def test_what_the_page_can_reach_a_stranger_cannot(self):
        """Unpaired, on the tailnet: only health, the pairing door and the page's own three files answer."""
        rig = Rig(brains={"gemini": FakeBrain(["x"])})
        open_paths = {"/api/health", "/", "/index.html", "/app.js", "/app.css"}
        for path in sorted(open_paths | {"/api/status", "/api/v1/me", "/api/v1/usage", "/api/v1/audit",
                                         "/api/v1/nodes", "/api/v1/builds", "/api/v1/approvals",
                                         "/api/v1/chat/history"}):
            status = rig.call("GET", path, token=None, **DIRECT).status
            self.assertEqual(status, 200 if path in open_paths else 401, path)


if __name__ == "__main__":
    unittest.main()
