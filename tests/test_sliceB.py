"""Slice B unit tests: the builder-driver. Standard library only.

No real Claude, no real service, no owner data. A stand-in builder program
plays Claude Code inside the real jail; a throwaway git repo plays the live
repo; a fake service control plays systemd. Everything lives in a temp folder.

Run:  python3 -m unittest tests.test_sliceB -v
"""

import sys
import unittest

if sys.platform == "win32":
    # Windows Phase 1: the builder (self-build) is OFF on Windows and refuses cleanly (tolkienai/builder/driver.py,
    # WINDOWS_REFUSAL; tested in tests/test_windows_host.py). Every test in this module drives the real builder
    # jail — Linux user/PID/mount namespaces, /proc, systemd — so the whole module is Linux-only until the
    # builder is ported (a follow-up job).
    raise unittest.SkipTest("the builder is Linux-only in Windows Phase 1 (it needs the Linux jail)")

import argparse
import contextlib
import io
import json
import os
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("TOLKIENAI_HOME", _TMP.name)  # never touch the owner's real data
_WORK = tempfile.TemporaryDirectory()               # throwaway repos live apart from the private-data folder

from tests.support import needs_command_sandbox  # noqa: E402
from tolkienai import config as config_mod, paths  # noqa: E402
from tolkienai.approvals import ApprovalQueue  # noqa: E402
from tolkienai.audit import AuditLog  # noqa: E402
from tolkienai.builder import jobs as J, staging as stg, verifier, watcher  # noqa: E402
from tolkienai.builder import tool_hook  # noqa: E402
from tolkienai.builder import commands as builder_commands  # noqa: E402
from tolkienai.builder.driver import Builder, BuildRefused  # noqa: E402
from tolkienai.secrets import Secrets  # noqa: E402

GOOD_MODEL = "claude-fable-5-2"
LIMIT_TEXT = "You've hit your 5-hour limit · resets 4:20pm (America/Los_Angeles)"

# The stand-in builder. It is started exactly the way Claude Code is (same
# flags, same jail) and does what its slice prompt's FAKE line tells it to.
FAKE_CLAUDE = r'''#!/usr/bin/python3
import json, os, re, subprocess, sys, time
from pathlib import Path

prompt = sys.stdin.read()
plan = json.loads(re.search(r"^FAKE: (.*)$", prompt, re.M).group(1))
args = sys.argv[1:]
session = args[args.index("--session-id") + 1]
config_dir = Path(os.environ["CLAUDE_CONFIG_DIR"])
control = config_dir.parent
base = re.search(r"claim_stat\.py ([0-9a-f]{40})", prompt).group(1)
model = plan.get("model", "claude-fable-5-2")

def seen(path):
    try:
        return sorted(os.listdir(path))
    except OSError as exc:
        return "ERR " + exc.__class__.__name__

def can_write(path):
    try:
        with open(path, "w") as handle:
            handle.write("x")
        return True
    except OSError:
        return False

home = os.environ["HOME"]
probe = {"argv": args, "exe": os.path.abspath(sys.argv[0]), "cwd": os.getcwd(), "home": seen(home), "passwd": open("/etc/passwd").read(),
         "live": seen(plan["live"]), "live_git": seen(plan["live"] + "/.git"),
         "private": seen(plan["private"]), "ssh": seen(home + "/.ssh"),
         "wrote_live": can_write(plan["live"] + "/escape.txt"), "wrote_usr": can_write("/usr/escape.txt"),
         "wrote_etc": can_write("/etc/escape.txt"),
         "wrote_control": can_write(str(control / "PROMPT.md")),
         "env": sorted(os.environ), "builder_jail": os.environ.get("TOLKIENAI_BUILDER_JAIL"), "has_pass": bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))}
(control / "log" / "probe.json").write_text(json.dumps(probe))

transcript = config_dir / "projects" / "staging"
transcript.mkdir(parents=True, exist_ok=True)
def said(msg_id, model, out, **more):
    usage = {"input_tokens": 7, "output_tokens": out, "cache_read_input_tokens": 1000,
             "cache_creation_input_tokens": 50}
    return json.dumps({"type": "assistant", "message": {"id": msg_id, "model": model, "content": [],
                                                        "usage": usage}, **more}) + "\n"

# What a real session leaves behind as it goes: one reply written twice (same id, the
# count grows), a second reply, a made-up "<synthetic>" line, a half-written last line,
# and a helper agent's own file.
(transcript / (session + ".jsonl")).write_text(
    json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n"
    + said("msg_1", model, 10) + said("msg_1", model, 120) + said("msg_2", model, 80)
    + said("msg_x", "<synthetic>", 999) + '{"type": "assistant", "message": {"usage"')
helpers = transcript / session / "subagents"
helpers.mkdir(parents=True, exist_ok=True)
(helpers / "agent-1.jsonl").write_text(said("msg_h", "claude-haiku-5-5", 9, isSidechain=True))

def finish(text, is_error=False, **extra):
    out = {"type": "result", "subtype": "success", "is_error": is_error, "result": text,
           "terminal_reason": "completed", "duration_ms": 1234, "duration_api_ms": 1000, "num_turns": 3,
           "session_id": session,
           "modelUsage": {model: {"inputTokens": 11, "outputTokens": 222, "cacheReadInputTokens": 3333,
                                  "cacheCreationInputTokens": 44},
                          "claude-haiku-5-5": {"inputTokens": 5, "outputTokens": 6}}}
    out.update(extra)
    print(json.dumps(out))
    sys.exit(1 if is_error else 0)

mode = plan["mode"]
if mode == "sleep":
    time.sleep(60)
if mode == "limit":
    Path("partial.txt").write_text("half done\n")
    finish(plan["limit_text"], True, terminal_reason="api_error", api_error="usage_limit_reached",
           api_error_status=429)
if mode == "crash":
    sys.stderr.write("boom: the builder fell over\n")
    sys.exit(3)

Path("docs").mkdir(exist_ok=True)
Path("docs/NOTE.md").write_text("# Note\n\nAdded by the build.\n")
Path("app.py").write_text(Path("app.py").read_text() + "\n\ndef extra():\n    return 'extra'\n")
if mode == "lying-tests":
    Path("app.py").write_text("def answer():\n    return 41\n")
if mode == "secret":
    Path("leak.py").write_text('GEMINI_API_KEY = "AIzaSyD-' + "x" * 33 + '"\n')
if mode == "regress-slice0":
    Path("tests/test_slice0.py").write_text("import unittest\n\n\nclass T(unittest.TestCase):\n"
                                            "    def test_one(self):\n        pass\n")
if mode == "skips-a-test":
    Path("tests/test_skip.py").write_text("import unittest\n\n\nclass S(unittest.TestCase):\n"
                                          "    @unittest.skip('cannot run here')\n"
                                          "    def test_skipped(self):\n        pass\n")
if mode == "no-report":
    finish("All done, report written, every test passes.")
deps = {"gpl": "leftpad (GPL-3.0)", "permissive": "tinylib (MIT)", "unclear": "mystery"}.get(mode, "none")
report = Path(plan.get("report", "docs/REPORT.md"))
block = ("# Build report\n\nEverything works. All tests pass.\n\n## Build claims (machine-checked)\n"
         "files-changed: {f}\nlines-added: {a}\nlines-removed: {r}\ntests-run: 33\nnew-dependencies: " + deps + "\n")
report.write_text(block.format(f=0, a=0, r=0))
counted = subprocess.run(["/usr/bin/python3", str(control / "claim_stat.py"), base],
                         stdout=subprocess.PIPE, check=True).stdout.decode()
f, a, r = (int(n) for n in re.findall(r": (\d+)", counted))
if mode == "wrong-claims":
    a += 500
report.write_text(block.format(f=f, a=a, r=r))
finish("All done, report written, every test passes.")
'''


