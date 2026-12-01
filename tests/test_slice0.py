"""Slice 0 unit tests. Standard library only; no network, no real secrets.

Run:  python3 -m unittest discover -s tests -v
"""

import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["TOLKIENAI_HOME"] = _TMP.name  # never touch the owner's real data

from tests.support import (needs_command_sandbox, make_world_readable, assert_private, linux_only,  # noqa: E402
                           FREE_ARGV, NEAR_MISS)
from tolkienai import config as config_mod  # noqa: E402
from tolkienai.agent import Agent  # noqa: E402
from tolkienai.brains import BrainError, BrainNotReady, Completed, Delta, Message, Usage  # noqa: E402
from tolkienai.brains.base import Brain, BrainStatus  # noqa: E402
from tolkienai.brains.chatgpt_codex import ChatGPTCodexBrain  # noqa: E402
from tolkienai.brains.gemini import GeminiBrain  # noqa: E402
from tolkienai.safety import AbliteratedGate, BrainBlocked  # noqa: E402
from tolkienai.secrets import Secrets  # noqa: E402
from tolkienai.sessions import SessionError, SessionStore  # noqa: E402
from tolkienai.storage import StorageError  # noqa: E402
from tolkienai.usage import UsageLedger, format_counter  # noqa: E402


def tmpdir() -> Path:
    return Path(tempfile.mkdtemp(dir=_TMP.name))


class FakeBrain(Brain):
    def __init__(self, name="fake", kind="standard", usage=None):
        super().__init__(name, {"kind": kind, "model": "fake-1", "pricing": {}})
        self.usage = usage or Usage(10, 5, 15, True)
        self.seen = []

    def status(self):
        return BrainStatus("ready")

    def send(self, messages, system, *, reasoning="medium", fast=False):
        self.seen.append(list(messages))
        yield Delta("four")
        yield Completed("four", self.usage, "fake-1")


class FakeDoor:
    name = "test_chat"

    def __init__(self, confirm=True, switch=None):
        self._confirm, self._switch = confirm, switch
        self.confirms, self.reminders = [], []

    def confirm(self, text):
        self.confirms.append(text)
        return self._confirm

    def remind(self, text, options):
        self.reminders.append((text, options))
        return self._switch


def make_agent(brains):
    d = tmpdir()
    return Agent(cfg=config_mod.load_config(user_file=d / "none.json"), secrets=Secrets(d / "no-secrets.env"),
                 ledger=UsageLedger(d / "usage.json"), sessions=SessionStore(d / "sessions"), brains=brains)


class SecretsTests(unittest.TestCase):
    def test_reads_values_and_never_shows_them(self):
        f = tmpdir() / "secrets.env"
        f.write_text('# comment\nGEMINI_API_KEY="abc123secretvalue"\nexport OTHER=xyz789value\n')
        f.chmod(0o600)
        s = Secrets(f)
        self.assertEqual(s.get("GEMINI_API_KEY"), "abc123secretvalue")
        self.assertEqual(s.get("OTHER"), "xyz789value")
        self.assertNotIn("abc123secretvalue", repr(s))
        self.assertEqual(s.redact("key=abc123secretvalue!"), "key=[REDACTED]!")

    def test_refuses_file_readable_by_others(self):
        f = tmpdir() / "secrets.env"
        f.write_text("GEMINI_API_KEY=abc123secretvalue\n")
        make_world_readable(f)
        s = Secrets(f)
        self.assertFalse(s.has("GEMINI_API_KEY"))
        self.assertIn("readable by other users", s.problem)

    def test_missing_file_is_reported_not_fatal(self):
        s = Secrets(tmpdir() / "nope.env")
        self.assertFalse(s.loaded)
        self.assertEqual(GeminiBrain("gemini", {"model": "m"}, s).status().state, "sign_in_required")


