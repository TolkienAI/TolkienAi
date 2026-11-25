"""Claude router brain tests: leg switching, cooldowns, re-probes, caps, the shared ledger.

NO real provider is ever called. The CLI is a fake script in a temp folder (its behaviour comes from a
scenario file the test rewrites between turns); the API is a stub server on 127.0.0.1. Keys are made-up
placeholders. Standard library only.

Run:  python3 -m unittest tests.test_claude_router -v
"""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_TMP = tempfile.TemporaryDirectory()
os.environ["TOLKIENAI_HOME"] = _TMP.name  # never touch the owner's real data

from tests.support import linux_only  # noqa: E402
from tolkienai import paths as paths_mod  # noqa: E402
from tolkienai.brains import BrainError, BrainNotReady, Completed, Delta, Message, ToolSpec, build_brains  # noqa: E402
from tolkienai.brains import _FACTORIES  # noqa: E402
from tolkienai.brains.claude_api import ClaudeApiBrain  # noqa: E402
from tolkienai.brains.claude_router import ClaudeRouter  # noqa: E402
from tolkienai.secrets import Secrets  # noqa: E402
from tolkienai.spend import record_spend  # noqa: E402
from tolkienai.usage import format_counter  # noqa: E402

PLACEHOLDER = "placeholder-value-0001"      # not a key; just something the secrets file can hold

FAKE_CLI = '''#!/usr/bin/env python3
import json, os, sys
SCENARIO = r"{scenario}"
CALLS = r"{calls}"
def main():
    args = sys.argv[1:]
    scenario = json.load(open(SCENARIO))
    if args[:2] == ["auth", "status"]:
        auth = scenario.get("auth", "claude.ai")
        if auth == "claude.ai":
            print(json.dumps({{"loggedIn": True, "authMethod": "claude.ai", "email": "owner@example.com",
                              "planTier": "max", "loginExpiresAt": "2026-12-18T00:00:00Z"}}))
        elif auth == "api_key":
            print(json.dumps({{"loggedIn": True, "authMethod": "api_key"}}))
        else:
            print(json.dumps({{"loggedIn": False}}))
        return 0
    prompt = sys.stdin.read()
    with open(CALLS, "a") as f:
        f.write(json.dumps({{"args": args, "prompt": prompt, "cwd": os.getcwd(),
                            "env_keys": sorted(os.environ)}}) + "\\n")
    turn = scenario.get("turn", "ok")
    if turn == "crash":
        return 1
    if turn == "ok":
        print(json.dumps({{"type": "system", "subtype": "init"}}))
        print(json.dumps({{"type": "assistant", "message": {{"model": "claude-haiku-4-5", "content": [
            {{"type": "text", "text": "Hi from fake"}}]}}}}))
        print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "Hi from fake",
                          "usage": {{"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 0}},
                          "total_cost_usd": 0.0006}}))
        return 0
    errors = {{
        "auth_error": ("error_during_execution", "Login expired, please run claude auth login"),
        "pool_error": ("error_during_execution", "Credit balance is too low"),
        "transient_error": ("error_during_execution", "Rate limit exceeded, retry after 30 seconds"),
        "budget_error": ("error_max_budget_usd", "Turn exceeded the $1.00 budget"),
        "partial_pool_error": ("error_during_execution", "Credit balance is too low"),
    }}
    subtype, text = errors[turn]
    if turn == "partial_pool_error":
        print(json.dumps({{"type": "assistant", "message": {{"model": "claude-haiku-4-5", "content": [
            {{"type": "text", "text": "Partial words"}}]}}}}))
    print(json.dumps({{"type": "result", "subtype": subtype, "is_error": True, "result": text,
                      "usage": {{"input_tokens": 50, "output_tokens": 2}}}}))
    return 0
sys.exit(main())
'''


def secrets_with(**values):
    folder = Path(tempfile.mkdtemp())
    path = folder / "secrets.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    path.chmod(0o600)
    return Secrets(path)


