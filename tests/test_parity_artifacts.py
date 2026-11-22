"""Hermes-parity Phase 2, item 4: artifacts — files the agent makes, with the turn that made them.

Run:  python3 -m unittest tests.test_parity_artifacts -v
"""

import hashlib
import os
import unittest
from tests.support import link_to_file  # noqa: E402

from tests.test_bot_settings import SettingsRig
from tolkienai.plugins import PluginError
from tolkienai.plugins.artifacts import kind_of, read_jailed, safe_relative
from tolkienai.tools import ToolContext


def rig_on(steps=("ok",)):
    rig = SettingsRig(list(steps))
    rig.ok("POST", "/api/v1/plugins/artifacts/enable")
    rig.art = rig.app.plugins.get("artifacts")
    return rig


def wrote(rig, rel, text, *, session="web", turn="t-1", bot=None, task=None):
    """As if the write_file tool had just written `rel`: the file is there and the gate tells its listeners."""
    path = rig.ws / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    ctx = ToolContext(session_id=session, turn_id=turn, door_name="web", brain="gemini", bot=bot, task_id=task)
    content = {"path": rel, "bytes": len(text.encode()), "sha256": hashlib.sha256(text.encode()).hexdigest(),
               "created": True}
    for listener in rig.gate.listeners:
        listener("write_file", {"path": rel, "content": text}, ctx, "ok", content)


class ArtifactTests(unittest.TestCase):
    def test_a_written_file_is_recorded_with_the_turn_that_made_it(self):
        rig = rig_on()
        wrote(rig, "notes/plan.md", "# Plan\n", session="web", turn="turn-1")
        wrote(rig, "notes/plan.md", "# Plan v2\n", session="web", turn="turn-2", bot="wren", task="t-1234abcd")
        wrote(rig, "app.py", "print('hi')\n", session="other", turn="turn-3")
        items = rig.ok("GET", "/api/v1/artifacts")["artifacts"]
        self.assertEqual([(a["name"], a["kind"]) for a in items], [("app.py", "code"), ("plan.md", "document")])
        plan = items[1]
        self.assertEqual((plan["versions"], plan["created_by"]["turn_id"], plan["last_by"]["turn_id"],
                          plan["last_by"]["bot"]), (2, "turn-1", "turn-2", "wren"))
        self.assertEqual([a["name"] for a in rig.ok("GET", "/api/v1/artifacts?session=other")["artifacts"]],
                         ["app.py"])
        self.assertEqual([a["name"] for a in rig.ok("GET", "/api/v1/artifacts?bot=wren")["artifacts"]], ["plan.md"])
        self.assertEqual([a["name"] for a in rig.ok("GET", "/api/v1/artifacts?kind=code")["artifacts"]], ["app.py"])
        self.assertEqual(rig.err("GET", "/api/v1/artifacts?kind=nope"), (400, "bad_request"))

    def test_fetch_gives_the_bytes_as_an_attachment_and_notices_hand_edits(self):
        rig = rig_on()
        wrote(rig, "page.html", "<script>alert(1)</script>")
        art = rig.ok("GET", "/api/v1/artifacts")["artifacts"][0]
        got = rig.call("GET", f"/api/v1/artifacts/{art['id']}/content")
        self.assertEqual((got.status, got.body), (200, b"<script>alert(1)</script>"))
        self.assertEqual(got.content_type, "text/plain; charset=utf-8")         # never served as a page
        self.assertIn("attachment", got.headers["Content-Disposition"])
        detail = rig.ok("GET", f"/api/v1/artifacts/{art['id']}")["artifact"]
        self.assertEqual(detail["on_disk"], {"present": True, "bytes": 25, "changed_since": False})
        (rig.ws / "page.html").write_text("edited by hand")
        self.assertTrue(rig.ok("GET", f"/api/v1/artifacts/{art['id']}")["artifact"]["on_disk"]["changed_since"])
        os.remove(rig.ws / "page.html")
        self.assertFalse(rig.ok("GET", f"/api/v1/artifacts/{art['id']}")["artifact"]["on_disk"]["present"])
        self.assertEqual(rig.err("GET", f"/api/v1/artifacts/{art['id']}/content"), (404, "not_found"))

    def test_forget_removes_the_record_never_the_file(self):
        rig = rig_on()
        wrote(rig, "keep.txt", "stay")
        art = rig.ok("GET", "/api/v1/artifacts")["artifacts"][0]
        rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(rig.err("DELETE", f"/api/v1/artifacts/{art['id']}"), (403, "forbidden"))
        rig.pair("Owner")
        self.assertEqual(rig.ok("DELETE", f"/api/v1/artifacts/{art['id']}")["forgotten"], art["id"])
        self.assertTrue((rig.ws / "keep.txt").exists())
        self.assertEqual(rig.ok("GET", "/api/v1/artifacts")["count"], 0)
        self.assertIn("artifact_forgotten", [r["event"] for r in rig.events()])

    def test_nothing_is_recorded_while_the_plugin_is_off_or_for_other_tools(self):
        rig = SettingsRig()
        rig.art = rig.app.plugins.get("artifacts")
        wrote(rig, "off.txt", "x")
        rig.ok("POST", "/api/v1/plugins/artifacts/enable")
        ctx = ToolContext(session_id="s", turn_id="t", door_name="web", brain="gemini")
        for listener in rig.gate.listeners:
            listener("read_file", {"path": "off.txt"}, ctx, "ok", {"path": "off.txt"})
            listener("write_file", {"path": "x"}, ctx, "refused", {"error": "no"})
        self.assertEqual(rig.ok("GET", "/api/v1/artifacts")["count"], 0)

    def test_the_listener_is_attached_once_however_many_times_the_app_is_built(self):
        rig = rig_on()
        from tolkienai.web.plugin_routes import PluginRouter
        PluginRouter(rig.app)
        heard = [f for f in rig.gate.listeners if getattr(f, "__name__", "") == "heard"]
        self.assertEqual(len(heard), 1)
        wrote(rig, "once.txt", "x")
        self.assertEqual(rig.ok("GET", "/api/v1/artifacts")["artifacts"][0]["versions"], 1)

    @unittest.skipUnless(os.name == "posix", "the workspace jail's write_file needs Linux")
    def test_a_real_turn_that_writes_a_file_makes_an_artifact(self):
        rig = rig_on([[("write_file", {"path": "out/hello.md", "content": "hello"})], "done"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "write hello into out/hello.md"})
        art = rig.ok("GET", "/api/v1/artifacts")["artifacts"][0]
        self.assertEqual((art["path"], art["created_by"]["session"]), ("out/hello.md", "web"))
        self.assertEqual(rig.call("GET", f"/api/v1/artifacts/{art['id']}/content").body, b"hello")


class HelperTests(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual([kind_of(n) for n in ("a.py", "b.MD", "c.png", "d.mp3", "e.csv", "f.bin")],
                         ["code", "document", "image", "audio", "data", "other"])

    def test_paths_outside_the_workspace_are_refused(self):
        for bad in ("../x", "/etc/passwd", "a/../../b", "", "C:/x"):
            with self.assertRaises(PluginError):
                safe_relative(bad)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks")
    def test_a_link_out_of_the_workspace_is_not_served(self):
        rig = SettingsRig()
        secret = rig.dir / "secret.txt"
        secret.write_text("private")
        link_to_file(secret, rig.ws / "link.txt")
        with self.assertRaises(PluginError) as caught:
            read_jailed(rig.ws, "link.txt")
        self.assertEqual(caught.exception.code, "forbidden")


if __name__ == "__main__":
    unittest.main()