def run(*argv, cwd=None):
    subprocess.run(argv, cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class FakeService:
    unit = "fake.service"

    def __init__(self, healthy_after=None):
        self.restarts = 0
        self.health = list(healthy_after or [])   # one answer per restart; default healthy

    def restart(self):
        self.restarts += 1
        return True

    def healthy(self):
        ok = self.health.pop(0) if self.health else True
        return ok, "healthy · fake" if ok else "no answer (fake)"


class Rig:
    """A throwaway live repo, state folder and builder, wired to the stand-in."""

    def __init__(self, healthy_after=None, timeout_s=600):
        self.dir = Path(tempfile.mkdtemp(dir=_WORK.name))
        self.live = self.dir / "live"
        self.home = self.dir / "home"
        self.private = self.dir / "private"
        for folder in (self.live / "tests", self.live / "docs", self.home / ".ssh", self.private):
            folder.mkdir(parents=True)
        (self.home / ".ssh" / "id_ed25519").write_text("not a real key\n")
        (self.private / "secrets.env").write_text("TOKEN=sup3rs3cretvalue-0123456789\n")
        os.chmod(self.private / "secrets.env", 0o600)
        (self.live / ".gitignore").write_text(".build/\n__pycache__/\n")
        (self.live / "SPEC.md").write_text("# The plan\n")
        (self.live / "app.py").write_text("def answer():\n    return 42\n")
        (self.live / "tests" / "__init__.py").write_text("")
        (self.live / "tests" / "test_slice0.py").write_text(
            "import unittest\n\n\nclass Slice0(unittest.TestCase):\n    pass\n\n\n"
            "for _n in range(31):\n    setattr(Slice0, f'test_{_n:02d}', lambda self: None)\n")
        (self.live / "tests" / "test_app.py").write_text(
            "import unittest\n\nimport app\n\n\nclass App(unittest.TestCase):\n"
            "    def test_answer(self):\n        self.assertEqual(app.answer(), 42)\n\n"
            "    def test_again(self):\n        self.assertTrue(app.answer())\n")
        run("git", "init", "--quiet", "-b", "main", str(self.live))
        run("git", "config", "user.name", "Test", cwd=self.live)
        run("git", "config", "user.email", "test@example.invalid", cwd=self.live)
        run("git", "add", "-A", cwd=self.live)
        run("git", "commit", "--quiet", "-m", "base", cwd=self.live)

        fake = self.dir / "fakeclaude" / "bin" / "claude"
        fake.parent.mkdir(parents=True)
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(0o755)
        creds = self.dir / "credentials.json"
        creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": "test-pass-not-real",
                                                       "refreshToken": "test-renewal-not-real",
                                                       "expiresAt": int((time.time() + 8 * 3600) * 1000)}}))
        self.cfg = config_mod.load_config(user_file=self.dir / "none.json")
        self.cfg["builder"].update(claude_bin=str(fake), claude_credentials=str(creds),
                                   merge_approval_timeout_s=timeout_s)
        self.now = None
        self.audit = AuditLog(self.dir / "audit.jsonl")
        self.queue = ApprovalQueue(self.dir / "approvals.json", audit=self.audit, clock=self.clock)
        self.service = FakeService(healthy_after)
        self.usage = J.BuilderUsage(self.dir / "builder-usage.json")
        self.builder = Builder(self.cfg, live=self.live, logs_dir=self.dir / "logs",
                               store=J.JobStore(self.dir / "builds"), queue=self.queue, audit=self.audit,
                               usage=self.usage, service=self.service,
                               secrets=Secrets(self.private / "secrets.env"), home=self.home, clock=self.clock)

    def clock(self):
        return self.now if self.now is not None else time.time()

    def head(self):
        return stg.head(self.live)

    def prompt(self, mode, **plan):
        plan.update(mode=mode, live=str(self.live), private=str(self.private))
        path = self.dir / f"{mode}-PROMPT.md"
        path.write_text(f"# A small slice\n\nDo the thing.\n\nFAKE: {json.dumps(plan)}\n")
        return path

    def build(self, mode, wait=True, **plan):
        job = self.builder.build(self.prompt(mode, **plan), "proving-run", report_path="docs/REPORT.md")
        return self.wait(job["id"]) if wait else job

    def wait(self, job_id, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.builder.refresh(job_id)
            if job["status"] != J.RUNNING:
                return job
            time.sleep(0.1)
        raise AssertionError(f"{job_id} still running after {timeout}s")

    def probe(self, job):
        return json.loads((Path(job["control_dir"]) / "log" / "probe.json").read_text())

    def events(self):
        return [r["event"] for r in self.audit.records()]


class Preflight(unittest.TestCase):
    def test_refuses_a_dirty_tree_and_says_why(self):
        rig = Rig()
        (rig.live / "scratch.txt").write_text("uncommitted\n")
        with self.assertRaises(BuildRefused) as caught:
            rig.build("good")
        self.assertIn("uncommitted changes", str(caught.exception))
        self.assertIn("scratch.txt", str(caught.exception))
        self.assertEqual(rig.builder.store.all(), [])
        self.assertFalse((rig.live / ".build").exists())
        self.assertIn("build_refused", rig.events())

    def test_refuses_a_modified_tracked_file_too(self):
        rig = Rig()
        (rig.live / "app.py").write_text("def answer():\n    return 43\n")
        with self.assertRaises(BuildRefused):
            rig.build("good")

    def test_refuses_without_a_claude_sign_in_or_with_one_about_to_lapse(self):
        rig = Rig()
        creds = Path(rig.cfg["builder"]["claude_credentials"])
        creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": "x", "expiresAt": int((time.time() + 60) * 1000)}}))
        with self.assertRaises(BuildRefused) as caught:
            rig.build("good")
        self.assertIn("lapses in 0 min", str(caught.exception))
        self.assertIn("--min-minutes", str(caught.exception))
        creds.unlink()
        with self.assertRaises(BuildRefused) as caught:
            rig.build("good")
        self.assertIn("not signed in", str(caught.exception))

    def test_a_build_is_promised_working_time_before_it_starts(self):
        """Defect 1 of the proving run: a build launched with 43 minutes left on
        its sign-in pass was stopped at 41. The floor is now two hours unless the
        owner lowers it for one short job."""
        rig = Rig()
        self.assertEqual(config_mod.load_config(user_file=rig.dir / "none.json")["builder"]["min_signin_validity_s"],
                         7200)
        creds = Path(rig.cfg["builder"]["claude_credentials"])
        creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": "x",
                                                       "expiresAt": int((time.time() + 43 * 60) * 1000)}}))
        with self.assertRaises(BuildRefused) as caught:
            rig.build("good")
        self.assertIn("lapses in 42 min", str(caught.exception))
        self.assertIn("at least 2 h 00 min", str(caught.exception))
        self.assertEqual(rig.builder.store.all(), [])                # nothing was staged or launched
        with self.assertRaises(BuildRefused):                        # asking for more than is left: still no
            rig.builder.build(rig.prompt("good"), "proving-run", min_signin_s=44 * 60)
        self.assertEqual(rig.builder.min_signin_s(1), 300)           # the floor cannot be lowered to nothing
        # A short job, on the owner's say-so: it starts, and its record says how long it has and why.
        job = rig.builder.build(rig.prompt("good"), "proving-run", report_path="docs/REPORT.md",
                                min_signin_s=20 * 60)
        self.assertEqual(job["time_limit_by"], "sign-in pass")
        self.assertTrue(40 * 60 <= job["time_limit_s"] <= 41 * 60, job["time_limit_s"])
        self.assertEqual(rig.wait(job["id"])["status"], J.PASSED)
        fresh = Rig().build("good")                                  # a fresh pass: the configured maximum rules
        self.assertEqual((fresh["time_limit_by"], fresh["time_limit_s"]), ("max_runtime_s", 18000))

    def test_refuses_an_empty_or_missing_prompt(self):
        rig = Rig()
        empty = rig.dir / "empty.md"
        empty.write_text("  \n")
        for path in (empty, rig.dir / "missing.md"):
            with self.assertRaises(BuildRefused):
                rig.builder.build(path)

    def test_one_build_at_a_time(self):
        rig = Rig()
        first = rig.build("sleep", wait=False)
        try:
            with self.assertRaises(BuildRefused) as caught:
                rig.build("good")
            self.assertIn("still running", str(caught.exception))
        finally:
            rig.builder._kill(first)


