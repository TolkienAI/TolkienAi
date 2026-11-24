"""Slice 3 tests: the web face and the paired-device door. Standard library only.

No real network beyond loopback, no real brain, no owner data: a stand-in brain
answers, and everything lives in a temporary folder. Most tests drive
`WebApp.handle` directly (it is a plain function of a request); one starts the
real listening socket.

Run:  python3 -m unittest tests.test_slice3 -v
"""

import argparse
import contextlib
import io
import json
import logging
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("TOLKIENAI_HOME", _TMP.name)  # never touch the owner's real data

from tests.support import needs_command_sandbox, touch_cmd, assert_private, FREE_CMD  # noqa: E402
from tolkienai import __version__, cli, config as config_mod, paths, service  # noqa: E402
from tolkienai.agent import Agent  # noqa: E402
from tolkienai.approvals import ApprovalQueue  # noqa: E402
from tolkienai.audit import AuditLog  # noqa: E402
from tolkienai.brains import BrainError, Completed, Delta, ToolCall, Usage  # noqa: E402
from tolkienai.brains.base import Brain, BrainStatus  # noqa: E402
from tolkienai.builder.jobs import JobStore, new_job  # noqa: E402
from tolkienai.nodes import NodeError, NodeStore, normalise_code  # noqa: E402
from tolkienai.secrets import Secrets  # noqa: E402
from tolkienai.sessions import SessionStore  # noqa: E402
from tolkienai.tools import ToolGate  # noqa: E402
from tolkienai.tools.commands import CommandRunner  # noqa: E402
from tolkienai.tools.files import Workspace  # noqa: E402
from tolkienai.usage import UsageLedger  # noqa: E402
from tolkienai.web import net  # noqa: E402
from tolkienai.web.app import MAX_BODY_BYTES, Request, WebApp  # noqa: E402

logging.getLogger("tolkienai").addHandler(logging.NullHandler())  # keep test output quiet
TAILNET_PEER = "203.0.113.12"


def tmpdir() -> Path:
    return Path(tempfile.mkdtemp(dir=_TMP.name))


class FakeBrain(Brain):
    """Answers from a script: a string is a reply, a list is tool calls, an exception is raised."""
    supports_tools = True

    def __init__(self, steps=(), name="gemini", kind="standard"):
        super().__init__(name, {"label": f"Fake {name}", "model": "fake-1", "kind": kind})
        self.steps = list(steps)
        self.calls = 0

    def status(self):
        return BrainStatus("ready")

    def send(self, messages, system, tools=None, *, reasoning="medium", fast=False):
        self.calls += 1
        step = self.steps.pop(0) if self.steps else "ok"
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            yield Delta(step)
            yield Completed(step, Usage(100, 10, 110, True), "fake-1")
        else:
            calls = [ToolCall(f"k{self.calls}{i}", name, args) for i, (name, args) in enumerate(step)]
            yield Completed("", Usage(100, 10, 110, True), "fake-1", tool_calls=calls)


class FakeRunner:
    """Stands in for systemd-run: a test must never start a real merge unit."""

    def __init__(self):
        self.cannot = None          # a reason the hand-over is impossible
        self.fails = None           # a reason it fails when tried
        self.started = []

    def problem(self):
        return self.cannot

    def start(self, job_id, note=""):
        if self.fails:
            raise OSError(self.fails)
        self.started.append((job_id, note))
        return f"tolkienai-merge-{job_id}-1"


