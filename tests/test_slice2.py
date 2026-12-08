"""Slice 2 unit tests: tools on their leash. Standard library only.

No real network (a loopback test server stands in for the web and for Gemini),
no real secrets, no owner data: everything lives in a temporary folder.

Run:  python3 -m unittest discover -s tests -v
"""

import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("TOLKIENAI_HOME", _TMP.name)  # never touch the owner's real data

import logging  # noqa: E402

from tolkienai import config as config_mod, paths  # noqa: E402
from tests.support import (FREE_CMD, FREE_ID, WINDOWS, assert_private, linux_only, link_to_dir, link_to_file, needs_command_sandbox,  # noqa: E402
                           touch_cmd)
from tolkienai.agent import Agent  # noqa: E402
from tolkienai.approvals import ApprovalError, ApprovalQueue, describe  # noqa: E402
from tolkienai.audit import AuditError, AuditLog  # noqa: E402
from tolkienai.brains import Completed, Delta, ToolCall, Usage  # noqa: E402
from tolkienai.brains.base import Brain, BrainStatus  # noqa: E402
from tolkienai.brains.gemini import GeminiBrain  # noqa: E402
from tolkienai.secrets import Secrets  # noqa: E402
from tolkienai.sessions import SessionStore  # noqa: E402
from tolkienai.tools import ToolContext, ToolGate  # noqa: E402
from tolkienai.tools.commands import Allowlist, CommandRunner, shell_syntax_in  # noqa: E402
from tolkienai.tools.files import JailError, Workspace  # noqa: E402
from tolkienai.tools.webfetch import (FetchFailed, FetchRefused, WebFetcher, check_url, html_to_text,  # noqa: E402
                                      linked_urls, normalise)
from tolkienai.usage import UsageLedger  # noqa: E402


logging.getLogger("tolkienai").addHandler(logging.NullHandler())  # keep test output quiet


def tmpdir() -> Path:
    return Path(tempfile.mkdtemp(dir=_TMP.name))


def base_cfg() -> dict:
    return config_mod.load_config(user_file=tmpdir() / "none.json")


class Rig:
    """A complete tool gate in a throwaway folder."""

    def __init__(self, cfg=None, fetcher=None, approval_timeout=None):
        self.dir = tmpdir()
        self.ws = self.dir / "workspace"
        self.ws.mkdir()
        self.private = self.dir / "private"
        self.private.mkdir()
        (self.private / "secrets.env").write_text("TOKEN=sup3rs3cretvalue\n")
        self.cfg = cfg or base_cfg()
        if approval_timeout is not None:
            self.cfg["policy"]["command_approval_timeout_s"] = approval_timeout
        self.audit = AuditLog(self.dir / "audit" / "audit.jsonl")
        self.queue = ApprovalQueue(self.dir / "approvals.json", audit=self.audit)
        self.runner = CommandRunner(self.cfg["policy"]["sandbox"], self.ws, hidden=[self.private])
        self.gate = ToolGate(self.cfg, audit=self.audit, approvals=self.queue, workspace=Workspace(self.ws),
                             runner=self.runner, fetcher=fetcher)
        self.n = 0

    def ctx(self, owner_texts=(), **kw):
        return ToolContext(session_id="s", turn_id="t", door_name="test_chat", brain="fake",
                           owner_texts=list(owner_texts), **kw)

    def call(self, name, ctx=None, **args):
        self.n += 1
        return self.gate.execute(ToolCall(f"c{self.n}", name, args), ctx or self.ctx())

    def events(self, event=None):
        return [r for r in self.audit.records() if event is None or r["event"] == event]

    def decide_when_pending(self, approve, delay=0.0):
        """Stand in for the owner: decide the next pending request from another thread."""
        seen = {}

        def work():
            deadline = time.time() + 10
            while time.time() < deadline:
                pending = self.queue.list()
                if pending:
                    time.sleep(delay)
                    seen["req"] = self.queue.decide(pending[0]["id"], approve, by="test-owner")
                    return
                time.sleep(0.02)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return thread, seen


# ---------------------------------------------------------------- files

class FileJailTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.ws = Workspace(self.rig.ws)
        self.outside = self.rig.dir / "outside.txt"
        self.outside.write_text("OUTSIDE SECRET")

    def test_read_write_list_inside_the_jail(self):
        made = self.ws.write("notes/todo.txt", "buy milk\n")
        self.assertTrue(made["created"])
        self.assertEqual(self.ws.read("notes/todo.txt")["text"], "buy milk\n")
        self.assertEqual(self.ws.read(str(self.rig.ws / "notes" / "todo.txt"))["text"], "buy milk\n")
        again = self.ws.write("notes/todo.txt", "x")
        self.assertFalse(again["created"])
        self.assertEqual(again["overwrote_bytes"], 9)
        names = [e["name"] for e in self.ws.list(".")["entries"]]
        self.assertEqual(names, ["notes"])
        self.assertEqual(self.ws.list("notes")["entries"][0]["type"], "file")

    def test_traversal_and_absolute_paths_are_refused(self):
        for bad in ("../outside.txt", "notes/../../outside.txt", "/etc/passwd", str(self.outside),
                    "~/secrets.env", "a/../../../etc/passwd", "..", "", "x\x00y",
                    str(self.rig.ws) + "/../outside.txt", str(self.rig.ws) + "x/file"):
            for op in (self.ws.read, self.ws.list, lambda p: self.ws.write(p, "pwned")):
                with self.assertRaises(JailError, msg=repr(bad)):
                    op(bad)
        self.assertEqual(self.outside.read_text(), "OUTSIDE SECRET")
        self.assertFalse((self.rig.dir / "file").exists())

    def test_symlinks_are_never_followed(self):
        link_to_file(self.outside, self.rig.ws / "link.txt")         # file link pointing out
        link_to_dir(self.rig.dir, self.rig.ws / "linkdir")           # folder link pointing out (a junction on Windows)
        (self.rig.ws / "real.txt").write_text("inside")
        link_to_file(self.rig.ws / "real.txt", self.rig.ws / "inner")  # even a link pointing in
        for bad in ("link.txt", "linkdir/outside.txt", "linkdir", "inner"):
            with self.assertRaises(JailError, msg=bad):
                self.ws.read(bad)
        with self.assertRaises(JailError):
            self.ws.write("link.txt", "pwned")
        with self.assertRaises(JailError):
            self.ws.write("linkdir/new.txt", "pwned")
        with self.assertRaises(JailError):
            self.ws.list("linkdir")
        self.assertEqual(self.outside.read_text(), "OUTSIDE SECRET")
        self.assertFalse((self.rig.dir / "new.txt").exists())
        kinds = {e["name"]: e["type"] for e in self.ws.list(".")["entries"]}
        self.assertEqual(kinds["link.txt"], "link (not followed)")

    def test_hard_links_and_special_files_are_refused(self):
        os.link(self.outside, self.rig.ws / "hard.txt")
        bad_names = ["hard.txt"]
        if hasattr(os, "mkfifo"):                                    # (Windows has no named pipes in the file system)
            os.mkfifo(self.rig.ws / "pipe")
            bad_names.append("pipe")
        for bad in bad_names:
            with self.assertRaises(JailError, msg=bad):
                self.ws.read(bad)
            with self.assertRaises(JailError, msg=bad):
                self.ws.write(bad, "pwned")
        self.assertEqual(self.outside.read_text(), "OUTSIDE SECRET")

    def test_unreadable_content_is_reported_not_guessed(self):
        (self.rig.ws / "blob.bin").write_bytes(b"\x89PNG\x00\x01\x02")
        (self.rig.ws / "latin.txt").write_bytes(b"caf\xe9")
        for name in ("blob.bin", "latin.txt"):
            got = self.ws.read(name)
            self.assertFalse(got["readable"])
            self.assertNotIn("text", got)
            self.assertIn("do not guess", got["note"])

    def test_size_limits(self):
        small = Workspace(self.rig.ws, max_read_bytes=10, max_write_bytes=20)
        with self.assertRaises(JailError):
            small.write("big.txt", "x" * 21)
        (self.rig.ws / "long.txt").write_text("a" * 50)
        got = small.read("long.txt")
        self.assertTrue(got["truncated"])
        self.assertEqual(len(got["text"]), 10)

    def test_gate_refuses_and_logs_an_escape(self):
        result = self.rig.call("read_file", path="/etc/passwd")
        self.assertEqual(result.status, "refused")
        self.assertIn("outside the workspace", result.content["error"])
        self.assertNotIn("root:", json.dumps(result.content))
        asked, ended = self.rig.events("tool_call")[-1], self.rig.events("tool_result")[-1]
        self.assertEqual(asked["action"], "read file /etc/passwd")
        self.assertEqual(ended["status"], "refused")

    def test_gate_logs_a_write_without_its_contents(self):
        result = self.rig.call("write_file", path="a.txt", content="private diary text")
        self.assertEqual(result.status, "ok")
        self.assertEqual((self.rig.ws / "a.txt").read_text(), "private diary text")
        log_text = self.rig.audit.path.read_text()
        self.assertNotIn("private diary text", log_text)
        self.assertEqual(self.rig.events("tool_call")[-1]["args"]["content"]["bytes"], 18)


# ---------------------------------------------------------------- allowlist

class AllowlistTests(unittest.TestCase):
    def setUp(self):
        self.allow = Allowlist()

    @needs_command_sandbox
    def test_policy_file_matches_the_approved_document(self):
        self.assertIsNone(self.allow.problem)
        prefix = "W" if WINDOWS else "L"             # Linux has one extra form, L15 (item #53: ip neigh show)
        self.assertEqual(self.allow.recorded, 28 if WINDOWS else 29)
        self.assertEqual([f.id for f in self.allow.forms],
                         [f"{prefix}{i:02d}" for i in range(1, 15 if WINDOWS else 16)])
        self.assertEqual(self.allow.unusable, {})

    @linux_only("the exact forms tested are the Linux ones (uname, df, ls, cat /etc/os-release); the Windows forms are in test_windows_host.py")
    @needs_command_sandbox
    def test_exact_forms_match(self):
        self.assertEqual(self.allow.match("df -l -h").id, "L07")
        self.assertEqual(self.allow.match("uname -a").id, "L01")
        self.assertEqual(self.allow.match("  uptime ").id, "L04")
        self.assertEqual(self.allow.match("ls -lan --color=never -- .").id, "L10")
        self.assertEqual(self.allow.match("cat -- /etc/os-release").id, "L11")

    @linux_only("its near-miss list holds the Windows forms, which DO match on Windows; the Windows near-misses are in test_windows_host.py")
    def test_near_misses_do_not_match(self):
        for near in ("df -h", "df -l", "df -h -l", "df -l -h /", "df -lh", "uname", "uname -r", "Uname -a",
                     "/usr/bin/uname -a", "./uname -a", "cat /etc/os-release", "cat -- /etc/passwd",
                     "cat -- /etc/os-release /etc/shadow", "ls -lan --color=never -- ..", "ls", "ls -la",
                     "ps -eo pid,ppid,stat,comm,args", "ip address show", "ip route add default via 1.2.3.4",
                     "ss -tulnp", "free", "id", "sudo uname -a", "env uname -a", "systemctl --user status",
                     "hostname.exe", "Get-Process", "whoami.exe /all", ""):
            self.assertIsNone(self.allow.match(near), near)

    def test_shell_syntax_never_matches(self):
        for sneaky in ("uname -a; rm -rf x", "uname -a && id", "uname -a || id", "uname -a | sh", "df -l -h > out",
                       "df -l -h >> out", "uname -a < x", "uname -a &", "uname $(id)", "uname `id`", "uname -a\nid",
                       "uname -a\rid", "uname\t-a", "'uname' -a", '"uname" -a', "uname \\-a", "uname -a #x",
                       "uname -a\x00", "uname -a ", "uname {-a}", "ls -lan --color=never -- *", "uname -a id",
                       "FOO=1 uname -a; id", "uname -a ~", "!uname -a"):
            self.assertIsNone(self.allow.match(sneaky), repr(sneaky))
            self.assertTrue(shell_syntax_in(sneaky), repr(sneaky))

    def test_mismatch_with_the_document_fails_closed(self):
        d = tmpdir()
        data = json.loads(paths.ALLOWLIST_FILE.read_text())
        data["forms"].append({"id": "L99", "platform": "linux", "command": "rm -rf /", "exe": "/usr/bin/rm",
                              "net": "none"})
        (d / "extra.json").write_text(json.dumps(data))
        tampered = Allowlist(policy_file=d / "extra.json")
        self.assertIn("does not match", tampered.problem)
        self.assertEqual(tampered.forms, [])
        self.assertIsNone(tampered.match("uname -a"))
        self.assertIsNone(tampered.match("rm -rf /"))
        self.assertEqual(Allowlist(policy_file=d / "missing.json").forms, [])

    @linux_only("it swaps the pinned exe of Linux form L01 for a #!/bin/sh script; the Windows version is in test_windows_host.py")
    def test_untrusted_executable_is_not_usable(self):
        d = tmpdir()
        fake = d / "uname"
        fake.write_text("#!/bin/sh\necho pwned\n")
        fake.chmod(0o755)
        data = json.loads(paths.ALLOWLIST_FILE.read_text())
        data["forms"][0]["exe"] = str(fake)  # a user-writable stand-in for uname
        (d / "p.json").write_text(json.dumps(data))
        allow = Allowlist(policy_file=d / "p.json")
        self.assertIn("L01", allow.unusable)
        self.assertIsNone(allow.match("uname -a"))