class ConfigTests(unittest.TestCase):
    def _load_with(self, override):
        f = tmpdir() / "config.json"
        f.write_text(json.dumps(override))
        return config_mod.load_config(user_file=f)

    def test_defaults_are_strict_and_closed(self):
        cfg = self._load_with({})
        self.assertEqual(cfg["policy"]["command_policy"], "STRICT")
        # Slice 2 added the command runner, so execution is on — still STRICT:
        # unknown forms need approval and the sandbox has no host fallback.
        self.assertEqual(cfg["policy"]["unknown_forms"], "approval_required")
        self.assertFalse(cfg["policy"]["sandbox"]["host_fallback"])
        self.assertEqual(cfg["nodes"]["capabilities_default"], "deny")
        self.assertEqual(cfg["nodes"]["paired"], [])
        self.assertFalse(cfg["doors"]["public_tryit"]["enabled"])
        for brain in cfg["brains"].values():
            # No price is ever invented: either an explicit 0.0 or no pricing block at all (unpriced),
            # or a real metered price WITH caps (a monthly hard stop + a daily soft cap) — the guard
            # that makes a metered brain safe to ship by default. Uncapped metered pricing is still
            # forbidden. (The Claude brain is the metered-but-capped case: Haiku $1/$5 per MTok.)
            price = (brain.get("pricing") or {}).get("input_per_mtok_usd", 0.0)
            if price == 0.0:
                continue
            caps = brain.get("caps") or {}
            self.assertGreater(float(caps.get("monthly_hard_usd", 0) or 0), 0)
            self.assertGreater(float(caps.get("daily_soft_usd", 0) or 0), 0)

    def test_owner_override_merges(self):
        cfg = self._load_with({"agent": {"default_brain": "chatgpt"}})
        self.assertEqual(cfg["agent"]["default_brain"], "chatgpt")
        self.assertIn("max_history_messages", cfg["agent"])

    def test_loosened_rails_do_not_load(self):
        for bad in ({"policy": {"command_policy": "LOOSE"}},
                    {"policy": {"unknown_forms": "allow"}},  # Slice 2: was "execution must be off"
                    {"policy": {"sandbox": {"host_fallback": True}}},
                    {"service": {"bind": "0.0.0.0"}},
                    {"service": {"bind": "192.168.1.5"}},
                    {"abliterated_warning": {"full_text": ""}},
                    {"brains": {"gemini": {"kind": "abliterated"}}}):
            with self.assertRaises(config_mod.ConfigError, msg=str(bad)):
                self._load_with(bad)