class Rig:
    """A whole service in a throwaway folder: agent, tool gate, node store, web app."""

    def __init__(self, steps=(), brains=None, cfg_patch=None):
        self.dir = tmpdir()
        self.ws = self.dir / "workspace"
        self.ws.mkdir()
        self.cfg = config_mod.load_config(user_file=self.dir / "none.json")
        for key, value in (cfg_patch or {}).items():
            self.cfg[key].update(value)
        self.now = None
        self.audit = AuditLog(self.dir / "audit" / "audit.jsonl")
        self.queue = ApprovalQueue(self.dir / "approvals.json", audit=self.audit, clock=self.clock)
        self.gate = ToolGate(self.cfg, audit=self.audit, approvals=self.queue, workspace=Workspace(self.ws),
                             runner=CommandRunner(self.cfg["policy"]["sandbox"], self.ws, hidden=[self.dir / "audit"]))
        self.brain = FakeBrain(steps)
        self.agent = Agent(cfg=self.cfg, secrets=Secrets(self.dir / "no-secrets.env"),
                           ledger=UsageLedger(self.dir / "usage.json"), sessions=SessionStore(self.dir / "sessions"),
                           brains=brains or {"gemini": self.brain}, tools=self.gate)
        self.nodes = NodeStore(self.dir / "nodes.json", audit=self.audit, clock=self.clock)
        self.runner = FakeRunner()
        self.jobs = JobStore(self.dir / "builds")
        self.app = WebApp(self.agent, nodes=self.nodes, jobs=self.jobs, merge_runner=self.runner)
        self.token = None

    def clock(self):
        return self.now if self.now is not None else time.time()

    def call(self, method, path, body=None, *, token="default", peer="127.0.0.1", host="127.0.0.1:8787",
             headers=None, raw=None):
        path, _, query = path.partition("?")
        hdrs = {"host": host}
        hdrs.update(headers or {})
        token = self.token if token == "default" else token
        if token:
            hdrs["authorization"] = f"Bearer {token}"
        data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        q = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
        return self.app.handle(Request(method=method, path=path, query=q, headers=hdrs, body=data, peer=peer))

    def pair(self, name="laptop browser", platform="web", capabilities=None, use=True):
        code = self.nodes.new_code(name, capabilities)["code"]
        made = self.call("POST", "/api/v1/pair", {"code": code, "device_name": name, "platform": platform},
                         token=None).json()
        if use:
            self.token = made["token"]
        return made

    def events(self, event=None):
        return [r for r in self.audit.records() if event is None or r["event"] == event]

    def chat_in_background(self, text, session="web"):
        """Start a chat turn that will wait on an approval; returns (thread, box)."""
        box = {}

        def work():
            box["response"] = self.call("POST", "/api/v1/chat", {"session_id": session, "text": text})

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return thread, box

    def wait_pending(self, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            pending = self.call("GET", "/api/v1/approvals").json()["approvals"]
            if pending:
                return pending
            time.sleep(0.02)
        raise AssertionError("no approval request appeared")


# ---------------------------------------------------------------- who may connect

class TailnetOnly(unittest.TestCase):
    def test_only_this_machine_and_the_tailnet_are_answered(self):
        rig = Rig()
        self.assertEqual(rig.call("GET", "/api/health", token=None).status, 200)
        self.assertEqual(rig.call("GET", "/api/health", token=None, peer=TAILNET_PEER,
                                  host="example-server.tailnet.ts.net").status, 200)
        self.assertEqual(rig.call("GET", "/api/health", token=None, peer="fd7a:115c:a1e0::1234",
                                  host="[fd7a:115c:a1e0::1]:8787").status, 200)
        for stranger in ("192.168.1.50", "10.0.0.7", "8.8.8.8", "2001:db8::1", "100.128.0.1", "not-an-address", ""):
            for path in ("/api/health", "/", "/api/status", "/api/v1/pair"):
                answer = rig.call("GET", path, token=None, peer=stranger)
                self.assertEqual((answer.status, answer.json()["code"]), (403, "forbidden"), (stranger, path))

    def test_a_foreign_host_name_is_refused(self):
        rig = Rig()
        for host in ("evil.example.com", "evil.example.com:8787", "192.168.1.13:8787", "ts.net.evil.com", ""):
            self.assertEqual(rig.call("GET", "/api/health", token=None, host=host).status, 403, host)
        for host in ("localhost:8787", "127.0.0.1", "203.0.113.10:8787", "example-server.tailnet.ts.net", "[::1]:8787"):
            self.assertEqual(rig.call("GET", "/api/health", token=None, host=host).status, 200, host)
        named = WebApp(rig.agent, nodes=rig.nodes, allowed_hosts=["hermes"], merge_runner=rig.runner)
        ok = named.handle(Request("GET", "/api/health", headers={"host": "hermes:8787"}))
        self.assertEqual(ok.status, 200)

    def test_the_service_can_only_bind_to_loopback_or_the_tailnet(self):
        def load(bind):
            f = tmpdir() / "config.json"
            f.write_text(json.dumps({"service": {"bind": bind}}))
            return config_mod.load_config(user_file=f)

        for bad in ("0.0.0.0", "192.168.1.13", "10.1.2.3", "8.8.8.8", "::", "100.128.0.1", "hermes", ""):
            with self.assertRaises(config_mod.ConfigError, msg=bad):
                load(bad)
        for good in ("127.0.0.1", "::1", "203.0.113.10", "fd7a:115c:a1e0::1"):
            self.assertEqual(load(good)["service"]["bind"], good)
        self.assertEqual(config_mod.load_config(user_file=tmpdir() / "none.json")["service"]["bind"], "127.0.0.1")
        self.assertTrue(net.is_tailnet("100.64.0.1") and net.is_tailnet("100.127.255.254"))
        self.assertFalse(net.is_tailnet("100.63.255.255") or net.is_tailnet("100.128.0.0"))
        self.assertTrue(net.peer_allowed("::ffff:127.0.0.1"))

    def test_everything_but_health_pairing_and_the_page_needs_a_paired_device(self):
        rig = Rig()
        for method, path in (("POST", "/api/v1/chat"), ("GET", "/api/v1/chat/history"), ("GET", "/api/v1/approvals"),
                             ("POST", "/api/v1/approvals/a-12345678/approve"), ("GET", "/api/v1/usage"),
                             ("POST", "/api/v1/usage/reset"), ("GET", "/api/v1/audit"), ("GET", "/api/v1/nodes"),
                             ("GET", "/api/v1/me"), ("DELETE", "/api/v1/pair")):
            for token in (None, "wrong-token", "x" * 500):
                answer = rig.call(method, path, {}, token=token, peer=TAILNET_PEER)
                self.assertEqual((answer.status, answer.json()["code"]), (401, "unauthorized"), (method, path))
        self.assertEqual(rig.brain.calls, 0)
        self.assertEqual(rig.call("GET", "/api/nothing", token=None).status, 404)
        self.assertEqual(rig.call("PUT", "/api/v1/chat", token=None).status, 405)

    def test_status_without_a_token_is_for_this_machine_only(self):
        rig = Rig()
        local = rig.call("GET", "/api/status", token=None)
        self.assertEqual(local.status, 200)                          # what `tolkienai status` uses
        self.assertEqual(local.json()["policy"]["command_policy"], "STRICT")
        self.assertEqual(rig.call("GET", "/api/status", token=None, peer=TAILNET_PEER).status, 401)
        # `tailscale serve` connects from loopback for a tailnet device and says so in a header
        for header in ("x-forwarded-for", "tailscale-user-login", "forwarded"):
            proxied = rig.call("GET", "/api/status", token=None, headers={header: "203.0.113.12"})
            self.assertEqual(proxied.status, 401, header)
        rig.pair()
        self.assertEqual(rig.call("GET", "/api/status", peer=TAILNET_PEER).json()["paired_nodes"], 1)
        self.assertEqual(rig.call("GET", "/api/status", token="wrong").status, 401)   # a bad token is never waved through


# ---------------------------------------------------------------- pairing

class Pairing(unittest.TestCase):
    def test_a_code_pairs_one_device_once(self):
        rig = Rig()
        made = rig.nodes.new_code("laptop browser")
        self.assertRegex(made["code"], r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")
        typed = made["code"].lower().replace("-", " ")               # typed sloppily on a phone
        first = rig.call("POST", "/api/v1/pair", {"code": typed, "device_name": "Dell <b>browser</b>",
                                                 "platform": "web"}, token=None, peer=TAILNET_PEER)
        body = first.json()
        self.assertEqual(first.status, 200)
        self.assertEqual(body["capabilities"], ["chat", "approvals", "status"])
        self.assertRegex(body["node_id"], r"^n-[0-9a-f]{8}$")
        self.assertGreaterEqual(len(body["token"]), 40)
        self.assertEqual(body["name"], "Dell bbrowserb")             # markup characters are dropped
        again = rig.call("POST", "/api/v1/pair", {"code": made["code"], "platform": "web"}, token=None)
        self.assertEqual((again.status, again.json()["code"]), (401, "unauthorized"))
        me = rig.call("GET", "/api/v1/me", token=body["token"]).json()["node"]
        self.assertEqual((me["id"], me["platform"]), (body["node_id"], "web"))
        self.assertNotIn("token_sha256", me)

    def test_neither_the_code_nor_the_token_is_stored_or_logged(self):
        rig = Rig()
        made = rig.nodes.new_code("Pixel")
        on_disk = rig.nodes.path.read_text()
        self.assertNotIn(made["code"], on_disk)
        self.assertNotIn(normalise_code(made["code"]), on_disk)
        token = rig.call("POST", "/api/v1/pair", {"code": made["code"], "device_name": "Pixel",
                                                 "platform": "android"}, token=None).json()["token"]
        everything = rig.nodes.path.read_text() + rig.audit.path.read_text()
        self.assertNotIn(token, everything)
        self.assertNotIn(normalise_code(made["code"]), everything)
        assert_private(self, rig.nodes.path)
        self.assertEqual([e["event"] for e in rig.events()], ["pair_code_created", "node_paired"])
        self.assertEqual(rig.events("node_paired")[0]["platform"], "android")

    def test_codes_expire_and_wrong_codes_pause_pairing(self):
        rig = Rig()
        rig.now = 1_800_000_000.0
        made = rig.nodes.new_code("Late")
        rig.now += 601
        late = rig.call("POST", "/api/v1/pair", {"code": made["code"], "platform": "web"}, token=None)
        self.assertEqual(late.status, 401)
        good = rig.nodes.new_code("Real")
        for _ in range(4):
            self.assertEqual(rig.call("POST", "/api/v1/pair", {"code": "AAAA-BBBB", "platform": "web"},
                                      token=None).status, 401)
        paused = rig.call("POST", "/api/v1/pair", {"code": good["code"], "platform": "web"}, token=None)
        self.assertEqual((paused.status, paused.json()["code"]), (429, "rate_limited"))   # right code, still no
        self.assertEqual(rig.nodes.count(), 0)
        rig.now += 301
        self.assertEqual(rig.call("POST", "/api/v1/pair", {"code": good["code"], "platform": "web"},
                                  token=None).status, 200)
        self.assertEqual(len(rig.events("node_pair_failed")), 5)
        self.assertEqual(rig.call("POST", "/api/v1/pair", {"code": "x", "platform": "toaster"}, token=None).status, 400)
        self.assertEqual(rig.call("POST", "/api/v1/pair", raw=b"not json", token=None).status, 400)

    def test_a_device_only_gets_the_capabilities_it_was_paired_with(self):
        rig = Rig(["hello"])
        rig.pair("Wall display", capabilities=["status"])
        self.assertEqual(rig.call("GET", "/api/v1/usage").status, 200)
        self.assertEqual(rig.call("GET", "/api/v1/audit").status, 200)
        for method, path in (("POST", "/api/v1/chat"), ("GET", "/api/v1/approvals"),
                             ("POST", "/api/v1/approvals/a-12345678/approve"), ("POST", "/api/v1/usage/reset")):
            answer = rig.call(method, path, {"session_id": "s", "text": "hi", "confirm": "RESET"})
            self.assertEqual((answer.status, answer.json()["code"]), (403, "forbidden"), path)
        self.assertEqual(rig.brain.calls, 0)
        with self.assertRaises(NodeError):
            rig.nodes.new_code("x", ["root"])
        with self.assertRaises(NodeError):
            rig.nodes.new_code("x", [])

    def test_unpairing_stops_the_token_at_once(self):
        rig = Rig()
        made = rig.pair("Pixel", platform="android")
        other = rig.pair("Dell", use=False)
        self.assertEqual(len(rig.call("GET", "/api/v1/nodes").json()["nodes"]), 2)
        self.assertEqual(rig.call("DELETE", "/api/v1/pair").json(), {"ok": True})
        self.assertEqual(rig.call("GET", "/api/v1/me").status, 401)
        self.assertEqual(rig.call("GET", "/api/v1/me", token=other["token"]).status, 200)
        rig.nodes.revoke(other["node_id"], by="cli:test")            # the owner's own way: tolkienai unpair
        self.assertEqual(rig.call("GET", "/api/v1/me", token=other["token"]).status, 401)
        self.assertEqual(rig.nodes.list(), [])
        self.assertEqual(len(rig.nodes.list(include_revoked=True)), 2)
        self.assertEqual([e["decided_by"] for e in rig.events("node_revoked")], [f"node:{made['node_id']}", "cli:test"])
        with self.assertRaises(NodeError):
            rig.nodes.revoke("n-00000000", by="cli:test")

    def test_the_pair_commands(self):
        store = NodeStore(tmpdir() / "nodes.json", audit=AuditLog(tmpdir() / "audit.jsonl"))
        out = io.StringIO()
        with mock.patch.object(cli, "_nodes", lambda: store), contextlib.redirect_stdout(out):
            self.assertEqual(cli.cmd_pair(argparse.Namespace(name="laptop browser", capabilities="chat,status")), 0)
            self.assertEqual(cli.cmd_pair(argparse.Namespace(name="x", capabilities="root")), 1)
            code = re.search(r"Pairing code:\s+(\S+)", out.getvalue()).group(1)
            node, _token = store.pair(code, "laptop browser", "web")
            self.assertEqual(cli.cmd_nodes(argparse.Namespace(all=False, json=False)), 0)
            self.assertEqual(cli.cmd_unpair(argparse.Namespace(id=node["id"])), 0)
            self.assertEqual(cli.cmd_unpair(argparse.Namespace(id=node["id"])), 1)
        text = out.getvalue()
        self.assertIn("good for 10 minutes and for one device · gives: chat, status", text)
        self.assertIn(f"{node['id']}  laptop browser", text)
        self.assertIn("Its token no longer works", text)


# ---------------------------------------------------------------- chat

class Chat(unittest.TestCase):
    def test_a_turn_answers_counts_tokens_and_is_remembered(self):
        rig = Rig(["Hello Errin.", "Second answer."])
        rig.pair()
        first = rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "hello"}, peer=TAILNET_PEER)
        body = first.json()
        self.assertEqual(first.status, 200)
        self.assertEqual((body["text"], body["brain"], body["session_id"], body["status"]),
                         ("Hello Errin.", "gemini", "web", "complete"))
        self.assertEqual(body["counter"]["turn"]["total_tokens"], 110)
        self.assertEqual(body["counter"]["session"]["turns"], 1)
        self.assertEqual(body["tools_used"], [])
        second = rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "again", "brain": "gemini"}).json()
        self.assertEqual(second["counter"]["session"]["total_tokens"], 220)
        history = rig.call("GET", "/api/v1/chat/history?session_id=web&limit=3").json()["messages"]
        self.assertEqual([(m["role"], m["text"]) for m in history],
                         [("assistant", "Hello Errin."), ("user", "again"), ("assistant", "Second answer.")])
        self.assertEqual(rig.agent.sessions.load("web", door="web", domain="private")["door"], "web")
        self.assertEqual(rig.agent.ledger.session_total("web")["total_tokens"], 220)

    def test_the_browser_is_the_web_door_and_the_apps_are_the_app_door(self):
        rig = Rig(["from the phone"])
        rig.pair("Pixel", platform="android")
        rig.call("POST", "/api/v1/chat", {"session_id": "android-1", "text": "hi"})
        self.assertEqual(rig.agent.sessions.load("android-1", door="app", domain="private")["door"], "app")
        for door in ("web", "app"):
            self.assertEqual((rig.cfg["doors"][door]["enabled"], rig.cfg["doors"][door]["domain"],
                              rig.cfg["doors"][door]["tools"]), (True, "private", True))
        self.assertFalse(rig.cfg["doors"]["public_tryit"]["enabled"])

    def test_a_switched_off_door_answers_nothing(self):
        rig = Rig(["never"], cfg_patch={"doors": {"web": {"enabled": False, "domain": "private"}}})
        rig.pair()
        answer = rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        self.assertEqual((answer.status, answer.json()["code"]), (503, "brain_blocked"))
        self.assertEqual(rig.brain.calls, 0)

    def test_bad_requests_and_brain_errors_are_said_plainly(self):
        rig = Rig([BrainError("Gemini free tier is busy", owner_action="Try again in a minute.")])
        rig.pair()
        failed = rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        self.assertEqual((failed.status, failed.json()["code"], failed.json()["owner_action"]),
                         (502, "brain_error", "Try again in a minute."))
        for body in ({"session_id": "web", "text": "  "}, {"session_id": "web"},
                     {"session_id": "web", "text": "x" * 32001}, {"session_id": "../etc", "text": "hi"},
                     {"session_id": "web", "text": "hi", "brain": "skynet"}):
            answer = rig.call("POST", "/api/v1/chat", body)
            self.assertEqual((answer.status, answer.json()["code"]), (400, "bad_request"), str(body)[:60])
        self.assertEqual(rig.call("POST", "/api/v1/chat", raw=b"[1,2]").status, 400)
        self.assertEqual(rig.call("POST", "/api/v1/chat", raw=b"x" * (MAX_BODY_BYTES + 1)).status, 413)
        self.assertEqual(rig.call("GET", "/api/v1/chat/history?session_id=../x").status, 400)
        self.assertEqual(rig.brain.calls, 1)

    def test_one_turn_at_a_time_in_a_conversation(self):
        rig = Rig(["fine"])
        rig.pair()
        rig.app._in_flight.add("web")
        busy = rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        self.assertEqual((busy.status, busy.json()["code"]), (409, "conflict"))
        rig.app._in_flight.update({"a", "b", "c"})
        self.assertEqual(rig.call("POST", "/api/v1/chat", {"session_id": "other", "text": "hi"}).status, 429)
        rig.app._in_flight.clear()
        self.assertEqual(rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"}).status, 200)
        self.assertEqual(rig.app._in_flight, set())

    def test_an_abliterated_brain_needs_the_warning_tapped_every_time(self):
        wild = FakeBrain(["unfiltered answer"], name="wild", kind="abliterated")
        rig = Rig(brains={"gemini": FakeBrain(["tame"]), "wild": wild})
        rig.pair()
        first = rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "hi", "brain": "wild"})
        body = first.json()
        self.assertEqual((first.status, body["code"], body["needs_confirmation"]), (503, "brain_blocked", True))
        self.assertIn("NOT for long runs", body["warning"])
        self.assertEqual(wild.calls, 0)                               # nothing was sent to it
        yes = rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "hi", "brain": "wild",
                                                "confirm_warning": True})
        self.assertEqual(yes.json()["text"], "unfiltered answer")
        not_a_tap = rig.call("POST", "/api/v1/chat", {"session_id": "other", "text": "hi", "brain": "wild",
                                                      "confirm_warning": "true"})
        self.assertEqual(not_a_tap.status, 503)                       # only a real true counts


