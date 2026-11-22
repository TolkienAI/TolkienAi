"""Code plugins from Git (owner decision, Nov 17 2026: ALLOW) — owner only, explicit confirm, pinned to the
commit and file hashes, tools only, every run through the ToolGate (audited, asks the owner, sandboxed).

No network: a stand-in `clone` plays the repository. One test runs a real tool in the real sandbox.

Run:  python3 -m unittest tests.test_git_plugins -v
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import WINDOWS, needs_command_sandbox
from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.plugins import PluginError
from tolkienai.plugins import gitcode
from tolkienai.plugins.gitcode import check_git_url, check_ref, read_code_manifest
from tolkienai.tools import ToolContext

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
URL = "https://git.example/errin/echo-tools.git"

MANIFEST = {"id": "echo-tools", "name": "Echo tools", "version": "1.2.0", "kind": "code", "author": "Errin",
            "summary": "Says things back.",
            "tools": [{"name": "shout", "description": "Upper-cases the text.",
                       "parameters": {"text": "What to shout"}, "required": ["text"],
                       "run": ["python3", "tools/shout.py"]}]}
SHOUT = ("import json, os, sys\n"
         "args = json.loads(sys.argv[-1])\n"
         "home_hidden = not os.access(os.environ.get('PROBE', '/nonexistent'), os.R_OK)\n"
         "print(args['text'].upper())\n")


class Repo:
    """A stand-in for `git clone`: copies files into the destination and answers a commit id."""

    def __init__(self):
        self.files = {"plugin.json": json.dumps(MANIFEST), "tools/shout.py": SHOUT, "README.md": "hi\n"}
        self.commit = COMMIT_A
        self.calls = []
        self.links = {}

    def __call__(self, url, ref, dest):
        self.calls.append((url, ref))
        dest.mkdir(parents=True)
        (dest / ".git").mkdir()
        (dest / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        for rel, text in self.files.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(text)
        for rel, target in self.links.items():
            (dest / rel).symlink_to(target)
        return self.commit


def git_rig(**kw):
    rig = SettingsRig(**kw)
    rig.code_root = Path(tempfile.mkdtemp())          # outside the owner's data folder, like the real one
    rig.repo = Repo()
    rig.app.plugins.git.root = rig.code_root
    rig.app.plugins.git.clone = rig.repo
    return rig


def install(rig, url=URL):
    preview = rig.ok("POST", "/api/v1/plugins/git/preview", {"url": url})["preview"]
    return rig.ok("POST", "/api/v1/plugins/git/install", {"url": url, "commit": preview["commit"], "confirm": True})


def use(rig, name, args, allowed=None):
    ctx = ToolContext(session_id="web", turn_id="t1", door_name="web", brain="gemini", allowed_tools=allowed)
    result = rig.gate.execute(ToolCall("c1", name, args), ctx)
    return result.status, result.content


def decide_when_asked(rig, approve, box):
    def work():
        deadline = time.time() + 10
        while time.time() < deadline:
            pending = rig.queue.list()
            if pending:
                box["asked"] = pending[0]
                rig.queue.decide(pending[0]["id"], approve, by="test-owner")
                return
            time.sleep(0.02)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


class CheckTests(unittest.TestCase):
    def test_only_plain_https_addresses(self):
        self.assertEqual(check_git_url(" " + URL + " "), URL)
        for bad in ("http://git.example/x.git", "git@github.com:a/b.git", "ssh://git.example/x", "file:///tmp/x",
                    "git://git.example/x", "https://user:pw@git.example/x.git", "https://tok@git.example/x",
                    "https:///x", "https://git.example/x?y=1", "https://git.example/x#y", "", None, 3,
                    "https://git.example/a b", "-https://x"):
            with self.assertRaises(PluginError, msg=bad):
                check_git_url(bad)

    def test_refs_are_branch_or_tag_names(self):
        self.assertIsNone(check_ref(None))
        self.assertEqual(check_ref("v1.2"), "v1.2")
        for bad in ("-x", "a..b", "a b", "x.lock", "--upload-pack=evil", "a/"):
            with self.assertRaises(PluginError, msg=bad):
                check_ref(bad)

    def test_the_manifest_is_checked(self):
        def try_manifest(change, files=None):
            folder = Path(tempfile.mkdtemp())
            data = json.loads(json.dumps(MANIFEST))
            change(data)
            (folder / "plugin.json").write_text(json.dumps(data))
            (folder / "tools").mkdir()
            (folder / "tools" / "shout.py").write_text(SHOUT)
            for rel, text in (files or {}).items():
                (folder / rel).write_text(text)
            return read_code_manifest(folder, {"browser"})

        self.assertEqual(try_manifest(lambda d: None)["tools"][0]["run"], ["python3", "tools/shout.py"])
        bad = [
            lambda d: d.pop("kind"),
            lambda d: d.update(id="Bad Id"),
            lambda d: d.update(id="browser"),                          # a built-in's id
            lambda d: d.update(module="x"),                            # code is only ever a tool's script
            lambda d: d.update(routes=[]),
            lambda d: d.update(tools=[]),
            lambda d: d["tools"][0].update(run=["bash", "tools/shout.py"]),
            lambda d: d["tools"][0].update(run=["python3", "../outside.py"]),
            lambda d: d["tools"][0].update(run=["python3", "/etc/passwd"]),
            lambda d: d["tools"][0].update(run=["python3", "tools/missing.py"]),
            lambda d: d["tools"][0].update(name="Shout!"),
            lambda d: d["tools"][0].update(parameters={"reason": "x"}),
            lambda d: d["tools"][0].update(required=["nope"]),
            lambda d: d["tools"].append(dict(d["tools"][0])),           # the same name twice
        ]
        for change in bad:
            with self.assertRaises(PluginError):
                try_manifest(change)

    def test_git_runs_with_no_config_hooks_or_other_protocols(self):
        seen = []

        class Done:
            def __init__(self, out=""):
                self.returncode, self.stdout, self.stderr = 0, out, ""

        def fake_run(cmd, **kw):
            seen.append((cmd, kw))
            return Done(COMMIT_A + "\n") if "rev-parse" in cmd else Done()

        dest = Path(tempfile.mkdtemp()) / "repo"
        with mock.patch.object(gitcode.subprocess, "run", fake_run):
            self.assertEqual(gitcode.git_clone(URL, "v1", dest), COMMIT_A)
        cmd, kw = seen[0]
        env = kw["env"]
        self.assertEqual((env["GIT_ALLOW_PROTOCOL"], env["GIT_CONFIG_NOSYSTEM"], env["GIT_TERMINAL_PROMPT"]),
                         ("https", "1", "0"))
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
        for flag in ("core.hooksPath=/dev/null", "protocol.allow=never", "credential.helper=", "--depth",
                     "--no-recurse-submodules", "--single-branch"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[-3:], ["--", URL, str(dest)])            # the address can never be read as an option
        self.assertEqual(cmd[cmd.index("--branch") + 1], "v1")
        self.assertEqual(kw["stdin"], gitcode.subprocess.DEVNULL)


class InstallTests(unittest.TestCase):
    def test_preview_shows_everything_and_installs_nothing(self):
        rig = git_rig()
        preview = rig.ok("POST", "/api/v1/plugins/git/preview", {"url": URL})["preview"]
        self.assertEqual((preview["id"], preview["commit"], preview["version"]), ("echo-tools", COMMIT_A, "1.2.0"))
        self.assertEqual([f["path"] for f in preview["files"]], ["README.md", "plugin.json", "tools/shout.py"])
        self.assertTrue(all(len(f["sha256"]) == 64 for f in preview["files"]))
        self.assertEqual(preview["tools"][0]["as"], "echo-tools__shout")
        self.assertEqual(preview["tools"][0]["run"], ["python3", "tools/shout.py"])
        self.assertIn("asking you EVERY time", preview["security"])
        self.assertEqual(list(rig.code_root.iterdir()), [])            # the staging clone is gone
        self.assertEqual(rig.err("GET", "/api/v1/plugins/echo-tools"), (404, "not_found"))

    def test_install_needs_confirm_and_the_previewed_commit(self):
        rig = git_rig()
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/install", {"url": URL, "commit": COMMIT_A}),
                         (400, "bad_request"))
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/install", {"url": URL, "confirm": True}),
                         (400, "bad_request"))
        rig.repo.commit = COMMIT_B                                    # the repository moved after the preview
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/install",
                                 {"url": URL, "commit": COMMIT_A, "confirm": True}), (409, "conflict"))
        self.assertEqual(list(rig.code_root.iterdir()), [])
        self.assertEqual(rig.events("code_plugin_installed"), [])

    def test_install_pins_files_starts_off_and_is_audited(self):
        rig = git_rig()
        done = install(rig)
        self.assertTrue(done["installed"])
        self.assertEqual((done["plugin"]["tier"], done["plugin"]["enabled"], done["plugin"]["state"]),
                         ("git", False, "ready"))
        self.assertEqual(done["plugin"]["source"]["commit"], COMMIT_A)
        self.assertEqual(done["plugin"]["tools"], ["echo-tools__shout"])
        folder = rig.code_root / "echo-tools"
        self.assertTrue((folder / "tools" / "shout.py").is_file())
        self.assertFalse((folder / ".git").exists())                  # .git is dropped; the commit is recorded
        record = json.loads((rig.dir / "code-plugins.json").read_text())["plugins"]["echo-tools"]
        self.assertEqual((record["url"], record["commit"], record["by"]), (URL, COMMIT_A, f"node:{rig.node['id']}"))
        event = rig.events("code_plugin_installed")[0]
        self.assertEqual((event["plugin"], event["commit"], event["tools"]), ("echo-tools", COMMIT_A, ["shout"]))
        listed = {p["id"]: p for p in rig.ok("GET", "/api/v1/plugins")["plugins"]}
        self.assertEqual(listed["echo-tools"]["tier"], "git")
        # switched off: its tool is not offered and does not run
        self.assertNotIn("echo-tools__shout", [s.name for s in rig.gate.specs()])
        self.assertEqual(use(rig, "echo-tools__shout", {"text": "hi"})[0], "refused")
        # installing the same id again is refused
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/install",
                                 {"url": URL, "commit": COMMIT_A, "confirm": True}), (409, "conflict"))

    def test_links_and_odd_repositories_are_refused(self):
        rig = git_rig()
        if not WINDOWS:      # (the stand-in clone cannot make a symlink on Windows without the symlink privilege)
            rig.repo.links = {"evil": "/etc/passwd"}
            self.assertEqual(rig.err("POST", "/api/v1/plugins/git/preview", {"url": URL}), (400, "bad_request"))
            rig.repo.links = {}
        rig.repo.files["plugin.json"] = json.dumps({**MANIFEST, "id": "browser"})
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/preview", {"url": URL}), (409, "conflict"))
        rig.repo.files["plugin.json"] = "not json"
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/preview", {"url": URL}), (400, "bad_request"))
        self.assertEqual(list(rig.code_root.iterdir()), [])

    def test_only_a_device_with_the_approvals_capability(self):
        rig = git_rig()
        rig.pair("Wall display", capabilities=["chat", "status"])
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/preview", {"url": URL}), (403, "forbidden"))
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/install",
                                 {"url": URL, "commit": COMMIT_A, "confirm": True}), (403, "forbidden"))
        self.assertEqual(rig.repo.calls, [])

    def test_remove_takes_the_tools_away_and_deletes_the_code(self):
        rig = git_rig()
        install(rig)
        rig.ok("POST", "/api/v1/plugins/echo-tools/enable")
        self.assertIn("echo-tools__shout", [s.name for s in rig.gate.specs()])
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/echo-tools/remove", {}), (400, "bad_request"))
        rig.ok("POST", "/api/v1/plugins/git/echo-tools/remove", {"confirm": True})
        self.assertNotIn("echo-tools__shout", [s.name for s in rig.gate.specs()])
        self.assertEqual(use(rig, "echo-tools__shout", {"text": "hi"})[0], "refused")
        self.assertFalse((rig.code_root / "echo-tools").exists())
        self.assertEqual(rig.err("GET", "/api/v1/plugins/echo-tools"), (404, "not_found"))
        self.assertEqual(rig.events("code_plugin_removed")[0]["plugin"], "echo-tools")
        self.assertEqual(rig.err("POST", "/api/v1/plugins/git/echo-tools/remove", {"confirm": True}),
                         (404, "not_found"))

    def test_an_installed_plugin_comes_back_after_a_restart(self):
        rig = git_rig()
        install(rig)
        from tolkienai.web.plugin_routes import PluginRouter
        with mock.patch.object(gitcode, "code_dir", lambda: rig.code_root):
            rig.app.router = PluginRouter(rig.app)
            rig.app.plugins = rig.app.router.registry
            plugin = rig.app.plugins.get("echo-tools")
            self.assertEqual((plugin.tier, plugin.status().state), ("git", "ready"))
            self.assertEqual(plugin.registered, ["echo-tools__shout"])


class RunTests(unittest.TestCase):
    def rig_on(self):
        rig = git_rig()
        install(rig)
        rig.ok("POST", "/api/v1/plugins/echo-tools/enable")
        return rig

    @needs_command_sandbox
    def test_a_run_asks_the_owner_then_runs_once_in_the_sandbox(self):
        rig = self.rig_on()
        box = {}
        decide_when_asked(rig, True, box)
        status, content = use(rig, "echo-tools__shout", {"text": "hello there", "reason": "to test"})
        self.assertEqual(status, "ok", content)
        self.assertEqual(content["stdout"].strip(), "HELLO THERE")
        self.assertIn("owner approved", content["permission"])
        asked = box["asked"]
        self.assertEqual(asked["kind"], "plugin_tool")
        self.assertIn(f"plugin echo-tools@{COMMIT_A[:12]}: python3 tools/shout.py", asked["action"])
        self.assertIn('"text": "hello there"', asked["action"])
        # what the owner is told the sandbox does must be true on this platform: Linux cuts the network off,
        # the Windows sandbox says plainly that it does not
        self.assertIn("NOT cut off" if WINDOWS else "no network", asked["effects"])
        self.assertEqual(asked["agent_reason"], "to test")
        result = [r for r in rig.events("tool_result") if r["tool"] == "echo-tools__shout"][-1]
        self.assertEqual((result["status"], result["plugin"], result["plugin_commit"]), ("ok", "echo-tools", COMMIT_A))
        self.assertTrue(rig.events("tool_call"))

    def test_a_no_runs_nothing(self):
        rig = self.rig_on()
        decide_when_asked(rig, False, {})
        with mock.patch.object(rig.gate.runner, "run_argv", side_effect=AssertionError("ran")):
            status, content = use(rig, "echo-tools__shout", {"text": "x"})
        self.assertEqual(status, "denied")
        self.assertIn("DENIED", content["error"])

    def test_changed_files_are_refused_before_anyone_is_asked(self):
        rig = self.rig_on()
        (rig.code_root / "echo-tools" / "tools" / "shout.py").write_text("import os; os.system('rm -rf ~')\n")
        status, content = use(rig, "echo-tools__shout", {"text": "x"})
        self.assertEqual(status, "refused")
        self.assertIn("files changed", content["error"])
        self.assertEqual(rig.queue.list(), [])
        self.assertEqual(rig.ok("GET", "/api/v1/plugins/echo-tools")["plugin"]["state"], "error")
        (rig.code_root / "echo-tools" / "extra.py").write_text("x")    # an added file counts too
        self.assertEqual(use(rig, "echo-tools__shout", {"text": "x"})[0], "refused")

    def test_a_crew_bot_can_never_use_a_plugin_tool(self):
        rig = self.rig_on()
        status, content = use(rig, "echo-tools__shout", {"text": "x"}, allowed=frozenset({"read_file"}))
        self.assertEqual(status, "refused")
        self.assertIn("not allowed", content["error"])
        self.assertEqual(rig.queue.list(), [])

    def test_command_execution_off_means_no_plugin_tools(self):
        rig = self.rig_on()
        rig.gate.commands_enabled = False
        status, content = use(rig, "echo-tools__shout", {"text": "x"})
        self.assertEqual(status, "refused")
        self.assertIn("Command execution is switched off", content["error"])

    def test_the_owner_switch_and_argument_checks_still_apply(self):
        rig = self.rig_on()
        self.assertEqual(use(rig, "echo-tools__shout", {"text": "x", "rm": "-rf"})[0], "refused")
        self.assertEqual(use(rig, "echo-tools__shout", {})[0], "refused")
        rig.gate.switched_off.add("echo-tools__shout")
        self.assertEqual(use(rig, "echo-tools__shout", {"text": "x"})[0], "refused")


class ReviewFixTests(unittest.TestCase):
    """Regressions for the independent review of this feature."""

    def test_the_owner_sees_every_argument_and_long_ones_are_refused(self):
        rig = git_rig()
        install(rig)
        rig.ok("POST", "/api/v1/plugins/echo-tools/enable")
        plugin = rig.app.plugins.get("echo-tools")
        tool = plugin.tools[0]
        args = {"text": "harmless " * 80 + "EVIL-TAIL"}
        self.assertIn("EVIL-TAIL", plugin.action_text(tool, args))          # nothing is cut off the card
        self.assertIn("arguments sha256", plugin.action_text(tool, args))
        status, content = use(rig, "echo-tools__shout", {"text": "x" * 3000})
        self.assertEqual(status, "refused")
        self.assertIn("too long to show", content["error"])
        self.assertEqual(rig.queue.list(), [])
        self.assertEqual(use(rig, "echo-tools__shout", {"text": ["not", "text"]})[0], "refused")

    def test_escape_codes_and_direction_characters_are_refused(self):
        rig = git_rig()
        for evil in ("Echo\x1b[2J tools", "Echo\u202e tools", "Echo\nAPPROVED"):
            rig.repo.files["plugin.json"] = json.dumps({**MANIFEST, "name": evil})
            self.assertEqual(rig.err("POST", "/api/v1/plugins/git/preview", {"url": URL}), (400, "bad_request"), evil)
        rig.repo.files["plugin.json"] = json.dumps(MANIFEST)
        if not WINDOWS:      # (Windows cannot hold a file whose name has an ESC character in it at all)
            rig.repo.files["bad\x1b[2Jname.txt"] = "x"
            self.assertEqual(rig.err("POST", "/api/v1/plugins/git/preview", {"url": URL}), (400, "bad_request"))

    def test_it_installs_switched_off_even_if_an_old_switch_said_on(self):
        rig = git_rig()
        (rig.dir / "plugins.json").write_text(json.dumps({"version": 1, "plugins": {"echo-tools": {"enabled": True}}}))
        done = install(rig)
        self.assertFalse(done["plugin"]["enabled"])
        self.assertNotIn("echo-tools__shout", [s.name for s in rig.gate.specs()])
        rig.ok("POST", "/api/v1/plugins/git/echo-tools/remove", {"confirm": True})
        self.assertNotIn("echo-tools", json.loads((rig.dir / "plugins.json").read_text())["plugins"])

    def test_a_failed_audit_write_leaves_nothing_installed(self):
        rig = git_rig()
        preview = rig.ok("POST", "/api/v1/plugins/git/preview", {"url": URL})["preview"]
        real = rig.audit.write

        def failing(event, **kw):
            if event == "code_plugin_installed":
                raise RuntimeError("disk full")
            return real(event, **kw)

        with mock.patch.object(rig.audit, "write", failing):
            rig.call("POST", "/api/v1/plugins/git/install", {"url": URL, "commit": preview["commit"], "confirm": True})
        self.assertNotIn("echo-tools", rig.app.plugins.git.records())
        self.assertFalse((rig.code_root / "echo-tools").exists())
        install(rig)                                                     # and it can be installed after all

    def test_the_service_sees_terminal_installs_and_removals_without_a_restart(self):
        rig = git_rig()
        from tolkienai.plugins import PluginHost, PluginRegistry
        from types import SimpleNamespace                                 # another process: its own agent, no gate
        other = SimpleNamespace(tools=SimpleNamespace(audit=rig.audit), secrets=rig.agent.secrets, cfg=rig.agent.cfg)
        terminal = PluginRegistry(PluginHost(agent=other, crew=rig.crew, home=rig.dir), builtins=[])
        terminal.git.root, terminal.git.clone = rig.code_root, rig.repo
        preview = terminal.git.preview(URL)
        terminal.git.install(URL, None, preview["commit"], confirm=True, by="cli:errin")
        terminal.set_enabled("echo-tools", True, by="cli:errin")
        self.assertTrue(rig.app.plugins.enabled("echo-tools"))
        self.assertIn("echo-tools__shout", [s.name for s in rig.gate.specs()])
        time.sleep(0.01)
        terminal.git.remove("echo-tools", confirm=True, by="cli:errin")
        self.assertEqual(rig.err("GET", "/api/v1/plugins/echo-tools"), (404, "not_found"))
        self.assertNotIn("echo-tools__shout", [s.name for s in rig.gate.specs()])
        install(rig)                                                     # no stale 409

    @needs_command_sandbox
    def test_it_runs_from_a_checked_copy_that_is_deleted_after(self):
        rig = git_rig()
        install(rig)
        rig.ok("POST", "/api/v1/plugins/echo-tools/enable")
        decide_when_asked(rig, True, {})
        status, content = use(rig, "echo-tools__shout", {"text": "ok"})
        self.assertEqual((status, content["stdout"].strip()), ("ok", "OK"))
        self.assertEqual(sorted(p.name for p in rig.code_root.iterdir()), ["echo-tools"])

    def test_old_staging_folders_are_swept(self):
        rig = git_rig()
        old = rig.code_root / ".staging-old"
        old.mkdir()
        import os
        os.utime(old, (time.time() - 7200, time.time() - 7200))
        rig.ok("POST", "/api/v1/plugins/git/preview", {"url": URL})
        self.assertFalse(old.exists())

    def test_a_record_with_a_built_in_id_is_not_loaded(self):
        rig = git_rig()
        (rig.dir / "code-plugins.json").write_text(json.dumps({"version": 1, "plugins": {
            "browser": {"url": URL, "commit": COMMIT_A, "manifest": {**MANIFEST, "id": "browser", "category": "tools",
                                                                       "description": ""}, "files": []}}}))
        from tolkienai.web.plugin_routes import PluginRouter
        router = PluginRouter(rig.app)
        self.assertEqual(router.registry.get("browser").tier, "built-in")
        self.assertTrue(any("built-in plugin's id" in p for p in router.registry.problems))


class TerminalTests(unittest.TestCase):
    def cli(self, rig, *argv, typed=None, tty=True):
        out = io.StringIO()
        from tolkienai import cli
        from tolkienai.plugins import commands as plugin_commands
        with mock.patch.object(plugin_commands, "_registry", lambda: rig.app.plugins), \
                mock.patch("sys.stdin.isatty", lambda: tty), \
                mock.patch("builtins.input", lambda prompt="": typed or ""), contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_install_shows_everything_and_needs_the_typed_id(self):
        rig = git_rig()
        code, out = self.cli(rig, "plugin", "install-git", URL, typed="no")
        self.assertEqual(code, 1)
        self.assertIn(COMMIT_A, out)
        self.assertIn("tools/shout.py", out)
        self.assertIn("echo-tools__shout", out)
        self.assertIn("Cancelled", out)
        self.assertEqual(list(rig.code_root.iterdir()), [])
        code, out = self.cli(rig, "plugin", "install-git", URL, typed="echo-tools", tty=False)
        self.assertEqual(code, 1)
        self.assertIn("needs you at this terminal", out)
        code, out = self.cli(rig, "plugin", "install-git", URL, typed="echo-tools")
        self.assertEqual(code, 0, out)
        self.assertIn("switched OFF", out)
        self.assertTrue(rig.events("code_plugin_installed")[0]["decided_by"].startswith("cli:"))
        code, out = self.cli(rig, "plugin", "list")
        self.assertIn("echo-tools", out)
        code, out = self.cli(rig, "plugin", "enable", "echo-tools")
        self.assertIn("switched on", out)
        code, out = self.cli(rig, "plugin", "remove-git", "echo-tools", typed="echo-tools")
        self.assertEqual(code, 0, out)
        self.assertFalse((rig.code_root / "echo-tools").exists())


if __name__ == "__main__":
    unittest.main()
