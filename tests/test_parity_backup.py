"""Hermes-parity Phase 3, item 20: Backup & Transfer — a portable file of settings and state, made with the
snapshot code; restoring never overwrites without a yes.

Run:  python3 -m unittest tests.test_parity_backup -v
"""

import argparse
import base64
import contextlib
import io
import json
import unittest
import zipfile
from unittest import mock

from tests.test_bot_settings import SettingsRig
from tolkienai import cli


def export(rig):
    answer = rig.call("POST", "/api/v1/backup/export", {"reason": "moving to a new box"})
    assert answer.status == 200, answer.body[:300]
    return answer


def upload(rig, data, piece=150_000):
    upload_id = None
    for start in range(0, len(data), piece):
        body = {"content_base64": base64.b64encode(data[start:start + piece]).decode()}
        if upload_id:
            body["upload_id"] = upload_id
        upload_id = rig.ok("POST", "/api/v1/backup/upload", body)["upload_id"]
    return upload_id


class BackupTests(unittest.TestCase):
    def test_export_is_a_zip_of_settings_and_state_without_secrets_approvals_or_builds(self):
        rig = SettingsRig()
        rig.bot("Wren", "drafts posts")
        (rig.dir / "secrets.env").write_text("KEY=x")
        (rig.dir / "state").mkdir(exist_ok=True)
        (rig.dir / "state" / "approvals.json").write_text('{"requests": []}')
        (rig.dir / "state" / "builds").mkdir(exist_ok=True)
        (rig.dir / "state" / "builds" / "b.json").write_text("{}")
        (rig.dir / "state" / "telegram.json").write_text("{}")
        (rig.dir / "state" / "nodes.json").write_text('{"nodes": []}')
        (rig.dir / "state" / "usage.json").write_text("{}")
        answer = export(rig)
        self.assertEqual(answer.content_type, "application/zip")
        self.assertIn("attachment", answer.headers["Content-Disposition"])
        names = zipfile.ZipFile(io.BytesIO(answer.body)).namelist()
        self.assertIn("data/bots.json", names)
        self.assertIn("data/state/usage.json", names)
        for never in ("secrets", "approvals.json", "builds/", "audit", "nodes.json", "telegram.json"):
            self.assertFalse([n for n in names if never in n], never)
        self.assertIn("backup_exported", [r["event"] for r in rig.events()])

    def test_transfer_to_another_home_needs_a_yes_and_keeps_a_way_back(self):
        old = SettingsRig()
        old.bot("Wren", "drafts posts")
        data = export(old).body
        new = SettingsRig()
        new.bot("Ada", "keeps the books")
        upload_id = upload(new, data, piece=max(1, len(data) // 3))
        seen = new.ok("POST", "/api/v1/backup/import", {"upload_id": upload_id})["import"]
        self.assertFalse(seen["restored"])
        self.assertIn("bots.json", seen["would_overwrite"])
        self.assertEqual([b["id"] for b in new.crew.bots.list()], ["chief", "ada"])      # nothing changed
        done = new.ok("POST", "/api/v1/backup/import", {"upload_id": upload_id, "confirm": True})["import"]
        self.assertTrue(done["restored"])
        self.assertEqual([b["id"] for b in new.crew.bots.list()], ["chief", "wren"])
        back = new.ok("POST", "/api/v1/backup/import", {"snapshot": done["before"], "confirm": True})["import"]
        self.assertTrue(back["restored"])
        self.assertEqual([b["id"] for b in new.crew.bots.list()], ["chief", "ada"])     # the way back works
        self.assertIn("backup_imported", [r["event"] for r in new.events()])

    def test_refusals(self):
        rig = SettingsRig()
        self.assertEqual(rig.err("POST", "/api/v1/backup/import", {}), (400, "bad_request"))
        self.assertEqual(rig.err("POST", "/api/v1/backup/import", {"upload_id": "up-000000000000"}), (404, "not_found"))
        self.assertEqual(rig.err("POST", "/api/v1/backup/upload", {"content_base64": "%%%"}), (400, "bad_request"))
        bad = upload(rig, b"not a zip at all")
        self.assertEqual(rig.err("POST", "/api/v1/backup/import", {"upload_id": bad}), (400, "bad_request"))
        rig.pair("Viewer", capabilities=["chat", "status"])
        self.assertEqual(rig.call("GET", "/api/v1/backup").status, 200)
        self.assertEqual(rig.err("POST", "/api/v1/backup/export", {}), (403, "forbidden"))


class BackupCliTests(unittest.TestCase):
    def test_export_and_import_from_the_terminal(self):
        rig = SettingsRig()
        rig.bot("Wren", "drafts posts")
        target = rig.dir / "out.zip"

        def run(**kw):
            out = io.StringIO()
            with mock.patch("tolkienai.paths.home_dir", lambda: rig.dir), contextlib.redirect_stdout(out):
                code = cli.cmd_backup(argparse.Namespace(**kw))
            return code, out.getvalue()

        self.assertEqual(run(action="export", file=str(target), yes=False)[0], 0)
        self.assertTrue(zipfile.is_zipfile(target))
        rig.crew.remove_bot("wren", by="test")
        code, out = run(action="import", file=str(target), yes=False)
        self.assertIn("Nothing was changed", out)
        self.assertEqual([b["id"] for b in rig.crew.bots.list()], ["chief"])
        code, out = run(action="import", file=str(target), yes=True)
        self.assertIn("Restored", out)
        self.assertEqual([b["id"] for b in rig.crew.bots.list()], ["chief", "wren"])
        self.assertIn("ss-", run(action="list", file=None, yes=False)[1])


if __name__ == "__main__":
    unittest.main()