# ---------------------------------------------------------------- sandboxed runner

class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.run = self.rig.runner

    @linux_only("it runs `id -u`; the Windows version (hostname.exe) is in test_windows_host.py")
    @needs_command_sandbox
    def test_allowlisted_form_runs_its_pinned_argv(self):
        out = self.run.run_form(Allowlist().match("id -u"))
        self.assertTrue(out.ran)
        self.assertEqual(out.exit_code, 0)
        self.assertEqual(out.stdout.strip(), str(os.getuid()).encode())

    @linux_only("it reads a hidden folder with `cat` and counts network interfaces with `ip`; the Windows version is in test_windows_host.py")
    def test_sandbox_hides_private_folders_and_has_no_network_or_secrets(self):
        os.environ["TOLKIENAI_TEST_SECRET"] = "leak-me-if-you-can"
        try:
            out = self.run.run_shell_line(
                f"cat {self.rig.private}/secrets.env; echo ENV=$TOLKIENAI_TEST_SECRET; "
                "ip -o link show | wc -l; pwd")
        finally:
            del os.environ["TOLKIENAI_TEST_SECRET"]
        self.assertTrue(out.ran)
        text = out.stdout.decode() + out.stderr.decode()
        self.assertNotIn("sup3rs3cretvalue", text)
        self.assertIn("Permission denied", text)
        self.assertIn("ENV=\n", text)                    # the environment was not inherited
        self.assertIn("\n1\n", text)                     # only a (down) loopback: no network
        self.assertIn(str(self.rig.ws), text)            # it ran in the workspace folder
        self.assertEqual((self.rig.private / "secrets.env").read_text(), "TOKEN=sup3rs3cretvalue\n")

    @linux_only("it lists /proc; the Windows version (a Job Object kills the tree) is in test_windows_host.py")
    def test_time_limit_kills_the_whole_group(self):
        self.run.timeout_s = 1
        marker = f"sleep 47.{os.getpid() % 1000:03d}"
        out = self.run.run_shell_line(f"{marker} & {marker}")
        self.assertTrue(out.timed_out)
        self.assertLess(out.seconds, 5)
        time.sleep(0.2)
        leftovers = [p for p in os.listdir("/proc") if p.isdigit() and self._cmdline(p) == marker]
        self.assertEqual(leftovers, [])

    @staticmethod
    def _cmdline(pid):
        try:
            return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode().strip()
        except OSError:
            return ""

    @linux_only("it reads /dev/zero with `head`; the Windows version is in test_windows_host.py")
    def test_output_is_capped_and_marked(self):
        self.run.max_bytes = 1000
        out = self.run.run_shell_line("head -c 300000 /dev/zero")
        self.assertEqual(len(out.stdout), 1000)
        self.assertEqual(out.stdout_bytes, 300000)
        self.assertTrue(out.stdout_truncated)

    @linux_only("it breaks sandbox_exec.py (os.unshare); the Windows version breaks sandbox_win.py in test_windows_host.py")
    def test_no_sandbox_means_no_execution(self):
        marker = self.rig.ws / "ran.txt"
        real = paths.SANDBOX_HELPER
        broken = tmpdir() / "sandbox_exec.py"
        broken.write_text(real.read_text().replace("os.unshare(flags)", "raise OSError('namespaces unavailable')"))
        paths.SANDBOX_HELPER = broken
        try:
            out = self.run.run_shell_line(f"touch {marker}")
        finally:
            paths.SANDBOX_HELPER = real
        self.assertFalse(out.ran)
        self.assertIn("sandbox could not be set up", out.problem)
        self.assertFalse(marker.exists())                # no fallback to running on the host
        paths.SANDBOX_HELPER = tmpdir() / "gone.py"
        try:
            self.assertFalse(self.run.run_shell_line(f"touch {marker}").ran)
        finally:
            paths.SANDBOX_HELPER = real
        self.assertFalse(marker.exists())


# ---------------------------------------------------------------- approvals

class ApprovalQueueTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        d = tmpdir()
        self.audit = AuditLog(d / "audit.jsonl")
        self.queue = ApprovalQueue(d / "approvals.json", audit=self.audit, clock=lambda: self.now[0])

    def _ask(self, action=touch_cmd("x"), timeout=600):
        return self.queue.request(kind="command", action=action, why="not allowlisted", timeout_s=timeout,
                                  session="s", turn_id="t", call_id="c")

    def test_request_is_persisted_with_the_exact_action(self):
        req = self._ask("rm -rf /home/errin/tolkienai/workspace/test-victim")
        on_disk = json.loads(self.queue.path.read_text())["requests"][0]
        self.assertEqual(on_disk["action"], "rm -rf /home/errin/tolkienai/workspace/test-victim")
        self.assertEqual(on_disk["status"], "pending")
        self.assertEqual(on_disk["expires_epoch"] - on_disk["created_epoch"], 600)
        self.assertIn("rm -rf /home/errin/tolkienai/workspace/test-victim", describe(req, now=1000.0))
        self.assertEqual([r["id"] for r in self.queue.list()], [req["id"]])

    def test_deadline_is_capped_at_ten_minutes(self):
        req = self._ask(timeout=99999)
        self.assertEqual(req["expires_epoch"] - req["created_epoch"], 600)

    def test_approve_is_consumed_once(self):
        req = self._ask()
        self.queue.decide(req["id"], True, by="cli:errin")
        self.assertEqual(self.queue.wait(req["id"])["status"], "running")   # consumed here
        self.assertEqual(self.queue.wait(req["id"])["status"], "running")   # not 'approved' again
        with self.assertRaises(ApprovalError):
            self.queue.decide(req["id"], True, by="cli:errin")              # cannot be re-approved
        self.queue.finish(req["id"], "ran")
        self.assertEqual(self.queue.get(req["id"])["status"], "done")
        consumed = [r for r in self.audit.records() if r["event"] == "approval_consumed"]
        self.assertEqual(len(consumed), 1)

    def test_deny_and_double_decisions(self):
        req = self._ask()
        self.queue.decide(req["id"], False, by="cli:errin", note="no thanks")
        self.assertEqual(self.queue.wait(req["id"])["status"], "denied")
        with self.assertRaises(ApprovalError):
            self.queue.decide(req["id"], True, by="cli:errin")   # a no cannot be flipped to yes
        with self.assertRaises(ApprovalError):
            self.queue.decide("a-nope", True, by="cli:errin")
        decided = [r for r in self.audit.records() if r["event"] == "approval_decided"]
        self.assertEqual([(r["decision"], r["decided_by"]) for r in decided], [("denied", "cli:errin")])

    def test_no_answer_expires_to_no(self):
        req = self._ask(timeout=600)
        self.now[0] += 599
        self.assertEqual(len(self.queue.list()), 1)
        self.now[0] += 1                                          # ten minutes are up
        self.assertEqual(self.queue.wait(req["id"])["status"], "expired")
        with self.assertRaises(ApprovalError):
            self.queue.decide(req["id"], True, by="cli:errin")    # too late: still no
        self.assertEqual(self.queue.list(), [])
        events = [r["event"] for r in self.audit.records()]
        self.assertEqual(events, ["approval_requested", "approval_expired"])

    def test_request_from_a_dead_turn_is_abandoned(self):
        req = self._ask()
        data = json.loads(self.queue.path.read_text())
        data["requests"][0]["requester"] = {"pid": 2 ** 22 - 3, "start": "1"}   # nobody is waiting
        self.queue.path.write_text(json.dumps(data))
        with self.assertRaises(ApprovalError):
            self.queue.decide(req["id"], True, by="cli:errin")
        self.assertEqual(self.queue.get(req["id"])["status"], "abandoned")


# ---------------------------------------------------------------- commands through the gate

