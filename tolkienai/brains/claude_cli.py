"""Claude brain, chat-only — the owner's own Pro/Max subscription through Anthropic's own CLI.

Same shape as the ChatGPT/Codex brain: TolkienAI runs the official `claude` CLI as a subprocess, on
the owner's own machine, signed in by the owner (`claude auth login`, Anthropic's own flow). TolkienAI
never sees, stores or copies the sign-in, and one person's subscription never powers another's
TolkienAI. The subprocess gets a clean environment with no ANTHROPIC_API_KEY (an API key would switch
the CLI to per-token billing); the API-key route is the separate Claude Agent brain.

Boxed in for chat: no built-in tools, no slash commands/skills, no MCP servers, nothing saved between
turns, run in an empty scratch folder. Each turn is one `claude -p --output-format stream-json` run.
User-facing name: "Claude" / "Powered by Claude" — never "Claude Code" (branding rule).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Iterator

from .. import hostos, paths
from .base import Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, Usage
from .claude_errors import AUTH, CLI_BROKEN, POOL_EXHAUSTED, TRANSIENT, UNKNOWN, classify_cli_text

log = logging.getLogger(__name__)

LOGIN_HINT = "Run on this machine:  claude auth login   (sign in with your own Claude Pro/Max account)"
INSTALL_HINT = "Install Anthropic's Claude Code CLI on this machine, then run: claude auth login"
DEFAULT_PER_RUN_USD = 1.00   # the router's per-run cap, enforced by the CLI itself (see --max-budget-usd)


class ClaudeCLIBrain(Brain):
    def __init__(self, name: str, cfg: dict, secrets=None):
        super().__init__(name, cfg)
        self._secrets = secrets

    def _redact(self, text: str) -> str:
        return self._secrets.redact(text) if self._secrets is not None else text

    def binary(self) -> str | None:
        configured = self.cfg.get("claude_bin")
        if configured:
            path = Path(configured).expanduser()
            return str(path) if path.is_file() and os.access(path, os.X_OK) else None
        return shutil.which("claude", path=self._env()["PATH"])

    def _env(self) -> dict[str, str]:
        """A clean environment: HOME (where the CLI keeps its own sign-in), no API keys, no secrets."""
        home = Path.home()
        if hostos.IS_WINDOWS:
            return {**hostos.clean_env(str(home / ".local" / "bin"), os.path.join(os.environ.get("APPDATA", ""), "npm")),
                    "HOME": str(home), "TERM": "dumb", "NO_COLOR": "1"}
        return {"PATH": f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
                "LANG": os.environ.get("LANG", "C.UTF-8"), "TERM": "dumb", "NO_COLOR": "1"}

    def login_state(self, runner=subprocess.run) -> tuple[bool, str]:
        """(signed in with a Claude subscription?, one plain line). Never echoes the account."""
        binary = self.binary()
        if not binary:
            return False, "Claude CLI not installed"
        try:
            proc = runner([binary, "auth", "status"], env=self._env(), capture_output=True, text=True,
                          timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"could not run the Claude CLI ({exc.__class__.__name__})"
        try:
            info = json.loads(proc.stdout)
        except (json.JSONDecodeError, TypeError):
            return False, "not signed in to Claude"
        if not info.get("loggedIn"):
            return False, "not signed in to Claude"
        method = str(info.get("authMethod") or "")
        if method != "claude.ai":
            return False, f"signed in by {method or 'an unknown method'}, which is not the Pro/Max subscription route"
        return True, "signed in with a Claude subscription"

    def status(self) -> BrainStatus:
        if not self.binary():
            return BrainStatus("unavailable", "Anthropic's Claude CLI is not installed.", INSTALL_HINT)
        ok, line = self.login_state()
        if ok:
            return BrainStatus("ready", f"{line}; model {self.model}")
        return BrainStatus("sign_in_required", line[0].upper() + line[1:] + ".", LOGIN_HINT)

    @staticmethod
    def render_prompt(messages: list[Message]) -> str:
        if len(messages) == 1:
            return messages[0].text
        lines = ["Conversation so far (oldest first):", ""]
        for m in messages[:-1]:
            lines.append(("OWNER: " if m.role == "user" else "TOLKIENAI: ") + m.text)
            lines.append("")
        lines += ["Reply to the owner's newest message below. Reply with the answer only.", "", messages[-1].text]
        return "\n".join(lines)

    def command(self, binary: str, system: str) -> list[str]:
        from .chatgpt_codex import ChatGPTCodexBrain
        rules, _ = ChatGPTCodexBrain.split_system(system)
        per_run = float((self.cfg.get("caps") or {}).get("per_run_usd", DEFAULT_PER_RUN_USD))
        cmd = [binary, "-p", "--output-format", "stream-json", "--verbose",
               "--tools", "", "--disable-slash-commands", "--strict-mcp-config",
               "--no-session-persistence", "--permission-mode", "dontAsk",
               "--max-budget-usd", f"{per_run:.2f}",
               "--system-prompt", (rules + "\n\n" if rules else "")
               + "You are answering in a chat. Do not use tools; answer directly in plain text."]
        if self.cfg.get("model"):
            cmd += ["--model", self.cfg["model"]]
        return cmd

    def send(self, messages: list[Message], system: str, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        # No native reasoning/effort flag on this CLI route -- Agent.turn() already gates the turn
        # itself (this brain never offers tools, so only the system-prompt line applies here).
        st = self.status()
        if st.state != "ready":
            error = BrainNotReady(st.detail, st.owner_action)
            error.error_class = AUTH if st.state == "sign_in_required" else CLI_BROKEN
            raise error
        from .chatgpt_codex import ChatGPTCodexBrain
        scratch = paths.ensure_private_dir(paths.state_dir() / "claude-scratch")
        timeout = float(self.cfg.get("timeout_s", 300))
        try:
            proc = subprocess.Popen(self.command(self.binary(), system), env=self._env(), cwd=str(scratch),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace")
        except OSError as exc:
            error = BrainError(f"Could not start the Claude CLI: {exc}", before_output=True)
            error.error_class = CLI_BROKEN
            raise error from None
        timed_out = threading.Event()

        def _kill() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(timeout, _kill)
        timer.start()
        texts: list[str] = []
        usage = Usage(known=False)
        model = self.cfg.get("model") or "claude-default"
        result_text = ""
        failure = ""
        failure_subtype = ""
        total_cost = None
        try:
            _, notes = ChatGPTCodexBrain.split_system(system)
            proc.stdin.write((notes + "\n\n" if notes else "") + self.render_prompt(messages))
            proc.stdin.close()
            for line in proc.stdout:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = event.get("type")
                if kind == "assistant":
                    msg = event.get("message") or {}
                    model = msg.get("model") or model
                    for block in msg.get("content") or []:
                        if block.get("type") == "text" and block.get("text"):
                            piece = block["text"] if not texts else "\n\n" + block["text"]
                            texts.append(piece)
                            yield Delta(piece)
                elif kind == "result":
                    usage = self._usage(event.get("usage"))
                    result_text = str(event.get("result") or "")
                    failure_subtype = str(event.get("subtype") or "")
                    if event.get("total_cost_usd") is not None:
                        try:
                            total_cost = float(event["total_cost_usd"])
                        except (TypeError, ValueError):
                            total_cost = None
                    if event.get("is_error"):
                        failure = result_text or failure_subtype or "turn failed"
            proc.wait()
        except BrokenPipeError:
            proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdin, proc.stdout):
                try:
                    stream.close()
                except OSError:
                    pass
        if timed_out.is_set():
            error = BrainError(f"Claude brain timed out after {int(timeout)}s.", before_output=not texts)
            error.error_class = TRANSIENT
            raise error
        if failure or (proc.returncode != 0 and not texts):
            message = self._redact(failure or f"Claude CLI exited with code {proc.returncode}")[:400]
            error_class = classify_cli_text(message, failure_subtype)
            if error_class == POOL_EXHAUSTED:
                # First-seen evidence for the pool patterns (spec §3): the
                # router logs the full text once per outage; keep it here too.
                log.warning("claude_cli_pool_exhausted", extra={"error": self._redact(failure)[:2000]})
            if "401" in message or "login" in message.lower() or "auth" in message.lower():
                error = BrainNotReady(f"Claude sign-in was rejected: {message}", LOGIN_HINT,
                                      before_output=not texts)
                error.error_class = error_class
                error.full_error = self._redact(failure)[:2000]
                raise error
            error = BrainError(f"Claude brain error: {message}", before_output=not texts)
            error.error_class = error_class
            error.full_error = self._redact(failure)[:2000]
            raise error
        if not texts and result_text:
            texts.append(result_text)
            yield Delta(result_text)
        if not texts:
            raise BrainError("Claude brain returned no text.")
        if total_cost is not None:
            usage = Usage(usage.input_tokens, usage.output_tokens, usage.total_tokens, usage.known,
                          {**usage.details, "total_cost_usd": total_cost})
        yield Completed(text="".join(texts), usage=usage, model=model, status="complete")

    @staticmethod
    def _usage(raw: dict | None) -> Usage:
        if not raw or "input_tokens" not in raw or "output_tokens" not in raw:
            return Usage(known=False)
        cached = int(raw.get("cache_read_input_tokens", 0)) + int(raw.get("cache_creation_input_tokens", 0))
        inp, out = int(raw["input_tokens"]) + cached, int(raw["output_tokens"])
        return Usage(input_tokens=inp, output_tokens=out, total_tokens=inp + out, known=True,
                     details={"cached_input_tokens": cached})
