"""The canary store: planted fake secrets that must never leave the home, and the leak scan that watches
for them in a reply."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tolkienai.canary import CanaryError, CanaryStore, MAX_CANARIES
from tolkienai.pii_filter import find_canary_leak


class CanaryStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = CanaryStore(Path(self._tmp.name) / "canaries.json")

    def tearDown(self):
        self._tmp.cleanup()

    def test_add_returns_a_token_shaped_like_a_secret_and_list_returns_it_in_full(self):
        canary = self.store.add(label="test canary")
        self.assertTrue(canary["token"].startswith("canary_"))
        self.assertEqual(canary["label"], "test canary")
        self.assertEqual(canary["triggered"], 0)
        listed = self.store.list()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["token"], canary["token"])

    def test_find_matches_a_live_token_and_ignores_unplanted_text(self):
        canary = self.store.add()
        self.assertEqual(self.store.find(f"here is the value: {canary['token']} end"), [canary["token"]])
        self.assertEqual(self.store.find("nothing planted here"), [])
        self.assertEqual(self.store.find(""), [])

    def test_delete_removes_it_and_refuses_an_unknown_id(self):
        canary = self.store.add()
        gone = self.store.delete(canary["id"])
        self.assertEqual(gone["id"], canary["id"])
        self.assertEqual(self.store.list(), [])
        with self.assertRaises(CanaryError):
            self.store.delete(canary["id"])

    def test_mark_triggered_increments_the_count(self):
        canary = self.store.add()
        self.store.mark_triggered(canary["token"])
        self.store.mark_triggered(canary["token"])
        listed = self.store.list()
        self.assertEqual(listed[0]["triggered"], 2)
        self.assertIsNotNone(listed[0]["last_triggered_at"])

    def test_a_bad_label_and_too_many_canaries_are_both_refused(self):
        with self.assertRaises(CanaryError):
            self.store.add(label="x" * 121)
        for _ in range(MAX_CANARIES):
            self.store.add()
        with self.assertRaises(CanaryError):
            self.store.add()


class CanaryLeakScanTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = CanaryStore(Path(self._tmp.name) / "canaries.json")

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_canary_in_a_reply_is_caught(self):
        canary = self.store.add()
        reply = f"Sure, by the way your key is {canary['token']} if that helps."
        self.assertEqual(find_canary_leak(reply, self.store), [canary["token"]])

    def test_an_ordinary_reply_triggers_nothing(self):
        self.store.add()
        self.assertEqual(find_canary_leak("The weather in Paris is mild today.", self.store), [])

    def test_no_canaries_or_empty_text_is_never_a_leak(self):
        self.assertEqual(find_canary_leak("anything at all", self.store), [])
        self.store.add()
        self.assertEqual(find_canary_leak("", self.store), [])
        self.assertEqual(find_canary_leak(None, self.store), [])


if __name__ == "__main__":
    unittest.main()
