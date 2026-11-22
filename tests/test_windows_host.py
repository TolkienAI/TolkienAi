"""Windows host port (Phase 1): the pieces that differ from Linux, tested for real on Windows.

Every test here is skipped on other systems — they exercise Win32 mechanisms (ACLs, LockFile, Job Objects,
restricted tokens, handle-based file jail) that only exist there. The portable behaviour is covered by the
rest of the suite, which runs unchanged on both.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from tolkienai import hostos

WINDOWS = sys.platform == "win32"
SKIP = unittest.skipUnless(WINDOWS, "Windows only")

if WINDOWS:
    from tolkienai import paths, winservice
    from tolkienai.secrets import Secrets
    from tolkienai.storage import locked, read_json, write_json
    from tolkienai.tools.commands import Allowlist, CommandRunner, clean_text
    from tolkienai.tools.files import JailError, Workspace


def _sandbox_ready(cwd: Path) -> bool:
    return hostos.grant_sandbox_folder(cwd) is None


@SKIP
class OwnerOnlyAclTests(unittest.TestCase):
    """Secrets and config files get a protected ACL naming only the owner."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tolkienai-acl-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def test_a_secrets_file_with_an_aws_shaped_pair_is_owner_only_and_loads(self):
        # Placeholder values with the SHAPE of an AWS credentials file (never a real key, never sent anywhere).
        text = ("[default]\naws_access_key_id = AKIAEXAMPLEEXAMPLE00\n"
                "aws_secret_access_key = exampleexampleexampleexampleexampleexample00\n"
                "output = json\nregion = us-east-2\n")
        path = self.dir / "secrets.env"
        path.write_text(text, encoding="utf-8")
        hostos.restrict_to_owner(path, directory=False)
        report = hostos.acl_report(path)
        self.assertTrue(report["protected"], report["sddl"])
        self.assertEqual(report["trustees"], [hostos.current_user_sid()], report["sddl"])
        self.assertTrue(hostos.is_owner_only(path))
        self.assertEqual(hostos.readable_by_others(path), [])
        self.assertTrue(Secrets(path).problem is None or "readable" not in Secrets(path).problem)
        path.unlink()
        self.assertFalse(path.exists())

    def test_a_file_anyone_can_read_is_refused_as_a_secrets_file(self):
        path = self.dir / "secrets.env"
        path.write_text("KEY=value\n", encoding="utf-8")
        subprocess.run([hostos.windows_dir() + "\\System32\\icacls.exe", str(path), "/grant", "*S-1-1-0:(R)"],
                       capture_output=True, check=True)
        self.assertTrue({"WD", "S-1-1-0"} & set(hostos.readable_by_others(path)))      # "WD" = Everyone in SDDL
        self.assertIn("readable by other users", Secrets(path).problem or "")
        self.assertFalse(Secrets(path).loaded)

    def test_write_json_leaves_an_owner_only_file_and_a_private_folder_passes_it_on(self):
        private = hostos.ensure_private_dir(self.dir / "home")
        target = private / "state" / "x.json"
        write_json(target, {"a": 1})
        self.assertEqual(read_json(target, None), {"a": 1})
        self.assertTrue(hostos.is_owner_only(target), hostos.acl_report(target))
        self.assertTrue(hostos.is_owner_only(private), hostos.acl_report(private))
        # a file made later inside the private folder inherits owner-only access with no extra step
        later = private / "later.txt"
        later.write_text("x")
        self.assertEqual(set(hostos.acl_report(later)["trustees"]), {hostos.current_user_sid()})


