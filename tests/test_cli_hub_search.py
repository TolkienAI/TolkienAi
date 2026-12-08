"""cli_hub_search tests. No real registry call: CommandRunner is stubbed.

Run:  python3 -m unittest tests.test_cli_hub_search -v
"""

import json
import os
import stat
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("TOLKIENAI_HOME", _TMP.name)

from pathlib import Path  # noqa: E402

from tolkienai import config as config_mod  # noqa: E402
from tolkienai.approvals import ApprovalQueue  # noqa: E402
from tolkienai.audit import AuditLog  # noqa: E402
from tolkienai.brains.base import ToolCall  # noqa: E402
from tolkienai.tools import ToolContext, ToolGate  # noqa: E402
from tolkienai.tools.clihub import CliHubSearcher, CliHubUnavailable, _is_installed  # noqa: E402
from tolkienai.tools.commands import Outcome  # noqa: E402
from tolkienai.tools.files import Workspace  # noqa: E402

REGISTRY = [
    {"name": "elevenlabs", "category": "audio", "package_manager": "npm", "_source": "public",
     "description": "Official ElevenLabs CLI", "entry_point": "elevenlabs-does-not-exist-anywhere"},
    {"name": "blender-harness", "category": "3d", "_source": "harness",
     "description": "Local rendering via blender --background", "entry_point": "blender-harness-does-not-exist"},
    {"name": "mystery-tool", "category": "misc", "_source": "harness",
     "description": "Not reviewed by anyone yet", "entry_point": "mystery-does-not-exist"},
]


def classification_file(entries):
    d = Path(tempfile.mkdtemp(dir=_TMP.name))
    f = d / "cli-hub-classification.json"
    f.write_text(json.dumps({"harnesses": entries}), encoding="utf-8")
    return f


class StubRunner:
    """Stands in for CommandRunner: records the exact argv it was asked to run, returns canned output."""

    def __init__(self, stdout=b"", exit_code=0, problem="", timed_out=False):
        self.calls = []
        self.stdout, self.exit_code, self.problem, self.timed_out = stdout, exit_code, problem, timed_out

    def run_argv(self, exe, argv):
        self.calls.append((exe, list(argv)))
        if self.problem:
            return Outcome(ran=False, problem=self.problem)
        return Outcome(ran=True, exit_code=self.exit_code, stdout=self.stdout, timed_out=self.timed_out)


REVIEWED = [{"name": "elevenlabs", "label": "account-touching", "reviewed_by": "sable",
            "reviewed_at": "2026-12-07", "notes": "npm package, holds an ElevenLabs API credential."}]
PROPOSED_NOT_REVIEWED = [{"name": "elevenlabs", "label": "account-touching", "reviewed_by": "proposed-by-lin",
                          "reviewed_at": "2026-12-07", "notes": "awaiting Sable's review"}]


class SearcherTests(unittest.TestCase):
    def test_unclassified_harness_is_dropped_not_surfaced(self):
        s = CliHubSearcher(StubRunner(stdout=json.dumps(REGISTRY).encode()),
                           classification_file=classification_file(REVIEWED))
        found = s.search("tool")
        self.assertEqual([r["name"] for r in found["results"]], ["elevenlabs"])

    def test_entry_not_reviewed_by_sable_is_treated_as_unclassified(self):
        s = CliHubSearcher(StubRunner(stdout=json.dumps(REGISTRY).encode()),
                           classification_file=classification_file(PROPOSED_NOT_REVIEWED))
        found = s.search("tool")
        self.assertEqual(found["results"], [])

    def test_missing_classification_file_means_everything_refused(self):
        missing = Path(tempfile.mkdtemp(dir=_TMP.name)) / "nope.json"
        s = CliHubSearcher(StubRunner(stdout=json.dumps(REGISTRY).encode()), classification_file=missing)
        self.assertEqual(s.search("tool")["results"], [])

    def test_literal_argv_no_shell_syntax_interpolated(self):
        runner = StubRunner(stdout=b"[]")
        s = CliHubSearcher(runner, classification_file=classification_file([]))
        s.search("video; rm -rf /")
        exe, argv = runner.calls[0]
        self.assertEqual(exe, s.exe)
        self.assertEqual(argv, ["cli-hub", "search", "video; rm -rf /", "--json"])

    def test_blank_query_refused(self):
        s = CliHubSearcher(StubRunner(), classification_file=classification_file([]))
        with self.assertRaises(CliHubUnavailable):
            s.search("   ")

    def test_registry_unreachable_no_stale_fallback(self):
        s = CliHubSearcher(StubRunner(problem="sandbox unavailable (launcher missing); nothing ran"),
                           classification_file=classification_file([]))
        with self.assertRaisesRegex(CliHubUnavailable, "sandbox unavailable"):
            s.search("x")

    def test_nonzero_exit_is_clean_error(self):
        s = CliHubSearcher(StubRunner(exit_code=1, stdout=b""), classification_file=classification_file([]))
        with self.assertRaises(CliHubUnavailable):
            s.search("x")

    def test_timeout_is_clean_error(self):
        s = CliHubSearcher(StubRunner(timed_out=True), classification_file=classification_file([]))
        with self.assertRaisesRegex(CliHubUnavailable, "timed out"):
            s.search("x")


