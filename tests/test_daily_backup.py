"""Daily backups: what goes in, what stays out, rotation, the check, and both ways of restoring.

Everything happens in made-up folders; no test reads or writes the real data folder, workspace or backup folder.

Run:  python3 -m unittest tests.test_daily_backup -v
"""

import argparse
import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import socket
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

from tests.support import assert_private, linux_only, needs_command_sandbox
from tolkienai import cli, config, dailybackup as db, hostos, paths, service, vault
from tolkienai.audit import AuditLog


def at(day: int, hour: int = 4) -> float:
    """Local time on a day of November 2026 (days past the 30th roll into December)."""
    return time.mktime((2026, 11, day, hour, 0, 0, 0, 0, -1))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_of(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): sha(p) for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


class Rig(unittest.TestCase):
    """A made-up machine: a data folder, a workspace, plugin code, the ledger, the unit and a backup folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = db.Sources(data=self.root / "home", workspace=self.root / "workspace",
                              code_plugins=self.root / "code-plugins",
                              spend_ledger=self.root / "claude-agent" / "api-spend-shared.json",
                              unit=self.root / "unit" / "tolkienai.service")
        self.folder = self.root / "backups"
        self.put("config.json", '{"owner": {"name": "Tester"}}')
        self.put("secrets.env", "SOME_API_KEY=not-a-real-key-123456\n")
        self.put("bots.json", '{"bots": []}')
        self.put("bots/chief/memory/notes.md", "remember this")
        self.put("state/sessions/web.json", '{"messages": [1, 2, 3]}')
        self.put("state/sessions/web.attachments/t1/a.txt", "attached")
        self.put("state/approvals.json", '{"requests": ["old"]}')
        self.put("state/builds/job.json", '{"id": "old"}')
        self.put("state/nodes.json", '{"nodes": ["old-phone"]}')
        self.put("gmail-token.json", '{"refresh_token": "made-up"}')
        self.put("team/team.json", "{}")
        self.put("a-file-nobody-listed.json", "{}")
        (self.src.data / "bots" / "chief" / "skills").mkdir()
        AuditLog(self.src.data / "audit" / "audit.jsonl").write("first")
        self.write(self.src.workspace / "notes" / "todo.txt", "buy milk")
        self.write(self.src.code_plugins / "dice" / "tools" / "roll.sh", "echo 4")
        self.write(self.src.spend_ledger, '{"spent_usd": 1.5}')
        self.write(self.src.unit, "[Unit]\n")

    def write(self, path: Path, text: str = "x") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def put(self, rel: str, text: str = "x") -> Path:
        return self.write(self.src.data / rel, text)

    def run_backup(self, day: int = 20, **kw) -> dict:
        return db.run(self.folder, self.src, now=at(day), **kw)

    def made(self, day: int = 20) -> Path:
        return Path(self.run_backup(day)["file"])

    def members(self, archive: Path) -> set:
        return {f["path"] for f in db.read_manifest(archive)["files"]}

    def names(self) -> list:
        return [p.name for p in db.backups(self.folder)]


class BackupContentTests(Rig):
    def test_one_dated_private_file_holds_everything_that_matters(self):
        done = self.run_backup()
        archive = Path(done["file"])
        self.assertEqual(archive.name, "tolkienai-20261120.zip")
        self.assertEqual(done["problems"], [])
        assert_private(self, archive)
        assert_private(self, self.folder, directory=True)
        got = self.members(archive)
        for want in ("data/config.json", "data/secrets.env", "data/audit/audit.jsonl", "data/gmail-token.json",
                     "data/state/approvals.json", "data/state/nodes.json", "data/team/team.json",
                     "data/state/sessions/web.attachments/t1/a.txt", "data/a-file-nobody-listed.json",
                     "workspace/notes/todo.txt", "code-plugins/dice/tools/roll.sh",
                     "extra/claude-spend-ledger.json", "extra/tolkienai.service"):
            self.assertIn(want, got)
        self.assertFalse(list(self.folder.glob(".partial*")))

    def test_downloads_scratch_temp_files_and_copies_are_left_out(self):
        for rel in ("tools/codex/node_modules/x.js", "snapshots/ss.zip", "checkpoints/workspace/blobs/a",
                    "codex-home/tmp/junk", "codex-home/log/codex.log", "state/codex-scratch/s",
                    "state/claude-scratch/s", "state/usage.json.ab12.tmp", "bots.json.restore-tmp", ".vault-abc123"):
            self.put(rel)
        self.put("state/usage.json.lock", "")
        self.put("codex-home/auth.json", "{}")
        self.put("tools-i-made.json")
        self.write(self.src.workspace / "build.tmp", "the owner's own file")      # the rules are for the data folder
        got = self.members(self.made())
        self.assertFalse([m for m in got if any(x in m for x in
                          ("data/tools/", "snapshots", "checkpoints", "tmp", "scratch", "codex-home/log",
                           ".lock", ".vault-")) and m != "workspace/build.tmp"])
        self.assertIn("data/codex-home/auth.json", got)
        self.assertIn("data/tools-i-made.json", got)
        self.assertIn("workspace/build.tmp", got)

    @linux_only("making a symlink needs a privilege on Windows")
    def test_links_are_never_followed_and_are_listed(self):
        outside = self.write(self.root / "outside" / "private.txt", "someone else's")
        os.symlink(outside, self.src.workspace / "file-link")
        os.symlink(outside.parent, self.src.workspace / "folder-link")
        done = self.run_backup()
        manifest = db.read_manifest(Path(done["file"]))
        self.assertEqual({s["path"] for s in manifest["skipped"]}, {"workspace/file-link", "workspace/folder-link"})
        self.assertFalse([f for f in manifest["files"] if "link" in f["path"] or "private" in f["path"]])
        self.assertEqual(done["problems"], [])

    @linux_only("making a symlink needs a privilege on Windows")
    def test_a_linked_unit_file_is_saved_and_a_linked_ledger_is_listed(self):
        real = self.write(self.root / "repo" / "tolkienai.service", "[Unit]\nDescription=from the repo\n")
        self.src.unit.unlink()
        os.symlink(real, self.src.unit)
        self.src.spend_ledger.unlink()
        os.symlink(real, self.src.spend_ledger)
        archive = self.made()
        self.assertEqual([s["path"] for s in db.read_manifest(archive)["skipped"]],
                         ["extra/claude-spend-ledger.json"])
        db.extract(archive, self.root / "out")
        self.assertEqual((self.root / "out" / "extra" / "tolkienai.service").read_text(), real.read_text())

    def test_a_database_in_use_is_copied_whole_with_its_unflushed_rows(self):
        path = self.src.data / "codex-home" / "state.sqlite"
        path.parent.mkdir(parents=True)
        live = sqlite3.connect(path)
        self.addCleanup(live.close)
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("PRAGMA wal_autocheckpoint=0")
        live.execute("CREATE TABLE t (n INTEGER)")
        live.executemany("INSERT INTO t VALUES (?)", [(n,) for n in range(500)])
        live.commit()
        live.execute("INSERT INTO t VALUES (999999)")                 # not committed: must not be carried
        self.assertTrue(Path(str(path) + "-wal").stat().st_size)
        done = self.run_backup()
        self.assertEqual(done["problems"], [])
        got = self.members(Path(done["file"]))
        self.assertIn("data/codex-home/state.sqlite", got)
        self.assertFalse([m for m in got if m.endswith(("-wal", "-shm", "-journal"))])
        db.extract(Path(done["file"]), self.root / "out")
        with contextlib.closing(sqlite3.connect(self.root / "out" / "data" / "codex-home" / "state.sqlite")) as c:
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(c.execute("SELECT COUNT(*), MAX(n) FROM t").fetchone(), (500, 499))

    def test_backing_up_an_idle_database_leaves_its_folder_as_it_was(self):
        path = self.src.data / "codex-home" / "idle.sqlite"
        path.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(path)) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE t (n INTEGER)")
            c.commit()
        before = tree_of(path.parent)
        self.assertEqual(list(before), ["idle.sqlite"])
        self.assertEqual(self.run_backup()["problems"], [])
        self.assertEqual(tree_of(path.parent), before)

    def test_a_damaged_database_is_stored_raw_and_reported(self):
        path = self.src.data / "codex-home" / "bad.sqlite"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 300)
        done = self.run_backup()
        self.assertEqual(len(done["problems"]), 1)
        self.assertIn("data/codex-home/bad.sqlite", self.members(Path(done["file"])))

    @linux_only("chmod 000 does not stop reading on Windows")
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads everything")
    def test_a_file_that_cannot_be_read_is_reported_and_the_rest_is_saved(self):
        locked_out = self.write(self.src.workspace / "locked.txt")
        locked_out.chmod(0)
        self.addCleanup(locked_out.chmod, 0o600)
        done = self.run_backup()
        self.assertEqual(len(done["problems"]), 1)
        self.assertIn("workspace/locked.txt", done["problems"][0])
        self.assertIn("data/secrets.env", self.members(Path(done["file"])))

    def test_the_audit_lock_is_neither_created_nor_emptied(self):
        lock = self.src.data / "audit" / "audit.jsonl.lock"
        lock.write_text("marker")
        self.made(20)
        self.assertEqual(lock.read_text(), "marker")
        lock.unlink()
        self.made(21)
        self.assertFalse(lock.exists())

    def test_strange_file_dates_do_not_stop_a_backup(self):
        os.utime(self.src.workspace / "notes" / "todo.txt", (0, 0))
        self.assertEqual(self.run_backup()["problems"], [])


class RotationAndSafetyTests(Rig):
    def test_the_newest_n_are_kept_and_other_files_are_never_touched(self):
        self.made(1)
        others = [self.write(self.folder / n) for n in
                  ("notes.txt", "tolkienai-20200101.zip.bak", "tolkienai-manual.zip")]
        for day in range(2, 6):
            self.run_backup(day, keep=3)
        self.assertEqual(self.names(), [f"tolkienai-202611{d:02d}.zip" for d in (5, 4, 3)])
        self.assertTrue(all(p.exists() for p in others))

    def test_the_last_backup_without_problems_survives_a_run_of_bad_ones(self):
        self.made(1)
        self.put("codex-home/bad.sqlite", "SQLite format 3\x00" + "z" * 300)
        for day in range(2, 7):
            self.run_backup(day, keep=2)
        self.assertEqual(self.names(), [f"tolkienai-202611{d:02d}.zip" for d in (6, 5, 1)])

    def test_the_backup_just_made_is_kept_even_if_the_clock_went_backwards(self):
        self.made(10)
        self.made(11)
        done = self.run_backup(2, keep=2)
        self.assertTrue(Path(done["file"]).exists())
        self.assertEqual(done["removed"], [])

    def test_todays_backup_is_not_overwritten_without_asking(self):
        first = self.made()
        before = sha(first)
        self.put("bots.json", '{"bots": ["new"]}')
        with self.assertRaisesRegex(db.BackupError, "already exists"):
            self.run_backup()
        self.assertEqual(sha(first), before)
        self.run_backup(replace=True)
        self.assertNotEqual(sha(first), before)

    def test_a_bad_run_never_replaces_a_good_file(self):
        first = self.made()
        before = sha(first)
        self.put("codex-home/bad.sqlite", "SQLite format 3\x00" + "z" * 300)
        with self.assertRaisesRegex(db.BackupError, "earlier one was kept"):
            self.run_backup(replace=True)
        self.assertEqual(sha(first), before)

    def test_an_empty_or_missing_data_folder_writes_and_removes_nothing(self):
        for day in (1, 2, 3):
            self.made(day)
        shutil.rmtree(self.src.data)
        for _ in range(2):
            with self.assertRaisesRegex(db.BackupError, "nothing to back up"):
                self.run_backup(4, keep=1)
            self.src.data.mkdir(exist_ok=True)
        self.assertEqual(len(self.names()), 3)
        self.assertFalse(list(self.folder.glob(".partial*")))

    def test_a_write_that_fails_leaves_earlier_backups_and_no_half_file(self):
        self.made(1)
        with mock.patch.object(db, "verify", side_effect=OSError(28, "No space left on device")):
            with self.assertRaisesRegex(db.BackupError, "No space left"):
                self.run_backup(2, keep=1)
        self.assertEqual(self.names(), ["tolkienai-20261101.zip"])
        self.assertFalse(list(self.folder.glob(".partial*")))

    def test_too_little_free_space_is_refused_before_writing(self):
        with mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=1000)):
            with self.assertRaisesRegex(db.BackupError, "free space"):
                self.run_backup()
        self.assertEqual(self.names(), [])

    def test_a_folder_that_cannot_be_private_is_refused(self):
        with mock.patch.object(hostos, "readable_by_others", return_value=["group/other"]):
            with self.assertRaisesRegex(db.BackupError, "owner-only"):
                self.run_backup()
        self.assertEqual(self.names(), [])

    def test_a_folder_inside_or_around_what_is_backed_up_is_refused(self):
        for bad in (self.src.data / "backups", self.src.workspace / "b", self.root, Path.home()):
            with self.assertRaises(db.BackupError, msg=str(bad)):
                db.run(bad, self.src, now=at(20))

    @linux_only("making a symlink needs a privilege on Windows")
    def test_a_linked_backup_folder_is_refused_because_the_sandbox_could_not_hide_it(self):
        (self.root / "real").mkdir()
        os.symlink(self.root / "real", self.folder)
        with self.assertRaisesRegex(db.BackupError, "is a link"):
            self.run_backup()

    def test_two_runs_cannot_overlap(self):
        hostos.ensure_private_dir(self.folder)
        with db._exclusive(self.folder):
            with self.assertRaisesRegex(db.BackupError, "Another backup"):
                self.run_backup()
        self.run_backup()

    def test_leftovers_of_a_cut_off_run_are_cleared(self):
        hostos.ensure_private_dir(self.folder)
        junk = self.write(self.folder / ".partial-dead.zip")
        self.made()
        self.assertFalse(junk.exists())


class VerifyTests(Rig):
    def rebuild(self, archive: Path, change) -> Path:
        """A copy of `archive` with `change(manifest, members)` applied."""
        with zipfile.ZipFile(archive) as zf:
            members = {n: zf.read(n) for n in zf.namelist() if n != db.MANIFEST}
            manifest = json.loads(zf.read(db.MANIFEST))
        change(manifest, members)
        out = self.root / "changed.zip"
        with zipfile.ZipFile(out, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, data)
            zf.writestr(db.MANIFEST, json.dumps(manifest))
        return out

    def refused(self, archive: Path):
        with self.assertRaises(db.BackupError):
            db.verify(archive)
        target = self.root / "must-stay-empty"
        with self.assertRaises(db.BackupError):
            db.extract(archive, target)
        self.assertFalse(target.exists())

    def test_a_good_backup_passes(self):
        self.assertTrue(db.verify(self.made())["files"])

    def test_changed_contents_are_caught(self):
        def change(manifest, members):
            members["data/bots.json"] = b'{"bots": ["evil"]}'
        self.refused(self.rebuild(self.made(), change))

    def test_extra_or_missing_members_are_caught(self):
        good = self.made()
        self.refused(self.rebuild(good, lambda m, members: members.update({"data/extra.json": b"{}"})))
        self.refused(self.rebuild(good, lambda m, members: members.pop("data/bots.json")))

    def test_paths_that_would_leave_the_folder_are_refused(self):
        good = self.made()
        for bad in ("data/../../escape", "/etc/passwd", "data//x", "elsewhere/x", "extra/other", "data\\..\\x"):
            def change(manifest, members, bad=bad):
                members[bad] = b"x"
                manifest["files"].append({"path": bad, "size": 1, "sha256": hashlib.sha256(b"x").hexdigest(),
                                          "mode": 0o600, "mtime": 0})
            self.refused(self.rebuild(good, change))
            self.refused(self.rebuild(good, lambda m, members, bad=bad: m["folders"].append(bad)))
        self.assertFalse((self.root / "escape").exists())

    def test_a_name_listed_twice_is_refused(self):
        good = self.made()
        twice = self.root / "twice.zip"
        shutil.copy(good, twice)
        with warnings.catch_warnings(), zipfile.ZipFile(twice, "a") as zf:
            warnings.simplefilter("ignore")
            zf.writestr("data/bots.json", "second")
        self.refused(twice)

    def test_truncated_flipped_and_foreign_files_are_refused(self):
        good = self.made()
        data = good.read_bytes()
        cut = self.root / "cut.zip"
        cut.write_bytes(data[:len(data) // 2])
        self.refused(cut)
        with zipfile.ZipFile(good) as zf:                       # a byte inside one member's stored data
            info = zf.getinfo("data/secrets.env")
        lengths = data[info.header_offset + 26:info.header_offset + 30]
        spot = info.header_offset + 30 + int.from_bytes(lengths[:2], "little") + \
            int.from_bytes(lengths[2:], "little") + info.compress_size // 2
        flipped = self.root / "flip.zip"
        flipped.write_bytes(data[:spot] + bytes([data[spot] ^ 0xFF]) + data[spot + 1:])
        self.refused(flipped)
        foreign = self.root / "foreign.zip"
        with zipfile.ZipFile(foreign, "w") as zf:
            zf.writestr("MANIFEST.json", '{"format": "tolkienai-snapshot", "version": 1}')
        self.refused(foreign)


class ExtractTests(Rig):
    def test_everything_comes_back_byte_for_byte_and_private(self):
        self.src.code_plugins.joinpath("dice", "tools", "roll.sh").chmod(0o755)
        os.utime(self.src.data / "bots.json", (1_700_000_000, 1_700_000_000))
        archive = self.made()
        out = self.root / "out"
        db.extract(archive, out)
        want = {k: v for k, v in tree_of(self.src.data).items() if not k.endswith(".lock")}
        self.assertEqual(tree_of(out / "data"), want)
        self.assertEqual(tree_of(out / "workspace"), tree_of(self.src.workspace))
        self.assertEqual(tree_of(out / "code-plugins"), tree_of(self.src.code_plugins))
        self.assertTrue((out / "data" / "bots" / "chief" / "skills").is_dir())          # an empty folder too
        assert_private(self, out, directory=True)
        assert_private(self, out / "data" / "secrets.env")
        self.assertEqual(int((out / "data" / "bots.json").stat().st_mtime), 1_700_000_000)
        if not hostos.IS_WINDOWS:
            script = out / "code-plugins" / "dice" / "tools" / "roll.sh"
            self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o700)
            assert_private(self, out / "data", directory=True)

    def test_only_into_a_new_or_empty_folder(self):
        archive = self.made()
        full = self.root / "full"
        self.write(full / "keep.txt", "mine")
        with self.assertRaisesRegex(db.BackupError, "not an empty folder"):
            db.extract(archive, full)
        self.assertEqual([p.name for p in full.iterdir()], ["keep.txt"])
        (self.root / "empty").mkdir()
        db.extract(archive, self.root / "empty")

    def test_never_into_the_workspace_where_the_agent_reads(self):
        archive = self.made()
        with mock.patch.dict(os.environ, {"TOLKIENAI_WORKSPACE": str(self.src.workspace)}):
            for target in (self.src.workspace, self.src.workspace / "look"):
                with self.assertRaisesRegex(db.BackupError, "inside the workspace"):
                    db.extract(archive, target)
        self.assertFalse((self.src.workspace / "look").exists())

    def test_the_restored_vault_opens_and_the_audit_chain_checks_out(self):
        passphrase = "made-up passphrase"
        with mock.patch.dict(vault.KDF, {"n": 2 ** 10}):
            box = vault.Vault(self.src.data / "vault.enc")
            box.create(passphrase)
            box.set_key("XAI_API_KEY", "made-up-value-123456")
        log = AuditLog(self.src.data / "audit" / "audit.jsonl")
        log.write("second")
        db.extract(self.made(), self.root / "out")
        back = vault.Vault(self.root / "out" / "data" / "vault.enc")
        back.unlock(passphrase)
        self.assertIn("made-up-value-123456", list(back.secret_values()))
        restored = AuditLog(self.root / "out" / "data" / "audit" / "audit.jsonl")
        self.assertTrue(restored.verify()[0])
        self.assertEqual([r["event"] for r in restored.records()], ["first", "second"])


class ApplyTests(Rig):
    def setUp(self):
        super().setUp()
        self.archive = self.made()
        self.at_backup = tree_of(self.src.data)

    def change_everything(self):
        self.put("bots.json", '{"bots": ["after"]}')
        self.put("made-after.json")
        (self.src.data / "secrets.env").unlink()
        self.put("state/approvals.json", '{"requests": ["new"]}')
        self.put("state/builds/job.json", '{"id": "new"}')
        self.put("state/nodes.json", '{"nodes": ["new-phone"]}')
        self.put("tools/codex/big-download", "keep me")
        self.put("snapshots/ss.zip", "my restore point")
        AuditLog(self.src.data / "audit" / "audit.jsonl").write("after-the-backup")
        self.write(self.src.workspace / "notes" / "todo.txt", "changed")
        self.write(self.src.spend_ledger, '{"spent_usd": 9.0}')
        self.write(self.src.unit, "[Unit]\nDescription=newer\n")

    def apply(self, **kw):
        kw.setdefault("confirmed", True)
        kw.setdefault("running", lambda: None)
        return db.apply(self.archive, self.src, self.folder, **kw)

    def read(self, rel):
        return (self.src.data / rel).read_text()

    def test_without_a_yes_it_only_says_what_it_would_do(self):
        self.change_everything()
        before = tree_of(self.root)
        plan = self.apply(confirmed=False, running=lambda: self.fail("not asked for a plan"))
        self.assertFalse(plan["restored"])
        self.assertEqual(set(plan["replaces"]), {"data", "workspace", "code-plugins"})
        self.assertEqual(tree_of(self.root), before)

    def test_refused_while_the_service_runs(self):
        self.change_everything()
        before = tree_of(self.root)
        with self.assertRaisesRegex(db.BackupError, "service is running"):
            self.apply(running=lambda: "the unit is active")
        self.assertEqual(tree_of(self.root), before)

    def test_puts_the_backup_back_and_keeps_what_was_there(self):
        self.change_everything()
        now = tree_of(self.src.data)
        done = self.apply()
        self.assertTrue(done["restored"])
        self.assertEqual(sha(self.src.data / "bots.json"), self.at_backup["bots.json"])
        self.assertEqual(sha(self.src.data / "secrets.env"), self.at_backup["secrets.env"])
        self.assertFalse((self.src.data / "made-after.json").exists())
        self.assertEqual((self.src.workspace / "notes" / "todo.txt").read_text(), "buy milk")
        before = Path(done["before"])
        self.assertEqual(before.parent, self.folder)
        self.assertEqual((before / "data" / "made-after.json").read_text(), "x")
        self.assertEqual((before / "data" / "bots.json").read_text(), '{"bots": ["after"]}')
        self.assertEqual((before / "workspace" / "notes" / "todo.txt").read_text(), "changed")
        self.assertEqual(sha(before / "data" / "state" / "approvals.json"), now["state/approvals.json"])
        self.assertEqual((before / "from-backup-extra" / "tolkienai.service").read_text(), "[Unit]\n")
        self.assertIn("newer", self.src.unit.read_text())                          # the unit is never replaced
        self.assertFalse(list(self.folder.glob(".restore-*")))
        assert_private(self, before, directory=True)
        assert_private(self, self.src.data, directory=True)

    def test_approvals_builds_devices_audit_and_spend_are_never_wound_back(self):
        self.change_everything()
        done = self.apply()
        self.assertIn("new", self.read("state/approvals.json"))
        self.assertIn("new", self.read("state/builds/job.json"))
        self.assertIn("new-phone", self.read("state/nodes.json"))
        self.assertIn("after-the-backup", self.read("audit/audit.jsonl"))
        self.assertTrue(AuditLog(self.src.data / "audit" / "audit.jsonl").verify()[0])
        self.assertIn("9.0", self.src.spend_ledger.read_text())
        self.assertEqual(set(done["kept_current"]), {"audit", "state/approvals.json", "state/builds",
                                                     "state/nodes.json", "extra/claude-spend-ledger.json"})
        self.assertEqual(done["held_back"], [])

    def test_what_is_never_backed_up_stays_in_service(self):
        self.change_everything()
        self.apply()
        self.assertEqual(self.read("tools/codex/big-download"), "keep me")
        self.assertEqual(self.read("snapshots/ss.zip"), "my restore point")

    def test_on_an_empty_machine_old_approvals_builds_and_devices_are_held_back(self):
        for path in (self.src.data, self.src.workspace, self.src.code_plugins):
            shutil.rmtree(path)
        self.src.spend_ledger.unlink()
        done = self.apply()
        self.assertEqual(sha(self.src.data / "secrets.env"), self.at_backup["secrets.env"])
        self.assertTrue((self.src.workspace / "notes" / "todo.txt").is_file())
        self.assertTrue((self.src.code_plugins / "dice" / "tools" / "roll.sh").is_file())
        for rel in ("state/approvals.json", "state/builds", "state/nodes.json"):
            self.assertFalse((self.src.data / rel).exists(), rel)
            self.assertTrue((Path(done["before"]) / "held-back" / rel).exists(), rel)
        self.assertEqual(set(done["held_back"]), {"state/approvals.json", "state/builds", "state/nodes.json"})
        self.assertIn("first", self.read("audit/audit.jsonl"))                # an old history beats none
        self.assertIn("1.5", self.src.spend_ledger.read_text())

    def test_devices_come_back_only_when_asked_for(self):
        self.change_everything()
        self.apply(with_devices=True)
        self.assertIn("old-phone", self.read("state/nodes.json"))
        self.assertIn("new", self.read("state/approvals.json"))

    def test_asking_for_devices_the_backup_does_not_have_keeps_the_current_ones(self):
        (self.src.data / "state" / "nodes.json").unlink()
        self.archive = self.made(21)
        self.put("state/nodes.json", '{"nodes": ["new-phone"]}')
        self.apply(with_devices=True)
        self.assertIn("new-phone", self.read("state/nodes.json"))

    def test_a_damaged_backup_changes_nothing(self):
        self.change_everything()
        data = self.archive.read_bytes()
        self.archive.write_bytes(data[:len(data) // 2])
        before = tree_of(self.root)
        with self.assertRaises(db.BackupError):
            self.apply()
        self.assertEqual(tree_of(self.root), before)

    def test_a_failure_part_way_puts_everything_back(self):
        self.change_everything()
        before = [tree_of(p) for p in (self.src.data, self.src.workspace, self.src.code_plugins)]
        real = shutil.move
        for failing in ("workspace", "code-plugins", "tools"):
            def move(src, dst, failing=failing):
                if Path(src).name == failing and (".restore-" in str(src) or failing == "tools"
                                                  and "before-restore" in str(src)):
                    raise OSError(5, "made-up disk error")
                return real(src, dst)
            with mock.patch.object(shutil, "move", side_effect=move):
                with self.assertRaisesRegex(db.BackupError, "put back"):
                    self.apply()
            self.assertEqual([tree_of(p) for p in (self.src.data, self.src.workspace, self.src.code_plugins)],
                             before, failing)
        self.assertFalse(list(self.folder.glob(".restore-*")))

    @linux_only("making a symlink needs a privilege on Windows")
    def test_a_linked_target_is_never_replaced(self):
        elsewhere = self.root / "elsewhere"
        shutil.move(self.src.workspace, elsewhere)
        os.symlink(elsewhere, self.src.workspace)
        with self.assertRaisesRegex(db.BackupError, "is a link"):
            self.apply()
        self.assertTrue(self.src.workspace.is_symlink())


class ServiceRunningTests(unittest.TestCase):
    def check(self, state: str, port: int):
        with mock.patch("subprocess.run", return_value=mock.Mock(stdout=state + "\n")):
            return db.service_running({"service": {"bind": "127.0.0.1", "port": port}})

    def test_the_unit_or_a_listener_counts_as_running(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        self.assertIsNone(self.check("inactive", port))              # bound but not listening
        listener.listen(1)
        self.assertIn("listening", self.check("inactive", port))
        if not hostos.IS_WINDOWS:
            self.assertIn("active", self.check("active", port))
            self.assertIn("activating", self.check("activating", port))


class ScheduleTests(Rig):
    def scheduler(self, clock, enabled=True, **section):
        self.events = []
        cfg = {"daily_backup": {"enabled": enabled, "hour": 3, "keep": 2, **section}}
        return db.Scheduler(cfg, lambda event, **f: self.events.append((event, f)), folder=self.folder,
                            sources=self.src, clock=lambda: clock[0])

    def test_switched_off_it_does_nothing_at_all(self):
        self.assertIsNone(self.scheduler([at(20)], enabled=False).tick())
        self.assertFalse(self.folder.exists())

    def test_one_a_day_from_the_hour_and_rotated(self):
        clock = [at(20, 2)]
        plan = self.scheduler(clock)
        self.assertIsNone(plan.tick())
        clock[0] = at(20, 3)
        self.assertTrue(plan.tick())
        clock[0] = at(20, 23)
        self.assertIsNone(plan.tick())
        for day in (21, 22):
            clock[0] = at(day, 3)
            self.assertTrue(plan.tick())
        self.assertEqual(self.names(), ["tolkienai-20261122.zip", "tolkienai-20261121.zip"])
        self.assertEqual([e for e, _ in self.events], ["daily_backup_made"] * 3)

    def test_a_machine_that_was_off_at_the_hour_catches_up(self):
        self.assertTrue(self.scheduler([at(20, 17)]).tick())

    def test_a_failure_is_recorded_not_raised_and_retried_later(self):
        clock = [at(20)]
        plan = self.scheduler(clock)
        with mock.patch.object(db, "run", side_effect=RuntimeError("boom")) as run:
            self.assertIsNone(plan.tick())
            clock[0] += db.CHECK_EVERY_S
            plan.tick()
            self.assertEqual(run.call_count, 1)
        self.assertEqual(self.events[0][0], "daily_backup_failed")
        clock[0] += db.RETRY_AFTER_FAILURE_S
        self.assertTrue(plan.tick())

    def test_a_run_is_written_to_the_real_audit_log_and_the_service_log(self):
        plan = self.scheduler([at(20)])
        audit = AuditLog(self.src.data / "audit" / "audit.jsonl")
        plan.audit = audit.write
        with self.assertLogs("tolkienai.daily_backup", "INFO") as seen:
            self.assertTrue(plan.tick())
        self.assertIn("daily_backup_made", seen.output[0])
        self.assertEqual(audit.records()[-1]["event"], "daily_backup_made")
        self.assertTrue(audit.verify()[0])

    def test_a_broken_audit_log_does_not_stop_the_loop(self):
        plan = self.scheduler([at(20)])
        plan.audit = mock.Mock(side_effect=OSError("full"))
        self.assertTrue(plan.tick())

    def test_the_loop_ends_when_the_service_stops(self):
        stop = threading.Event()
        thread = threading.Thread(target=self.scheduler([at(20)]).serve, args=(stop,), daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while not self.names() and time.monotonic() < deadline:
            time.sleep(0.02)
        stop.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.names(), ["tolkienai-20261120.zip"])


class WiringTests(unittest.TestCase):
    def cfg(self, section=None):
        cfg = config.load_config(user_file=paths.DEFAULT_CONFIG_FILE)
        if section is not None:
            cfg["daily_backup"] = section
        return cfg

    def test_shipped_switched_off(self):
        shipped = json.loads(paths.DEFAULT_CONFIG_FILE.read_text())["daily_backup"]
        self.assertIs(shipped["enabled"], False)
        self.assertFalse(db.settings(self.cfg())["enabled"])
        self.assertFalse(db.settings({})["enabled"])

    def test_the_service_starts_no_loop_while_off(self):
        agent = mock.Mock(cfg=self.cfg())
        with mock.patch.object(db.Scheduler, "serve") as serve:
            self.assertIsNone(service._start_daily_backup(agent, threading.Event()))
        serve.assert_not_called()

    def test_the_service_starts_the_loop_when_on(self):
        agent = mock.Mock(cfg=self.cfg({"enabled": True}))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TOLKIENAI_BACKUP_DIR": tmp}), \
                mock.patch.object(db.Scheduler, "serve") as serve:
            service._start_daily_backup(agent, threading.Event()).join(10)
        serve.assert_called_once()

    def test_config_refuses_nonsense(self):
        for bad in ([], {"enabled": "yes"}, {"hour": 24}, {"keep": 0}, {"keep": True}, {"where": "/tmp"}):
            cfg = self.cfg(copy.deepcopy(bad))
            with self.assertRaises(config.ConfigError, msg=str(bad)):
                config.validate(cfg)
        config.validate(self.cfg({"enabled": True, "hour": 0, "keep": 365}))
        cfg = self.cfg()
        del cfg["daily_backup"]
        config.validate(cfg)

    def test_the_folder_is_outside_the_data_folder_and_can_be_moved(self):
        env = {k: v for k, v in os.environ.items() if k not in ("TOLKIENAI_BACKUP_DIR", "TOLKIENAI_HOME")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(paths.backup_dir(), Path.home() / "tolkienai-backups")
            self.assertNotIn(paths.home_dir(), paths.backup_dir().parents)
        with mock.patch.dict(os.environ, {"TOLKIENAI_BACKUP_DIR": "/somewhere/else"}):
            self.assertEqual(paths.backup_dir(), Path(os.path.abspath("/somewhere/else")))

    def test_commands_and_builds_cannot_see_it(self):
        from tolkienai.builder import staging
        from tolkienai.tools.commands import CommandRunner
        self.assertIn(paths.backup_dir(), CommandRunner({}, Path(".")).hidden)
        self.assertIn(paths.backup_dir(), staging.hidden_dirs())

    @linux_only("uses sh and the Linux mount sandbox; Windows hides it through the same hidden list")
    @needs_command_sandbox
    def test_a_sandboxed_command_really_cannot_read_a_backup(self):
        from tolkienai.tools.commands import CommandRunner
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            folder, work = Path(tmp) / "backups", Path(tmp) / "work"
            folder.mkdir()
            work.mkdir()
            (folder / "tolkienai-20261120.zip").write_text("secret-inside")
            with mock.patch.dict(os.environ, {"TOLKIENAI_BACKUP_DIR": str(folder)}):
                runner = CommandRunner({"timeout_s": 20}, work)
            out = runner.run_shell_line(f"cat '{folder}/tolkienai-20261120.zip'")
        self.assertTrue(out.ran, out.problem)
        self.assertNotEqual(out.exit_code, 0)
        self.assertNotIn(b"secret-inside", out.stdout)


class CliTests(Rig):
    def setUp(self):
        super().setUp()
        env = {"TOLKIENAI_HOME": str(self.src.data), "TOLKIENAI_WORKSPACE": str(self.src.workspace),
               "TOLKIENAI_CODE_PLUGINS": str(self.src.code_plugins), "TOLKIENAI_BACKUP_DIR": str(self.folder),
               "ANTHROPIC_SPEND_LEDGER": str(self.src.spend_ledger)}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def cli(self, *words, running=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            if running is None:
                code = cli.main(["daily-backup", *words])
            else:
                action, backup = words[0], words[1]
                args = argparse.Namespace(action=action, backup=backup, replace=False, to=None, apply=True,
                                          yes=True, with_devices=False)
                code = cli.cmd_daily_backup(args, running=running)
        return code, out.getvalue()

    def test_make_list_check_unpack_and_restore(self):
        code, out = self.cli("list")
        self.assertEqual(code, 0)
        self.assertIn("OFF", out)
        code, out = self.cli("run")
        self.assertEqual(code, 0, out)
        day = db.backups(self.folder)[0].stem.split("-")[1]
        self.assertIn("already exists", self.cli("run")[1])
        self.assertEqual(self.cli("run", "--replace")[0], 0)
        self.assertIn(f"tolkienai-{day}.zip", self.cli("list")[1])
        self.assertIn("intact", self.cli("verify", day)[1])
        code, out = self.cli("restore", day, "--to", str(self.folder / "look"))
        self.assertEqual(code, 0, out)
        self.assertNotIn("commands can read it", out)
        code, out = self.cli("restore", day, "--to", str(self.root / "copy"))
        self.assertEqual(code, 0, out)
        self.assertIn("commands can read it", out)
        self.assertTrue((self.root / "copy" / "data" / "secrets.env").is_file())
        self.put("bots.json", '{"bots": ["after"]}')
        code, out = self.cli("restore", day, "--apply")
        self.assertIn("Nothing was changed", out)
        self.assertIn("after", (self.src.data / "bots.json").read_text())
        code, out = self.cli("restore", day, running=lambda: "the unit is active")
        self.assertEqual(code, 1)
        self.assertIn("service is running", out)
        code, out = self.cli("restore", day, running=lambda: None)
        self.assertEqual(code, 0, out)
        self.assertEqual((self.src.data / "bots.json").read_text(), '{"bots": []}')
        events = AuditLog(self.src.data / "audit" / "audit.jsonl")
        self.assertEqual(events.records()[-1]["event"], "daily_backup_restored")
        self.assertTrue(events.verify()[0])

    def test_a_broken_config_does_not_block_a_restore(self):
        self.cli("run")
        day = db.backups(self.folder)[0].name
        self.put("config.json", "{ broken")
        code, out = self.cli("restore", day, running=lambda: None)
        self.assertEqual(code, 0, out)
        self.assertIn("built-in settings", out)
        json.loads((self.src.data / "config.json").read_text())

    def test_plain_refusals(self):
        self.assertEqual(self.cli("verify")[0], 2)
        self.assertEqual(self.cli("verify", "20000101")[0], 1)
        self.cli("run")
        day = db.backups(self.folder)[0].name
        self.assertEqual(self.cli("restore", day)[0], 2)
        self.assertEqual(self.cli("restore", day, "--apply", "--to", str(self.root / "x"))[0], 2)

    def test_help_lists_it(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["--help"])
        self.assertIn("daily-backup", out.getvalue())


if __name__ == "__main__":
    unittest.main()
