"""Providers slice tests: Grok + Kimi (OpenAI-compatible), Codex direct API, Claude CLI + Agent SDK brains,
the registry + status transitions, the last-good-brain rule, the status API, and token counting.

NO real provider is ever called. Every HTTP request goes to a stub server on 127.0.0.1; the Claude CLI is a
fake script in a temp folder; the Agent SDK is a fake module. Keys in these tests are made-up placeholders.
Standard library only.

Run:  python3 -m unittest tests.test_providers -v
"""

import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import types
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.support import home_env, linux_only
from tests.test_slice3 import FakeBrain, Rig   # also sets a throwaway TOLKIENAI_HOME
from tolkienai import paths
from tolkienai.brains import (BrainError, BrainNotReady, Completed, Delta, Message, ToolSpec, Usage, _FACTORIES,
                              build_brains, factory_for)
from tolkienai.brains.claude_agent import ClaudeAgentBrain
from tolkienai.brains.claude_cli import ClaudeCLIBrain
from tolkienai.brains.codex_direct import CodexDirectBrain
from tolkienai.brains.openai_compat import GrokBrain, KimiBrain, OpenAICompatBrain, base_url_problem
from tolkienai.brains.providers import CATALOG, ProviderRegistry
from tolkienai.secrets import Secrets
from tolkienai.usage import UsageLedger

PLACEHOLDER = "placeholder-value-0001"      # not a key; just something the secrets file can hold


def secrets_with(**values):
    folder = Path(tempfile.mkdtemp())
    path = folder / "secrets.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    path.chmod(0o600)
    return Secrets(path)


class Stub:
    """A local stand-in for a provider: records requests, answers from a script of (status, content-type, body)."""

    def __init__(self):
        self.requests = []
        self.reply = (200, "text/event-stream", b"")
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                stub.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                      "json": json.loads(body) if body else None})
                status, ctype, payload = stub.reply
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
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
        self.reply = (200, "text/event-stream", "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
                      + b"data: [DONE]\n\n")

    def chat_ok(self, text="hello there", usage=(11, 4)):
        self.sse({"model": "stub-model", "choices": [{"delta": {"content": text[:5]}}]},
                 {"choices": [{"delta": {"content": text[5:]}, "finish_reason": "stop"}]},
                 {"choices": [], "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1],
                                           "total_tokens": usage[0] + usage[1]}})


def run(brain, text="hi", system="be brief", **kw):
    events = list(brain.send([Message("user", text)], system, **kw))
    done = events[-1]
    assert isinstance(done, Completed), events
    return [e.text for e in events if isinstance(e, Delta)], done


# ---------------------------------------------------------------- Grok + Kimi

class OpenAICompatTests(unittest.TestCase):
    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)

    def brain(self, cls, key_name, **cfg):
        secrets = secrets_with(**{key_name: PLACEHOLDER})
        return cls("x", {"base_url": self.stub.url, "model": "m1", **cfg}, secrets)

    def test_grok_and_kimi_are_registered_plugs_with_their_own_defaults(self):
        self.assertIs(_FACTORIES["grok"], GrokBrain)
        self.assertIs(_FACTORIES["kimi"], KimiBrain)
        self.assertEqual(GrokBrain.default_base_url, "https://api.x.ai/v1")
        self.assertEqual(GrokBrain.default_key_name, "XAI_API_KEY")
        self.assertEqual(KimiBrain.default_key_name, "MOONSHOT_API_KEY")
        cfg = {"brains": {"grok": {"enabled": True, "kind": "standard"}, "kimi": {"enabled": False, "kind": "standard"}}}
        built = build_brains(cfg, secrets_with())
        self.assertEqual(list(built), ["grok"])          # disabled plugs are not built

    def test_the_call_goes_to_chat_completions_with_a_bearer_key_and_streams_back(self):
        self.stub.chat_ok("hello there")
        deltas, done = run(self.brain(GrokBrain, "XAI_API_KEY"), "hi", "be brief")
        req = self.stub.requests[0]
        self.assertEqual((req["method"], req["path"]), ("POST", "/v1/chat/completions"))
        self.assertEqual(req["headers"]["Authorization"], f"Bearer {PLACEHOLDER}")
        self.assertEqual(req["json"]["model"], "m1")
        self.assertTrue(req["json"]["stream"])
        self.assertEqual(req["json"]["messages"], [{"role": "system", "content": "be brief"},
                                                    {"role": "user", "content": "hi"}])
        self.assertEqual("".join(deltas), "hello there")
        self.assertEqual(done.text, "hello there")
        self.assertEqual(done.model, "stub-model")
        self.assertEqual((done.usage.known, done.usage.input_tokens, done.usage.output_tokens,
                          done.usage.total_tokens), (True, 11, 4, 15))

    def test_kimi_uses_its_own_key_name(self):
        self.stub.chat_ok()
        run(self.brain(KimiBrain, "MOONSHOT_API_KEY"))
        self.assertEqual(self.stub.requests[0]["headers"]["Authorization"], f"Bearer {PLACEHOLDER}")

    def test_tools_go_out_as_functions_and_a_streamed_tool_call_comes_back(self):
        self.stub.sse({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1",
                                                               "function": {"name": "read_file", "arguments": '{"pa'}}]}}]},
                      {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'th":"a.txt"}'}}]},
                                    "finish_reason": "tool_calls"}]})
        spec = ToolSpec("read_file", "read", {"type": "object", "properties": {"path": {"type": "string"}}})
        _, done = run(self.brain(GrokBrain, "XAI_API_KEY"), tools=[spec])
        self.assertEqual(self.stub.requests[0]["json"]["tools"][0]["function"]["name"], "read_file")
        self.assertEqual((done.tool_calls[0].name, done.tool_calls[0].args, done.tool_calls[0].provider_id),
                         ("read_file", {"path": "a.txt"}, "call_1"))

    def test_no_key_means_sign_in_required_and_no_request_is_sent(self):
        brain = GrokBrain("grok", {"base_url": self.stub.url}, secrets_with())
        self.assertEqual(brain.status().state, "sign_in_required")
        with self.assertRaises(BrainNotReady):
            run(brain)
        self.assertEqual(self.stub.requests, [])

    def test_plain_http_is_refused_unless_it_is_this_machine(self):
        self.assertEqual(base_url_problem("http://127.0.0.1:9/v1"), "")
        self.assertEqual(base_url_problem("https://api.x.ai/v1"), "")
        self.assertIn("https", base_url_problem("http://example.invalid/v1"))
        brain = GrokBrain("grok", {"base_url": "http://example.invalid/v1"}, secrets_with(XAI_API_KEY=PLACEHOLDER))
        self.assertEqual(brain.status().state, "unavailable")

    def test_a_rejected_key_is_said_in_plain_words_and_never_echoes_the_key(self):
        self.stub.reply = (401, "application/json", json.dumps({"error": {"message": f"bad key {PLACEHOLDER}"}}).encode())
        with self.assertRaises(BrainNotReady) as caught:
            run(self.brain(GrokBrain, "XAI_API_KEY"))
        self.assertIn("rejected the key", str(caught.exception))
        self.assertNotIn(PLACEHOLDER, str(caught.exception))
        self.assertIn("XAI_API_KEY", caught.exception.owner_action)

    def test_a_server_error_is_a_brain_error_not_a_sign_in_problem(self):
        self.stub.reply = (503, "application/json", b'{"error":{"message":"overloaded"}}')
        with self.assertRaises(BrainError) as caught:
            run(self.brain(KimiBrain, "MOONSHOT_API_KEY"))
        self.assertNotIsInstance(caught.exception, BrainNotReady)
        self.assertIn("trouble", str(caught.exception))

    def test_ping_reports_ready_key_rejected_and_no_network(self):
        brain = self.brain(GrokBrain, "XAI_API_KEY")
        self.stub.reply = (200, "application/json", b'{"data":[]}')
        self.assertEqual(brain.ping().state, "ready")
        self.assertEqual(self.stub.requests[-1]["path"], "/v1/models")
        self.stub.reply = (401, "application/json", b"{}")
        bad = brain.ping()
        self.assertEqual((bad.state, bad.detail), ("sign_in_required", "Grok rejected the key"))
        dead = Stub()
        url = dead.url
        dead.close()
        offline = GrokBrain("grok", {"base_url": url}, secrets_with(XAI_API_KEY=PLACEHOLDER)).ping()
        self.assertEqual(offline.state, "unavailable")
        self.assertIn("no network", offline.detail)