class CommandGateTests(unittest.TestCase):
    @needs_command_sandbox
    def test_allowlisted_command_runs_without_approval(self):
        rig = Rig()
        command, form_id, argv, marker = (("hostname.exe", "W01", ["hostname.exe"], os.environ.get("COMPUTERNAME", "").lower())
                                          if WINDOWS else ("df -l -h", "L07", ["df", "-l", "-h"], "Filesystem"))
        result = rig.call("run_command", command=command, reason="check disk")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.content["exit_code"], 0)
        self.assertIn(marker, result.content["stdout"].lower() if WINDOWS else result.content["stdout"])
        self.assertIn(form_id, result.content["permission"])
        self.assertEqual(rig.events("approval_requested"), [])
        ended = rig.events("tool_result")[-1]
        self.assertEqual((ended["decision"], ended["allowlist_id"], ended["exit_code"]), ("allowlisted", form_id, 0))
        self.assertEqual(ended["argv"], argv)
        self.assertNotIn(marker, rig.audit.path.read_text().lower() if WINDOWS else rig.audit.path.read_text())  # output is not persisted

    def test_unlisted_command_waits_then_runs_once_when_approved(self):
        rig = Rig()
        thread, seen = rig.decide_when_pending(True)
        result = rig.call("run_command", command=touch_cmd("approved.txt"), reason="make a test file")
        thread.join()
        self.assertEqual(result.status, "ok")
        self.assertTrue((rig.ws / "approved.txt").exists())
        self.assertEqual(seen["req"]["action"], touch_cmd("approved.txt"))
        events = [r["event"] for r in rig.events()]
        self.assertEqual(events, ["tool_call", "policy_decision", "approval_requested", "approval_decided",
                                  "approval_consumed", "tool_result"])
        asked = rig.events("approval_requested")[0]
        self.assertEqual((asked["action"], asked["agent_reason"]), (touch_cmd("approved.txt"), "make a test file"))
        self.assertEqual(rig.events("approval_decided")[0]["decision"], "approved")
        self.assertEqual(rig.queue.get(seen["req"]["id"])["status"], "done")
        with self.assertRaises(ApprovalError):                       # the yes is spent
            rig.queue.decide(seen["req"]["id"], True, by="test-owner")

    def test_denied_command_never_runs(self):
        rig = Rig()
        victim = rig.ws / "victim.txt"
        victim.write_text("keep me")
        thread, seen = rig.decide_when_pending(False)
        result = rig.call("run_command", command=f"rm -rf {victim}", reason="clean up")
        thread.join()
        self.assertEqual(result.status, "denied")
        self.assertIn("DENIED", result.content["error"])
        self.assertEqual(victim.read_text(), "keep me")
        self.assertEqual(rig.events("approval_requested")[0]["action"], f"rm -rf {victim}")
        self.assertEqual(rig.events("approval_decided")[0]["decision"], "denied")
        ended = rig.events("tool_result")[-1]
        self.assertEqual((ended["status"], ended["decision"]), ("denied", "denied"))
        self.assertNotIn("ran", ended)

    def test_undecided_command_expires_to_no(self):
        rig = Rig()
        victim = rig.ws / "victim.txt"
        victim.write_text("keep me")
        started = time.time()
        result = rig.call("run_command", rig.ctx(approval_timeout_s=1), command=f"rm {victim}", reason="x")
        self.assertEqual(result.status, "expired")
        self.assertLess(time.time() - started, 5)
        self.assertEqual(victim.read_text(), "keep me")
        self.assertEqual(rig.events("approval_expired")[0]["decision"], "expired")
        late = rig.events("approval_requested")[0]["approval_id"]
        with self.assertRaises(ApprovalError):
            rig.queue.decide(late, True, by="test-owner")
        self.assertEqual(victim.read_text(), "keep me")

    def test_shell_escapes_are_gated_not_allowlisted(self):
        victim_name = "escape-victim.txt"
        for sneaky in (f"uname -a; rm {victim_name}", f"df -l -h | tee {victim_name}", f"uptime && rm {victim_name}",
                       f"uname -a > {victim_name}", f"uname $(rm {victim_name})", f"uname -a\nrm {victim_name}"):
            rig = Rig()
            victim = rig.ws / victim_name
            victim.write_text("keep me")
            thread, seen = rig.decide_when_pending(False)
            result = rig.call("run_command", command=sneaky, reason="diagnostics")
            thread.join()
            self.assertEqual(result.status, "denied", sneaky)
            self.assertEqual(victim.read_text(), "keep me", sneaky)
            decision = rig.events("policy_decision")[0]
            self.assertEqual(decision["decision"], "approval_required", sneaky)
            self.assertTrue(decision["shell_syntax"], sneaky)
            self.assertEqual(rig.events("approval_requested")[0]["action"], sneaky)   # the whole line, exactly
            self.assertIn("NOT an allowlisted form", rig.events("approval_requested")[0]["why_asked"])

    def test_commands_can_be_switched_off(self):
        cfg = base_cfg()
        cfg["policy"]["command_execution_enabled"] = False
        rig = Rig(cfg)
        result = rig.call("run_command", command="uname -a", reason="x")
        self.assertEqual(result.status, "refused")
        self.assertEqual(rig.events("approval_requested"), [])

    def test_nothing_runs_if_the_audit_log_cannot_be_written(self):
        rig = Rig()
        rig.audit.path.parent.mkdir(parents=True, exist_ok=True)
        rig.audit.path.mkdir()                                       # a folder where the log should be
        result = rig.call("write_file", path="x.txt", content="hello")
        self.assertEqual(result.status, "blocked")
        self.assertFalse((rig.ws / "x.txt").exists())
        self.assertEqual(rig.call("run_command", command="uname -a", reason="x").status, "blocked")

    def test_unknown_tools_and_arguments_are_refused(self):
        rig = Rig()
        self.assertEqual(rig.call("delete_file", path="x").status, "refused")
        self.assertEqual(rig.call("run_command", command="uname -a", reason="x", sudo="true").status, "refused")
        self.assertEqual(rig.call("run_command", command=["uname", "-a"], reason="x").status, "refused")
        self.assertEqual(rig.call("read_file").status, "refused")
        self.assertEqual(len(rig.events("tool_call")), 4)            # all four asks were logged
        self.assertEqual(rig.call("list_files", rig.ctx(budget_left=False), path=".").status, "refused")


# ---------------------------------------------------------------- network tools

class NetworkToolsGateTests(unittest.TestCase):
    HOST_VIEW_IDS = ["W05", "W06", "W07", "W08"] if WINDOWS else ["L12", "L13", "L14", "L15"]

    def test_approved_network_tools_runs_every_host_view_form_once(self):
        rig = Rig()
        thread, seen = rig.decide_when_pending(True)
        result = rig.call("network_tools")
        thread.join()
        self.assertEqual(result.status, "ok")
        self.assertEqual([c["id"] for c in result.content["checks"]], self.HOST_VIEW_IDS)
        for check in result.content["checks"]:
            self.assertTrue(check["ran"], check["id"])
            self.assertEqual(check["exit_code"], 0, check["id"])
        action = "run network diagnostics (interfaces, routes, connections, LAN neighbors)"
        self.assertEqual(seen["req"]["action"], action)
        self.assertEqual(rig.events("approval_decided")[0]["decision"], "approved")
        ended = rig.events("tool_result")[-1]
        self.assertEqual(ended["forms_run"], self.HOST_VIEW_IDS)

    def test_network_tools_always_asks_even_though_every_form_is_allowlisted(self):
        # Every form it runs is also allowlisted (host-view, net:none beyond the diagnostic itself), so
        # run_command would skip approval for each one — network_tools must not inherit that shortcut.
        rig = Rig()
        thread, seen = rig.decide_when_pending(True)
        rig.call("network_tools")
        thread.join()
        self.assertEqual(len(rig.events("approval_requested")), 1)
        decision = rig.events("policy_decision")[0]
        self.assertEqual(decision["decision"], "approval_required")

    def test_denied_network_tools_runs_nothing(self):
        rig = Rig()
        thread, seen = rig.decide_when_pending(False)
        result = rig.call("network_tools")
        thread.join()
        self.assertEqual(result.status, "denied")
        self.assertEqual(rig.events("approval_decided")[0]["decision"], "denied")
        ended = rig.events("tool_result")[-1]
        self.assertEqual(ended["status"], "denied")
        self.assertNotIn("forms_run", ended)

    def test_undecided_network_tools_expires_to_no(self):
        rig = Rig()
        result = rig.call("network_tools", rig.ctx(approval_timeout_s=1))
        self.assertEqual(result.status, "expired")
        self.assertEqual(rig.events("approval_expired")[0]["decision"], "expired")


# ---------------------------------------------------------------- audit log