class Stub:
    """A local stand-in for the Anthropic API: records requests, answers from a scripted reply."""

    def __init__(self):
        self.requests = []
        self.reply = (200, "text/event-stream", b"", {})
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                stub.requests.append({"method": self.command, "path": self.path,
                                      "headers": dict(self.headers),
                                      "json": json.loads(body) if body else None})
                status, ctype, payload, extra = stub.reply
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _answer

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def sse(self, *events):
        self.reply = (200, "text/event-stream",
                      "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode() + b"data: [DONE]\n\n", {})

    def api_ok(self, text="Hello from API", usage=(50, 5)):
        self.sse({"type": "message_start",
                  "message": {"id": "msg_1", "type": "message", "role": "assistant",
                              "model": "claude-haiku-4-5", "usage": {"input_tokens": usage[0],
                                                                     "output_tokens": 0}}},
                 {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                 {"type": "content_block_delta", "index": 0,
                  "delta": {"type": "text_delta", "text": text}},
                 {"type": "content_block_stop", "index": 0},
                 {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                  "usage": {"output_tokens": usage[1]}},
                 {"type": "message_stop"})

    def api_tool_ok(self):
        self.sse({"type": "message_start",
                  "message": {"id": "msg_1", "type": "message", "role": "assistant",
                              "model": "claude-haiku-4-5", "usage": {"input_tokens": 60,
                                                                     "output_tokens": 0}}},
                 {"type": "content_block_start", "index": 0,
                  "content_block": {"type": "tool_use", "id": "toolu_abc123", "name": "get_time"}},
                 {"type": "content_block_delta", "index": 0,
                  "delta": {"type": "input_json_delta", "partial_json": '{"city": "Walla '}},
                 {"type": "content_block_delta", "index": 0,
                  "delta": {"type": "input_json_delta", "partial_json": 'Walla"}'}},
                 {"type": "content_block_stop", "index": 0},
                 {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                  "usage": {"output_tokens": 8}},
                 {"type": "message_stop"})

    def api_error(self, status, message, retry_after=None, err_type="rate_limit_error"):
        body = json.dumps({"type": "error",
                           "error": {"type": err_type, "message": message}}).encode()
        extra = {"Retry-After": str(retry_after)} if retry_after else {}
        self.reply = (status, "application/json", body, extra)


def run(brain, text="hi", system="be brief", **kw):
    events = list(brain.send([Message("user", text)], system, **kw))
    done = events[-1]
    assert isinstance(done, Completed), events
    return [e.text for e in events if isinstance(e, Delta)], done


class FakeClock:
    def __init__(self, start=1_800_000_000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.home = self.dir / "home"
        self.home.mkdir()
        self.ledger = self.dir / "shared.json"
        patcher = mock.patch.dict(os.environ, {"TOLKIENAI_HOME": str(self.home),
                                               "ANTHROPIC_SPEND_LEDGER": str(self.ledger)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.scenario_path = self.dir / "scenario.json"
        self.calls_path = self.dir / "calls.jsonl"
        self.set_scenario(auth="claude.ai", turn="ok")
        self.bin = self.dir / "claude"
        self.bin.write_text(FAKE_CLI.format(scenario=self.scenario_path, calls=self.calls_path))
        self.bin.chmod(0o755)
        self.clock = FakeClock()
        self.sleeps: list[float] = []
        self.stub.api_ok()

    def set_scenario(self, **scenario):
        self.scenario_path.write_text(json.dumps(scenario))

    def router(self, **overrides):
        cfg = {"model": "claude-haiku-4-5", "claude_bin": str(self.bin), "api_base": self.stub.url,
               "timeout_s": 30, "max_tokens": 256,
               "pricing": {"input_per_mtok_usd": 1.0, "output_per_mtok_usd": 5.0},
               "caps": {"daily_soft_usd": 3.30, "per_run_usd": 1.00, "monthly_hard_usd": 95.00,
                        "pool_total_usd": 100.00, "pool_expires": "2026-12-15T16:00:00-08:00",
                        "next_credit": "2026-12-14"},
               "reprobe_interval_s": 3600}
        cfg.update(overrides)
        return ClaudeRouter("claude", cfg, secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER),
                            clock=self.clock, sleeper=self.sleeps.append)

    def cli_turns(self):
        if not self.calls_path.exists():
            return []
        return [json.loads(line) for line in self.calls_path.read_text().splitlines()
                if "-p" in json.loads(line)["args"]]

    def ledger_data(self):
        return json.loads(self.ledger.read_text())

    # -- the happy path ---------------------------------------------------------
    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_cli_leg_answers_first_and_records_real_spend(self):
        router = self.router()
        _deltas, done = run(router)
        self.assertEqual(done.text, "Hi from fake")
        self.assertEqual(done.usage.details["leg"], "cli")
        self.assertEqual(done.usage.details["total_cost_usd"], 0.0006)
        self.assertEqual(self.ledger_data()["spent_usd"], 0.0006)   # the CLI's own cost, not an estimate
        self.assertEqual(self.stub.requests, [])                     # the API leg was never called

    def test_router_is_the_registered_claude_plug_and_gemini_stays_default(self):
        self.assertIs(_FACTORIES["claude"], ClaudeRouter)
        built = build_brains({"brains": {"claude": {"enabled": True, "kind": "standard"}}},
                            secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER))
        self.assertIsInstance(built["claude"], ClaudeRouter)
        defaults = json.loads((Path(__file__).resolve().parent.parent / "config.default.json").read_text())
        self.assertEqual(defaults["agent"]["default_brain"], "gemini")   # v1 does not flip the default
        self.assertEqual(defaults["brains"]["claude"]["model"], "claude-haiku-4-5")
        self.assertEqual(defaults["brains"]["claude"]["pricing"],
                         {"input_per_mtok_usd": 1.0, "output_per_mtok_usd": 5.0})

    # -- fallback per error class -------------------------------------------------
    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_cli_auth_failure_falls_back_to_api_and_marks_cli_down(self):
        self.set_scenario(auth="logged_out", turn="ok")
        router = self.router()
        _deltas, done = run(router)
        self.assertEqual(done.text, "Hello from API")
        self.assertEqual(done.usage.details["leg"], "api")
        self.assertIn("re-login", done.usage.details["fallback_note"])
        self.assertTrue(router._state["legs"]["cli"]["down"])
        self.assertEqual(router._state["legs"]["cli"]["last_error_class"], "auth")

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_cli_pool_error_tries_api_once_when_the_pool_is_not_spent(self):
        self.set_scenario(turn="pool_error")
        router = self.router()
        with self.assertLogs("tolkienai.brains.claude_router", level="WARNING") as logs:
            _deltas, done = run(router)
        self.assertEqual(done.usage.details["leg"], "api")
        self.assertIn("pool limit", done.usage.details["fallback_note"])
        self.assertTrue(any("pool_exhausted" in line for line in logs.output))  # first-seen evidence logged

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_pool_out_refuses_before_spending_either_leg(self):
        record_spend(self.ledger, "claude-agent", 95.00)
        self.set_scenario(turn="pool_error")
        router = self.router()
        with self.assertRaises(BrainError) as ctx:
            run(router)
        self.assertIn("pool out", str(ctx.exception))
        self.assertIn("do NOT refill", str(ctx.exception))   # the reset nudge says the honest thing
        self.assertEqual(self.cli_turns(), [])        # the CLI was never run
        self.assertEqual(self.stub.requests, [])      # and neither was the API

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_transient_retries_with_backoff_then_falls_back(self):
        self.set_scenario(turn="transient_error")
        router = self.router()
        _deltas, done = run(router)
        self.assertEqual(done.usage.details["leg"], "api")
        self.assertEqual(self.sleeps, [30.0, 120.0, 300.0])   # initial try + 3 retries, then fallback
        self.assertEqual(len(self.cli_turns()), 4)

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_cli_broken_falls_back_and_cools_down_for_an_hour(self):
        router = self.router(claude_bin=str(self.dir / "no-such-claude"))
        _deltas, done = run(router)
        self.assertEqual(done.usage.details["leg"], "api")
        state = router._state["legs"]["cli"]
        self.assertTrue(state["down"])
        self.assertEqual(state["last_error_class"], "cli_broken")
        self.assertAlmostEqual(state["cooldown_until"] - self.clock.now, 3600.0, delta=1.0)

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_partial_output_is_never_replaced_by_a_fallback(self):
        self.set_scenario(turn="partial_pool_error")
        router = self.router()
        with self.assertRaises(BrainError):
            run(router)
        self.assertEqual(self.stub.requests, [])   # the API was never tried: words were already out

    def test_unknown_error_gets_no_fallback_and_no_penalty(self):
        self.set_scenario(turn="budget_error")
        router = self.router()
        with self.assertRaisesRegex(BrainError, "budget"):
            run(router)
        self.assertEqual(self.stub.requests, [])
        self.assertFalse(router._state["legs"]["cli"]["down"])

    # -- caps ----------------------------------------------------------------------
    def test_daily_soft_cap_refuses_new_turns(self):
        record_spend(self.ledger, "tolkienai", 3.30)
        router = self.router()
        with self.assertRaisesRegex(BrainError, "daily soft cap"):
            run(router)
        self.assertEqual(self.stub.requests, [])
        self.assertEqual(self.cli_turns(), [])

    def test_monthly_hard_stop_refuses_before_spending(self):
        record_spend(self.ledger, "tolkienai", 95.00)
        router = self.router()
        with self.assertRaisesRegex(BrainError, "hard stop"):
            run(router)
        self.assertEqual(self.stub.requests, [])
        self.assertEqual(self.cli_turns(), [])

    # -- cooldowns and re-probes -------------------------------------------------------
    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_cooldown_skips_the_cli_then_reprobe_clears_it(self):
        self.set_scenario(turn="crash")
        router = self.router()
        _deltas, done = run(router)                       # CLI crashes -> API answers
        self.assertEqual(done.usage.details["leg"], "api")
        self.assertEqual(len(self.cli_turns()), 1)
        _deltas, done = run(router)                       # still cooling down: CLI not tried again
        self.assertEqual(len(self.cli_turns()), 1)
        self.clock.advance(3601)
        self.set_scenario(turn="ok")
        _deltas, done = run(router)                       # re-probe succeeds -> CLI answers again
        self.assertEqual(done.usage.details["leg"], "cli")
        self.assertEqual(len(self.cli_turns()), 2)

    # -- the API leg ----------------------------------------------------------------------
    def test_api_leg_answers_directly_with_usage(self):
        brain = ClaudeApiBrain("claude", {"model": "claude-haiku-4-5", "api_base": self.stub.url,
                                          "timeout_s": 30, "max_tokens": 256},
                               secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER))
        _deltas, done = run(brain)
        self.assertEqual((done.text, done.model), ("Hello from API", "claude-haiku-4-5"))
        self.assertEqual((done.usage.input_tokens, done.usage.output_tokens), (50, 5))

    def test_api_401_is_a_key_problem_not_a_pool_problem(self):
        self.stub.api_error(401, "invalid x-api-key", err_type="authentication_error")
        brain = ClaudeApiBrain("claude", {"model": "claude-haiku-4-5", "api_base": self.stub.url,
                                          "timeout_s": 30, "max_tokens": 256},
                               secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER))
        with self.assertRaises(BrainNotReady) as ctx:
            run(brain)
        self.assertEqual(ctx.exception.error_class, "api_key_bad")

    def test_api_429_without_retry_after_is_pool_exhausted(self):
        self.stub.api_error(429, "Your credit balance is too low")
        brain = ClaudeApiBrain("claude", {"model": "claude-haiku-4-5", "api_base": self.stub.url,
                                          "timeout_s": 30, "max_tokens": 256},
                               secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER))
        with self.assertRaises(BrainError) as ctx:
            run(brain)
        self.assertEqual(ctx.exception.error_class, "pool_exhausted")

    def test_api_429_with_retry_after_is_transient(self):
        self.stub.api_error(429, "Rate limit exceeded", retry_after=5)
        brain = ClaudeApiBrain("claude", {"model": "claude-haiku-4-5", "api_base": self.stub.url,
                                          "timeout_s": 30, "max_tokens": 256},
                               secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER))
        with self.assertRaises(BrainError) as ctx:
            run(brain)
        self.assertEqual(ctx.exception.error_class, "transient")

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_api_key_bad_tries_the_cli_once_then_reports_the_key(self):
        self.stub.api_error(401, "invalid x-api-key", err_type="authentication_error")
        self.set_scenario(auth="logged_out", turn="ok")   # the CLI is down too
        router = self.router()
        with self.assertRaises(BrainNotReady) as ctx:
            run(router)
        self.assertIn("API key", str(ctx.exception))

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_tool_turn_uses_the_api_leg_not_the_cli(self):
        self.stub.api_tool_ok()
        router = self.router()
        _deltas, done = run(router, tools=[ToolSpec("get_time", "What time is it?", {"type": "object",
                                                                                     "properties": {}})])
        self.assertEqual(len(done.tool_calls), 1)
        self.assertEqual(done.tool_calls[0].name, "get_time")
        self.assertEqual(done.tool_calls[0].args, {"city": "Walla Walla"})
        self.assertEqual(self.cli_turns(), [])            # the chat-only CLI leg was never tried
        sent_tools = self.stub.requests[0]["json"]["tools"]
        self.assertEqual(sent_tools[0]["name"], "get_time")

    # -- the ledger -----------------------------------------------------------------------
    def test_ledger_locking_under_two_writers(self):
        def add_many():
            for _ in range(50):
                record_spend(self.ledger, "tolkienai", 0.01)

        threads = [threading.Thread(target=add_many) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.ledger_data()["spent_usd"], 1.00)   # no lost updates
        self.assertEqual(self.ledger_data()["by_agent"]["tolkienai"]["month_usd"], 1.00)

    def test_format_counter_shows_leg_and_fallback_note(self):
        view = {"turn": {"turn_id": "t", "brain": "claude", "model": "claude-haiku-4-5", "usage_known": True,
                         "input_tokens": 10, "output_tokens": 5, "total_tokens": 15, "est_cost_usd": 0.0001,
                         "details": {"leg": "api",
                                     "fallback_note": "answered via the other leg because the CLI leg "
                                                      "needs a re-login"}},
                "session": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15, "turns": 1,
                            "est_cost_usd": 0.0001},
                "brain_since_reset": {"total_tokens": 15, "turns": 1, "est_cost_usd": 0.0001}}
        line = format_counter(view)
        self.assertIn("via api", line)
        self.assertIn("fallback  : answered via the other leg", line)

    def test_status_names_both_legs_and_the_pool(self):
        router = self.router()
        st = router.status()
        self.assertEqual(st.state, "ready")
        self.assertIn("CLI leg", st.detail)
        self.assertIn("API leg", st.detail)
        self.assertIn("pool $100.00 of $100.00 left", st.detail)


if __name__ == "__main__":
    unittest.main()