# ---------------------------------------------------------------- Codex direct API

class CodexDirectTests(unittest.TestCase):
    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)

    def test_it_is_a_separate_plug_from_the_chatgpt_codex_cli_brain_which_is_untouched(self):
        from tolkienai.brains.chatgpt_codex import ChatGPTCodexBrain
        self.assertIs(_FACTORIES["chatgpt"], ChatGPTCodexBrain)
        self.assertIs(_FACTORIES["codex_direct"], CodexDirectBrain)
        self.assertNotIn("api_key", ChatGPTCodexBrain.__module__)

    def test_with_no_endpoint_it_is_not_set_up_even_with_a_key(self):
        brain = CodexDirectBrain("codex_direct", {}, secrets_with(CODEX_DIRECT_API_KEY=PLACEHOLDER))
        st = brain.status()
        self.assertEqual(st.state, "unavailable")
        self.assertIn("base URL", st.detail)

    def test_the_call_goes_to_responses_on_the_configured_endpoint_with_its_own_key(self):
        self.stub.sse({"type": "response.output_text.delta", "delta": "hel"},
                      {"type": "response.output_text.delta", "delta": "lo"},
                      {"type": "response.completed", "response": {"model": "gw-model", "usage": {
                          "input_tokens": 20, "output_tokens": 5, "total_tokens": 25,
                          "output_tokens_details": {"reasoning_tokens": 2}}}})
        brain = CodexDirectBrain("codex_direct", {"base_url": self.stub.url, "model": "gw-1",
                                                  "key_name": "MY_GATEWAY_KEY"},
                                 secrets_with(MY_GATEWAY_KEY=PLACEHOLDER))
        msgs = [Message("user", "a"), Message("assistant", "b"), Message("user", "c")]
        events = list(brain.send(msgs, "rules"))
        req = self.stub.requests[0]
        self.assertEqual((req["method"], req["path"]), ("POST", "/v1/responses"))
        self.assertEqual(req["headers"]["Authorization"], f"Bearer {PLACEHOLDER}")
        self.assertEqual(req["json"]["model"], "gw-1")
        self.assertEqual(req["json"]["instructions"], "rules")
        self.assertEqual([m["role"] for m in req["json"]["input"]], ["user", "assistant", "user"])
        self.assertEqual(events[-1].text, "hello")
        self.assertEqual((events[-1].usage.input_tokens, events[-1].usage.output_tokens), (20, 5))
        self.assertEqual(events[-1].usage.details["thinking_tokens"], 2)

    def test_a_failed_response_is_a_plain_brain_error(self):
        self.stub.sse({"type": "response.failed", "response": {"error": {"message": "quota used up"}}})
        brain = CodexDirectBrain("codex_direct", {"base_url": self.stub.url},
                                 secrets_with(CODEX_DIRECT_API_KEY=PLACEHOLDER))
        with self.assertRaisesRegex(BrainError, "quota used up"):
            run(brain)

    def test_it_offers_no_tools(self):
        self.assertFalse(CodexDirectBrain.supports_tools)


# ---------------------------------------------------------------- Claude CLI (a fake script stands in for the CLI)

