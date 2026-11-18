"""Hermes-parity Phase 3, item 13: /worktree — isolated working trees, made the builder's way (standalone
clones, never `git worktree`). Uses a throwaway git repo; the real repo is never touched.

Run:  python3 -m unittest tests.test_parity_worktree -v
"""

import shutil
import subprocess
import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.slash import SlashContext, registry
from tolkienai.slash.builder import Worktrees


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True).stdout.decode()


@unittest.skipUnless(shutil.which("git"), "needs git")
class WorktreeTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.live = self.rig.dir / "live"
        self.live.mkdir()
        git(self.live, "init", "-q")
        (self.live / "app.py").write_text("print('hi')\n")
        git(self.live, "add", "app.py")
        git(self.live, "commit", "-q", "-m", "first")
        self.trees = Worktrees(self.live, self.live / ".build")

    def slash(self, text, **kw):
        return registry().run(text, SlashContext(agent=self.rig.agent, session_id="web", door="cli",
                                                 state={"worktrees": self.trees}, **kw))

    def test_new_makes_a_standalone_clone_with_no_road_back(self):
        reply = self.slash("/worktree new Try the parser")
        tree = self.live / ".build" / "wt-try-the-parser"
        self.assertEqual(reply.data["name"], "wt-try-the-parser")
        self.assertTrue((tree / "app.py").exists())
        self.assertTrue((tree / ".git").is_dir())                         # its own .git, not a worktree link file
        self.assertEqual(git(tree, "remote").strip(), "")
        self.assertEqual(git(self.live, "worktree", "list").count("\n"), 1)   # the live repo has no worktrees
        self.assertIn("worktree_created", [r["event"] for r in self.rig.events()])
        self.assertIn("already", self.slash("/worktree new try the parser").text)

    def test_list_shows_changes_and_prune_only_removes_unchanged_trees_of_yours(self):
        self.slash("/worktree new clean")
        self.slash("/worktree new busy")
        (self.live / ".build" / "wt-busy" / "app.py").write_text("print('changed')\n")
        builder = self.live / ".build" / "build-20261117-x"
        subprocess.run(["git", "clone", "-q", str(self.live), str(builder)], check=True, capture_output=True)
        listing = {t["name"]: t for t in self.slash("/worktree list").data["trees"]}
        self.assertEqual((listing["wt-busy"]["changes"], listing["wt-clean"]["changes"]), (1, 0))
        self.assertEqual(listing["build-20261117-x"]["owner"], "builder")
        preview = self.slash("/worktree prune --dry-run").data
        self.assertEqual((preview["would_remove"], preview["kept"]), (["wt-clean"], ["wt-busy"]))
        self.assertTrue((self.live / ".build" / "wt-clean").exists())
        done = self.slash("/worktree prune").data
        self.assertEqual(done["removed"], ["wt-clean"])
        self.assertFalse((self.live / ".build" / "wt-clean").exists())
        self.assertTrue(builder.exists() and (self.live / ".build" / "wt-busy").exists())

    def test_show_and_uncommitted_live_changes_are_flagged(self):
        self.assertIn("no isolated trees", self.slash("/worktree").text)
        (self.live / "app.py").write_text("print('uncommitted')\n")
        made = self.slash("/worktree new x")
        self.assertIn("uncommitted change(s) in the live repo are not in it", made.text)
        self.assertIn(str(self.live), self.slash("/worktree").text)
        self.assertIn("Usage", self.slash("/worktree jump").text)

    def test_owner_only(self):
        reply = registry().run("/worktree", SlashContext(agent=self.rig.agent, session_id="web", door="web",
                                                         capabilities=("chat",)))
        self.assertIn("approvals", reply.text)


if __name__ == "__main__":
    unittest.main()
