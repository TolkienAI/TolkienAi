"""Claude Agent brain — Anthropic's Agent SDK, with TolkienAI's tools and its approval gate.

Route: an Anthropic API key (ANTHROPIC_API_KEY in secrets.env — a Console key, e.g. from an org linked
to a Max account, which draws on the Max API credit first). Same one-person rule as every Claude route.
The chat-only subscription route is the separate CLI brain (`claude_cli.py`).

Tools: each ToolSpec becomes an SDK custom tool (`@tool`, one in-process MCP server). The SDK's own
built-in tools stay off (`allowed_tools` lists only ours). A PreToolUse hook sends every tool use to the
`bridge` — TolkienAI's own gate — which decides allow/deny BEFORE the tool runs; the tool body then runs
through the same bridge. No bridge, no tools: the brain is chat-only, never ungated.

The SDK is imported lazily, so TolkienAI runs without it; without it this brain is "unavailable".
Subscription-through-the-SDK is NOT implemented: the one reference for it (Hermes' official plugin
`claude-subscription-directsdk`) is not installed here, so that mechanism is unread (see the report).
User-facing name: "Claude Agent" / "Powered by Claude" — never "Claude Code".
"""

from __future__ import annotations

import asyncio
import importlib
import queue
import threading
from typing import Any, Callable, Iterator, Protocol

from .base import (Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, ToolSpec, Usage)
from .claude_cli import ClaudeCLIBrain

KEY_NAME = "ANTHROPIC_API_KEY"
SERVER = "tolkienai"


class ToolBridge(Protocol):
    def decide(self, name: str, args: dict) -> tuple[bool, str]: ...    # the approval gate: (allowed?, reason)
    def run(self, name: str, args: dict) -> dict: ...                   # runs an allowed tool, returns its result