# ---------------------------------------------------------------- approvals

class Approvals(unittest.TestCase):
    def test_a_gated_command_waits_for_the_button_and_a_no_runs_nothing(self):
        rig = Rig([[("run_command", {"command": "rm -rf victim.txt", "reason": "tidy up"})], "I did not delete it."])
        made = rig.pair()
        victim = rig.ws / "victim.txt"
        victim.write_text("keep me")
        thread, box = rig.chat_in_background("delete victim.txt")
        pending = rig.wait_pending()
        self.assertEqual(len(pending), 1)
        card = pending[0]
        self.assertEqual((card["status"], card["kind"], card["action"], card["agent_reason"], card["door"]),
                         ("pending", "command", "rm -rf victim.txt", "tidy up", "web"))
        self.assertIn("not one of the approved exact command forms", card["why_asked"])
        self.assertNotIn("requester", card)
        self.assertGreater(card["expires_epoch"], time.time())
        self.assertEqual(rig.call("GET", "/api/status").json()["approvals_pending"], 1)
        denied = rig.call("POST", f"/api/v1/approvals/{card['id']}/deny", {"note": "no thanks"}, peer=TAILNET_PEER)
        self.assertEqual((denied.status, denied.json()["approval"]["status"]), (200, "denied"))
        self.assertEqual(denied.json()["approval"]["decided_by"], f"node:{made['node_id']}")
        thread.join(15)
        reply = box["response"].json()
        self.assertEqual(reply["tools_used"][0]["status"], "denied")
        self.assertEqual(reply["text"], "I did not delete it.")
        self.assertEqual(victim.read_text(), "keep me")
        decided = rig.events("approval_decided")[0]
        self.assertEqual((decided["decision"], decided["decided_by"], decided["note"]),
                         ("denied", f"node:{made['node_id']}", "no thanks"))
        again = rig.call("POST", f"/api/v1/approvals/{card['id']}/approve", {})
        self.assertEqual((again.status, again.json()["code"]), (409, "conflict"))
        self.assertIn("nothing will run", again.json()["error"])
        self.assertEqual(rig.call("POST", "/api/v1/approvals/a-00000000/approve", {}).status, 404)
        self.assertEqual(rig.call("GET", "/api/v1/approvals").json()["approvals"], [])
        closed = rig.call("GET", "/api/v1/approvals?include_closed=true").json()["approvals"]
        self.assertEqual([c["status"] for c in closed], ["denied"])

    @needs_command_sandbox
    def test_a_yes_runs_the_exact_action_once_and_the_allowlist_still_runs_free(self):
        rig = Rig([[("run_command", {"command": FREE_CMD, "reason": "which system"})],
                   [("run_command", {"command": touch_cmd("approved.txt"), "reason": "make a file"})], "Done."])
        rig.pair()
        thread, box = rig.chat_in_background("make approved.txt")
        card = rig.wait_pending()[0]
        self.assertEqual(card["action"], touch_cmd("approved.txt"))        # uname -a did not ask: it is allowlisted
        self.assertFalse((rig.ws / "approved.txt").exists())          # nothing ran while it waited
        approved = rig.call("POST", f"/api/v1/approvals/{card['id']}/approve", {})
        self.assertEqual(approved.json()["approval"]["status"], "approved")
        thread.join(20)
        reply = box["response"].json()
        self.assertEqual([t["status"] for t in reply["tools_used"]], ["ok", "ok"])
        self.assertTrue((rig.ws / "approved.txt").exists())
        self.assertEqual(reply["counter"]["turn"]["details"]["brain_calls"], 3)
        self.assertEqual(len(rig.events("approval_requested")), 1)
        self.assertEqual(rig.queue.get(card["id"])["status"], "done")
        late = rig.call("POST", f"/api/v1/approvals/{card['id']}/approve", {})
        self.assertEqual(late.status, 409)                            # the yes is spent

    def test_no_answer_in_time_is_a_no_from_the_web_too(self):
        rig = Rig()
        rig.pair()
        rig.now = 1_800_000_000.0
        req = rig.queue.request(kind="command", action="rm x", why="not allowlisted", detached=True)
        rig.now += 601
        late = rig.call("POST", f"/api/v1/approvals/{req['id']}/approve", {})
        self.assertEqual((late.status, late.json()["code"]), (409, "conflict"))
        self.assertIn("expired", late.json()["error"])

    def test_a_build_merge_yes_is_handed_to_its_own_unit_never_run_by_the_service(self):
        rig = Rig()
        made = rig.pair("laptop browser")
        job_id = "build-20261113-slice-9"

        def ask():
            return rig.queue.request(kind="build_merge", action=f"Merge build {job_id}: 2 files", why="a build passed",
                                     detached=True, meta={"job_id": job_id, "diff_sha256": "ab" * 32})

        req = ask()
        listed = rig.call("GET", "/api/v1/approvals").json()["approvals"][0]
        self.assertEqual((listed["kind"], listed["job_id"]), ("build_merge", job_id))
        self.assertNotIn("meta", listed)
        # 1. systemd cannot take it: the yes is NOT recorded, the owner is sent to the terminal
        rig.runner.cannot = "systemd-run is not available on this machine"
        no_way = rig.call("POST", f"/api/v1/approvals/{req['id']}/approve", {})
        self.assertEqual((no_way.status, no_way.json()["code"]), (409, "conflict"))
        self.assertIn(f"tolkienai builds approve {job_id}", no_way.json()["error"])
        self.assertEqual(rig.queue.get(req["id"])["status"], "pending")
        self.assertEqual(rig.runner.started, [])
        # 2. it can: the yes is recorded with the device's id and the merge starts in its own unit
        rig.runner.cannot = None
        yes = rig.call("POST", f"/api/v1/approvals/{req['id']}/approve", {}).json()
        self.assertEqual(yes["approval"]["status"], "approved")
        self.assertEqual(yes["approval"]["decided_by"], f"node:{made['node_id']}")
        self.assertEqual((yes["merge"]["started"], yes["merge"]["job_id"]), (True, job_id))
        self.assertEqual(rig.runner.started, [(job_id, f"approved from laptop browser ({made['node_id']})")])
        self.assertEqual(rig.queue.get(req["id"])["status"], "approved")     # still to be consumed by that unit
        self.assertEqual(rig.events("build_merge_handed_over")[0]["job_id"], job_id)
        # 3. the hand-over fails after the yes: said plainly, nothing merged, audited
        rig.runner.fails = "Failed to connect to bus"
        other = ask()
        failed = rig.call("POST", f"/api/v1/approvals/{other['id']}/approve", {}).json()
        self.assertEqual(failed["merge"]["started"], False)
        self.assertIn("did NOT start", failed["merge"]["note"])
        self.assertIn(f"tolkienai builds approve {job_id}", failed["merge"]["note"])
        self.assertEqual(len(rig.events("build_merge_handover_failed")), 1)
        # 4. a no needs no hand-over: it touches nothing
        third = ask()
        no = rig.call("POST", f"/api/v1/approvals/{third['id']}/deny", {}).json()
        self.assertEqual(no["approval"]["status"], "denied")
        self.assertNotIn("merge", no)
        # 5. a merge request that names no real build id is never handed anywhere
        rig.runner.fails = None
        odd = rig.queue.request(kind="build_merge", action="Merge ???", why="x", detached=True,
                                meta={"job_id": "x; rm -rf ~"})
        self.assertEqual(rig.call("POST", f"/api/v1/approvals/{odd['id']}/approve", {}).status, 409)
        self.assertEqual(rig.queue.get(odd["id"])["status"], "pending")
        self.assertEqual(len(rig.runner.started), 1)

    def test_the_merge_command_is_the_terminal_command_in_its_own_unit(self):
        from tolkienai.web.merges import MergeRunner
        cmd = MergeRunner("/usr/bin/systemd-run").command("build-20261113-slice-9", note="approved from Pixel (n-1)")
        self.assertEqual(cmd[:4], ["/usr/bin/systemd-run", "--user", "--collect", "--quiet"])
        self.assertRegex(cmd[4], r"^--unit=tolkienai-merge-build-20261113-slice-9-\d+$")
        self.assertEqual(cmd[-7:], ["-m", "tolkienai", "builds", "approve", "build-20261113-slice-9", "--note",
                                    "approved from Pixel (n-1)"])
        with self.assertRaises(OSError):
            MergeRunner("/nonexistent/systemd-run").start("build-20261113-slice-9")