class LedgerTests(unittest.TestCase):
    def test_two_turns_add_up_and_persist(self):
        path = tmpdir() / "usage.json"
        led = UsageLedger(path)
        led.record(session_id="s", turn_id="t1", brain="gemini", model="m", usage=Usage(100, 20, 120, True))
        view = led.record(session_id="s", turn_id="t2", brain="gemini", model="m", usage=Usage(150, 30, 180, True))
        self.assertEqual(view["turn"]["total_tokens"], 180)
        self.assertEqual(view["session"], {"turns": 2, "input_tokens": 250, "output_tokens": 50,
                                           "total_tokens": 300, "est_cost_usd": 0.0, "turns_usage_unknown": 0})
        again = UsageLedger(path)  # a fresh process reading the same file
        self.assertEqual(again.session_total("s")["total_tokens"], 300)
        v3 = again.record(session_id="s", turn_id="t3", brain="chatgpt", model="c", usage=Usage(1, 1, 2, True))
        self.assertEqual(v3["session"]["total_tokens"], 302)
        self.assertEqual(v3["session_brain"]["total_tokens"], 2)
        assert_private(self, path)
        self.assertIn("est. cost $0.00", format_counter(v3))

    def test_replayed_turn_is_not_double_counted(self):
        led = UsageLedger(tmpdir() / "usage.json")
        for _ in range(3):
            view = led.record(session_id="s", turn_id="same", brain="b", model="m", usage=Usage(5, 5, 10, True))
        self.assertEqual(view["session"]["total_tokens"], 10)
        self.assertEqual(view["session"]["turns"], 1)

    def test_unknown_usage_is_marked_not_invented(self):
        led = UsageLedger(tmpdir() / "usage.json")
        view = led.record(session_id="s", turn_id="t", brain="b", model="m", usage=Usage(known=False))
        self.assertEqual(view["session"]["total_tokens"], 0)
        self.assertEqual(view["session"]["turns_usage_unknown"], 1)
        self.assertIn("not reported", format_counter(view))

    def test_cost_estimate_for_a_metered_brain(self):
        led = UsageLedger(tmpdir() / "usage.json")
        view = led.record(session_id="s", turn_id="t", brain="nano", model="m",
                          usage=Usage(1_000_000, 500_000, 1_500_000, True),
                          pricing={"input_per_mtok_usd": 2.0, "output_per_mtok_usd": 4.0})
        self.assertEqual(view["turn"]["est_cost_usd"], 4.0)

    def test_reset_is_manual_and_keeps_sessions(self):
        led = UsageLedger(tmpdir() / "usage.json")
        led.record(session_id="s", turn_id="t", brain="b", model="m", usage=Usage(5, 5, 10, True))
        led.reset()
        snap = led.snapshot()
        self.assertEqual(snap["since_reset"]["total"]["total_tokens"], 0)
        self.assertIsNotNone(snap["since_reset"]["reset_at"])
        self.assertEqual(snap["sessions"]["s"]["total"]["total_tokens"], 10)
        self.assertEqual(snap["all_time"]["total"]["total_tokens"], 10)

    def test_corrupt_file_is_an_error_not_an_empty_counter(self):
        path = tmpdir() / "usage.json"
        path.write_text("{ not json")
        with self.assertRaises(StorageError):
            UsageLedger(path).record(session_id="s", turn_id="t", brain="b", model="m", usage=Usage(1, 1, 2, True))
        self.assertEqual(path.read_text(), "{ not json")


class AgentTests(unittest.TestCase):
    def test_turn_streams_records_history_and_usage(self):
        brain = FakeBrain()
        agent = make_agent({"gemini": brain})
        pieces = []
        r1 = agent.turn(session_id="s1", text="What is 2+2?", on_delta=pieces.append)
        r2 = agent.turn(session_id="s1", text="And 3+3?")
        self.assertEqual(pieces, ["four"])
        self.assertEqual(r1.counter["session"]["total_tokens"], 15)
        self.assertEqual(r2.counter["session"]["total_tokens"], 30)
        self.assertEqual([m.role for m in brain.seen[1]], ["user", "assistant", "user"])
        self.assertEqual(brain.seen[1][0].text, "What is 2+2?")

    def test_system_prompt_carries_the_behaviour_rails(self):
        system = make_agent({"gemini": FakeBrain()}).system
        self.assertIn("Errin Tolkien", system)
        self.assertIn("unclear", system)
        self.assertIn("outside your job", system)
        self.assertIn("tells you it is", system)
        self.assertIn("Never refuse", system)

    def test_unknown_brain_and_disabled_door_are_refused(self):
        agent = make_agent({"gemini": FakeBrain()})
        with self.assertRaises(BrainError):
            agent.turn(session_id="s", text="hi", brain="nope")
        with self.assertRaises(BrainBlocked):
            agent.turn(session_id="s", text="hi", door_name="public_tryit")

    def test_private_and_public_sessions_never_mix(self):
        store = SessionStore(tmpdir())
        session = store.load("s", door="test_chat", domain="private")
        store.append_turn(session, turn_id="t", brain="b", user_text="q", reply_text="a", status="complete")
        with self.assertRaises(SessionError):
            store.load("s", door="public_tryit", domain="public")
        with self.assertRaises(SessionError):
            store.load("../escape", door="test_chat", domain="private")

    @needs_command_sandbox
    def test_command_policy_is_strict(self):
        # Slice 0 asserted "blocks everything" because no runner existed. Slice 2 has one:
        # an exact approved form is allowlisted, anything else needs approval, "off" blocks all.
        agent = make_agent({"gemini": FakeBrain()})
        self.assertEqual(agent.policy.name, "STRICT")
        self.assertEqual(agent.policy.decide(FREE_ARGV)[0], "allowlisted")
        self.assertEqual(agent.policy.decide(NEAR_MISS)[0], "approval_required")
        agent.policy.enabled = False
        self.assertEqual(agent.policy.decide(FREE_ARGV)[0], "blocked")


