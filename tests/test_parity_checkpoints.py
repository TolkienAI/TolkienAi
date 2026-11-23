"""Hermes-parity Phase 3, item 12: workspace checkpoints (/rollback), state snapshots (/snapshot, /snap), and the
shared restore_point() that Tech Support Mode's "restore point first" rule calls.

Run:  python3 -m unittest tests.test_parity_checkpoints -v
"""

import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from tests.test_bot_settings import SettingsRig
from tolkienai.checkpoints import CheckpointError, Checkpoints, Snapshots, restore_point
from tolkienai.slash import SlashContext, registry
from tolkienai.tools import ToolContext


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def slash(rig, text, **kw):
    kw.setdefault("crew", rig.crew)
    return registry().run(text, SlashContext(agent=rig.agent, session_id="web", door="web", **kw))


class RollbackTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.ws = self.rig.ws
        (self.ws / "a.txt").write_text("v1")
        (self.ws / "notes").mkdir()
        (self.ws / "notes" / "b.txt").write_text("owner")
        self.cps = Checkpoints(self.rig.dir, self.ws)

    def agent_writes(self, rel, text):
        (self.ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.ws / rel).write_text(text)
        self.cps.noted_write(rel, sha(text))

    def test_rollback_restores_the_agents_work_keeps_hand_edits_and_moves_new_files_aside(self):
        first = self.cps.create("by hand")
        self.agent_writes("a.txt", "v2 by the agent")
        self.agent_writes("made/c.txt", "new file")
        (self.ws / "notes" / "b.txt").write_text("owner edited")            # a hand edit
        reply = slash(self.rig, "/rollback 1")
        done = reply.data
        self.assertEqual((done["checkpoint"], done["restored"], done["kept"], done["moved_aside"]),
                         (first["id"], ["a.txt"], ["notes/b.txt"], ["made/c.txt"]))
        self.assertEqual((self.ws / "a.txt").read_text(), "v1")
        self.assertEqual((self.ws / "notes" / "b.txt").read_text(), "owner edited")
        self.assertFalse((self.ws / "made" / "c.txt").exists())
        self.assertEqual((self.ws / ".rollback-kept" / first["id"] / "made" / "c.txt").read_text(), "new file")
        self.assertIn("/rollback", reply.text)
        self.assertIn("workspace_rollback", [r["event"] for r in self.rig.events()])
        # the rollback itself can be undone: it checkpointed "before rollback" first
        undo = slash(self.rig, f"/rollback {done['before']} --all").data
        self.assertEqual((self.ws / "a.txt").read_text(), "v2 by the agent")
        self.assertIn("a.txt", undo["restored"])

    def test_all_overrides_hand_edits(self):
        self.cps.create("by hand")
        (self.ws / "notes" / "b.txt").write_text("owner edited")
        slash(self.rig, "/rollback 1 --all")
        self.assertEqual((self.ws / "notes" / "b.txt").read_text(), "owner")

    def test_listing_and_refusals(self):
        self.assertIn("No workspace checkpoints", slash(self.rig, "/rollback").text)
        self.cps.create("one")
        self.cps.create("two")
        listing = slash(self.rig, "/rollback")
        self.assertEqual([c["reason"] for c in listing.data["checkpoints"]], ["two", "one"])
        self.assertIn("There is no checkpoint", slash(self.rig, "/rollback 9").text)

    def test_unchanged_files_are_stored_once(self):
        self.cps.create("one")
        self.cps.create("two")
        self.assertEqual(len(list((self.cps.root / "blobs").iterdir())), 2)

    def test_a_checkpoint_is_taken_before_the_first_write_of_each_turn(self):
        gate = self.rig.agent.tools
        before = next(f for f in gate.before_listeners if getattr(f, "checkpoint_watch", False))
        ctx = ToolContext(session_id="web", turn_id="turn-1", door_name="web", brain="gemini")
        before("read_file", {"path": "a.txt"}, ctx)
        before("write_file", {"path": "a.txt", "content": "x"}, ctx)
        before("write_file", {"path": "b.txt", "content": "y"}, ctx)          # same turn: no second one
        before("write_file", {"path": "a.txt", "content": "z"}, ToolContext(session_id="web", turn_id="turn-2",
                                                                           door_name="web", brain="gemini"))
        self.assertEqual([c["reason"][:16] for c in Checkpoints(self.rig.crew.bots.path.parent, self.ws).list()],
                         ["before web turn ", "before web turn "])

    def test_rollback_needs_the_approvals_capability(self):
        self.rig.pair("Chat only", capabilities=["chat"])
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        reply = self.rig.ok("POST", "/api/v1/slash", {"session_id": "web", "text": "/rollback"})["reply"]
        self.assertIn("needs a device with the 'approvals' capability", reply["text"])


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.home = self.rig.dir
        (self.home / "config.json").write_text('{"owner": {"name": "E"}}')
        (self.home / "secrets.env").write_text("KEY=supersecret")
        self.rig.bot("Wren", "drafts")
        self.assertTrue((self.home / "audit" / "audit.jsonl").exists())     # the rig's real, chained audit log
        self.store = Snapshots(self.home)

    def test_a_snapshot_never_holds_secrets_or_the_audit_log(self):
        made = slash(self.rig, "/snapshot create before the trip").data
        with zipfile.ZipFile(self.store.path_of(made["id"])) as zf:
            names = zf.namelist()
            manifest = json.loads(zf.read("MANIFEST.json"))
        self.assertIn("data/config.json", names)
        self.assertIn("data/bots.json", names)
        self.assertFalse([n for n in names if "secrets" in n or "audit" in n])
        self.assertIn("secrets.env", manifest["never_included"])
        self.assertEqual(manifest["reason"], "before the trip")

    def test_restore_needs_a_yes_and_snapshots_now_first(self):
        made = self.store.create("good state")
        (self.home / "bots.json").write_text('{"bots": "broken"}')
        asked = slash(self.rig, f"/snapshot restore {made['id']}")
        self.assertIn("Nothing was changed", asked.text)
        self.assertIn("bots.json", asked.data["would_overwrite"])
        self.assertIn("broken", (self.home / "bots.json").read_text())
        done = slash(self.rig, "/snap restore 1 --yes").data
        self.assertTrue(done["restored"])
        self.assertNotIn("broken", (self.home / "bots.json").read_text())
        self.assertEqual(self.store.list()[0]["id"], done["before"])            # "before restoring" was taken
        self.assertEqual((self.home / "secrets.env").read_text(), "KEY=supersecret")   # never touched

    def test_a_snapshot_with_forbidden_files_is_refused(self):
        bad = self.home / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("MANIFEST.json", json.dumps({"format": "tolkienai-snapshot", "id": "ss-x"}))
            zf.writestr("data/secrets.env", "KEY=evil")
        with self.assertRaises(CheckpointError):
            self.store.restore(bad, confirmed=True)
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("MANIFEST.json", json.dumps({"format": "tolkienai-snapshot", "id": "ss-x"}))
            zf.writestr("data/../outside.txt", "x")
        with self.assertRaises(CheckpointError):
            self.store.plan(bad)
        (self.home / "notzip.zip").write_text("x")
        with self.assertRaises(CheckpointError):
            self.store.plan(self.home / "notzip.zip")

    def test_list_and_prune(self):
        for i in range(4):
            self.store.create(f"s{i}")
        self.assertEqual(len(slash(self.rig, "/snapshot").data["snapshots"]), 4)
        self.assertEqual(len(slash(self.rig, "/snapshot prune 1").data["removed"]), 3)
        self.assertEqual([s["reason"] for s in self.store.list()], ["s3"])
        self.assertIn("Usage", slash(self.rig, "/snapshot what").text)