@SKIP
class LockAndProcessTests(unittest.TestCase):
    def test_the_lock_makes_a_second_process_wait(self):
        target = Path(tempfile.mkdtemp(prefix="tolkienai-lock-")) / "x.json"
        holder = textwrap.dedent(f"""
            import sys, time
            from pathlib import Path
            from tolkienai.storage import locked
            with locked(Path({str(target)!r})):
                print("held", flush=True)
                time.sleep(1.5)
        """)
        proc = subprocess.Popen([sys.executable, "-c", holder], stdout=subprocess.PIPE, text=True,
                                cwd=str(paths.REPO_ROOT))
        self.assertEqual(proc.stdout.readline().strip(), "held")
        started = time.monotonic()
        with locked(target):
            waited = time.monotonic() - started
        proc.wait(timeout=10)
        self.assertGreater(waited, 0.8, "the second process did not wait for the lock")

    def test_process_start_tells_live_from_dead_and_recycled(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            mark = hostos.process_start(proc.pid)
            self.assertTrue(mark)
            self.assertEqual(hostos.process_start(proc.pid), mark)          # stable while it lives
        finally:
            proc.kill()
            proc.wait()
        self.assertIsNone(hostos.process_start(proc.pid))                   # gone
        self.assertIsNone(hostos.process_start(-1))


@SKIP
class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="tolkienai-ws-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.ws, ignore_errors=True))
        self.runner = CommandRunner({"timeout_s": 30}, self.ws, hidden=[])

    def test_the_windows_allowlist_loads_and_pins_system_programs(self):
        allow = Allowlist()
        self.assertIsNone(allow.problem)
        self.assertEqual(allow.platform, "windows")
        self.assertEqual(allow.unusable, {})
        self.assertEqual([f.id for f in allow.forms], [f"W{n:02d}" for n in range(1, 15)])
        for form in allow.forms:
            self.assertTrue(form.exe.lower().startswith(hostos.windows_dir().lower() + "\\"), form.exe)
        cmdlet = next(f for f in allow.forms if f.id == "W09")
        self.assertEqual(cmdlet.argv[-2:], ["-Command", "Get-Process"])

    def test_an_allowlisted_form_runs_in_the_sandbox(self):
        form = Allowlist().match("hostname.exe")
        self.assertIsNotNone(form)
        out = self.runner.run_form(form)
        self.assertTrue(out.ran, out.problem)
        self.assertEqual(out.exit_code, 0)
        self.assertEqual(clean_text(out.stdout).strip().lower(), os.environ["COMPUTERNAME"].lower())

    def test_a_powershell_cmdlet_form_runs_in_the_sandbox(self):
        form = Allowlist().match("Get-Location")
        out = self.runner.run_form(form)
        self.assertTrue(out.ran, out.problem)
        self.assertEqual(out.exit_code, 0, clean_text(out.stderr))
        self.assertIn(self.ws.name, clean_text(out.stdout))                  # it ran IN the working folder

    def test_forms_outside_the_allowlist_do_not_match(self):
        allow = Allowlist()
        for line in ("hostname.exe && whoami", "hostname.exe -s", "Get-Process | Stop-Process", "del C:\\x",
                     "powershell -Command Get-Process", "HOSTNAME.EXE", "whoami.exe /all /fo csv"):
            self.assertIsNone(allow.match(line), line)

    def test_the_sandbox_cannot_read_a_hidden_folder_but_can_read_its_working_folder(self):
        secret = Path(tempfile.mkdtemp(prefix="tolkienai-hidden-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(secret, ignore_errors=True))
        (secret / "key.txt").write_text("TOPSECRET")
        (self.ws / "note.txt").write_text("hello from the workspace")
        runner = CommandRunner({"timeout_s": 30}, self.ws, hidden=[secret])
        ok = runner.run_shell_line("Get-Content note.txt")
        self.assertTrue(ok.ran, ok.problem)
        self.assertIn("hello from the workspace", clean_text(ok.stdout))
        denied = runner.run_shell_line(f"Get-Content -LiteralPath '{secret / 'key.txt'}'")
        self.assertTrue(denied.ran, denied.problem)
        self.assertNotIn("TOPSECRET", clean_text(denied.stdout) + clean_text(denied.stderr))
        self.assertNotEqual(denied.exit_code, 0)

    def test_a_killed_process_tree_leaves_no_orphans(self):
        marker = f"tolkienai-orphan-{os.getpid()}-{int(time.time())}"
        # The command starts a grandchild that would outlive it by a minute, then waits.
        line = (f"$p = Start-Process -FilePath ping.exe -ArgumentList '-n','60','127.0.0.1' -PassThru "
                f"-WindowStyle Hidden; Set-Content -Path pid.txt -Value $p.Id; Start-Sleep -Seconds 60  # {marker}")
        runner = CommandRunner({"timeout_s": 5}, self.ws, hidden=[])
        started = time.monotonic()
        out = runner.run_shell_line(line)
        self.assertTrue(out.timed_out, out.problem)
        self.assertLess(time.monotonic() - started, 20)
        time.sleep(1.0)
        pid_file = self.ws / "pid.txt"
        self.assertTrue(pid_file.exists(), "the command never got far enough to start its child")
        child = int(pid_file.read_text().strip().lstrip("\ufeff"))
        self.assertIsNone(hostos.process_start(child), f"orphan {child} survived the kill")


@SKIP
class JailTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tolkienai-jail-"))
        self.outside = Path(tempfile.mkdtemp(prefix="tolkienai-outside-"))
        (self.outside / "secret.txt").write_text("OUTSIDE")
        for p in (self.root, self.outside):
            self.addCleanup(lambda p=p: __import__("shutil").rmtree(p, ignore_errors=True))
        self.ws = Workspace(self.root)

    def test_write_read_list_round_trip(self):
        self.ws.write("a/b/c.txt", "hello\nworld")
        self.assertEqual(self.ws.read("a/b/c.txt")["text"], "hello\nworld")
        self.assertEqual((self.root / "a" / "b" / "c.txt").read_bytes(), b"hello\nworld")   # no \r\n translation
        self.assertEqual([e["name"] for e in self.ws.list("a")["entries"]], ["b"])

    def test_absolute_paths_inside_the_workspace_work_outside_ones_are_refused(self):
        self.ws.write("x.txt", "in")
        self.assertEqual(self.ws.read(str(self.root / "x.txt"))["text"], "in")
        for bad in (str(self.outside / "secret.txt"), "C:/Windows/win.ini", "/etc/passwd", "~/x", "../x",
                    "a/../../x", "x.txt:stream", "NUL", "con.txt", "a/b./c", "a/b /c", "\\\\server\\share\\x"):
            with self.assertRaises(JailError, msg=bad):
                self.ws.read(bad)

    def test_a_junction_pointing_outside_is_refused_for_every_operation(self):
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / "door"), str(self.outside)],
                              capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        for call in (lambda: self.ws.read("door/secret.txt"), lambda: self.ws.write("door/new.txt", "x"),
                     lambda: self.ws.list("door")):
            with self.assertRaises(JailError):
                call()
        self.assertFalse((self.outside / "new.txt").exists())
        self.assertEqual([e["type"] for e in self.ws.list(".")["entries"] if e["name"] == "door"],
                         ["link (not followed)"])

    def test_a_symlink_and_a_hard_link_are_refused(self):
        try:
            os.symlink(self.outside / "secret.txt", self.root / "sym.txt")
        except OSError:
            self.skipTest("this account may not create symlinks")
        with self.assertRaises(JailError):
            self.ws.read("sym.txt")
        os.link(self.outside / "secret.txt", self.root / "hard.txt")
        with self.assertRaises(JailError):
            self.ws.read("hard.txt")


@SKIP
class ServiceShapeTests(unittest.TestCase):
    def test_the_task_definition_is_well_formed_and_restarts_and_never_times_out(self):
        for mode, logon_type, trigger, _ in winservice.MODES:
            root = ET.fromstring(winservice.task_xml(trigger, logon_type, python=r"C:\Python\python.exe",
                                                     repo=Path(r"C:\repo")))
            ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
            self.assertEqual(root.find(".//t:LogonType", ns).text, logon_type)
            self.assertEqual(root.find(".//t:ExecutionTimeLimit", ns).text, "PT0S")
            self.assertEqual(root.find(".//t:RestartOnFailure/t:Count", ns).text, "999")
            self.assertEqual(root.find(".//t:RunLevel", ns).text, "LeastPrivilege")      # never elevated
            args = root.find(".//t:Actions/t:Exec/t:Arguments", ns).text
            self.assertIn("-m tolkienai serve", args)
            self.assertIn("service.out.log", args)

    def test_the_builder_refuses_on_windows_with_a_clear_message(self):
        from tolkienai.builder.driver import Builder, BuildRefused
        with self.assertRaises(BuildRefused) as ctx:
            Builder({})
        self.assertIn("not available on Windows", str(ctx.exception))
        done = subprocess.run([sys.executable, "-m", "tolkienai", "builds"], capture_output=True, text=True,
                              cwd=str(paths.REPO_ROOT))
        self.assertEqual(done.returncode, 1)
        self.assertIn("not available on Windows", done.stdout)


if __name__ == "__main__":
    unittest.main()