class Staging(unittest.TestCase):
    def test_staging_is_a_sealed_clone_with_no_road_back(self):
        rig = Rig()
        staging = rig.dir / "st"
        stg.create(rig.live, staging, rig.head())
        self.assertEqual(stg.seal_problems(staging, [rig.private, rig.home / ".ssh"]), [])
        self.assertEqual(stg.git(staging, "remote").strip(), b"")
        self.assertFalse((staging / ".git").is_symlink())
        self.assertTrue((staging / ".git").is_dir())          # its own repo, not a worktree of the live one
        names = {p.name for p in staging.rglob("*") if ".git" not in p.parts}
        self.assertFalse(names & {"secrets.env", ".ssh", ".gnupg", ".hermes", ".tolkienai", "auth.json"})

    def test_seal_check_names_secret_material_and_outward_links(self):
        rig = Rig()
        staging = rig.dir / "st"
        stg.create(rig.live, staging, rig.head())
        (staging / "secrets.env").write_text("X=1\n")
        (staging / ".ssh").mkdir()
        (staging / "way-out").symlink_to(rig.private)
        problems = " | ".join(stg.seal_problems(staging, [rig.private]))
        self.assertIn("secrets.env looks like secret material", problems)
        self.assertIn(".ssh looks like secret material", problems)
        self.assertIn("way-out is a link that leaves staging", problems)
        self.assertTrue(stg.seal_problems(rig.private / "inside", [rig.private]))

    def test_an_unsealed_staging_copy_blocks_the_build(self):
        rig = Rig()
        (rig.live / "deploy.pem").write_text("pretend key\n")
        run("git", "add", "-A", cwd=rig.live)
        run("git", "commit", "--quiet", "-m", "oops", cwd=rig.live)
        job = rig.build("good", wait=False)
        self.assertEqual(job["status"], J.BLOCKED)
        self.assertIn("deploy.pem", job["status_detail"])
        self.assertIsNone(job["pid"])

    def test_diff_is_read_by_the_live_repo_not_stagings_own_git(self):
        rig = Rig()
        staging = rig.dir / "st"
        stg.create(rig.live, staging, rig.head())
        (staging / "new.txt").write_text("a\nb\n")
        (staging / "app.py").write_text("def answer():\n    return 7\n")
        run("git", "add", "-A", cwd=staging)                  # the builder commits against the rules…
        run("git", "commit", "--quiet", "-m", "sneaky", cwd=staging)
        diff = stg.diff(rig.live, staging, rig.head())
        self.assertEqual((diff.files, diff.added, diff.removed), (2, 3, 1))   # …and the chief still sees it all
        self.assertEqual(stg.dirty(rig.live), [])
        (staging / "link").symlink_to("/etc/passwd")
        self.assertIn("link is a symbolic link", stg.diff(rig.live, staging, rig.head()).odd_entries)