class ClaudeAgentBrain(Brain):
    supports_tools = True

    def __init__(self, name: str, cfg: dict, secrets, sdk: Any = None):
        super().__init__(name, cfg)
        self._secrets = secrets
        self._sdk = sdk
        self.bridge: ToolBridge | None = None   # set by whatever owns the tool gate

    def _load_sdk(self):
        if self._sdk is None:
            try:
                self._sdk = importlib.import_module("claude_agent_sdk")
            except ImportError:
                return None
        return self._sdk

    def status(self) -> BrainStatus:
        if str(self.cfg.get("auth") or "api_key") != "api_key":
            return BrainStatus("unavailable", "Only the API-key route is built for the Claude Agent brain; "
                               "the subscription route is the Claude (CLI) brain.", "Set auth to api_key.")
        if self._load_sdk() is None:
            return BrainStatus("unavailable", "The Claude Agent SDK is not installed.",
                               "Install it: pip install claude-agent-sdk (Python 3.10+).")
        if not self._secrets.has(KEY_NAME):
            why = self._secrets.problem or f"{KEY_NAME} is not in the secrets file"
            return BrainStatus("sign_in_required", why, f"Add {KEY_NAME}=... to {self._secrets.display_path} (mode 600).")
        return BrainStatus("ready", f"key present; model {self.model}")

    # -- the pieces the SDK needs (pure: testable with a fake SDK) -----------
    def make_hook(self) -> Callable:
        """The PreToolUse hook: our tools go to the gate; anything else (a built-in) is denied outright."""
        async def pre_tool_use(input_data, tool_use_id, context):
            name = str(input_data.get("tool_name", ""))
            args = input_data.get("tool_input") or {}
            prefix = f"mcp__{SERVER}__"
            allowed, reason = False, "TolkienAI does not offer that tool"
            if name.startswith(prefix) and self.bridge is not None:
                allowed, reason = await asyncio.to_thread(self.bridge.decide, name[len(prefix):], dict(args))
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                           "permissionDecision": "allow" if allowed else "deny",
                                           "permissionDecisionReason": reason or ("approved" if allowed else "refused")}}
        return pre_tool_use

    def make_server(self, sdk, tools: list[ToolSpec]):
        sdk_tools = []
        for spec in tools:
            def make(spec=spec):
                @sdk.tool(spec.name, spec.description, spec.parameters)
                async def handler(args):
                    result = await asyncio.to_thread(self.bridge.run, spec.name, dict(args))
                    import json
                    return {"content": [{"type": "text", "text": json.dumps(result)}]}
                return handler
            sdk_tools.append(make())
        return sdk.create_sdk_mcp_server(name=SERVER, version="1.0.0", tools=sdk_tools)

    def build_options(self, sdk, system: str, tools: list[ToolSpec] | None):
        env = {KEY_NAME: self._secrets.get(KEY_NAME)}
        kwargs: dict = {"system_prompt": system or None, "env": env, "max_turns": int(self.cfg.get("max_turns", 8)),
                        "permission_mode": "default", "allowed_tools": []}
        if self.cfg.get("model"):
            kwargs["model"] = self.cfg["model"]
        if self.cfg.get("claude_bin"):
            kwargs["cli_path"] = self.cfg["claude_bin"]
        if tools and self.bridge is not None:
            kwargs["mcp_servers"] = {SERVER: self.make_server(sdk, tools)}
            kwargs["allowed_tools"] = [f"mcp__{SERVER}__{t.name}" for t in tools]
            kwargs["hooks"] = {"PreToolUse": [sdk.HookMatcher(matcher=None, hooks=[self.make_hook()])]}
        return sdk.ClaudeAgentOptions(**kwargs)

    # -- one turn --------------------------------------------------------------
    def send(self, messages: list[Message], system: str, tools: list[ToolSpec] | None = None, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        # No native reasoning/effort parameter on this route (checked: build_options() below sets none) --
        # Agent.turn() already gates the turn itself (tool-round budget, system-prompt line).
        st = self.status()
        if st.state != "ready":
            raise BrainNotReady(st.detail, st.owner_action)
        sdk = self._load_sdk()
        options = self.build_options(sdk, system, tools)
        prompt = ClaudeCLIBrain.render_prompt([m for m in messages if m.role in ("user", "assistant")])
        events: queue.Queue = queue.Queue()

        async def run():
            try:
                async with sdk.ClaudeSDKClient(options=options) as client:
                    await client.query(prompt)
                    async for msg in client.receive_response():
                        events.put(("msg", msg))
            except Exception as exc:  # reported in plain words below
                events.put(("err", exc))
            finally:
                events.put(("end", None))

        threading.Thread(target=lambda: asyncio.run(run()), daemon=True).start()
        texts: list[str] = []
        usage, model, failure = Usage(known=False), self.cfg.get("model") or "claude-default", ""
        while True:
            kind, item = events.get()
            if kind == "end":
                break
            if kind == "err":
                failure = self._secrets.redact(str(item))[:300]
                continue
            name = type(item).__name__
            if name == "AssistantMessage":
                model = getattr(item, "model", None) or model
                for block in getattr(item, "content", []) or []:
                    text = getattr(block, "text", None)
                    if text and type(block).__name__ == "TextBlock":
                        texts.append(text)
                        yield Delta(text)
            elif name == "ResultMessage":
                usage = self._usage(getattr(item, "usage", None))
                if getattr(item, "is_error", False):
                    failure = str(getattr(item, "result", "") or "the turn failed")[:300]
        if failure:
            if "401" in failure or "authentication" in failure.lower() or "api key" in failure.lower():
                raise BrainNotReady(f"Anthropic rejected the key: {failure}", f"Check {KEY_NAME} in {self._secrets.display_path}.",
                                    before_output=not texts)
            raise BrainError(f"Claude Agent error: {failure}", before_output=not texts)
        if not texts:
            raise BrainError("Claude Agent returned no text.")
        yield Completed(text="".join(texts), usage=usage, model=model, status="complete")

    @staticmethod
    def _usage(raw: dict | None) -> Usage:
        if not raw or "input_tokens" not in raw or "output_tokens" not in raw:
            return Usage(known=False)
        cached = int(raw.get("cache_read_input_tokens", 0)) + int(raw.get("cache_creation_input_tokens", 0))
        inp, out = int(raw["input_tokens"]) + cached, int(raw["output_tokens"])
        return Usage(input_tokens=inp, output_tokens=out, total_tokens=inp + out, known=True,
                     details={"cached_input_tokens": cached})
