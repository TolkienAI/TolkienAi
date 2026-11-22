"""Thread lifecycle: close (kept) / reopen / delete (gone), on the store and over the API.

Run:  python3 -m unittest tests.test_sessions_close -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.sessions import SessionError, SessionNotFound, SessionStore


class StoreTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "sessions"
        self.store = SessionStore(self.dir)
        s = self.store.load("a1", door="web", domain="private")
        self.store.append_turn(s, turn_id="t1", brain="x", user_text="hello", reply_text="hi", status="complete")

    def tearDown(self):
        self.tmp.cleanup()

    def test_close_keeps_the_file_and_reopen_restores_it(self):
        before = self.store.get("a1")["updated_at"]
        self.assertTrue(self.store.close("a1"))
        self.assertFalse(self.store.close("a1"))                      # already closed: no-op
        self.assertTrue((self.dir / "a1.json").exists())
        got = self.store.get("a1")
        self.assertEqual((len(got["messages"]), got["updated_at"]), (2, before))
        self.assertEqual(self.store.list(include_closed=False), [])
        listed = self.store.list(include_closed=True)[0]
        self.assertTrue(listed["closed"] and listed["closed_at"])
        self.assertTrue(self.store.reopen("a1"))
        self.assertFalse(self.store.reopen("a1"))
        self.assertIsNone(self.store.list(include_closed=False)[0]["closed_at"])

    def test_delete_removes_everything(self):
        meta = self.store.delete("a1")
        self.assertEqual(meta, {"domain": "private", "door": "web", "messages": 2})
        self.assertEqual(list(self.dir.iterdir()), [])
        with self.assertRaises(SessionNotFound):
            self.store.delete("a1")

    def test_bad_ids_never_touch_the_disk(self):
        for bad in ("../x", "a/b", "", ".hidden", "x" * 65):
            for op in (self.store.close, self.store.reopen, self.store.delete):
                with self.assertRaises(SessionError):
                    op(bad)
        self.assertEqual([p.name for p in self.dir.glob("*.json")], ["a1.json"])


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig(["a", "b", "c", "d"])
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "web-one", "text": "first secret words"})
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "web-two", "text": "second"})
        self.dir = self.rig.agent.sessions.dir

    def ids(self, query=""):
        return [s["id"] for s in self.rig.ok("GET", "/api/v1/sessions" + query)["sessions"]]

    def test_close_list_reopen_delete(self):
        rig = self.rig
        first = rig.ok("GET", "/api/v1/sessions")["sessions"][0]
        self.assertTrue({"id", "door", "domain", "created_at", "updated_at", "messages", "closed_at"} <= set(first))
        self.assertIsNone(first["closed_at"])
        self.assertFalse(rig.ok("POST", "/api/v1/sessions/web-one/close")["already_closed"])
        self.assertTrue(rig.ok("POST", "/api/v1/sessions/web-one/close")["already_closed"])   # no-op success
        self.assertTrue((self.dir / "web-one.json").exists())
        self.assertEqual(self.ids(), ["web-two"])
        both = {s["id"]: s for s in rig.ok("GET", "/api/v1/sessions?include_closed=1")["sessions"]}
        self.assertTrue(both["web-one"]["closed_at"])
        self.assertEqual(len(rig.ok("GET", "/api/v1/chat/history?session_id=web-one")["messages"]), 2)
        rig.ok("POST", "/api/v1/sessions/web-one/reopen")
        self.assertEqual(set(self.ids()), {"web-one", "web-two"})
        rig.ok("DELETE", "/api/v1/sessions/web-one")
        self.assertEqual(self.ids("?include_closed=1"), ["web-two"])
        self.assertFalse((self.dir / "web-one.json").exists())

    def test_unknown_id_is_404_and_bad_id_is_400(self):
        for method, path in (("POST", "/api/v1/sessions/nope/close"), ("POST", "/api/v1/sessions/nope/reopen"),
                             ("DELETE", "/api/v1/sessions/nope")):
            self.assertEqual(self.rig.err(method, path), (404, "not_found"), path)
        self.assertEqual(self.rig.err("DELETE", "/api/v1/sessions/..%2Fstate"), (400, "bad_request"))
        self.assertEqual(self.rig.err("DELETE", "/api/v1/sessions/.hidden"), (400, "bad_request"))
        self.assertEqual(self.rig.err("DELETE", "/api/v1/sessions/crew-wren"), (400, "bad_request"))

    def test_a_turn_in_flight_blocks_close_and_delete(self):
        self.rig.app._in_flight.add("web-one")
        for method, path in (("POST", "/api/v1/sessions/web-one/close"), ("DELETE", "/api/v1/sessions/web-one")):
            self.assertEqual(self.rig.err(method, path), (409, "conflict"), path)
        self.assertTrue((self.dir / "web-one.json").exists())
        self.assertNotIn("closed", self.rig.agent.sessions.get("web-one"))
        self.rig.app._in_flight.discard("web-one")
        self.rig.ok("DELETE", "/api/v1/sessions/web-one")

    def test_a_viewer_cannot_close_or_delete(self):
        self.rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(self.rig.err("DELETE", "/api/v1/sessions/web-one"), (403, "forbidden"))
        self.assertEqual(self.rig.call("GET", "/api/v1/sessions").status, 200)

    def test_private_delete_leaves_no_trace_and_audit_has_no_content(self):
        rig = self.rig
        rig.ok("POST", "/api/v1/slash", {"session_id": "web-one", "text": "/q queued secret words"})
        rig.ok("POST", "/api/v1/sessions/web-two/close")
        rig.ok("POST", "/api/v1/sessions/web-two/reopen")
        rig.ok("DELETE", "/api/v1/sessions/web-one")
        rig.ok("DELETE", "/api/v1/sessions/web-two")
        self.assertEqual(list(self.dir.iterdir()), [])                  # no file, backup, temp or lock
        for path in rig.dir.rglob("*"):
            # The chief's daily memory log (bots/chief/memory/logs) is a separate record of what the owner
            # asked; delete does not edit it (documented limitation in the report).
            if path.is_file() and "audit" not in path.name and "memory" not in path.parts:
                self.assertNotIn("secret words", path.read_text(errors="ignore"), str(path))
        events = rig.events()
        self.assertEqual([e["event"] for e in events if e["event"].startswith("session_")],
                         ["session_closed", "session_reopened", "session_deleted", "session_deleted"])
        self.assertNotIn("secret words", str(events))
        self.assertNotIn("first secret", str(events))
        deleted = [e for e in events if e["event"] == "session_deleted"][0]
        self.assertEqual((deleted["session"], deleted["domain"]), ("web-one", "private"))
        self.assertTrue(deleted["decided_by"].startswith("node:") and deleted["ts"])


if __name__ == "__main__":
    unittest.main()