class AbliteratedGateTests(unittest.TestCase):
    def setUp(self):
        self.brains = {"gemini": FakeBrain("gemini"),
                       "abl": FakeBrain("abl", kind="abliterated", usage=Usage(40_000, 20_000, 60_000, True))}

    def test_no_door_means_no_abliterated_brain(self):
        agent = make_agent(self.brains)
        with self.assertRaises(BrainBlocked):
            agent.turn(session_id="s", text="hi", brain="abl", door=None)
        self.assertEqual(self.brains["abl"].seen, [])

    def test_unconfirmed_warning_sends_nothing(self):
        agent = make_agent(self.brains)
        door = FakeDoor(confirm=False)
        with self.assertRaises(BrainBlocked):
            agent.turn(session_id="s", text="hi", brain="abl", door=door)
        self.assertEqual(len(door.confirms), 1)
        self.assertIn("Abliterated brain selected", door.confirms[0])
        self.assertEqual(self.brains["abl"].seen, [])

    def test_warns_on_every_selection(self):
        agent = make_agent(self.brains)
        door = FakeDoor()
        agent.turn(session_id="s", text="1", brain="abl", door=door)
        agent.turn(session_id="s", text="2", brain="abl", door=door)
        self.assertEqual(len(door.confirms), 1)          # still the same selection
        agent.turn(session_id="s", text="3", brain="gemini", door=door)
        agent.turn(session_id="s", text="4", brain="abl", door=door)
        self.assertEqual(len(door.confirms), 2)          # selected again -> warned again

    def test_token_reminder_and_one_tap_switch_back(self):
        agent = make_agent(self.brains)
        door = FakeDoor(switch="gemini")
        agent.turn(session_id="s", text="1", brain="abl", door=door)   # 60k
        agent.turn(session_id="s", text="2", brain="abl", door=door)   # 120k -> next turn reminds
        self.assertEqual(door.reminders, [])
        result = agent.turn(session_id="s", text="3", brain="abl", door=door)
        self.assertEqual(len(door.reminders), 1)
        self.assertEqual(door.reminders[0][1], ["chatgpt", "gemini"])
        self.assertEqual(result.brain, "gemini")
        self.assertEqual(result.switched_to, "gemini")

    def test_turn_and_time_reminders(self):
        cfg = config_mod.load_config(user_file=tmpdir() / "none.json")["abliterated_warning"]
        now = [0.0]
        gate = AbliteratedGate(cfg, clock=lambda: now[0])
        door = FakeDoor()
        gate.before_turn(session_id="s", brain="abl", kind="abliterated", door=door)
        for _ in range(10):
            gate.after_turn(session_id="s", total_tokens=10)
        gate.before_turn(session_id="s", brain="abl", kind="abliterated", door=door)
        self.assertEqual(len(door.reminders), 1)         # 10 turns
        gate.before_turn(session_id="s", brain="abl", kind="abliterated", door=door)
        self.assertEqual(len(door.reminders), 1)         # counters were reset
        now[0] += 15 * 60
        gate.before_turn(session_id="s", brain="abl", kind="abliterated", door=door)
        self.assertEqual(len(door.reminders), 2)         # 15 minutes


