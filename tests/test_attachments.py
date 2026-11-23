"""#55 attachments on /api/v1/chat and /api/v1/bots/<id>/tasks: validated, size/mime-capped, stored
beside the session (never a shared pool), a text attachment's content reaches the turn, an image is
stored but honestly flagged as not shown to the brain, a private turn keeps nothing, and a deleted
session's attachments go with it.

Run:  python3 -m unittest tests.test_attachments -v
"""

import base64
import unittest

from tests.test_bot_settings import SettingsRig


def _att(name, mime, raw):
    return {"name": name, "mime_type": mime, "size_bytes": len(raw), "data_base64": base64.b64encode(raw).decode()}


class ChatAttachmentTests(unittest.TestCase):
    def test_a_text_attachment_reaches_the_turn(self):
        rig = SettingsRig(["ok, I see the file"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "look at this",
                     "attachments": [_att("notes.txt", "text/plain", b"the secret word is pangolin")]})
        self.assertEqual(out["attachments"][0]["name"], "notes.txt")
        sent = rig.brain.seen[-1]
        self.assertIn("pangolin", sent["texts"][-1])

    def test_an_image_is_stored_but_honestly_flagged(self):
        rig = SettingsRig(["ok"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "what is this",
                     "attachments": [_att("pic.png", "image/png", b"\x89PNG\r\n\x1a\nFAKE")]})
        self.assertIn("pic.png", out["note"])
        self.assertIn("not shown to the brain", out["note"])

    def test_oversize_is_refused_cleanly(self):
        rig = SettingsRig()
        big = b"x" * (10 * 1024 * 1024 + 1)
        status, code = rig.err("POST", "/api/v1/chat",
                               {"session_id": "s1", "text": "hi", "attachments": [_att("big.txt", "text/plain", big)]})
        self.assertIn(status, (400, 413))

    def test_an_executable_type_is_refused(self):
        rig = SettingsRig()
        self.assertEqual(rig.err("POST", "/api/v1/chat",
                         {"session_id": "s1", "text": "run this",
                          "attachments": [_att("x.exe", "application/x-msdownload", b"MZ")]}),
                         (400, "bad_request"))

    def test_bad_base64_never_crashes(self):
        rig = SettingsRig()
        bad = {"name": "a.txt", "mime_type": "text/plain", "size_bytes": 3, "data_base64": "not-base64!!"}
        self.assertEqual(rig.err("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi", "attachments": [bad]}),
                         (400, "bad_request"))

    def test_mismatched_size_is_refused(self):
        rig = SettingsRig()
        att = _att("a.txt", "text/plain", b"hello")
        att["size_bytes"] = 999
        self.assertEqual(rig.err("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi", "attachments": [att]}),
                         (400, "bad_request"))

    def test_a_private_turn_keeps_nothing_on_disk(self):
        rig = SettingsRig(["ok"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "quiet question", "private": True,
                     "attachments": [_att("secret.txt", "text/plain", b"shh")]})
        self.assertNotIn("attachments", out)
        home = rig.crew.bots.path.parent
        self.assertFalse(list((home / "sessions").glob("*.attachments")) if (home / "sessions").is_dir() else [])

    def test_stored_attachment_is_gone_after_session_delete(self):
        rig = SettingsRig(["ok, filed"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "keep this",
                     "attachments": [_att("notes.txt", "text/plain", b"keep me")]})
        sessions_dir = rig.agent.sessions.dir
        folder = sessions_dir / "s1.attachments"
        self.assertTrue(folder.is_dir())
        rig.ok("DELETE", "/api/v1/sessions/s1")
        self.assertFalse(folder.exists())


class TaskAttachmentTests(unittest.TestCase):
    def test_a_task_attachment_is_validated_and_stored(self):
        rig = SettingsRig(["an answer"])
        rig.bot(name="Wren", role="drafts blog posts")
        out = rig.ok("POST", "/api/v1/bots/wren/tasks", {"text": "read this",
                     "attachments": [_att("brief.txt", "text/plain", b"do the thing")]})
        self.assertEqual(out["attachments"][0]["name"], "brief.txt")

    def test_a_bad_task_attachment_is_refused(self):
        rig = SettingsRig()
        rig.bot(name="Wren", role="drafts blog posts")
        self.assertEqual(rig.err("POST", "/api/v1/bots/wren/tasks",
                         {"text": "x", "attachments": [{"name": "a", "mime_type": "bad/type",
                                                        "size_bytes": 1, "data_base64": "AA=="}]}),
                         (400, "bad_request"))


if __name__ == "__main__":
    unittest.main()
