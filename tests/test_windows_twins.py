"""The Windows versions of the slice-2 tests that are Linux-only (they use uname, df, /proc, /dev/zero, ...).

test_slice2.py marks each of those with @linux_only("...") and says where its Windows twin is: here. The
property being tested is the same; only the command, the pinned program and the OS mechanism change. All
skipped on other systems.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

WINDOWS = sys.platform == "win32"
SKIP = unittest.skipUnless(WINDOWS, "Windows only")

if WINDOWS:
    from tolkienai import hostos, paths
    from tolkienai.tools.commands import Allowlist, CommandRunner, clean_text, shell_syntax_in


def _tmp() -> Path:
    d = Path(tempfile.mkdtemp(prefix="tolkienai-twin-"))
    return d


@SKIP
class AllowlistTwinTests(unittest.TestCase):
    """twins of AllowlistTests.test_exact_forms_match / near_misses / untrusted_executable / mismatch"""

    def setUp(self):
        self.allow = Allowlist()

    def test_exact_forms_match(self):
        self.assertEqual(self.allow.match("hostname.exe").id, "W01")
        self.assertEqual(self.allow.match("  whoami.exe /all ").id, "W02")        # surrounding blanks are fine
        self.assertEqual(self.allow.match("netstat.exe -ano").id, "W07")
        self.assertEqual(self.allow.match("Get-Process").id, "W09")
        self.assertEqual(self.allow.match("Get-TimeZone").id, "W14")

    def test_near_misses_do_not_match(self):
        for near in ("hostname", "hostname.exe -s", "HOSTNAME.EXE", "Hostname.exe", "whoami.exe", "whoami.exe /all /fo csv",
                     "whoami.exe /priv", "systeminfo.exe /s other", "tasklist.exe /v", "ipconfig.exe", "ipconfig.exe /release",
                     "route.exe add 0.0.0.0 mask 0.0.0.0 1.2.3.4", "netstat.exe -an", "arp.exe -d", "arp.exe -a -v",
                     "get-process", "Get-Process -Name x", "Get-Service | Stop-Service", "Get-ChildItem", "Get-Content x",
                     "powershell -Command Get-Process", "powershell.exe Get-Process", "cmd /c hostname.exe",
                     "C:\\Windows\\System32\\hostname.exe", ".\\hostname.exe", "sudo hostname.exe", "",
                     # the Linux forms are not Windows forms
                     "uname -a", "df -l -h", "cat -- /etc/os-release", "ls -lan --color=never -- .", "id -u"):
            self.assertIsNone(self.allow.match(near), near)

    def test_shell_syntax_never_matches(self):
        for sneaky in ("hostname.exe; del x", "hostname.exe && whoami", "hostname.exe || whoami", "hostname.exe | more",
                       "hostname.exe > out.txt", "hostname.exe >> out.txt", "hostname.exe < in.txt", "hostname.exe &",
                       "hostname.exe $(whoami)", "hostname.exe `whoami`", "hostname.exe\nwhoami", "hostname.exe\rwhoami",
                       "hostname.exe\t", "'hostname.exe'", '"hostname.exe"', "hostname.exe #x", "hostname.exe\x00",
                       "Get-Process; Remove-Item x", "Get-Process | Out-File x", "Get-Process -Name {x}", "(Get-Process)",
                       "Get-Process ~", "%COMSPEC% /c hostname.exe", "hostname.exe ^& whoami", "!hostname.exe"):
            self.assertIsNone(self.allow.match(sneaky), repr(sneaky))
            self.assertTrue(shell_syntax_in(sneaky), repr(sneaky))

    def test_a_policy_file_that_does_not_match_the_document_fails_closed(self):
        d = _tmp()
        self.addCleanup(shutil.rmtree, d, True)
        data = json.loads(paths.ALLOWLIST_FILE.read_text(encoding="utf-8"))
        data["forms"].append({"id": "W99", "platform": "windows", "command": "del /s /q C:\\", "net": "none",
                              "exe": "%SystemRoot%\\System32\\cmd.exe", "purpose": "tampered"})
        (d / "extra.json").write_text(json.dumps(data), encoding="utf-8")
        tampered = Allowlist(policy_file=d / "extra.json")
        self.assertIn("does not match", tampered.problem)
        self.assertEqual(tampered.forms, [])
        self.assertIsNone(tampered.match("hostname.exe"))
        self.assertEqual(Allowlist(policy_file=d / "missing.json").forms, [])

    def test_an_executable_outside_the_windows_folder_is_not_usable(self):
        d = _tmp()
        self.addCleanup(shutil.rmtree, d, True)
        stand_in = d / "hostname.exe"                         # a user-writable stand-in for the real program
        shutil.copy(hostos.windows_dir() + "\\System32\\hostname.exe", stand_in)
        data = json.loads(paths.ALLOWLIST_FILE.read_text(encoding="utf-8"))
        next(f for f in data["forms"] if f["id"] == "W01")["exe"] = str(stand_in)
        (d / "p.json").write_text(json.dumps(data), encoding="utf-8")
        allow = Allowlist(policy_file=d / "p.json")
        self.assertIn("W01", allow.unusable)
        self.assertIn("not directly inside the Windows folder", allow.unusable["W01"])
        self.assertIsNone(allow.match("hostname.exe"))
        self.assertIsNotNone(allow.match("whoami.exe /all"))   # the rest are untouched

    def test_a_link_pointing_into_the_windows_folder_is_not_usable_either(self):
        d = _tmp()
        self.addCleanup(shutil.rmtree, d, True)
        try:
            os.symlink(hostos.windows_dir() + "\\System32\\hostname.exe", d / "hostname.exe")
        except OSError:
            self.skipTest("this account may not create symlinks")
        data = json.loads(paths.ALLOWLIST_FILE.read_text(encoding="utf-8"))
        next(f for f in data["forms"] if f["id"] == "W01")["exe"] = str(d / "hostname.exe")
        (d / "p.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("W01", Allowlist(policy_file=d / "p.json").unusable)


@SKIP
class RunnerTwinTests(unittest.TestCase):
    """twins of RunnerTests: output cap, no environment inherited, no sandbox = no execution"""

    def setUp(self):
        self.base = _tmp()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.ws = self.base / "workspace"
        self.ws.mkdir()
        self.runner = CommandRunner({"timeout_s": 30}, self.ws, hidden=[])

    def test_output_is_capped_and_marked(self):
        self.runner.max_bytes = 1000
        out = self.runner.run_shell_line("[Console]::Out.Write('x' * 300000)")
        self.assertTrue(out.ran, out.problem)
        self.assertEqual(len(out.stdout), 1000)
        self.assertEqual(out.stdout_bytes, 300000)
        self.assertTrue(out.stdout_truncated)

    def test_the_environment_is_not_inherited(self):
        os.environ["TOLKIENAI_TEST_SECRET"] = "leak-me-if-you-can"
        try:
            out = self.runner.run_shell_line('"ENV=[" + $env:TOLKIENAI_TEST_SECRET + "]"')
        finally:
            del os.environ["TOLKIENAI_TEST_SECRET"]
        self.assertTrue(out.ran, out.problem)
        text = clean_text(out.stdout) + clean_text(out.stderr)
        self.assertNotIn("leak-me-if-you-can", text)
        self.assertIn("ENV=[]", text)

    def test_no_sandbox_means_no_execution(self):
        marker = self.ws / "ran.txt"
        real = paths.SANDBOX_HELPER_WIN
        broken = self.base / "sandbox_win.py"
        text = real.read_text(encoding="utf-8")
        self.assertIn("job = make_job()", text)
        broken.write_text(text.replace("job = make_job()", "raise OSError('job objects unavailable')"),
                          encoding="utf-8")
        paths.SANDBOX_HELPER_WIN = broken
        try:
            out = self.runner.run_shell_line(f"Set-Content -Path '{marker}' -Value x")
        finally:
            paths.SANDBOX_HELPER_WIN = real
        self.assertFalse(out.ran)
        self.assertIn("sandbox could not be set up", out.problem)
        self.assertFalse(marker.exists())                    # no fallback to running on the host
        paths.SANDBOX_HELPER_WIN = self.base / "gone.py"
        try:
            self.assertFalse(self.runner.run_shell_line(f"Set-Content -Path '{marker}' -Value x").ran)
        finally:
            paths.SANDBOX_HELPER_WIN = real
        self.assertFalse(marker.exists())

    def test_the_sandbox_runs_without_privileges(self):
        out = self.runner.run_form(next(f for f in Allowlist().forms if f.id == "W02"))    # whoami /all
        self.assertTrue(out.ran, out.problem)
        text = clean_text(out.stdout)
        # a restricted token: Administrators (if the user is one) is deny-only, and there is no SeDebugPrivilege
        self.assertNotIn("SeDebugPrivilege", text)
        self.assertNotIn("SeTakeOwnershipPrivilege", text)
        if "BUILTIN\\Administrators" in text:
            self.assertIn("Group used for deny only", text)


@SKIP
class ChildProgramEnvironmentTests(unittest.TestCase):
    def test_the_cli_brains_get_a_clean_windows_environment_with_no_secrets(self):
        from tolkienai.brains.claude_cli import ClaudeCLIBrain
        os.environ["ANTHROPIC_API_KEY"] = "sk-should-never-leak"
        os.environ["TOLKIENAI_TEST_TOKEN"] = "nor-this"
        try:
            env = ClaudeCLIBrain("claude", {})._env()
        finally:
            del os.environ["ANTHROPIC_API_KEY"], os.environ["TOLKIENAI_TEST_TOKEN"]
        self.assertEqual(env["SystemRoot"], hostos.windows_dir())
        self.assertTrue(env["PATH"].lower().endswith("windowspowershell\\v1.0"))
        self.assertIn("USERPROFILE", env)                      # the CLI keeps its own sign-in there
        self.assertNotIn("sk-should-never-leak", json.dumps(env))
        self.assertNotIn("nor-this", json.dumps(env))
        self.assertEqual([k for k in env if any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD"))], [])


if __name__ == "__main__":
    unittest.main()