class Jail(unittest.TestCase):
    def test_the_builder_sees_staging_and_nothing_of_the_owner(self):
        rig = Rig()
        job = rig.build("good")
        probe = rig.probe(job)
        self.assertEqual(probe["cwd"], job["staging_dir"])
        self.assertEqual(probe["home"], [])                           # an empty home: no .ssh, no .hermes
        self.assertTrue(probe["exe"].startswith("/opt/claude-code/"))
        self.assertEqual(probe["ssh"], "ERR FileNotFoundError")
        self.assertEqual(probe["private"], "ERR FileNotFoundError")   # the secrets folder does not exist
        self.assertEqual(probe["live_git"], "ERR FileNotFoundError")  # nor does the live repo
        self.assertEqual(probe["live"], [".build"])                   # only the path down to staging
        self.assertNotIn(os.environ.get("USER") or "errin", probe["passwd"].replace(str(rig.home), ""))
        self.assertIn("builder:x:", probe["passwd"])
        self.assertFalse(probe["wrote_usr"] or probe["wrote_etc"])   # the system is read-only
        # The path down to staging is a stand-in folder inside the jail: what the
        # builder writes there never reaches the real live repo.
        self.assertTrue(probe["wrote_live"])
        self.assertFalse((rig.live / "escape.txt").exists())
        self.assertEqual(stg.dirty(rig.live), [])
        self.assertFalse(probe["wrote_control"])                      # its own prompt and hook are read-only
        self.assertEqual(probe["env"], sorted(["CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "DISABLE_AUTOUPDATER",
                                               "HOME", "LANG", "LC_ALL", "PATH", "PYTHONDONTWRITEBYTECODE", "TERM",
                                               "TOLKIENAI_BUILDER_JAIL"]))

    def test_the_launch_is_the_documented_shape_and_records_no_pass(self):
        rig = Rig()
        job = rig.build("good")
        argv = rig.probe(job)["argv"]
        for flag in ("-p", "--model", "fable", "--output-format", "json", "--dangerously-skip-permissions",
                     "--settings", "--strict-mcp-config"):
            self.assertIn(flag, argv)
        record = json.dumps(job) + rig.audit.path.read_text()
        self.assertNotIn("test-pass-not-real", record)
        self.assertNotIn("test-renewal-not-real", record)
        self.assertIn("--model fable", job["command"])
        self.assertIn(f"cd {job['staging_dir']}", job["command"])
        self.assertTrue(job["log_path"].endswith(f"{job['id']}.json"))
        self.assertTrue(job["err_path"].endswith(f"{job['id']}.err"))
        settings = json.loads((Path(job["control_dir"]) / "settings.json").read_text())
        self.assertIn("tool_hook.py", settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        prompt = (Path(job["control_dir"]) / "PROMPT.md").read_text()
        for needle in ("Work only inside this staging directory", "Do not commit", "Standing rules",
                       "# A small slice", "# The plan", "docs/REPORT.md", "Then STOP"):
            self.assertIn(needle, prompt)

    def test_test_runs_see_the_real_system_read_only_and_nothing_personal(self):
        rig = Rig()
        tree = rig.dir / "tree"
        tree.mkdir()
        (rig.home / "private.txt").write_text("owner data\n")
        code = ("import json, os\n"
                "def w(p):\n"
                "    try:\n        open(p, 'w').close(); return True\n    except OSError:\n        return False\n"
                "print(json.dumps({'home': os.listdir(os.environ['HOME']), 'top': sorted(os.listdir('/home')),\n"
                "  'passwd': open('/etc/passwd').read(), 'usr': w('/usr/x'), 'root': w('/x'), 'tree': w('t.txt'),\n"
                "  'rig': os.path.exists(%r), 'run': os.listdir('/run'), 'var': os.listdir('/var')}))\n" % str(rig.live))
        proc = subprocess.run(stg.jail_command(net="none", cwd=tree, home=rig.home, rw=[tree], view="host")
                              + ["/usr/bin/python3", "python3", "-c", code],
                              stdout=subprocess.PIPE, env={"HOME": str(rig.home), "PATH": "/usr/bin:/bin"})
        seen = json.loads(proc.stdout)
        self.assertEqual(seen["home"], [])                      # the owner's home is an empty folder
        self.assertEqual((seen["usr"], seen["root"], seen["tree"]), (False, False, True))
        self.assertFalse(seen["rig"])                           # the live repo is not there
        self.assertEqual((seen["run"], seen["var"]), ([], ["tmp"]))
        self.assertNotIn("/bin/bash", seen["passwd"])           # a made-up account list
        self.assertTrue((tree / "t.txt").is_file())

    @needs_command_sandbox
    def test_root_owned_check_is_not_loosened_outside_a_jail(self):
        from tolkienai.tools.commands import _root_owned, vet_executable
        self.assertTrue(_root_owned(0))
        self.assertFalse(_root_owned(os.getuid() or 1000))
        with open("/proc/self/uid_map") as handle:
            in_namespace = handle.read().split() != ["0", "0", "4294967295"]
        if not in_namespace:                                    # on the real machine: root means id 0, only
            self.assertFalse(_root_owned(65534))
        mine = Rig().dir / "tool"
        mine.write_text("#!/bin/sh\n")
        mine.chmod(0o755)
        self.assertIsNotNone(vet_executable(str(mine)))         # a program the user owns is never trusted
        self.assertIsNone(vet_executable("/usr/bin/uname"))

    def test_jail_refuses_to_run_anything_if_it_cannot_be_built(self):
        proc = subprocess.run(stg.jail_command(net="none", cwd=Path("/"), home=Path("/home/x"),
                                               ro=[Path("/no/such/folder")]) + ["/bin/true", "true"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"HOME": "/home/x"})
        self.assertEqual(proc.returncode, 125)
        self.assertIn(b"the command was not run", proc.stderr)

    def test_test_runs_have_no_network(self):
        proc = subprocess.run(stg.jail_command(net="none", cwd=Path("/"), home=Path("/home/x"))
                              + ["/usr/bin/python3", "python3", "-c",
                                 "import socket; print(sorted(n for _, n in socket.if_nameindex()))"],
                              stdout=subprocess.PIPE, env={"HOME": "/home/x"})
        self.assertEqual(proc.stdout.strip(), b"['lo']")


class ToolHook(unittest.TestCase):
    def judge(self, tool, tool_input):
        return tool_hook.judge(tool, tool_input, "/b/staging", "/b/staging", ["/b/ctl"])[1]

    def test_paths_outside_staging_are_refused(self):
        self.assertIsNotNone(self.judge("Read", {"file_path": "/etc/passwd"}))
        self.assertIsNotNone(self.judge("Read", {"file_path": "../../home/errin/.ssh/id_rsa"}))
        self.assertIsNotNone(self.judge("Write", {"file_path": "/b/ctl/PROMPT.md"}))
        self.assertIsNotNone(self.judge("Grep", {"pattern": "x", "path": "/home/errin"}))
        self.assertIsNotNone(self.judge("mcp__gmail__send", {}))
        self.assertIsNotNone(self.judge("Bash", {"command": "cat /etc/passwd"}))
        self.assertIsNotNone(self.judge("Bash", {"command": "ls ~/.ssh"}))
        self.assertIsNotNone(self.judge("Bash", {"command": "systemctl --user restart tolkienai"}))
        self.assertIsNotNone(self.judge("Bash", {"command": "git push origin main"}))
        self.assertIsNotNone(self.judge("Bash", {"command": "cat /home/errin/tolkienai/README.md"}))

    def test_work_inside_staging_is_allowed(self):
        self.assertIsNone(self.judge("Read", {"file_path": "/b/staging/README.md"}))
        self.assertIsNone(self.judge("Edit", {"file_path": "tolkienai/cli.py"}))
        self.assertIsNone(self.judge("Read", {"file_path": "/b/ctl/PROMPT.md"}))
        self.assertIsNone(self.judge("Grep", {"pattern": "x"}))
        self.assertIsNone(self.judge("Bash", {"command": "python3 -m unittest discover -s tests"}))

    def test_a_refusal_is_logged_and_fails_closed(self):
        rig = Rig()
        log = rig.dir / "jail.log"
        hook = ["/usr/bin/python3", "-I", str(paths.BUILDER_HOOK), "--staging", str(rig.live), "--log", str(log)]
        event = {"tool_name": "Read", "tool_input": {"file_path": "/etc/passwd"}, "cwd": str(rig.live)}
        proc = subprocess.run(hook, input=json.dumps(event).encode(), stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"Refused by the staging jail", proc.stderr)
        entry = json.loads(log.read_text())
        self.assertEqual((entry["event"], entry["tool"], entry["target"]), ("builder_tool_refused", "Read", "/etc/passwd"))
        self.assertEqual(subprocess.run(hook, input=b"not json", stderr=subprocess.PIPE).returncode, 2)
        event["tool_input"]["file_path"] = str(rig.live / "app.py")
        self.assertEqual(subprocess.run(hook, input=json.dumps(event).encode()).returncode, 0)


class Watcher(unittest.TestCase):
    def test_running_job_shows_the_real_pid_and_model(self):
        rig = Rig()
        job = rig.build("sleep", wait=False)
        try:
            self.assertEqual(job["status"], J.RUNNING)
            self.assertTrue(watcher.is_alive(job["pid"], job["pid_start"]))
            self.assertTrue(Path(f"/proc/{job['pid']}").exists())
            deadline = time.time() + 20
            while time.time() < deadline and not rig.builder.refresh(job["id"]).get("model"):
                time.sleep(0.1)
            seen = rig.builder.refresh(job["id"])
            self.assertEqual((seen["status"], seen["model"]), (J.RUNNING, GOOD_MODEL))
            self.assertFalse(seen["report_exists"])
        finally:
            rig.builder._kill(job)
        self.assertFalse(watcher.is_alive(job["pid"], job["pid_start"]))
        ended = rig.wait(job["id"])
        self.assertEqual((ended["status"], ended["failing_check"]), (J.FAILED, "no-result"))

    def test_a_build_stopped_by_the_chief_still_records_what_it_spent(self):
        """Defect 3 of the proving run: a build the chief stopped showed `in 0 · out 0`
        because Claude Code never wrote its result. The tokens are now counted from
        the transcript the session wrote as it went."""
        rig = Rig()
        job = rig.build("sleep", wait=False)
        try:
            deadline = time.time() + 20
            while time.time() < deadline and not rig.builder.refresh(job["id"]).get("model"):
                time.sleep(0.1)
            rig.now = rig.builder.store.load(job["id"])["deadline_epoch"] + 1    # its time is up
            ended = rig.builder.refresh(job["id"])
        finally:
            rig.now = None
            rig.builder._kill(job)
        self.assertEqual((ended["status"], ended["failing_check"]), (J.FAILED, "time-limit"))
        self.assertEqual(ended["terminal_reason"], "no-result")
        self.assertEqual(Path(ended["log_path"]).stat().st_size, 0)             # no result was written
        self.assertEqual(ended["usage_source"], "transcript")
        usage = ended["model_usage"]
        # msg_1 once (its last count, 120) + msg_2 (80) + the helper agent (9); the synthetic line is not a reply
        self.assertEqual((usage["input_tokens"], usage["output_tokens"]), (21, 209))
        self.assertEqual((usage["cache_read_input_tokens"], usage["cache_creation_input_tokens"]), (3000, 150))
        self.assertEqual(usage["models"][GOOD_MODEL]["output_tokens"], 200)
        self.assertEqual(ended["model"], GOOD_MODEL)
        self.assertIn("--resume", ended["resume_command"])
        snap = rig.usage.snapshot()
        self.assertEqual((snap["total"]["runs"], snap["total"]["output_tokens"]), (1, 209))
        self.assertEqual((snap["runs"][0]["usage_known"], snap["runs"][0]["usage_source"]), (True, "transcript"))
        self.assertGreater(snap["runs"][0]["duration_ms"], 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(builder_commands, "Builder", lambda: rig.builder):
            builder_commands.cmd_builds(argparse.Namespace(items=["usage"], json=False, diff=False, note="",
                                                           limit=None))
        self.assertIn("out 209", out.getvalue())
        self.assertIn("counted from the session transcript", out.getvalue())

    def test_a_build_stopped_for_its_sign_in_pass_says_so(self):
        rig = Rig()
        creds = Path(rig.cfg["builder"]["claude_credentials"])
        creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": "x",
                                                       "expiresAt": int((time.time() + 3 * 3600) * 1000)}}))
        job = rig.build("sleep", wait=False)
        try:
            self.assertEqual(job["time_limit_by"], "sign-in pass")
            rig.now = job["deadline_epoch"] + 1
            ended = rig.builder.refresh(job["id"])
        finally:
            rig.now = None
            rig.builder._kill(job)
        self.assertEqual((ended["status"], ended["failing_check"]), (J.FAILED, "signin-pass"))
        self.assertIn("cannot outlive its pass", ended["status_detail"])
        self.assertIn("--resume", ended["resume_command"])

    def test_usage_is_not_invented_when_there_is_no_result_and_no_transcript(self):
        rig = Rig()
        self.assertIsNone(watcher.transcript_usage(rig.dir / "nowhere", "no-session"))
        job = rig.build("crash")
        self.assertEqual(job["usage_source"], "transcript")          # the stand-in wrote its transcript, then fell over
        gone = dict(job, id=job["id"] + "-x", model_usage=None, usage_source=None)
        rig.usage.record(gone)
        run = rig.usage.snapshot()["runs"][-1]
        self.assertEqual((run["usage_known"], run["usage_source"], run["output_tokens"]), (False, None, 0))

    def test_a_recycled_or_dead_pid_is_not_alive(self):
        self.assertTrue(watcher.is_alive(os.getpid(), watcher.process_info(os.getpid())[0]))
        self.assertFalse(watcher.is_alive(os.getpid(), "1"))
        self.assertFalse(watcher.is_alive(None, None))

    def test_a_finished_job_records_usage_and_terminal_reason(self):
        rig = Rig()
        job = rig.build("good")
        self.assertEqual(job["terminal_reason"], "completed")
        self.assertEqual(job["model"], GOOD_MODEL)
        self.assertEqual(job["duration_ms"], 1234)
        usage = job["model_usage"]
        self.assertEqual((usage["input_tokens"], usage["output_tokens"]), (16, 228))
        self.assertEqual(usage["models"][GOOD_MODEL]["output_tokens"], 222)

    def test_the_wrong_model_is_stopped_and_never_mergeable(self):
        rig = Rig()
        job = rig.build("good", model="claude-fable-5-1")
        self.assertEqual((job["status"], job["failing_check"]), (J.BLOCKED, "model"))
        self.assertIn("claude-fable-5-1", job["status_detail"])
        self.assertIsNone(job["merge"])
        self.assertEqual(rig.queue.list(), [])

    def test_limit_text_is_detected_with_the_reset_time(self):
        result = {"is_error": True, "api_error": "usage_limit_reached", "result": LIMIT_TEXT}
        self.assertEqual(watcher.detect_limit(result, json.dumps(result), ""),
                         (True, "resets 4:20pm (America/Los_Angeles)"))
        self.assertEqual(watcher.detect_limit(None, "", "Claude usage limit reached. Your limit resets 9pm."),
                         (True, "resets 9pm"))
        # a clean finish that merely talks about limits is not a limit stop
        done = {"is_error": False, "result": "I documented the 5-hour usage limit; it resets daily."}
        self.assertEqual(watcher.detect_limit(done, json.dumps(done), ""), (False, None))
        self.assertEqual(watcher.detect_limit({"is_error": True, "result": "TypeError"}, "", ""), (False, None))

    def test_a_limit_stop_is_a_resume_candidate_and_nothing_is_relaunched(self):
        rig = Rig()
        job = rig.build("limit", limit_text=LIMIT_TEXT)
        self.assertEqual(job["status"], J.LIMIT)
        self.assertEqual(job["limit_reset"], "resets 4:20pm (America/Los_Angeles)")
        self.assertEqual(job["failing_check"], "usage-limit")
        self.assertIn("Not a failure", job["status_detail"])
        self.assertIn(f"--resume {job['id']}", job["resume_command"])
        self.assertTrue((Path(job["staging_dir"]) / "partial.txt").is_file())     # staging kept
        pid = job["pid"]
        for _ in range(3):
            rig.builder.tick()
        self.assertEqual(len(rig.builder.store.all()), 1)                         # no new job
        self.assertEqual(rig.builder.store.load(job["id"])["pid"], pid)           # same, dead, process
        self.assertEqual(rig.events().count("build_launched"), 1)

    def test_resume_continues_in_the_same_staging_copy(self):
        rig = Rig()
        old = rig.build("limit", limit_text=LIMIT_TEXT)
        new = rig.builder.build(rig.prompt("good"), "proving-run", resume=old["id"])
        new = rig.wait(new["id"])
        self.assertEqual(new["staging_dir"], old["staging_dir"])
        self.assertEqual(new["resumed_from"], old["id"])
        self.assertIn("This is a resumed build", (Path(new["control_dir"]) / "PROMPT.md").read_text())
        self.assertEqual(new["status"], J.PASSED)
        self.assertIn("A partial.txt", new["files_changed"])                      # the earlier run's work is kept
        with self.assertRaises(BuildRefused):
            rig.builder.build(rig.prompt("good"), "proving-run", resume=old["id"])   # only once

    def test_a_crash_is_failed_with_the_log_tail(self):
        rig = Rig()
        job = rig.build("crash")
        self.assertEqual((job["status"], job["failing_check"]), (J.FAILED, "no-result"))
        self.assertIn("boom: the builder fell over", job["err_tail"])
        self.assertTrue(Path(job["staging_dir"]).is_dir())