class Builds(unittest.TestCase):
    def test_builds_are_listed_read_only(self):
        rig = Rig()
        rig.pair()
        self.assertEqual(rig.call("GET", "/api/v1/builds").json(), {"ok": True, "builds": []})
        for n, status in enumerate(("failed", "passed"), 1):
            job = new_job(f"build-20261113-slice-{n}", slice=f"slice-{n}", status=status, created_at=f"2026-11-13T0{n}",
                          command="claude --model fable (long)", staging_dir="/home/errin/tolkienai/.build/x",
                          model="claude-fable-5-2", diff_stat="4 files, +238 / -3",
                          tests={"passed": 132, "ran": 132, "failed": 0, "slice0": {"passed": 31, "ran": 31}},
                          model_usage={"input_tokens": 34, "output_tokens": 14027, "cache_read_input_tokens": 5,
                                       "cache_creation_input_tokens": 6, "models": {}},
                          checks=[{"name": "tests", "ok": True, "detail": "132/132 passed"}])
            rig.jobs.save(job)
        listed = rig.call("GET", "/api/v1/builds?limit=1").json()["builds"]
        self.assertEqual([b["id"] for b in listed], ["build-20261113-slice-2"])
        both = rig.call("GET", "/api/v1/builds").json()["builds"]
        self.assertEqual([(b["id"], b["status"], b["merge"]) for b in both],
                         [("build-20261113-slice-1", "failed", None), ("build-20261113-slice-2", "passed", None)])
        self.assertEqual(both[1]["tests"], {"passed": 132, "ran": 132, "failed": 0, "slice0_passed": 31})
        self.assertEqual(both[1]["usage"]["output_tokens"], 14027)
        self.assertNotIn("command", both[1])
        self.assertNotIn("checks", both[1])                           # the list is a summary
        one = rig.call("GET", "/api/v1/builds/build-20261113-slice-2").json()["build"]
        self.assertEqual(one["checks"][0]["name"], "tests")
        self.assertNotIn("staging_dir", one)
        self.assertEqual(rig.call("GET", "/api/v1/builds/build-20261113-nope").status, 404)
        self.assertEqual(rig.call("GET", "/api/v1/builds/..%2F..%2Fetc").status, 404)
        for method in ("POST", "DELETE"):                             # nothing about a build can be changed from here
            self.assertEqual(rig.call(method, "/api/v1/builds/build-20261113-slice-2", {}).status, 405)
            self.assertEqual(rig.call(method, "/api/v1/builds", {}).status, 405)
        self.assertEqual(rig.call("GET", "/api/v1/builds", token=None).status, 401)