SSE_OK = (
    'data: {"candidates":[{"content":{"parts":[{"text":"hidden","thought":true}]}}]}\n\n'
    'data: {"candidates":[{"content":{"parts":[{"text":"2 + 2 "}]}}]}\n\n'
    'data: {"candidates":[{"content":{"parts":[{"text":"is 4."}]},"finishReason":"STOP"}],'
    '"usageMetadata":{"promptTokenCount":8,"candidatesTokenCount":7,"thoughtsTokenCount":97,'
    '"totalTokenCount":112},"modelVersion":"gemini-test-1"}\n\n')


class _FakeGemini(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        type(self).seen.append((self.path, self.headers.get("x-goog-api-key"), json.loads(self.rfile.read(length))))
        if "busy-model" in self.path:
            body, code = json.dumps({"error": {"message": "high demand"}}).encode(), 503
        elif "bad-key" in self.path:
            body, code = json.dumps({"error": {"message": "API key not valid: sekretsekret"}}).encode(), 400
        else:
            body, code = SSE_OK.encode(), 200
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class GeminiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _FakeGemini)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        f = tmpdir() / "secrets.env"
        f.write_text("GEMINI_API_KEY=sekretsekret\n")
        f.chmod(0o600)
        cls.secrets = Secrets(f)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def brain(self, model, fallbacks=()):
        return GeminiBrain("gemini", {"model": model, "fallback_models": list(fallbacks), "timeout_s": 5,
                                      "api_base": f"http://127.0.0.1:{self.server.server_port}/v1beta"},
                           self.secrets)

    def test_streams_text_and_reads_usage(self):
        _FakeGemini.seen.clear()
        events = list(self.brain("ok-model").send([Message("user", "What is 2+2?")], "SYSTEM"))
        self.assertEqual([e.text for e in events if isinstance(e, Delta)], ["2 + 2 ", "is 4."])
        done = events[-1]
        self.assertEqual(done.text, "2 + 2 is 4.")
        self.assertEqual((done.usage.input_tokens, done.usage.output_tokens, done.usage.total_tokens), (8, 104, 112))
        self.assertEqual(done.model, "gemini-test-1")
        path, key, body = _FakeGemini.seen[0]
        self.assertNotIn("sekretsekret", path)            # key in a header, never the URL
        self.assertEqual(key, "sekretsekret")
        self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "SYSTEM")

    def test_a_private_turn_sends_no_system_instruction_at_all(self):
        _FakeGemini.seen.clear()
        list(self.brain("ok-model").send([Message("user", "What is 2+2?")], ""))   # bot-settings slice: private mode
        _, _, body = _FakeGemini.seen[0]
        self.assertNotIn("systemInstruction", body)
        self.assertEqual([c["parts"][0]["text"] for c in body["contents"]], ["What is 2+2?"])

    def test_busy_model_falls_back_to_another_free_model(self):
        done = list(self.brain("busy-model", ["ok-model"]).send([Message("user", "hi")], "S"))[-1]
        self.assertIn("still free tier", done.note)

    def test_all_busy_is_an_honest_error(self):
        with self.assertRaises(BrainError) as ctx:
            list(self.brain("busy-model").send([Message("user", "hi")], "S"))
        self.assertIn("busy", str(ctx.exception))

    def test_error_text_never_carries_the_key(self):
        with self.assertRaises(BrainNotReady) as ctx:
            list(self.brain("bad-key").send([Message("user", "hi")], "S"))
        self.assertNotIn("sekretsekret", str(ctx.exception))