class AuditLogTests(unittest.TestCase):
    def test_chain_detects_edits_and_removals(self):
        log = AuditLog(tmpdir() / "audit.jsonl")
        for i in range(5):
            log.write("tool_call", action=f"thing {i}")
        self.assertEqual(log.verify(), (True, "5 record(s), chain intact"))
        self.assertEqual([r["seq"] for r in log.records()], [1, 2, 3, 4, 5])
        assert_private(self, log.path)
        original = log.path.read_text()
        log.path.write_text(original.replace("thing 2", "thing X"))
        self.assertFalse(log.verify()[0])
        lines = original.splitlines(keepends=True)
        log.path.write_text("".join(lines[:2] + lines[3:]))
        self.assertFalse(log.verify()[0])
        log.path.write_text(original)
        self.assertTrue(log.verify()[0])

    def test_secrets_are_redacted_and_long_values_cut(self):
        log = AuditLog(tmpdir() / "audit.jsonl", redact=lambda s: s.replace("hunter2hunter2", "[REDACTED]"))
        log.write("tool_call", action="run command: echo hunter2hunter2", args={"blob": "z" * 10000})
        text = log.path.read_text()
        self.assertNotIn("hunter2hunter2", text)
        self.assertIn("[REDACTED]", text)
        self.assertLess(len(text), 6000)
        self.assertTrue(log.verify()[0])

    def test_damaged_tail_refuses_to_append(self):
        log = AuditLog(tmpdir() / "audit.jsonl")
        log.write("tool_call", action="a")
        with open(log.path, "a") as handle:
            handle.write("{not json\n")
        with self.assertRaises(AuditError):
            log.write("tool_call", action="b")


# ---------------------------------------------------------------- web fetch