# ---------------------------------------------------------------- tokens and audit

class TokensAndAudit(unittest.TestCase):
    def test_the_counter_is_on_the_page_data_and_only_the_owner_resets_it(self):
        rig = Rig(["one", "two"])
        made = rig.pair()
        rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "a"})
        rig.call("POST", "/api/v1/chat", {"session_id": "other", "text": "b"})
        usage = rig.call("GET", "/api/v1/usage").json()
        self.assertEqual(usage["all_time"]["total"]["total_tokens"], 220)
        self.assertEqual(usage["since_reset"]["brains"]["gemini"]["turns"], 2)
        self.assertEqual(usage["sessions"]["web"]["total"]["input_tokens"], 100)
        self.assertEqual(usage["sessions"]["web"]["last_turn"]["output_tokens"], 10)
        self.assertEqual(usage["brains"]["gemini"]["metered"], False)
        self.assertEqual(rig.call("POST", "/api/v1/usage/reset", {}).status, 400)
        self.assertEqual(rig.call("POST", "/api/v1/usage/reset", {"confirm": "yes"}).status, 400)
        self.assertEqual(rig.call("GET", "/api/v1/usage").json()["since_reset"]["total"]["turns"], 2)
        done = rig.call("POST", "/api/v1/usage/reset", {"confirm": "RESET"}).json()
        self.assertEqual(done["before_reset"]["total_tokens"], 220)
        after = rig.call("GET", "/api/v1/usage").json()
        self.assertEqual(after["since_reset"]["total"]["total_tokens"], 0)
        self.assertEqual(after["all_time"]["total"]["total_tokens"], 220)     # a reset hides nothing
        self.assertEqual(rig.events("usage_reset")[0]["decided_by"], f"node:{made['node_id']}")

    def test_the_audit_log_is_shown_and_can_be_checked(self):
        rig = Rig([[("write_file", {"path": "note.txt", "content": "sup3rs3cret body text"})], "saved"])
        rig.pair()
        rig.call("POST", "/api/v1/chat", {"session_id": "web", "text": "save a note"})
        audit = rig.call("GET", "/api/v1/audit?verify=1").json()
        events = [r["event"] for r in audit["records"]]
        self.assertEqual(events[:2], ["pair_code_created", "node_paired"])
        self.assertIn("tool_call", events)
        self.assertIn("tool_result", events)
        self.assertEqual(audit["total"], len(events))
        self.assertEqual(audit["chain"]["ok"], True)
        self.assertTrue(all("hash" not in r and "prev" not in r for r in audit["records"]))
        self.assertNotIn("sup3rs3cret body text", json.dumps(audit))  # what was written is not in the log
        last_two = rig.call("GET", "/api/v1/audit?limit=2").json()["records"]
        self.assertEqual([r["seq"] for r in last_two], [audit["total"] - 1, audit["total"]])
        older = rig.call("GET", f"/api/v1/audit?limit=2&before={last_two[0]['seq']}").json()["records"]
        self.assertEqual([r["seq"] for r in older], [audit["total"] - 3, audit["total"] - 2])
        with open(rig.audit.path, "r+", encoding="utf-8") as handle:  # someone edits the log
            text = handle.read().replace("node_paired", "node_PAIRED")
            handle.seek(0)
            handle.write(text)
        self.assertEqual(rig.call("GET", "/api/v1/audit?verify=1").json()["chain"]["ok"], False)


