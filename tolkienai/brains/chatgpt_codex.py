"""ChatGPT brain — the owner's existing subscription, through the official Codex CLI.

Route chosen: TolkienAI runs OpenAI's
own Codex CLI (Apache-2.0) as a subprocess. The CLI does the "Sign in with
ChatGPT" login itself, in its own folder (~/.tolkienai/codex-home), and
refreshes its own tokens. TolkienAI never sees, stores, copies or rotates an
OpenAI credential, and never talks to the billed OpenAI API:

* the brain refuses to run unless `codex login status` says "ChatGPT";
* the CLI is told to accept ChatGPT sign-in only;
* no OPENAI_API_KEY (or any other secret) is passed into the subprocess.

The CLI is a coding agent by nature, so it is boxed in for chat use: its
shell, web, plugin, app, browser and computer-use features are switched off,
its sandbox is read-only, it runs in an empty scratch folder, and nothing is
saved between calls. Each turn is one `codex exec --json` run; the reply
arrives as whole messages (the CLI's JSON mode does not stream word by word).
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Iterator

from .. import hostos, paths
from .base import Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, Usage

# Agent features the chat brain has no business using.
DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "unified_exec_tty", "shell_snapshot", "sleep_tool",
    "plugins", "remote_plugin", "plugin_discovery_prefetch", "plugin_sharing", "apps",
    "browser_use", "browser_use_external", "browser_use_full_cdp_access", "computer_use",
    "image_generation", "view_image", "skill_search", "skill_mcp_dependency_install",
    "tool_suggest", "multi_agent", "goals", "hooks", "worktrees", "workspace_dependencies",
    "daemon_auto_start",
)

LOGIN_HINT = "Run on the machine running the service:  tolkienai login chatgpt   (one-time 'Sign in with ChatGPT')"


class ChatGPTCodexBrain(Brain):
    def __init__(self, name: str, cfg: dict, secrets=None):
        super().__init__(name, cfg)

    # -- locating and running the CLI ------------------------------------

    def binary(self) -> str | None:
        configured = self.cfg.get("codex_bin")
        if configured:
            path = Path(configured).expanduser()
            return str(path) if path.is_file() and os.access(path, os.X_OK) else None
        pattern = str(paths.codex_tools_dir() / "node_modules" / "@openai" / "codex-linux-*"
                      / "vendor" / "*" / "bin" / "codex")
        for candidate in sorted(glob.glob(pattern)):
            if os.access(candidate, os.X_OK):
                return candidate
        return None

    def _env(self) -> dict[str, str]:
        """A clean environment: no API keys, no secrets, its own sign-in folder."""
        home = paths.ensure_private_dir(paths.codex_home())
        if hostos.IS_WINDOWS:
            return {**hostos.clean_env(os.path.join(os.environ.get("APPDATA", ""), "npm")), "HOME": str(Path.home()),
                    "CODEX_HOME": str(home), "TERM": "dumb", "NO_COLOR": "1"}
        return {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(Path.home()),
            "CODEX_HOME": str(home),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "TERM": "dumb",
            "NO_COLOR": "1",
        }

    def _base_overrides(self) -> list[str]:
        return ["-c", 'forced_login_method="chatgpt"', "-c", 'cli_auth_credentials_store="file"']

    def login_state(self) -> tuple[bool, str]:
        """(signed in with ChatGPT?, the CLI's own one-line status)."""
        binary = self.binary()
        if not binary:
            return False, "Codex CLI not installed"
        try:
            proc = subprocess.run([binary, "login", "status", *self._base_overrides()],
                                  env=self._env(), capture_output=True, text=True, timeout=30,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"could not run the Codex CLI ({exc.__class__.__name__})"
        lines = [ln.strip() for ln in (proc.stdout + "\n" + proc.stderr).splitlines()
                 if ln.strip() and not ln.startswith("WARNING")]
        line = lines[-1] if lines else "no status reported"
        if " - " in line:  # never echo anything after a separator (API-key modes print a masked key)
            line = line.split(" - ", 1)[0]
        return (proc.returncode == 0 and "chatgpt" in line.lower()), line

    def status(self) -> BrainStatus:
        if not self.binary():
            return BrainStatus("unavailable", "The official Codex CLI is not installed.",
                               f"Install @openai/codex into {paths.codex_tools_dir()} (see docs/BETA.md).")
        ok, line = self.login_state()
        if ok:
            return BrainStatus("ready", f"{line}; model {self.model}")
        if line.lower().startswith("logged in"):
            return BrainStatus("sign_in_required",
                               f"{line} — that is not the ChatGPT-subscription route, so it is refused.",
                               LOGIN_HINT)
        return BrainStatus("sign_in_required", "Not signed in to ChatGPT yet.", LOGIN_HINT)

    # -- one turn ----------------------------------------------------------

    @staticmethod
    def render_prompt(messages: list[Message]) -> str:
        if len(messages) == 1:
            return messages[0].text
        lines = ["Conversation so far (oldest first):", ""]
        for m in messages[:-1]:
            lines.append(("OWNER: " if m.role == "user" else "TOLKIENAI: ") + m.text)
            lines.append("")
        lines += ["Reply to the owner's newest message below. Reply with the answer only.", "",
                  messages[-1].text]
        return "\n".join(lines)

    @staticmethod
    def split_system(system: str) -> tuple[str, str]:
        """(the rules, the owner's notes). The rules go on the command line as they always did; the notes —
        soul, MEMORY.md, topics, skills — go in with the conversation on stdin, so they never show in a
        process list and never hit the command line's length limit."""
        from ..prompts import STANDING_MARKER
        rules, marker, notes = system.partition(STANDING_MARKER)
        return rules.rstrip(), (marker + notes).strip()

    def command(self, binary: str, system: str, scratch: Path) -> list[str]:
        system, _ = self.split_system(system)
        cmd = [binary, "exec", "--json", "--color", "never", "--ephemeral", "--skip-git-repo-check",
               "--ignore-user-config", "--ignore-rules", "--sandbox", "read-only", "--cd", str(scratch),
               *self._base_overrides(),
               "-c", "project_doc_max_bytes=0",
               "-c", "developer_instructions=" + json.dumps(
                   (system + "\n\n" if system else "") + "You are answering in a chat. Do not use tools, run "
                   "commands or read files; answer directly in plain text.", ensure_ascii=False)]
        for feature in DISABLED_FEATURES:
            cmd += ["--disable", feature]
        if self.cfg.get("model"):
            cmd += ["--model", self.cfg["model"]]
        cmd.append("-")  # the conversation goes in on stdin, not on the command line
        return cmd

    def send(self, messages: list[Message], system: str, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        # No confirmed native reasoning-effort override on this CLI route -- Agent.turn() already gates
        # the turn itself (this brain never offers tools, so only the system-prompt line applies here).
        st = self.status()
        if st.state != "ready":
            raise BrainNotReady(st.detail, st.owner_action)
        binary = self.binary()
        scratch = paths.ensure_private_dir(paths.state_dir() / "codex-scratch")
        timeout = float(self.cfg.get("timeout_s", 300))
        try:
            proc = subprocess.Popen(self.command(binary, system, scratch), env=self._env(), cwd=str(scratch),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace")
        except OSError as exc:
            raise BrainError(f"Could not start the Codex CLI: {exc}", before_output=True) from None

        timed_out = threading.Event()

        def _kill() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(timeout, _kill)
        timer.start()
        texts: list[str] = []
        usage = Usage(known=False)
        failure = ""
        last_error = ""
        tool_items: list[str] = []
        try:
            _, notes = self.split_system(system)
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
                if kind == "item.completed":
                    item = event.get("item") or {}
                    if item.get("type") == "agent_message" and item.get("text"):
                        piece = item["text"] if not texts else "\n\n" + item["text"]
                        texts.append(piece)
                        yield Delta(piece)
                    elif item.get("type") not in ("reasoning", "error", None):
                        tool_items.append(str(item.get("type")))
                elif kind == "turn.completed":
                    usage = self._usage(event.get("usage"))
                elif kind == "turn.failed":
                    failure = str((event.get("error") or {}).get("message") or "turn failed")
                elif kind == "error":
                    last_error = str(event.get("message") or "")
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
            raise BrainError(f"ChatGPT brain timed out after {int(timeout)}s.", before_output=not texts)
        if failure or (proc.returncode != 0 and not texts):
            message = (failure or last_error or f"Codex CLI exited with code {proc.returncode}")[:400]
            if "401" in message or "auth" in message.lower():
                raise BrainNotReady(f"ChatGPT sign-in was rejected: {message}", LOGIN_HINT, before_output=not texts)
            raise BrainError(f"ChatGPT brain error: {message}", before_output=not texts)
        if not texts:
            raise BrainError("ChatGPT brain returned no text.")
        note = ""
        if tool_items:
            note = "the Codex CLI used tools it was told not to: " + ", ".join(sorted(set(tool_items)))
        yield Completed(text="".join(texts), usage=usage, model=self.cfg.get("model") or "codex-default",
                        status="complete", note=note)

    @staticmethod
    def _usage(raw: dict | None) -> Usage:
        if not raw or "input_tokens" not in raw or "output_tokens" not in raw:
            return Usage(known=False)
        inp, out = int(raw["input_tokens"]), int(raw["output_tokens"])
        return Usage(input_tokens=inp, output_tokens=out, total_tokens=inp + out, known=True,
                     details={"cached_input_tokens": int(raw.get("cached_input_tokens", 0)),
                              "thinking_tokens": int(raw.get("reasoning_output_tokens", 0))})

    # -- owner sign-in -----------------------------------------------------

    def login(self, browser: bool = False) -> int:
        """Run the CLI's own interactive sign-in in the owner's terminal."""
        binary = self.binary()
        if not binary:
            print(self.status().owner_action)
            return 1
        cmd = [binary, "login", *self._base_overrides()]
        if not browser:
            cmd.append("--device-auth")
        return subprocess.call(cmd, env=self._env())

    def logout(self) -> int:
        binary = self.binary()
        if not binary:
            return 1
        return subprocess.call([binary, "logout", *self._base_overrides()], env=self._env())