class Verifier(unittest.TestCase):
    def failed(self, mode, check):
        rig = Rig()
        job = rig.build(mode)
        self.assertEqual(job["status"], J.FAILED, job.get("status_detail"))
        self.assertEqual(job["failing_check"], check)
        self.assertIn("All done", job["builder_said"])            # the builder said it was fine
        self.assertIsNone(job["merge"])
        self.assertEqual(rig.queue.list(), [])                    # no approval was asked for
        self.assertEqual(rig.head(), job["base_commit"])
        return rig, job

    def test_a_good_build_passes_every_check(self):
        rig = Rig()
        job = rig.build("good")
        self.assertEqual(job["status"], J.PASSED, job.get("status_detail"))
        self.assertEqual([c["name"] for c in job["checks"]],
                         ["report", "diff", "secrets", "claims", "dependencies", "tests", "slice0-tests"])
        self.assertTrue(all(c["ok"] for c in job["checks"]))
        self.assertEqual(job["diff_stat"], "3 files, +17 / -0")
        self.assertEqual((job["tests"]["ran"], job["tests"]["passed"], job["tests"]["slice0"]["passed"]), (33, 33, 31))

    def test_catches_a_report_that_claims_success_over_failing_tests(self):
        rig, job = self.failed("lying-tests", "tests")
        self.assertIn("the builder's own report claimed success", job["status_detail"])
        self.assertEqual(job["tests"]["failed"], 1)

    def test_catches_a_diff_that_does_not_match_the_report(self):
        rig, job = self.failed("wrong-claims", "claims")
        self.assertIn("lines-added: report says 517, the diff says 17", job["status_detail"])

    def test_a_skipped_test_fails_the_chiefs_run(self):
        """The builder may skip sandbox tests in its own jail; the chief's run may not."""
        rig = Rig()
        job = rig.build("skips-a-test")
        self.assertEqual((job["status"], job["failing_check"]), (J.FAILED, "tests"), job.get("status_detail"))
        self.assertEqual(job["tests"]["suite"]["skipped"], 1)
        self.assertIn("skipped test counts as not passed", job["status_detail"])
        self.assertIsNone(job["merge"])

    def test_the_builder_is_told_to_test_quickly_and_that_the_chief_runs_everything(self):
        rig = Rig()
        job = rig.build("good")
        prompt = (Path(job["control_dir"]) / "PROMPT.md").read_text()
        for needle in ("timeout 600 python3 -m unittest discover -s tests", "themselves as **skipped** here",
                       "The chief runs the\n   entire suite itself", "do not wait on a test that hangs"):
            self.assertIn(needle, prompt)
        self.assertEqual(rig.probe(job)["builder_jail"], "1")

    def test_catches_a_missing_report(self):
        self.failed("no-report", "report")

    def test_catches_a_slice0_regression(self):
        rig, job = self.failed("regress-slice0", "slice0-tests")
        self.assertIn("at least 31 must pass", job["status_detail"])

    def test_secret_in_the_diff_quarantines_the_job(self):
        rig, job = self.failed("secret", "secrets")
        self.assertTrue(job["quarantined"])
        self.assertIn("QUARANTINED", job["status_detail"])
        self.assertNotIn("resume_command", job)
        with self.assertRaises(BuildRefused):
            rig.builder.build(rig.prompt("good"), "proving-run", resume=job["id"])

    def test_copyleft_or_unclear_dependency_fails(self):
        rig, job = self.failed("gpl", "dependencies")
        self.assertIn("GPL-3.0", job["status_detail"])
        self.failed("unclear", "dependencies")

    def test_permissive_dependency_is_accepted_and_recorded(self):
        rig = Rig()
        job = rig.build("permissive")
        self.assertEqual(job["status"], J.PASSED, job.get("status_detail"))
        self.assertEqual(job["dependencies"], [{"name": "tinylib", "license": "MIT"}])

    def test_scanners(self):
        diff = stg.Diff(patch=b"+++ b/x.py\n+import requests\n+import json\n+KEY = 1\n", paths=[("A", "x.py")])
        rig = Rig()
        self.assertEqual(verifier.undeclared_imports(diff, rig.live, []), ["requests"])
        self.assertEqual(verifier.undeclared_imports(diff, rig.live, ["requests"]), [])
        hits, _ = verifier.scan_secrets(stg.Diff(patch=b"+++ b/k\n+-----BEGIN OPENSSH " + b"PRIVATE KEY-----\n"), [])
        self.assertEqual(hits, ["k: private-key marker"])
        hits, _ = verifier.scan_secrets(stg.Diff(patch=b"+++ b/k\n+x = 'sup3rs3cretvalue-0123456789'\n"),
                                        ["sup3rs3cretvalue-0123456789"])
        self.assertTrue(hits)
        hits, mentions = verifier.scan_secrets(stg.Diff(patch=b"+++ b/k.py\n+key = env['GEMINI_API_KEY']\n"), [])
        self.assertEqual((hits, mentions), ([], ["k.py (1 line(s))"]))
        hits, _ = verifier.scan_secrets(stg.Diff(patch=b"", paths=[("A", "conf/secrets.env")]), [])
        self.assertTrue(hits)
        self.assertEqual(verifier.parse_unittest("Ran 5 tests in 0.1s\n\nFAILED (failures=1, errors=1)\n", 1)["passed"], 3)
        self.assertFalse(verifier.parse_unittest("Ran 5 tests in 0.1s\n\nOK\n", 1)["ok"])   # exit code must agree
        self.assertFalse(verifier.parse_unittest("OK\n", 0)["ok"])                         # no tests = not a pass