FAKE_CODEX = r'''#!/bin/sh
# Stand-in for the Codex CLI: prints the JSONL event shapes TolkienAI parses.
if [ "$1" = "login" ]; then
  [ -f "$CODEX_HOME/signed-in" ] && { echo "Logged in using ChatGPT"; exit 0; }
  [ -f "$CODEX_HOME/api-key" ] && { echo "Logged in using an API key - sk-***"; exit 0; }
  echo "Not logged in"; exit 1
fi
env > "$CODEX_HOME/env.txt"; echo "$@" > "$CODEX_HOME/args.txt"; cat > "$CODEX_HOME/stdin.txt"
if [ -f "$CODEX_HOME/fail" ]; then
  echo '{"type":"turn.failed","error":{"message":"unexpected status 401 Unauthorized"}}'; exit 1
fi
echo '{"type":"thread.started","thread_id":"t"}'
echo '{"type":"turn.started"}'
echo '{"type":"item.completed","item":{"id":"item_0","type":"reasoning","text":"thinking"}}'
echo '{"type":"item.completed","item":{"id":"item_1","type":"agent_message","text":"2 + 2 is 4."}}'
echo '{"type":"turn.completed","usage":{"input_tokens":6000,"cached_input_tokens":5000,"output_tokens":40,"reasoning_output_tokens":30}}'
'''


class CodexBrainTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(os.environ["TOLKIENAI_HOME"]) / "codex-home"
        self.home.mkdir(parents=True, exist_ok=True)
        for f in self.home.iterdir():
            f.unlink()
        fake = tmpdir() / "codex"
        fake.write_text(FAKE_CODEX)
        fake.chmod(0o755)
        self.brain = ChatGPTCodexBrain("chatgpt", {"codex_bin": str(fake), "model": "", "timeout_s": 20})

    def test_not_signed_in_is_reported_and_nothing_runs(self):
        self.assertEqual(self.brain.status().state, "sign_in_required")
        with self.assertRaises(BrainNotReady) as ctx:
            list(self.brain.send([Message("user", "hi")], "S"))
        self.assertIn("tolkienai login chatgpt", ctx.exception.owner_action)
        self.assertFalse((self.home / "args.txt").exists())

    def test_api_key_login_is_refused_as_the_billed_route(self):
        (self.home / "api-key").touch()
        st = self.brain.status()
        self.assertEqual(st.state, "sign_in_required")
        self.assertNotIn("sk-", st.detail)

    def test_missing_cli_is_unavailable(self):
        self.assertEqual(ChatGPTCodexBrain("chatgpt", {"codex_bin": "/nonexistent/codex"}).status().state,
                         "unavailable")

    @linux_only("the stand-in codex CLI is a #!/bin/sh script, which Windows cannot run directly")
    def test_answer_usage_and_lockdown(self):
        (self.home / "signed-in").touch()
        os.environ["OPENAI_API_KEY"] = "sk-should-never-leak"
        try:
            events = list(self.brain.send([Message("user", "What is 2+2?"), Message("assistant", "4"),
                                           Message("user", "Sure?")], "SYSTEM RULES"))
        finally:
            del os.environ["OPENAI_API_KEY"]
        done = events[-1]
        self.assertEqual(done.text, "2 + 2 is 4.")
        self.assertEqual((done.usage.input_tokens, done.usage.output_tokens, done.usage.total_tokens),
                         (6000, 40, 6040))
        self.assertEqual(done.usage.details["cached_input_tokens"], 5000)
        args = (self.home / "args.txt").read_text()
        for needle in ("exec --json", "--sandbox read-only", "--ephemeral", "--disable shell_tool",
                       "--disable unified_exec", 'forced_login_method="chatgpt"', "SYSTEM RULES"):
            self.assertIn(needle, args)
        self.assertNotIn("Sure?", args)                   # the conversation goes via stdin
        self.assertIn("Sure?", (self.home / "stdin.txt").read_text())
        env = (self.home / "env.txt").read_text()
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("GEMINI", env)

    def test_failed_turn_points_to_sign_in(self):
        (self.home / "signed-in").touch()
        (self.home / "fail").touch()
        with self.assertRaises(BrainNotReady):
            list(self.brain.send([Message("user", "hi")], "S"))


if __name__ == "__main__":
    unittest.main()