class IsInstalledTests(unittest.TestCase):
    """The `installed` field has to look past the service's own bare $PATH: both
    ~/.local/bin (pipx/uv install target) and the npm global bin dir."""

    def test_found_in_home_local_bin(self):
        home = Path(tempfile.mkdtemp(dir=_TMP.name))
        local_bin = home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        exe = local_bin / "a-real-harness"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        with mock.patch("tolkienai.tools.clihub.Path.home", return_value=home), \
                mock.patch("shutil.which", side_effect=lambda name, path=None: None):
            self.assertTrue(_is_installed("a-real-harness"))

    def test_genuinely_absent_harness_stays_false(self):
        home = Path(tempfile.mkdtemp(dir=_TMP.name))
        (home / ".local" / "bin").mkdir(parents=True)
        with mock.patch("tolkienai.tools.clihub.Path.home", return_value=home), \
                mock.patch("shutil.which", side_effect=lambda name, path=None: None):
            self.assertFalse(_is_installed("nothing-installed-anywhere-xyz"))


def gate(searcher):
    d = Path(tempfile.mkdtemp(dir=_TMP.name))
    (d / "ws").mkdir()
    cfg = config_mod.load_config(user_file=d / "none.json")
    audit = AuditLog(d / "audit.jsonl")
    return ToolGate(cfg, audit=audit, approvals=ApprovalQueue(d / "a.json", audit=audit),
                    workspace=Workspace(d / "ws"), clihub=searcher)


def run(g, query="video"):
    ctx = ToolContext(session_id="s", turn_id="t", door_name="test", brain="fake")
    return g.execute(ToolCall("c1", "cli_hub_search", {"query": query}), ctx)


class GateTests(unittest.TestCase):
    def test_listed_in_specs_always_on(self):
        g = gate(CliHubSearcher(StubRunner(stdout=json.dumps(REGISTRY).encode()),
                                classification_file=classification_file(REVIEWED)))
        self.assertIn("cli_hub_search", [s.name for s in g.specs()])

    def test_ok_result_lists_only_sable_reviewed(self):
        g = gate(CliHubSearcher(StubRunner(stdout=json.dumps(REGISTRY).encode()),
                                classification_file=classification_file(REVIEWED)))
        res = run(g)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.content["count"], 1)
        self.assertIn("elevenlabs", res.content["text"])
        self.assertNotIn("mystery-tool", res.content["text"])

    def test_registry_error_returns_error_not_crash(self):
        g = gate(CliHubSearcher(StubRunner(problem="sandbox unavailable"),
                                classification_file=classification_file([])))
        res = run(g)
        self.assertEqual(res.status, "error")
        self.assertIn("isn't reachable", res.content["error"])

    def test_extra_args_refused_and_switch_off_works(self):
        g = gate(CliHubSearcher(StubRunner(stdout=b"[]"), classification_file=classification_file([])))
        ctx = ToolContext(session_id="s", turn_id="t", door_name="test", brain="fake")
        self.assertEqual(
            g.execute(ToolCall("c", "cli_hub_search", {"query": "x", "url": "http://a"}), ctx).status, "refused")
        g.switched_off.add("cli_hub_search")
        self.assertNotIn("cli_hub_search", [s.name for s in g.specs()])
        self.assertEqual(run(g).status, "refused")

    def test_not_allowed_for_bot_is_refused(self):
        g = gate(CliHubSearcher(StubRunner(stdout=b"[]"), classification_file=classification_file([])))
        ctx = ToolContext(session_id="s", turn_id="t", door_name="test", brain="fake",
                          allowed_tools=frozenset({"read_file"}))
        res = g.execute(ToolCall("c", "cli_hub_search", {"query": "x"}), ctx)
        self.assertEqual(res.status, "refused")


if __name__ == "__main__":
    unittest.main()