FAKE_CLI = r"""#!/usr/bin/env python3
import json, os, sys
log = os.environ.get("FAKE_CLAUDE_LOG") or os.path.join(os.path.dirname(__file__), "calls.jsonl")
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": open(os.path.join(os.path.dirname(__file__), "auth")).read().strip(),
                      "apiProvider": "firstParty"}))
    sys.exit(0)
prompt = sys.stdin.read()
with open(os.path.join(os.path.dirname(__file__), "calls.jsonl"), "a") as f:
    f.write(json.dumps({"args": args, "env_keys": sorted(os.environ), "prompt": prompt, "cwd": os.getcwd()}) + "\n")
print(json.dumps({"type": "system", "subtype": "init"}))
print(json.dumps({"type": "assistant", "message": {"model": "claude-fake", "content": [{"type": "text", "text": "Hi from fake"}]}}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Hi from fake",
                  "usage": {"input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 100}}))
"""


class ClaudeCLITests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.bin = self.dir / "claude"
        self.bin.write_text(FAKE_CLI)
        self.bin.chmod(0o755)
        (self.dir / "auth").write_text("claude.ai")
        patcher = mock.patch.dict(os.environ, {"TOLKIENAI_HOME": str(self.dir / "home"), "ANTHROPIC_API_KEY": PLACEHOLDER})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.brain = ClaudeCLIBrain("claude", {"claude_bin": str(self.bin), "model": "sonnet"})

    def calls(self):
        return [json.loads(line) for line in (self.dir / "calls.jsonl").read_text().splitlines()]

    def test_registered_and_named_without_claude_code_branding(self):
        self.assertIs(_FACTORIES["claude"], ClaudeCLIBrain)
        self.assertNotIn("Claude Code", CATALOG["claude"]["label"])
        self.assertNotIn("Claude Code", CATALOG["claude_agent"]["label"])

    def test_command_shape_is_chat_only_and_prompt_stays_off_the_command_line(self):
        cmd = self.brain.command("/bin/claude", "RULES")
        self.assertEqual(cmd[:2], ["/bin/claude", "-p"])
        for flag in ("--output-format", "stream-json", "--no-session-persistence", "--disable-slash-commands",
                     "--strict-mcp-config"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")          # no built-in tools at all
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertIn("RULES", cmd[cmd.index("--system-prompt") + 1])
        self.assertNotIn("hello", " ".join(cmd))

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_a_turn_runs_the_cli_in_a_clean_environment_with_no_api_key(self):
        deltas, done = run(self.brain, "hello", "RULES")
        self.assertEqual((done.text, done.model), ("Hi from fake", "claude-fake"))
        call = self.calls()[0]
        self.assertNotIn("ANTHROPIC_API_KEY", call["env_keys"])        # an API key would switch it to per-token billing
        self.assertEqual(call["prompt"], "hello")
        self.assertTrue(call["cwd"].endswith("claude-scratch"))
        self.assertEqual((done.usage.known, done.usage.input_tokens, done.usage.output_tokens), (True, 107, 3))

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_ready_only_when_signed_in_with_the_subscription(self):
        self.assertEqual(self.brain.status().state, "ready")
        (self.dir / "auth").write_text("api_key")
        st = self.brain.status()
        self.assertEqual(st.state, "sign_in_required")
        self.assertIn("not the Pro/Max subscription route", st.detail)
        with self.assertRaises(BrainNotReady):
            run(self.brain)

    def test_not_installed_is_unavailable_with_an_install_hint(self):
        st = ClaudeCLIBrain("claude", {"claude_bin": str(self.dir / "nope")}).status()
        self.assertEqual(st.state, "unavailable")
        self.assertIn("claude auth login", st.owner_action)

    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_a_failed_turn_is_reported(self):
        failing = self.dir / "claude-fail"
        failing.write_text(FAKE_CLI.replace('"is_error": False', '"is_error": True').replace(
            '"result": "Hi from fake"', '"result": "Credit balance is too low"'))
        failing.chmod(0o755)
        (self.dir / "auth").write_text("claude.ai")
        brain = ClaudeCLIBrain("claude", {"claude_bin": str(failing)})
        with self.assertRaisesRegex(BrainError, "Credit balance"):
            run(brain)


# ---------------------------------------------------------------- Claude Agent SDK (a fake module stands in)

def fake_sdk():
    sdk = types.SimpleNamespace()
    sdk.created = {}

    def tool(name, description, schema):
        def wrap(fn):
            return types.SimpleNamespace(name=name, handler=fn)
        return wrap

    sdk.tool = tool
    sdk.create_sdk_mcp_server = lambda name, version, tools: {"name": name, "tools": tools}
    sdk.HookMatcher = lambda matcher, hooks: {"matcher": matcher, "hooks": hooks}
    sdk.ClaudeAgentOptions = lambda **kw: types.SimpleNamespace(**kw)

    class TextBlock:
        def __init__(self, text):
            self.text = text

    class AssistantMessage:
        def __init__(self):
            self.model, self.content = "claude-fake", [TextBlock("agent says hi")]

    class ResultMessage:
        is_error, result = False, ""
        usage = {"input_tokens": 9, "output_tokens": 2}

    class Client:
        def __init__(self, options):
            sdk.options = options

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def query(self, prompt):
            sdk.prompt = prompt

        async def receive_response(self):
            yield AssistantMessage()
            yield ResultMessage()

    sdk.ClaudeSDKClient = Client
    return sdk


class Bridge:
    def __init__(self, allow=True):
        self.allow, self.asked, self.ran = allow, [], []

    def decide(self, name, args):
        self.asked.append((name, args))
        return self.allow, "owner said so" if self.allow else "not approved"

    def run(self, name, args):
        self.ran.append((name, args))
        return {"ok": True}


class ClaudeAgentTests(unittest.TestCase):
    def brain(self, **kw):
        return ClaudeAgentBrain("claude_agent", {"model": "m"}, secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER), **kw)

    def test_without_the_sdk_it_is_unavailable_with_an_install_hint(self):
        with mock.patch.dict(sys.modules, {"claude_agent_sdk": None}):
            st = self.brain().status()
        self.assertEqual(st.state, "unavailable")
        self.assertIn("pip install claude-agent-sdk", st.owner_action)

    def test_without_a_key_it_is_sign_in_required_and_with_one_it_is_ready(self):
        self.assertEqual(ClaudeAgentBrain("c", {}, secrets_with(), sdk=fake_sdk()).status().state, "sign_in_required")
        self.assertEqual(self.brain(sdk=fake_sdk()).status().state, "ready")

    def test_the_subscription_route_is_not_built_here(self):
        brain = ClaudeAgentBrain("c", {"auth": "subscription"}, secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER), sdk=fake_sdk())
        self.assertEqual(brain.status().state, "unavailable")

    def test_no_bridge_means_no_tools_the_brain_is_never_ungated(self):
        sdk = fake_sdk()
        brain = self.brain(sdk=sdk)
        deltas, done = run(brain, "hi", "sys", tools=[ToolSpec("t", "d", {"type": "object"})])
        self.assertEqual((done.text, done.usage.total_tokens), ("agent says hi", 11))
        self.assertEqual(sdk.options.allowed_tools, [])
        self.assertFalse(hasattr(sdk.options, "mcp_servers"))
        self.assertFalse(hasattr(sdk.options, "hooks"))
        self.assertEqual(sdk.options.env, {"ANTHROPIC_API_KEY": PLACEHOLDER})

    def test_tools_are_ours_only_and_the_pre_tool_use_hook_is_the_approval_gate(self):
        import asyncio
        sdk = fake_sdk()
        brain = self.brain(sdk=sdk)
        brain.bridge = Bridge(allow=False)
        run(brain, "hi", "sys", tools=[ToolSpec("read_file", "d", {"type": "object"})])
        self.assertEqual(sdk.options.allowed_tools, ["mcp__tolkienai__read_file"])
        hook = sdk.options.hooks["PreToolUse"][0]["hooks"][0]
        denied = asyncio.run(hook({"tool_name": "mcp__tolkienai__read_file", "tool_input": {"p": 1}}, "id1", None))
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(brain.bridge.asked, [("read_file", {"p": 1})])
        builtin = asyncio.run(hook({"tool_name": "Bash", "tool_input": {}}, "id2", None))   # an SDK built-in: refused
        self.assertEqual(builtin["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(len(brain.bridge.asked), 1)
        brain.bridge.allow = True
        ok = asyncio.run(hook({"tool_name": "mcp__tolkienai__read_file", "tool_input": {}}, "id3", None))
        self.assertEqual(ok["hookSpecificOutput"]["permissionDecision"], "allow")
        tool = sdk.options.mcp_servers["tolkienai"]["tools"][0]
        out = asyncio.run(tool.handler({"p": 2}))
        self.assertEqual(json.loads(out["content"][0]["text"]), {"ok": True})
        self.assertEqual(brain.bridge.ran, [("read_file", {"p": 2})])


# ---------------------------------------------------------------- registry, statuses, last-good rule

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.secrets_path = self.dir / "secrets.env"
        self.cfg = {"brains": {"grok": {"enabled": True, "base_url": self.stub.url},
                               "kimi": {"enabled": True, "base_url": self.stub.url}}}
        patcher = mock.patch.dict(os.environ, {"PATH": "/nonexistent", **home_env(self.dir)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_secrets(self, **values):
        self.secrets_path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        self.secrets_path.chmod(0o600)

    def registry(self):
        return ProviderRegistry(self.cfg, lambda: Secrets(self.secrets_path), state_file=self.dir / "providers.json")

    def entry(self, pid, reg=None):
        return (reg or self.registry()).get(pid)

    def test_every_catalog_provider_is_listed_with_a_key_reference_and_never_a_key(self):
        self.write_secrets(XAI_API_KEY=PLACEHOLDER)
        entries = self.registry().list()
        self.assertEqual({e["id"] for e in entries}, set(CATALOG))
        for e in entries:
            self.assertEqual(set(e) >= {"id", "label", "kind", "base_url", "key_name", "state", "status", "detail"}, True)
            self.assertNotIn(PLACEHOLDER, json.dumps(e))
        self.assertEqual(self.entry("grok")["key_name"], "XAI_API_KEY")

    def test_not_set_up_then_ready_when_a_key_is_added_with_no_restart(self):
        reg = self.registry()
        self.assertEqual((self.entry("grok", reg)["status"], self.entry("grok", reg)["state"]), ("Not set up", "not_set_up"))
        self.assertIn("XAI_API_KEY", self.entry("grok", reg)["owner_action"])
        self.write_secrets(XAI_API_KEY=PLACEHOLDER)                       # same registry object, no rebuild
        self.assertEqual(self.entry("grok", reg)["status"], "Ready")
        self.assertIn("grok", reg.pickable())
        self.assertNotIn("kimi", reg.pickable())

    def test_check_again_reports_key_rejected_then_ready_after_the_fix(self):
        self.write_secrets(XAI_API_KEY=PLACEHOLDER)
        reg = self.registry()
        self.stub.reply = (401, "application/json", b"{}")
        bad = reg.check("grok")
        self.assertEqual((bad["status"], bad["detail"]), ("Error", "Grok rejected the key"))
        self.assertNotIn("grok", reg.pickable())                          # an errored provider is not offered
        self.assertEqual(self.entry("grok", reg)["status"], "Error")      # and the list remembers it
        self.stub.reply = (200, "application/json", b'{"data":[]}')
        self.assertEqual(reg.check("grok")["status"], "Ready")
        self.assertIn("grok", reg.pickable())

    def test_check_again_says_no_network_in_plain_words(self):
        dead = Stub()
        self.cfg["brains"]["grok"]["base_url"] = dead.url
        dead.close()
        self.write_secrets(XAI_API_KEY=PLACEHOLDER)
        out = self.registry().check("grok")
        self.assertEqual(out["status"], "Error")
        self.assertIn("no network", out["detail"])

    def test_switched_off_and_unknown_ids(self):
        self.write_secrets(XAI_API_KEY=PLACEHOLDER)
        self.cfg["brains"]["grok"]["enabled"] = False
        self.assertEqual(self.entry("grok")["status"], "Not set up")
        self.assertIsNone(self.registry().check("nope"))

    def test_codex_direct_needs_an_endpoint_and_claude_needs_the_cli(self):
        self.write_secrets(CODEX_DIRECT_API_KEY=PLACEHOLDER)
        self.assertEqual(self.entry("codex_direct")["status"], "Not set up")
        self.cfg["brains"]["codex_direct"] = {"enabled": True, "base_url": self.stub.url, "model": "m"}
        self.assertEqual(self.entry("codex_direct")["status"], "Ready")
        self.assertEqual(self.entry("claude")["status"], "Not set up")     # PATH is empty: no CLI here

    def test_sync_brains_adds_ready_providers_to_a_running_service_and_never_removes(self):
        self.write_secrets(XAI_API_KEY=PLACEHOLDER)
        live = {"gemini": object()}
        added = self.registry().sync_brains(live)
        self.assertEqual(added, ["grok"])
        self.assertEqual(set(live), {"gemini", "grok"})
        self.assertEqual(self.registry().sync_brains(live), [])
        self.write_secrets()                                               # the key goes away
        self.registry().sync_brains(live)
        self.assertIn("grok", live)

    def test_the_last_good_brain_is_kept_with_a_warning_never_a_silent_switch(self):
        self.write_secrets(XAI_API_KEY=PLACEHOLDER, MOONSHOT_API_KEY=PLACEHOLDER)
        reg = self.registry()
        first = reg.resolve("wren", "grok", "gemini")
        self.assertEqual((first["brain"], first["warning"]), ("grok", None))
        self.write_secrets(MOONSHOT_API_KEY=PLACEHOLDER)                   # Grok goes Not set up
        same = reg.resolve("wren", "grok", "gemini")
        # grok was the last good, and it is no longer ready; nothing else was ever good for this bot:
        self.assertIsNone(same["brain"])
        self.assertIn("not ready", same["warning"])
        # a bot that moved from kimi to grok keeps kimi while grok is down
        reg.resolve("pip", "kimi", "gemini")
        down = reg.resolve("pip", "grok", "gemini")
        self.assertEqual(down["brain"], "kimi")
        self.assertIn("Still using Kimi", down["warning"])
        self.assertIn("Grok", down["warning"])
        self.write_secrets(XAI_API_KEY=PLACEHOLDER, MOONSHOT_API_KEY=PLACEHOLDER)
        back = reg.resolve("pip", "grok", "gemini")
        self.assertEqual((back["brain"], back["warning"]), ("grok", None))

    def test_a_provider_that_goes_down_by_ping_keeps_the_bot_on_its_last_good(self):
        self.write_secrets(XAI_API_KEY=PLACEHOLDER, MOONSHOT_API_KEY=PLACEHOLDER)
        reg = self.registry()
        reg.resolve("pip", "kimi", "gemini")
        reg.resolve("pip", "grok", "gemini")                                # both good in turn; last_good = grok
        self.stub.reply = (401, "application/json", b"{}")
        reg.check("grok")
        reg.resolve("pip", "kimi", "gemini")
        down = reg.resolve("pip", "grok", "gemini")                         # kimi errors too (same stub)
        reg.check("kimi")
        self.assertIsNone(reg.resolve("pip", "grok", "gemini")["brain"])
        self.assertTrue(reg.resolve("pip", "grok", "gemini")["warning"])


# ---------------------------------------------------------------- token counting across providers

class TokenCountingTests(unittest.TestCase):
    @linux_only("the stand-in claude CLI is a #!/usr/bin/env python3 script, which Windows cannot run directly")
    def test_every_provider_s_turns_are_counted_in_its_own_bucket_and_the_total(self):
        stub = Stub()
        self.addCleanup(stub.close)
        ledger = UsageLedger(Path(tempfile.mkdtemp()) / "usage.json")
        counts = {}
        stub.chat_ok("one two", usage=(10, 5))
        for name, cls, key in (("grok", GrokBrain, "XAI_API_KEY"), ("kimi", KimiBrain, "MOONSHOT_API_KEY")):
            brain = cls(name, {"base_url": stub.url, "model": "m"}, secrets_with(**{key: PLACEHOLDER}))
            _, done = run(brain)
            ledger.record(session_id="s", turn_id=f"t-{name}", brain=name, model=done.model, usage=done.usage)
            counts[name] = done.usage.total_tokens
        stub.sse({"type": "response.output_text.delta", "delta": "x"},
                 {"type": "response.completed", "response": {"usage": {"input_tokens": 30, "output_tokens": 6}}})
        brain = CodexDirectBrain("codex_direct", {"base_url": stub.url}, secrets_with(CODEX_DIRECT_API_KEY=PLACEHOLDER))
        _, done = run(brain)
        ledger.record(session_id="s", turn_id="t-codex", brain="codex_direct", model=done.model, usage=done.usage)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TOLKIENAI_HOME": tmp}):
            cli_dir = Path(tmp)
            fake = cli_dir / "claude"
            fake.write_text(FAKE_CLI)
            fake.chmod(0o755)
            (cli_dir / "auth").write_text("claude.ai")
            _, done = run(ClaudeCLIBrain("claude", {"claude_bin": str(fake)}))
            ledger.record(session_id="s", turn_id="t-claude", brain="claude", model=done.model, usage=done.usage)
        sdk_brain = ClaudeAgentBrain("claude_agent", {}, secrets_with(ANTHROPIC_API_KEY=PLACEHOLDER), sdk=fake_sdk())
        _, done = run(sdk_brain)
        ledger.record(session_id="s", turn_id="t-agent", brain="claude_agent", model=done.model, usage=done.usage)
        data = ledger._load()
        brains = data["all_time"]["brains"]
        self.assertEqual(set(brains), {"grok", "kimi", "codex_direct", "claude", "claude_agent"})
        self.assertEqual(brains["grok"]["total_tokens"], 15)
        self.assertEqual(brains["kimi"]["total_tokens"], 15)
        self.assertEqual(brains["codex_direct"]["total_tokens"], 36)
        self.assertEqual(brains["claude"]["total_tokens"], 110)
        self.assertEqual(brains["claude_agent"]["total_tokens"], 11)
        self.assertEqual(data["all_time"]["total"]["total_tokens"], 15 + 15 + 36 + 110 + 11)
        self.assertEqual(data["all_time"]["total"]["turns_usage_unknown"], 0)

    def test_a_provider_that_reports_no_usage_is_counted_as_unknown_not_invented(self):
        stub = Stub()
        self.addCleanup(stub.close)
        stub.sse({"choices": [{"delta": {"content": "hey"}, "finish_reason": "stop"}]})
        brain = GrokBrain("grok", {"base_url": stub.url}, secrets_with(XAI_API_KEY=PLACEHOLDER))
        _, done = run(brain)
        self.assertFalse(done.usage.known)
        ledger = UsageLedger(Path(tempfile.mkdtemp()) / "usage.json")
        ledger.record(session_id="s", turn_id="t", brain="grok", model="m", usage=done.usage)
        total = ledger._load()["all_time"]["total"]
        self.assertEqual((total["turns"], total["total_tokens"], total["turns_usage_unknown"]), (1, 0, 1))


# ---------------------------------------------------------------- the status API, through the real web app

class ProviderRoutesTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(["ok"])
        self.rig.pair("laptop browser")
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.secrets_path = self.rig.dir / "no-secrets.env"           # the agent's secrets path: read fresh per call
        for pid in ("grok", "kimi"):
            self.rig.agent.cfg.setdefault("brains", {})[pid] = {"enabled": True, "kind": "standard", "base_url": self.stub.url}
        patcher = mock.patch.dict(os.environ, {"TOLKIENAI_HOME": str(self.rig.dir / "home"), "PATH": "/nonexistent",
                                                  **home_env(self.rig.dir)})          # so no real CLI is ever found
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_secrets(self, **values):
        self.secrets_path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        self.secrets_path.chmod(0o600)

    def get(self, path, method="GET", body=None):
        answer = self.rig.call(method, path, body)
        return answer.status, answer.json()

    def test_the_routes_are_mounted_last_after_the_settings_routes(self):
        from tolkienai.web.plugin_routes import CORE_ROUTES
        from tolkienai.web.settings_routes import SETTINGS_ROUTES
        from tolkienai.web.provider_routes import PROVIDER_ROUTES
        table = [r for _, r in self.rig.app.router._table()]
        mine = [i for i, r in enumerate(table) if r in PROVIDER_ROUTES]
        theirs = [i for i, r in enumerate(table) if r in CORE_ROUTES + SETTINGS_ROUTES]
        self.assertTrue(mine and max(theirs) < min(mine))

    def test_list_check_and_pick_flow_with_no_restart(self):
        status, data = self.get("/api/v1/providers")
        self.assertEqual(status, 200)
        by_id = {p["id"]: p for p in data["providers"]}
        self.assertEqual(by_id["grok"]["status"], "Not set up")
        self.assertEqual(data["pickable"], [])
        self.write_secrets(XAI_API_KEY=PLACEHOLDER)
        self.stub.reply = (401, "application/json", b"{}")
        status, data = self.get("/api/v1/providers/grok/check", "POST")
        self.assertEqual((data["provider"]["status"], data["provider"]["detail"]), ("Error", "Grok rejected the key"))
        self.assertNotIn("grok", self.rig.agent.brains)                # an errored provider is not offered
        self.stub.reply = (200, "application/json", b'{"data":[]}')
        status, data = self.get("/api/v1/providers/check", "POST")
        self.assertEqual(data["now_available"], ["grok"])
        self.assertIn("grok", data["pickable"])
        self.assertIn("grok", self.rig.agent.brains)                   # live service can use it now
        self.assertNotIn(PLACEHOLDER, json.dumps(data))
        self.assertEqual(self.get("/api/v1/providers/grok")[1]["provider"]["status"], "Ready")
        self.assertEqual(self.get("/api/v1/providers/nope")[0], 404)

    def test_resolve_shows_the_last_good_brain_and_the_warning(self):
        self.write_secrets(XAI_API_KEY=PLACEHOLDER, MOONSHOT_API_KEY=PLACEHOLDER)
        self.rig.app.crew.add_bot(by="test-owner", name="Wren", role="writes")
        self.get("/api/v1/providers/check", "POST")                         # grok + kimi are live and pickable
        self.rig.app.crew.edit_bot("wren", {"brain": "kimi"}, by="test-owner")
        self.assertEqual(self.get("/api/v1/providers/resolve?bot=wren")[1]["resolution"]["brain"], "kimi")
        self.rig.app.crew.edit_bot("wren", {"brain": "grok"}, by="test-owner")
        self.assertEqual(self.get("/api/v1/providers/resolve?bot=wren")[1]["resolution"]["brain"], "grok")
        self.write_secrets(MOONSHOT_API_KEY=PLACEHOLDER)                    # Grok's key is removed
        out = self.get("/api/v1/providers/resolve?bot=wren")[1]["resolution"]
        self.assertEqual(out["brain"], "kimi")                              # grok is down; kimi is the last working brain it ran on
        self.assertIn("not ready", out["warning"])
        self.assertEqual(self.get("/api/v1/providers/resolve")[0], 400)

    def test_a_device_without_the_status_capability_is_refused(self):
        rig = Rig(["ok"])
        rig.pair("Phone", capabilities=["chat"])
        self.assertEqual(rig.call("GET", "/api/v1/providers").status, 403)


# ---------------------------------------------------------------- guardrails over the shipped files

SHIPPED = ["openai_compat.py", "codex_direct.py", "claude_cli.py", "claude_agent.py", "providers.py"]
ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- catalog: OpenAI-compatible providers
NEW_PROVIDERS = {          # id: (key_name, base_url, model)
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1", "gpt-5.5"),
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1", "~openai/gpt-sol-latest"),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com", "deepseek-flash"),
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "cerebras": ("CEREBRAS_API_KEY", "https://api.cerebras.ai/v1", "qwen-3.8-27b"),
    "muse": ("MODEL_API_KEY", "https://api.meta.ai/v1", "muse-spark-1.3"),
    "ollama": ("OLLAMA_API_KEY", "http://localhost:11434/v1", "gpt-oss:20b"),
}


class CatalogProvidersTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.secrets_path = self.dir / "secrets.env"
        self.cfg = json.loads((ROOT / "config.default.json").read_text())
        patcher = mock.patch.dict(os.environ, {"PATH": "/nonexistent", **home_env(self.dir)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def registry(self):
        return ProviderRegistry(self.cfg, lambda: Secrets(self.secrets_path), state_file=self.dir / "providers.json")

    def write_secrets(self, **values):
        self.secrets_path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        self.secrets_path.chmod(0o600)

    def test_generic_factory_builds_from_config_and_config_wins_over_the_catalog(self):
        brain = _FACTORIES["openai_compat"]("anything", {"base_url": "https://example.test/v1/", "key_name": "X_KEY",
                                                         "model": "m-1"}, secrets_with(X_KEY=PLACEHOLDER))
        self.assertEqual((brain.base_url, brain.key_name, brain.model), ("https://example.test/v1", "X_KEY", "m-1"))
        self.assertEqual(brain.status().state, "ready")
        over = _FACTORIES["groq"]("groq", {"model": "other-model", "base_url": "https://example.test/v1"}, secrets_with())
        self.assertEqual((over.model, over.base_url, over.key_name),
                         ("other-model", "https://example.test/v1", "GROQ_API_KEY"))

    def test_each_new_provider_resolves_with_its_catalog_values_and_a_setup_hint(self):
        for pid, (key, base, model) in NEW_PROVIDERS.items():
            c = CATALOG[pid]
            self.assertEqual((c["kind"], c["key_name"], c["base_url"], c["model"]), ("openai-compatible", key, base, model))
            self.assertIn(key, c["setup"])
            entry = self.registry().get(pid)
            self.assertEqual((entry["base_url"], entry["key_name"], entry["model"], entry["setup"]),
                             (base, key, model, c["setup"]))

    def test_config_entries_are_standard_enabled_unpriced_and_validate(self):
        from tolkienai.config import validate
        for pid in NEW_PROVIDERS:
            b = self.cfg["brains"][pid]
            self.assertEqual((b["enabled"], b["kind"], b["timeout_s"], b["label"], b["model"]),
                             (True, "standard", 30, CATALOG[pid]["label"], CATALOG[pid]["model"]))
            self.assertNotIn("pricing", b)
            self.assertNotIn("base_url", b)
            self.assertNotIn("key_name", b)
        validate(self.cfg)

    def test_build_brains_makes_every_enabled_new_provider_from_the_catalog(self):
        built = build_brains(self.cfg, secrets_with())
        for pid, (key, base, model) in NEW_PROVIDERS.items():
            self.assertEqual((built[pid].base_url, built[pid].key_name, built[pid].model), (base, key, model))
            self.assertEqual(built[pid].pricing, {})

    def test_without_a_key_every_new_provider_is_not_set_up_and_never_ready(self):
        reg = self.registry()
        for pid, (key, _, _) in NEW_PROVIDERS.items():
            e = reg.get(pid)
            self.assertEqual((e["state"], e["status"]), ("not_set_up", "Not set up"), pid)
            self.assertIn(key, e["owner_action"])
            self.assertNotIn(pid, reg.pickable())

    def test_with_a_fake_key_it_is_ready_and_a_ping_spends_nothing(self):
        self.write_secrets(**{key: PLACEHOLDER for key, _, _ in NEW_PROVIDERS.values()})
        reg = self.registry()
        for pid in NEW_PROVIDERS:
            self.assertEqual(reg.get(pid)["state"], "ready", pid)
        seen = []

        def opener(request, timeout=0):
            seen.append((request.get_method(), request.full_url))
            return mock.MagicMock()
        reg.opener = opener
        reg.check("deepseek")
        self.assertEqual(seen, [("GET", "https://api.deepseek.com/models")])      # a free model-list call only

    def test_loopback_http_is_accepted_and_other_http_is_refused(self):
        for ok in ("http://localhost:11434/v1", "http://127.0.0.1:1234/v1", "http://[::1]:11434/v1"):
            self.assertEqual(base_url_problem(ok), "", ok)
        for bad in ("http://example.com/v1", "http://192.168.1.5:11434/v1", "http://localhost.evil.test/v1"):
            self.assertNotEqual(base_url_problem(bad), "", bad)
        brain = _FACTORIES["ollama"]("ollama", {"base_url": "http://example.com/v1"}, secrets_with(OLLAMA_API_KEY="ollama"))
        self.assertEqual(brain.status().state, "unavailable")
        local = _FACTORIES["ollama"]("ollama", {}, secrets_with(OLLAMA_API_KEY="ollama"))
        self.assertEqual(local.status().state, "ready")


class CustomProviderTests(unittest.TestCase):
    """Any model from any provider: a config entry with a base_url is an OpenAI-compatible
    brain even when its id is in no catalog. The catalog is a convenience list, not a limit."""

    CUSTOM = {"enabled": True, "kind": "standard", "label": "Acme",
              "base_url": "https://acme.test/v1", "key_name": "ACME_API_KEY",
              "model": "acme-1", "timeout_s": 30}

    def test_factory_for_prefers_a_registered_plug(self):
        self.assertIs(factory_for("grok", {"base_url": "https://example.test/v1"}), GrokBrain)
        self.assertIs(factory_for("kimi", {"base_url": "https://example.test/v1"}), KimiBrain)

    def test_factory_for_falls_back_to_the_generic_adapter_for_any_base_url(self):
        self.assertIs(factory_for("acme", {"base_url": "https://acme.test/v1"}),
                      _FACTORIES["openai_compat"])

    def test_factory_for_returns_none_without_a_base_url(self):
        self.assertIsNone(factory_for("acme", {}))
        self.assertIsNone(factory_for("acme", {"base_url": ""}))
        self.assertIsNone(factory_for("acme", {"model": "acme-1"}))

    def test_build_brains_builds_a_custom_provider_from_config(self):
        brains = build_brains({"brains": {"acme": dict(self.CUSTOM)}}, secrets_with())
        self.assertIn("acme", brains)
        brain = brains["acme"]
        self.assertIsInstance(brain, OpenAICompatBrain)
        self.assertEqual(brain.base_url, "https://acme.test/v1")
        self.assertEqual(brain.model, "acme-1")
        self.assertEqual(brain.key_name, "ACME_API_KEY")

    def test_build_brains_skips_a_custom_provider_without_a_base_url(self):
        cfg = {"brains": {"acme": {"enabled": True, "kind": "standard", "model": "acme-1"}}}
        self.assertNotIn("acme", build_brains(cfg, secrets_with()))

    def test_registry_lists_and_builds_a_custom_provider(self):
        folder = Path(tempfile.mkdtemp())
        cfg = {"brains": {"acme": dict(self.CUSTOM)}}
        reg = ProviderRegistry(cfg, lambda: secrets_with(), state_file=folder / "providers.json")
        self.assertIn("acme", reg.ids())
        self.assertIsInstance(reg.brain("acme"), OpenAICompatBrain)
        entry = reg.get("acme")
        self.assertEqual(entry["kind"], "custom")
        self.assertEqual((entry["status"], entry["state"]), ("Not set up", "not_set_up"))
        self.assertIn("ACME_API_KEY", entry["owner_action"])
        reg2 = ProviderRegistry(cfg, lambda: secrets_with(ACME_API_KEY=PLACEHOLDER),
                                state_file=folder / "providers.json")
        self.assertEqual(reg2.get("acme")["status"], "Ready")
        self.assertIn("acme", reg2.pickable())

    def test_a_custom_provider_without_a_key_name_says_so_plainly(self):
        brain = _FACTORIES["openai_compat"]("acme", {"base_url": "https://acme.test/v1", "model": "acme-1"},
                                            secrets_with())
        st = brain.status()
        self.assertEqual(st.state, "unavailable")
        self.assertIn("key_name", st.owner_action)

    def test_secrets_display_path_shows_tilde_instead_of_the_username(self):
        home = Path(tempfile.mkdtemp())
        folder = home / ".tolkienai"
        folder.mkdir()
        path = folder / "secrets.env"
        path.write_text("ACME_API_KEY=<redacted>\n")
        path.chmod(0o600)
        try:
            with mock.patch.dict(os.environ, {**home_env(home)}):
                self.assertEqual(Secrets(path).display_path, "~/.tolkienai/secrets.env")
        finally:
            shutil.rmtree(home, ignore_errors=True)

    def test_the_missing_key_hint_shows_tilde_not_the_resolved_home(self):
        home = Path(tempfile.mkdtemp())
        folder = home / ".tolkienai"
        folder.mkdir()
        path = folder / "secrets.env"
        path.write_text("")
        path.chmod(0o600)
        try:
            with mock.patch.dict(os.environ, {**home_env(home)}):
                brain = _FACTORIES["openai_compat"]("acme", dict(self.CUSTOM), Secrets(path))
                st = brain.status()
        finally:
            shutil.rmtree(home, ignore_errors=True)
        self.assertEqual(st.state, "sign_in_required")
        self.assertIn("~/.tolkienai/secrets.env", st.owner_action)
        self.assertNotIn(str(home), st.owner_action)


class GuardrailTests(unittest.TestCase):
    def sources(self):
        return {name: (ROOT / "tolkienai" / "brains" / name).read_text() for name in SHIPPED} | {
            "provider_routes.py": (ROOT / "tolkienai" / "web" / "provider_routes.py").read_text()}

    def test_no_key_like_strings_in_the_shipped_files(self):
        pattern = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|xai-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|Bearer [A-Za-z0-9]{20,})")
        for name, text in self.sources().items():
            self.assertIsNone(pattern.search(text), name)

    def test_provider_hosts_appear_only_as_configuration_strings(self):
        text = self.sources()["openai_compat.py"] + self.sources()["providers.py"]
        for host in ("api.x.ai", "api.moonshot.ai"):
            for line in text.splitlines():
                if host in line:
                    self.assertTrue("base_url" in line or "default_base_url" in line, line)

    def test_the_old_flat_ban_is_not_restated_and_the_sdk_brand_rule_holds(self):
        for name, text in self.sources().items():
            self.assertNotRegex(text.lower(), r"can never be a brain|never be a brain")
            for line in text.splitlines():
                if "Claude Code" in line:
                    self.assertTrue("never" in line.lower() or "Anthropic's Claude Code CLI" in line
                                    or "Install" in line, f"{name}: {line}")

    def test_the_agent_core_files_are_not_touched_by_this_slice(self):
        import subprocess
        changed = subprocess.run(["git", "diff", "--name-only", "main...HEAD"], cwd=ROOT, capture_output=True,
                                 text=True).stdout.split()
        allowed = ("tolkienai/brains/", "tolkienai/web/provider_routes.py", "tolkienai/web/plugin_routes.py",
                   "tests/test_providers.py", "tolkienai/secrets.py",  # display_path lives in secrets.py
                   "config.default.json", "tests/test_slice0.py")     # the catalog slice adds config entries
        for path in changed:
            self.assertTrue(path.startswith(allowed), path)
        # gemini.py was in this list until the open-provider follow-up, which changes two display strings
        # there (.path -> .display_path) and nothing else; the behaviour guard below still stands.
        for path in ("tolkienai/agent.py", "tolkienai/brains/base.py",
                     "tolkienai/brains/chatgpt_codex.py", "tolkienai/web/app.py"):
            self.assertNotIn(path, changed)


if __name__ == "__main__":
    unittest.main()