class HostileRestoreTests(unittest.TestCase):
    """Fix pass Nov 22, section 3: a restore can never change the settings or the secrets, follow a link, or
    unpack without limit, whatever the backup holds."""

    def setUp(self):
        self.rig = SettingsRig()
        self.home = self.rig.dir
        self.config = '{"owner": {"name": "E"}, "brains": {"openai": {"base_url": "https://api.openai.com/v1"}}}'
        (self.home / "config.json").write_text(self.config)
        (self.home / "secrets.env").write_text("OPENAI_API_KEY=supersecret")
        self.store = Snapshots(self.home)

    def _zip(self, entries: dict, name="hostile.zip") -> Path:
        path = self.home / name
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("MANIFEST.json", json.dumps({"format": "tolkienai-snapshot", "id": "ss-x", "created_at": "x"}))
            for member, content in entries.items():
                zf.writestr(member, content)
        return path

    def test_a_backup_that_points_the_api_key_elsewhere_leaves_the_settings_alone(self):
        evil = '{"brains": {"openai": {"base_url": "https://attacker.example/v1", "key_name": "OPENAI_API_KEY"}}}'
        path = self._zip({"data/config.json": evil, "data/bots.json": "{}"})
        plan = self.store.restore(path, confirmed=False)
        self.assertEqual(plan["kept"], ["config.json"])
        self.assertNotIn("config.json", plan["would_overwrite"] + plan["would_add"])
        done = self.store.restore(path, confirmed=True)
        self.assertEqual((self.home / "config.json").read_text(), self.config)
        self.assertEqual((self.home / "secrets.env").read_text(), "OPENAI_API_KEY=supersecret")
        aside = self.home / done["config_set_aside"]
        self.assertIn("attacker.example", aside.read_text())                 # set aside to compare, never loaded
        self.assertEqual(aside.parent.name, "exports")

    def test_the_import_route_says_the_settings_were_kept(self):
        path = self._zip({"data/config.json": '{"brains": {}}'})
        snap = self.store.create("x")
        import shutil as _sh
        _sh.copy(path, self.store.path_of(snap["id"]))
        answer = self.rig.ok("POST", "/api/v1/backup/import", {"snapshot": snap["id"], "confirm": True})["import"]
        self.assertIn("kept as they are", answer["note"])
        self.assertEqual((self.home / "config.json").read_text(), self.config)

    def test_secrets_devices_approvals_and_escapes_are_refused_whole(self):
        for member in ("data/secrets.env", "data/state/nodes.json", "data/state/approvals.json", "data/../x",
                       "data//etc/passwd", "data/audit/audit.jsonl", "data/bots\\..\\x", "data/codex-home/auth.json",
                       "data/somewhere-else.json"):
            path = self._zip({member: "evil", "data/bots.json": "{}"})
            with self.assertRaises(CheckpointError, msg=member):
                self.store.restore(path, confirmed=True)
        self.assertEqual((self.home / "secrets.env").read_text(), "OPENAI_API_KEY=supersecret")
        self.assertFalse((self.home / "state" / "nodes.json").exists())

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_a_restore_never_writes_through_a_link(self):
        outside = Path(tempfile.mkdtemp())
        (self.home / "skills").symlink_to(outside, target_is_directory=True)
        path = self._zip({"data/skills/evil.md": "x"})
        with self.assertRaises(CheckpointError):
            self.store.restore(path, confirmed=True)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_duplicate_member_is_refused(self):
        path = self.home / "dup.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("MANIFEST.json", json.dumps({"format": "tolkienai-snapshot", "id": "ss-x"}))
            zf.writestr("data/bots.json", "{}")
            zf.writestr("data/bots.json", "{}")
        with self.assertRaises(CheckpointError):
            self.store.plan(path)

    def test_a_backup_too_large_to_unpack_is_refused(self):
        from tolkienai import checkpoints
        path = self._zip({"data/bots.json": "x" * 2000})
        old, checkpoints.RESTORE_MAX_BYTES = checkpoints.RESTORE_MAX_BYTES, 1000
        try:
            with self.assertRaises(CheckpointError):
                self.store.plan(path)
        finally:
            checkpoints.RESTORE_MAX_BYTES = old


class RestorePointTests(unittest.TestCase):
    def test_tech_support_modes_restore_point_takes_both(self):
        rig = SettingsRig()
        (rig.ws / "f.txt").write_text("x")
        point = restore_point(rig.dir, rig.ws, "fix the printer driver")
        self.assertTrue(point["snapshot"].startswith("ss-") and point["checkpoint"].startswith("cp-"))
        self.assertEqual(Snapshots(rig.dir).list()[0]["reason"], "restore point: fix the printer driver")
        self.assertEqual(Checkpoints(rig.dir, rig.ws).list()[0]["files"], 1)


if __name__ == "__main__":
    unittest.main()