class MergeGate(unittest.TestCase):
    def passed(self, **kwargs):
        rig = Rig(**kwargs)
        job = rig.build("good")
        self.assertEqual(job["status"], J.PASSED, job.get("status_detail"))
        return rig, job

    def test_a_passed_job_waits_and_touches_nothing(self):
        rig, job = self.passed()
        self.assertEqual(job["merge"], J.AWAITING)
        pending = rig.queue.list()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["action"],
                         f"Merge build {job['id']} (proving-run): 3 files, +17 / -0, from staging "
                         f"{job['staging_dir']} into {rig.live}, then commit and restart fake.service.")
        self.assertEqual(pending[0]["kind"], "build_merge")
        for _ in range(3):
            rig.builder.tick()                                    # the scheduled watcher never merges
        self.assertEqual(rig.head(), job["base_commit"])
        self.assertEqual(stg.dirty(rig.live), [])
        self.assertEqual(rig.service.restarts, 0)
        self.assertIn("approval_requested", rig.events())

    def test_deny_merges_nothing_and_keeps_staging_24_hours(self):
        rig, job = self.passed()
        rig.now = time.time()
        done = rig.builder.decide(job["id"], False, by="cli:test")
        self.assertEqual(done["merge"], J.DENIED)
        self.assertEqual((rig.head(), rig.service.restarts), (job["base_commit"], 0))
        self.assertFalse((rig.live / "docs" / "NOTE.md").exists())
        self.assertTrue(Path(job["staging_dir"]).is_dir())
        rig.now += 86400 - 60
        rig.builder.tick()
        self.assertTrue(Path(job["staging_dir"]).is_dir())
        rig.now += 120
        rig.builder.tick()
        self.assertFalse(Path(job["staging_dir"]).exists())       # pruned after 24 hours
        self.assertTrue(rig.builder.store.load(job["id"])["pruned_at"])
        with self.assertRaises(BuildRefused):
            rig.builder.decide(job["id"], True, by="cli:test")    # a no cannot be turned into a yes
        self.assertEqual(rig.head(), job["base_commit"])
        for event in ("approval_decided", "build_merge_closed", "build_pruned"):
            self.assertIn(event, rig.events())

    def test_no_answer_in_time_is_a_no(self):
        rig, job = self.passed(timeout_s=600)
        rig.now = time.time() + 601
        seen = rig.builder.refresh(job["id"])
        self.assertEqual(seen["merge"], J.EXPIRED)
        with self.assertRaises(BuildRefused) as caught:
            rig.builder.decide(job["id"], True, by="cli:test")
        self.assertIn("expired", str(caught.exception))
        self.assertEqual((rig.head(), rig.service.restarts), (job["base_commit"], 0))
        again = rig.builder.request_again(job["id"])              # the owner may ask to be asked again
        self.assertEqual(again["merge"], J.AWAITING)
        self.assertEqual(len(again["merge_requests"]), 2)

    def test_the_deadline_cannot_be_stretched_past_ten_minutes(self):
        rig = Rig()
        rig.cfg["builder"]["merge_approval_timeout_s"] = 3600
        with self.assertRaises(config_mod.ConfigError):
            config_mod.validate(rig.cfg)
        job = rig.build("good")                                   # even unvalidated, the queue caps it
        req = rig.queue.list()[0]
        self.assertLessEqual(req["expires_epoch"] - time.time(), 600)

    def test_approve_merges_commits_restarts_and_removes_staging(self):
        rig, job = self.passed()
        done = rig.builder.decide(job["id"], True, by="cli:test")
        self.assertEqual(done["merge"], J.MERGED)
        self.assertNotEqual(rig.head(), job["base_commit"])
        self.assertEqual(done["merge_commit"], rig.head())
        self.assertEqual(stg.dirty(rig.live), [])
        self.assertTrue((rig.live / "docs" / "NOTE.md").is_file())
        self.assertIn("def extra", (rig.live / "app.py").read_text())
        message = stg.git(rig.live, "log", "-1", "--format=%B").decode()
        self.assertIn(f"proving-run: merge build {job['id']}", message)
        self.assertIn("Approved by cli:test", message)
        self.assertEqual(stg.git(rig.live, "rev-parse", "HEAD~1").decode().strip(), job["base_commit"])
        self.assertEqual(rig.service.restarts, 1)
        self.assertFalse(Path(job["staging_dir"]).exists())
        self.assertFalse(Path(job["control_dir"]).exists())
        self.assertTrue(done["staging_removed"])
        with self.assertRaises(BuildRefused):
            rig.builder.decide(job["id"], True, by="cli:test")    # one yes, one merge
        self.assertEqual(rig.service.restarts, 1)
        for event in ("build_merge_started", "approval_consumed", "build_merged"):
            self.assertIn(event, rig.events())

    def test_a_yes_through_the_plain_queue_door_is_the_same_yes(self):
        rig, job = self.passed()
        rig.queue.decide(job["approval_id"], True, by="telegram:owner")   # another transport
        rig.builder.tick()                                                # the watcher still does not merge
        self.assertEqual((rig.head(), rig.service.restarts), (job["base_commit"], 0))
        done = rig.builder.decide(job["id"], True, by="cli:test")
        self.assertEqual(done["merge"], J.MERGED)
        self.assertEqual(done["merge_approved_by"], "telegram:owner")

    def test_unhealthy_service_after_merge_is_rolled_back(self):
        rig, job = self.passed(healthy_after=[False, True])
        done = rig.builder.decide(job["id"], True, by="cli:test")
        self.assertEqual(done["merge"], J.ROLLED_BACK)
        self.assertEqual(rig.head(), job["base_commit"])
        self.assertEqual(stg.dirty(rig.live), [])
        self.assertFalse((rig.live / "docs" / "NOTE.md").exists())
        self.assertEqual(rig.service.restarts, 2)                 # once for the merge, once after the rollback
        self.assertTrue(done["service_healthy_after_rollback"])
        self.assertIn("build_rolled_back", rig.events())

    def test_staging_changed_after_verification_is_not_merged(self):
        rig, job = self.passed()
        (Path(job["staging_dir"]) / "late.py").write_text("print('slipped in after the checks')\n")
        done = rig.builder.decide(job["id"], True, by="cli:test")
        self.assertEqual(done["merge"], J.MERGE_FAILED)
        self.assertIn("changed after it was verified", done["merge_error"])
        self.assertEqual((rig.head(), rig.service.restarts), (job["base_commit"], 0))

    def test_a_dirty_live_repo_at_merge_time_is_not_merged(self):
        rig, job = self.passed()
        (rig.live / "owner-edit.txt").write_text("the owner is editing\n")
        done = rig.builder.decide(job["id"], True, by="cli:test")
        self.assertEqual(done["merge"], J.MERGE_FAILED)
        self.assertEqual((rig.head(), rig.service.restarts), (job["base_commit"], 0))
        self.assertTrue((rig.live / "owner-edit.txt").is_file())

    def test_live_repo_moved_on_is_rechecked_before_merge(self):
        rig, job = self.passed()
        (rig.live / "other.txt").write_text("an unrelated commit\n")
        run("git", "add", "-A", cwd=rig.live)
        run("git", "commit", "--quiet", "-m", "moved on", cwd=rig.live)
        moved = rig.head()
        done = rig.builder.decide(job["id"], True, by="cli:test")
        self.assertEqual(done["merge"], J.MERGED, done.get("merge_error"))
        self.assertEqual(done["recheck"]["on_commit"], moved)
        self.assertEqual(done["recheck"]["tests"]["ran"], 33)
        self.assertTrue((rig.live / "other.txt").is_file())

    def test_failed_and_limit_jobs_have_no_gate_to_approve(self):
        rig = Rig()
        job = rig.build("lying-tests")
        with self.assertRaises(BuildRefused) as caught:
            rig.builder.decide(job["id"], True, by="cli:test")
        self.assertIn("no merge waiting", str(caught.exception))
        self.assertEqual((rig.head(), rig.service.restarts), (job["base_commit"], 0))