# ---------------------------------------------------------------- the page and the socket

class PageAndSocket(unittest.TestCase):
    def test_the_page_is_served_locked_down(self):
        rig = Rig()
        page = rig.call("GET", "/", token=None, peer=TAILNET_PEER, host="example-server.tailnet.ts.net")
        html = page.body.decode()
        self.assertEqual((page.status, page.content_type), (200, "text/html; charset=utf-8"))
        csp = page.headers["Content-Security-Policy"]
        for rule in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'", "form-action 'none'",
                     "media-src 'self'"):
            self.assertIn(rule, csp)
        self.assertNotIn("unsafe", csp)
        self.assertEqual(page.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("Dreamed by Tolkien · Coded by Muse & Claude.", html)
        for panel in ('id="tab-chat"', 'id="tab-approvals"', 'id="tab-usage"', 'id="tab-audit"', 'id="counter"',
                      'id="pair-form"', 'id="onboarding"', 'id="onboarding-video"', 'id="onboarding-skip"'):
            self.assertIn(panel, html)
        # the onboarding video is the only video on the page, served from this origin, muted
        self.assertEqual(re.findall(r"<video[^>]*>", html), ['<video id="onboarding-video" src="/onboarding.mp4" muted playsinline preload="auto">'])
        # nothing inline: every script is a file of ours, no on* handlers, nothing from another site
        self.assertEqual(re.findall(r"<script[^>]*>", html), ['<script src="/app.js">'])
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html))
        self.assertIsNone(re.search(r"(src|href)=[\"'](https?:)?//", html))
        script = rig.call("GET", "/app.js", token=None)
        self.assertEqual(script.content_type, "text/javascript; charset=utf-8")
        js = script.body.decode()
        for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(risky, js)                               # service text goes on the page as text only
        self.assertNotIn("http://", js.replace("http://www.w3.org", ""))
        self.assertEqual(rig.call("GET", "/app.css", token=None).content_type, "text/css; charset=utf-8")
        for path in ("/../config.default.json", "/static/app.js", "/app.js/..", "/secrets.env", "/.git/config"):
            self.assertEqual(rig.call("GET", path, token=None).status, 404, path)
        self.assertEqual(rig.call("GET", "/api/v1/usage").headers["Cache-Control"], "no-store")

    def test_an_internal_error_does_not_leak_or_crash(self):
        rig = Rig()
        rig.pair()
        with mock.patch.object(rig.app, "usage_payload", side_effect=RuntimeError("secret detail /home/errin")):
            answer = rig.call("GET", "/api/v1/usage")
        self.assertEqual((answer.status, answer.json()["code"]), (500, "internal_error"))
        self.assertNotIn("secret detail", answer.body.decode())

    def test_the_real_socket_serves_the_same_app_on_loopback(self):
        rig = Rig(["over the wire"])
        rig.cfg["service"]["port"] = 0
        httpd = service.make_server(rig.agent)
        httpd.RequestHandlerClass.app = rig.app                       # the rig's node store and audit log
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        def fetch(method, path, body=None, token=None):
            request = urllib.request.Request(base + path, method=method,
                                             data=None if body is None else json.dumps(body).encode())
            if token:
                request.add_header("Authorization", f"Bearer {token}")
            try:
                with urllib.request.urlopen(request, timeout=10) as resp:
                    return resp.status, json.load(resp), resp.headers
            except urllib.error.HTTPError as exc:
                return exc.code, json.load(exc), exc.headers

        try:
            self.assertEqual(httpd.server_address[0], "127.0.0.1")
            status, health, headers = fetch("GET", "/api/health")
            self.assertEqual((status, health["ok"], health["name"], health["version"]),
                             (200, True, "tolkienai", __version__))
            self.assertNotIn("Python", headers.get("Server", ""))
            self.assertEqual(fetch("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})[0], 401)
            code = rig.nodes.new_code("socket test")["code"]
            token = fetch("POST", "/api/v1/pair", {"code": code, "platform": "web"})[1]["token"]
            status, reply, _ = fetch("POST", "/api/v1/chat?x=1", {"session_id": "web", "text": "hi"}, token)
            self.assertEqual((status, reply["text"]), (200, "over the wire"))
            self.assertEqual(fetch("GET", "/api/status")[1]["paired_nodes"], 1)
            big = urllib.request.Request(base + "/api/v1/chat", method="POST", data=b"x" * (MAX_BODY_BYTES + 10))
            big.add_header("Authorization", f"Bearer {token}")
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(big, timeout=10)
            self.assertEqual(caught.exception.code, 413)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_static_files_exist_and_carry_the_credit_line(self):
        for name in ("index.html", "app.js", "app.css"):
            self.assertIn("Dreamed by Tolkien · Coded by Muse & Claude", (paths.WEB_STATIC_DIR / name).read_text(encoding="utf-8"))

    def test_the_onboarding_video_is_served_unauthenticated_at_the_right_size(self):
        rig = Rig()
        asset = rig.call("GET", "/onboarding.mp4", token=None, peer=TAILNET_PEER, host="example-server.tailnet.ts.net")
        self.assertEqual(asset.status, 200)
        self.assertEqual(asset.content_type, "video/mp4")
        self.assertEqual(len(asset.body), 424_723)
        on_disk = paths.WEB_STATIC_DIR / "tolkienai-onboarding.mp4"
        self.assertTrue(on_disk.exists())
        self.assertEqual(on_disk.stat().st_size, 424_723)
        self.assertEqual(asset.body, on_disk.read_bytes())


if __name__ == "__main__":
    unittest.main()