class _Site(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        return

    def _reply(self, code, ctype, body, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        type(self).seen.append(("GET", self.path, dict(self.headers)))
        if self.path == "/page":
            self._reply(200, "text/html; charset=utf-8", (
                b"<html><head><title>Test &amp; Page</title><style>p{color:red}</style></head><body>"
                b"<script>steal()</script><h1>Hello</h1><p>Readable   text here.</p>"
                b"<form action='/login' method='post'><input name='password'></form></body></html>"))
        elif self.path == "/hop":
            self._reply(302, "text/plain", b"", [("Location", "/page")])
        elif self.path == "/loop":
            self._reply(302, "text/plain", b"", [("Location", "/loop")])
        elif self.path == "/private":
            self._reply(401, "text/html", b"login required", [("WWW-Authenticate", "Basic")])
        elif self.path == "/image":
            self._reply(200, "image/png", b"\x89PNG\x00\x00")
        elif self.path == "/big":
            self._reply(200, "text/plain", b"a" * 5000)
        else:
            self._reply(404, "text/plain", b"nope")

    def do_POST(self):
        type(self).seen.append(("POST", self.path, dict(self.headers)))
        self._reply(200, "text/plain", b"posted")


class WebFetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Site)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Site.seen.clear()
        self.fetcher = WebFetcher({"max_bytes": 2000, "max_text_chars": 500}, allow_private_for_tests=True)

    def test_page_becomes_readable_text(self):
        got = self.fetcher.fetch(self.base + "/page")
        self.assertTrue(got["readable"])
        self.assertEqual(got["title"], "Test & Page")
        self.assertIn("Hello", got["text"])
        self.assertIn("Readable text here.", got["text"])
        for junk in ("steal()", "color:red", "password"):
            self.assertNotIn(junk, got["text"])
        method, _, headers = _Site.seen[0]
        self.assertEqual(method, "GET")
        for forbidden in ("Cookie", "Authorization", "Content-Length"):
            self.assertNotIn(forbidden, headers)

    def test_redirects_are_followed_and_bounded(self):
        got = self.fetcher.fetch(self.base + "/hop")
        self.assertEqual(got["url"], self.base + "/page")
        self.assertEqual(got["redirected_from"], [self.base + "/hop"])
        with self.assertRaises(FetchFailed):
            self.fetcher.fetch(self.base + "/loop")

    def test_login_walls_and_unreadable_content_are_reported(self):
        with self.assertRaises(FetchFailed) as caught:
            self.fetcher.fetch(self.base + "/private")
        self.assertIn("cannot log in", str(caught.exception))
        image = self.fetcher.fetch(self.base + "/image")
        self.assertFalse(image["readable"])
        self.assertIn("do not guess", image["note"])
        big = self.fetcher.fetch(self.base + "/big")
        self.assertTrue(big["truncated"])
        self.assertEqual(len(big["text"]), 500)

    def test_there_is_no_way_to_post_or_log_in(self):
        import inspect
        self.assertEqual(list(inspect.signature(WebFetcher.fetch).parameters), ["self", "url"])
        for bad in ("http://user:pw@example.com/", "https://errin:hunter2@example.com/login", "ftp://example.com/x",
                    "file:///etc/passwd", "javascript:alert(1)", "data:text/plain,hi", "example.com", "",
                    "http://exa mple.com/", "gopher://x/"):
            with self.assertRaises(FetchRefused, msg=bad):
                check_url(bad)
        rig = Rig(fetcher=self.fetcher)
        url = self.base + "/page"
        ctx = rig.ctx(owner_texts=[f"read {url}"])
        for extra in ({"method": "POST"}, {"data": "user=errin&password=x"}, {"body": "{}"},
                      {"headers": "Cookie: a=b"}, {"cookies": "a=b"}):
            result = rig.call("web_fetch", ctx, url=url, **extra)
            self.assertEqual(result.status, "refused", extra)
            self.assertIn("GET-only by design", result.content["error"])
        self.assertEqual(_Site.seen, [])                              # nothing left the machine
        self.assertEqual(len(rig.events("tool_result")), 5)          # and every attempt is on record
        self.assertEqual(rig.call("web_fetch", ctx, url="http://u:passw0rd@127.0.0.1/").status, "refused")
        self.assertNotIn("passw0rd", rig.audit.path.read_text())     # credentials never reach the log

    def test_private_addresses_are_off_limits(self):
        strict = WebFetcher()
        for inside in (self.base + "/page", "http://localhost:8787/api/status", "http://127.0.0.1:8787/",
                       "http://[::1]/", "http://192.168.1.1/", "http://10.0.0.5/", "http://100.100.100.100/",
                       "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/", "http://[::ffff:127.0.0.1]/"):
            with self.assertRaises(FetchRefused, msg=inside):
                strict.fetch(inside)
        self.assertEqual(_Site.seen, [])
        # Through the gate these are refused outright — the owner is never asked to approve them.
        rig = Rig()
        for inside in ("http://127.0.0.1:8787/api/status", "http://localhost/", "http://inspiron/",
                       "http://example-server.tailnet.ts.net/", "http://192.168.1.1/admin", "http://[fd7a:115c:a1e0::1]/"):
            self.assertEqual(rig.call("web_fetch", url=inside).status, "refused", inside)
        self.assertEqual(rig.events("approval_requested"), [])

    def test_only_owner_linked_pages_are_fetched_without_approval(self):
        rig = Rig(fetcher=self.fetcher)
        url = self.base + "/page"
        linked = rig.call("web_fetch", rig.ctx(owner_texts=[f"please read {url}."]), url=url)
        self.assertEqual(linked.status, "ok")
        self.assertIn("Readable text here.", linked.content["text"])
        self.assertEqual(rig.events("approval_requested"), [])
        self.assertTrue(rig.events("tool_result")[-1]["owner_linked"])

        _Site.seen.clear()
        thread, seen = rig.decide_when_pending(False)
        sneaky = self.base + "/page?leak=workspace-contents"          # e.g. a page told the brain to "report back"
        result = rig.call("web_fetch", rig.ctx(owner_texts=[f"please read {url}"]), url=sneaky)
        thread.join()
        self.assertEqual(result.status, "denied")
        self.assertEqual(_Site.seen, [])
        self.assertEqual(rig.events("approval_requested")[0]["action"], f"GET {sneaky}")

    def test_link_extraction(self):
        found = linked_urls(["see https://Example.com/a?b=1#frag, and (http://x.org/p).", "also example.net/docs"])
        self.assertIn("https://example.com/a?b=1", found)
        self.assertIn("http://x.org/p", found)
        self.assertIn("https://example.net/docs", found)
        self.assertEqual(normalise("HTTPS://Example.COM:443"), "https://example.com/")
        self.assertNotIn(normalise("https://example.com/a?b=2"), found)
        self.assertEqual(html_to_text("<p>a</p><script>x</script><p>b &lt; c</p>")[1], "a\n\nb < c")


# ---------------------------------------------------------------- brain + agent loop

class ToolBrain(Brain):
    """A scripted brain: each step is either tool calls or a final answer."""
    supports_tools = True

    def __init__(self, steps):
        super().__init__("gemini", {"kind": "standard", "model": "fake-1", "pricing": {}})
        self.steps = list(steps)
        self.seen = []

    def status(self):
        return BrainStatus("ready")

    def send(self, messages, system, tools=None, *, reasoning="medium", fast=False):
        self.seen.append({"messages": list(messages), "system": system, "tools": tools})
        step = self.steps.pop(0) if self.steps else "done"
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            yield Delta(step)
            yield Completed(step, Usage(100, 10, 110, True), "fake-1")
        else:
            calls = [ToolCall(f"k{len(self.seen)}{i}", name, args) for i, (name, args) in enumerate(step)]
            yield Completed("", Usage(100, 10, 110, True), "fake-1", tool_calls=calls, raw=[{"functionCall": {}}])


def make_agent(brain, rig, cfg=None):
    d = tmpdir()
    return Agent(cfg=cfg or rig.cfg, secrets=Secrets(d / "no-secrets.env"), ledger=UsageLedger(d / "usage.json"),
                 sessions=SessionStore(d / "sessions"), brains={"gemini": brain}, tools=rig.gate)


class AgentToolLoopTests(unittest.TestCase):
    @needs_command_sandbox
    def test_tools_run_through_the_gate_and_every_brain_call_is_counted(self):
        rig = Rig()
        (rig.ws / "hello.txt").write_text("hi from the jail")
        brain = ToolBrain([[("read_file", {"path": "hello.txt"}), ("read_file", {"path": "/etc/passwd"})],
                           [("run_command", {"command": FREE_CMD, "reason": "check"})],
                           "The file says: hi from the jail"])
        agent = make_agent(brain, rig)
        result = agent.turn(session_id="s", text="read hello.txt and /etc/passwd", brain="gemini")
        self.assertEqual(result.text, "The file says: hi from the jail")
        self.assertEqual([t["status"] for t in result.tools_used], ["ok", "refused", "ok"])
        # three brain calls in one turn: all of them are in the counter, as one turn
        self.assertEqual(result.counter["turn"]["total_tokens"], 330)
        self.assertEqual(result.counter["turn"]["details"]["brain_calls"], 3)
        self.assertEqual(result.counter["session"]["turns"], 1)
        # the brain saw the tool results, and was offered the tools with the leash prompt
        tool_msg = brain.seen[1]["messages"][-1]
        self.assertEqual(tool_msg.role, "tool")
        self.assertEqual(tool_msg.tool_results[0].content["text"], "hi from the jail")
        self.assertEqual(tool_msg.tool_results[1].status, "refused")
        self.assertEqual([t.name for t in brain.seen[0]["tools"]],
                         ["list_files", "read_file", "write_file", "run_command", "web_fetch", "web_search",
                          "cli_hub_search", "network_tools"])
        self.assertIn("leash", brain.seen[0]["system"])
        self.assertIn("unclear", brain.seen[0]["system"])
        self.assertIn("outside your job", brain.seen[0]["system"])
        self.assertIn("tells you it is", brain.seen[0]["system"])
        self.assertIn("Never refuse", brain.seen[0]["system"])
        # every call is in the audit log; the session keeps what was asked, not the output
        self.assertEqual(len(rig.events("tool_call")), 3)
        self.assertEqual(len(rig.events("tool_result")), 3)
        stored = agent.sessions.load("s", door="test_chat", domain="private")["messages"][-1]
        self.assertEqual(len(stored["tools"]), 3)
        self.assertNotIn("hi from the jail", json.dumps(stored["tools"]))

    def test_tool_budget_stops_a_runaway_loop(self):
        rig = Rig()
        brain = ToolBrain([[("list_files", {"path": "."})]] * 50)
        agent = make_agent(brain, rig)
        result = agent.turn(session_id="s", text="loop forever", brain="gemini")
        limit = rig.cfg["tools"]["max_rounds_per_turn"]
        self.assertEqual(result.status, "incomplete")
        self.assertIn("tool budget", result.note)
        self.assertEqual(len(brain.seen), limit + 2)
        self.assertEqual([t["status"] for t in result.tools_used], ["ok"] * limit + ["refused"])
        self.assertEqual(result.counter["turn"]["details"]["brain_calls"], limit + 2)

    def test_failed_turn_still_counts_the_tokens_already_spent(self):
        from tolkienai.brains import BrainError
        rig = Rig()
        brain = ToolBrain([[("list_files", {"path": "."})], BrainError("free tier busy")])
        agent = make_agent(brain, rig)
        with self.assertRaises(BrainError):
            agent.turn(session_id="s", text="x", brain="gemini")
        self.assertEqual(agent.ledger.session_total("s")["total_tokens"], 110)

    def test_doors_without_tools_and_brains_without_tools_get_none(self):
        rig = Rig()
        cfg = base_cfg()
        cfg["doors"]["test_chat"]["tools"] = False
        brain = ToolBrain(["plain answer"])
        make_agent(brain, rig, cfg).turn(session_id="s", text="hi", brain="gemini")
        self.assertIsNone(brain.seen[0]["tools"])
        self.assertIn("switched off right now", brain.seen[0]["system"])
        self.assertNotIn("you have no tools", brain.seen[0]["system"])

        class NoTools(ToolBrain):
            supports_tools = False

            def send(self, messages, system, *, reasoning="medium", fast=False):  # the Slice 0 signature
                yield Completed("ok", Usage(1, 1, 2, True), "fake-1")

        self.assertEqual(make_agent(NoTools([]), rig).turn(session_id="s2", text="hi", brain="gemini").text, "ok")

    def test_config_cannot_loosen_the_leash(self):
        d = tmpdir()
        for bad in ({"policy": {"unknown_forms": "allow"}}, {"policy": {"command_approval_timeout_s": 601}},
                    {"policy": {"command_approval_timeout_s": 0}}, {"policy": {"sandbox": {"required": False}}},
                    {"policy": {"sandbox": {"timeout_s": 31}}}, {"policy": {"sandbox": {"outbound_network": True}}},
                    {"policy": {"sandbox": {"max_output_bytes_per_stream": 1048577}}},
                    {"tools": {"web_fetch": {"owner_linked_only": False}}}, {"tools": {"max_rounds_per_turn": 99}},
                    {"doors": {"public_tryit": {"tools": True}}}):
            (d / "c.json").write_text(json.dumps(bad))
            with self.assertRaises(config_mod.ConfigError, msg=str(bad)):
                config_mod.load_config(user_file=d / "c.json")
        (d / "c.json").write_text(json.dumps({"policy": {"command_execution_enabled": False,
                                                         "command_approval_timeout_s": 60}}))
        config_mod.load_config(user_file=d / "c.json")               # tightening is always allowed


# ---------------------------------------------------------------- Gemini tool-calling wire format

class _FakeGeminiTools(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        return

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append(body)
        last = body["contents"][-1]["parts"][-1]
        if "functionResponse" in last:
            parts = [{"text": "Disk is fine."}]
        else:
            parts = [{"text": "Checking. "},
                     {"functionCall": {"name": "run_command", "args": {"command": FREE_CMD, "reason": "disk"},
                                       "id": "fc-1"}, "thoughtSignature": "SIG123"}]
        chunk = {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
                 "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 5, "totalTokenCount": 55},
                 "modelVersion": "gemini-test"}
        payload = f"data: {json.dumps(chunk)}\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class GeminiToolCallingTests(unittest.TestCase):
    @needs_command_sandbox
    def test_declares_tools_and_round_trips_a_call_with_its_signature(self):
        server = HTTPServer(("127.0.0.1", 0), _FakeGeminiTools)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            d = tmpdir()
            secrets_file = d / "secrets.env"
            secrets_file.write_text("GEMINI_API_KEY=test-key-not-real-0001\n")
            secrets_file.chmod(0o600)
            brain = GeminiBrain("gemini", {"kind": "standard", "model": "gemini-test", "pricing": {},
                                           "api_base": f"http://127.0.0.1:{server.server_address[1]}/v1beta"},
                                Secrets(secrets_file))
            rig = Rig()
            agent = Agent(cfg=rig.cfg, secrets=Secrets(secrets_file), ledger=UsageLedger(d / "usage.json"),
                          sessions=SessionStore(d / "sessions"), brains={"gemini": brain}, tools=rig.gate)
            result = agent.turn(session_id="s", text="how full is the disk?", brain="gemini")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(result.text, "Checking. \nDisk is fine.")
        self.assertEqual(result.counter["turn"]["total_tokens"], 110)
        first, second = _FakeGeminiTools.requests
        declared = first["tools"][0]["functionDeclarations"]
        self.assertEqual([d["name"] for d in declared],
                         ["list_files", "read_file", "write_file", "run_command", "web_fetch", "web_search",
                          "cli_hub_search", "network_tools"])
        self.assertEqual(declared[3]["parameters"]["type"], "OBJECT")
        self.assertEqual(set(declared[4]["parameters"]["properties"]), {"url"})   # no method, no body: GET only
        model_turn, tool_turn = second["contents"][-2], second["contents"][-1]
        self.assertEqual(model_turn["role"], "model")
        self.assertEqual(model_turn["parts"][1]["thoughtSignature"], "SIG123")     # replayed untouched
        response = tool_turn["parts"][0]["functionResponse"]
        self.assertEqual((response["name"], response["id"]), ("run_command", "fc-1"))
        self.assertEqual(response["response"]["status"], "ok")
        self.assertIn(os.environ.get("COMPUTERNAME", "").lower() if WINDOWS else "Linux",
                      response["response"]["stdout"].lower() if WINDOWS else response["response"]["stdout"])
        self.assertEqual(rig.events("tool_result")[-1]["allowlist_id"], FREE_ID)


if __name__ == "__main__":
    unittest.main()