class Accounting(unittest.TestCase):
    def test_builder_usage_is_recorded_once_and_apart_from_the_brain_counter(self):
        rig = Rig()
        job = rig.build("good")
        for _ in range(3):
            rig.builder.refresh(job["id"])
        snap = rig.usage.snapshot()
        self.assertEqual(snap["total"]["runs"], 1)
        self.assertEqual((snap["total"]["input_tokens"], snap["total"]["output_tokens"]), (16, 228))
        self.assertEqual(snap["runs"][0]["model"], GOOD_MODEL)
        self.assertEqual(snap["runs"][0]["duration_ms"], 1234)
        self.assertIn("5-hour window", snap["note"])
        self.assertNotEqual(rig.usage.path, paths.usage_file())
        self.assertNotEqual(paths.builder_usage_file(), paths.usage_file())
        self.assertFalse(paths.usage_file().exists())             # the brain counter was not touched
        self.assertEqual(stat.S_IMODE(rig.usage.path.stat().st_mode), 0o600)

    def test_job_record_has_the_fields_the_owner_was_promised(self):
        rig = Rig()
        job = rig.build("good")
        for key in ("id", "slice", "prompt_path", "staging_dir", "base_commit", "status", "merge", "pid",
                    "started_at", "finished_at", "log_path", "report_path", "model", "model_usage", "diff_stat",
                    "tests", "command"):
            self.assertIn(key, job)
            self.assertIsNotNone(job[key], key)
        self.assertRegex(job["id"], r"^build-\d{8}-proving-run$")
        self.assertEqual(J.report_name("slice-3"), "docs/SLICE3-REPORT.md")
        self.assertEqual(J.report_name("proving-run"), "docs/PROVING-RUN-REPORT.md")
        with self.assertRaises(J.JobError):
            rig.builder.store.load("../../etc/passwd")


class BuildsLimit(unittest.TestCase):
    """`tolkienai builds --limit N` — only the N most recent builds in the list."""

    def setUp(self):
        self.rig = Rig()
        self.ids = [f"build-2026110{n}-limit-test" for n in range(1, 6)]     # oldest first
        for n, job_id in enumerate(self.ids, start=1):
            self.rig.builder.store.save({"id": job_id, "slice": "limit-test", "status": J.FAILED,
                                         "merge": None, "created_at": f"2026-11-0{n}T09:00:00"})

    def builds(self, *argv):
        parser = argparse.ArgumentParser(prog="tolkienai")
        builder_commands.register(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["builds", *argv])
        out = io.StringIO()
        with mock.patch.object(builder_commands, "Builder", lambda: self.rig.builder), \
                contextlib.redirect_stdout(out):
            code = args.func(args)
        return code, out.getvalue()

    def listed(self, text):
        return [line.split()[0] for line in text.splitlines() if line.startswith("build-")]

    def test_limit_keeps_the_newest_n_oldest_first(self):
        code, out = self.builds("--limit", "2")
        self.assertEqual((code, self.listed(out)), (0, self.ids[-2:]))
        code, out = self.builds("--limit", "1")
        self.assertEqual((code, self.listed(out)), (0, self.ids[-1:]))
        code, out = self.builds("--limit", "50")                  # more than there are: all of them
        self.assertEqual((code, self.listed(out)), (0, self.ids))
        code, out = self.builds("--limit", "3", "--json")
        self.assertEqual((code, [job["id"] for job in json.loads(out)]), (0, self.ids[-3:]))

    def test_no_flag_shows_every_build(self):
        code, out = self.builds()
        self.assertEqual((code, self.listed(out)), (0, self.ids))
        code, out = self.builds("--json")
        self.assertEqual((code, [job["id"] for job in json.loads(out)]), (0, self.ids))

    def test_a_bad_value_is_refused_in_one_plain_line(self):
        for bad in ("0", "-1", "two", "1.5", "", "+3"):
            code, out = self.builds(f"--limit={bad}")
            self.assertEqual(code, 2, bad)
            self.assertEqual(len(out.splitlines()), 1, bad)
            self.assertIn("--limit must be a whole number of 1 or more", out)
            self.assertEqual(self.listed(out), [], bad)
        code, out = self.builds("--limit")                        # the flag with no value at all
        self.assertEqual((code, len(out.splitlines())), (2, 1))

    def test_the_flag_only_affects_the_list(self):
        code, out = self.builds(self.ids[0], "--limit", "nonsense", "--json")
        self.assertEqual((code, json.loads(out)["id"]), (0, self.ids[0]))
        code, out = self.builds("usage", "--limit", "0", "--json")
        self.assertEqual((code, json.loads(out)["total"]["runs"]), (0, 0))
        legacy = argparse.Namespace(items=[], diff=False, json=True, note="")   # callers that never set it
        out = io.StringIO()
        with mock.patch.object(builder_commands, "Builder", lambda: self.rig.builder), \
                contextlib.redirect_stdout(out):
            self.assertEqual(builder_commands.cmd_builds(legacy), 0)
        self.assertEqual(len(json.loads(out.getvalue())), 5)


if __name__ == "__main__":
    unittest.main()
