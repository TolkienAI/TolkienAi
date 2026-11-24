"""Parity batch 3, items 6-8: one-off reminders (`once`), run-on-limit-reset (`limit_reset`),
and check-back/wait-until (`until`) schedule kinds on top of the existing routines slice."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from tolkienai.crew.routines import RoutineError, RoutineStore, clean_schedule, next_run


class OnceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = [1_000_000.0]
        self.store = RoutineStore(Path(self.tmp.name) / "routines.json", clock=lambda: self.clock[0])

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_one_off_reminder_fires_once_then_disables_itself(self):
        future = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.clock[0] + 3600))
        routine = self.store.add(bot="b-1", text="remind me", schedule={"kind": "once", "at": future})
        self.assertEqual(routine["when"], f"once, at {future}")
        self.assertEqual(self.store.claim_due(), [])          # not due yet
        self.clock[0] += 3601
        due = self.store.claim_due()
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["id"], routine["id"])
        after = self.store.get(routine["id"])
        self.assertFalse(after["enabled"])
        self.assertIsNone(after["next_run_at"])
        self.assertEqual(self.store.claim_due(), [])          # never fires again

    def test_a_past_time_is_refused(self):
        past = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.clock[0] - 3600))
        with self.assertRaises(RoutineError):
            self.store.add(bot="b-1", text="remind me", schedule={"kind": "once", "at": past})

    def test_bad_datetime_text_is_refused(self):
        with self.assertRaises(RoutineError):
            clean_schedule({"kind": "once", "at": "not a time"})


class LimitResetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = [1_000_000.0]
        self.limited = {"claude": True}
        self.store = RoutineStore(Path(self.tmp.name) / "routines.json", clock=lambda: self.clock[0],
                                  limit_active=lambda brain: self.limited.get(brain, False))

    def tearDown(self):
        self.tmp.cleanup()

    def test_it_waits_while_the_brain_is_still_limited_then_fires_once(self):
        routine = self.store.add(bot="b-1", text="resume the build",
                                 schedule={"kind": "limit_reset", "brain": "claude"})
        self.clock[0] += 200
        self.assertEqual(self.store.claim_due(), [])          # still limited: rescheduled, not fired
        self.limited["claude"] = False
        self.clock[0] += 200
        due = self.store.claim_due()
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["id"], routine["id"])
        self.assertFalse(self.store.get(routine["id"])["enabled"])

    def test_with_no_brain_named_it_means_the_engines_own_limit(self):
        routine = self.store.add(bot="b-1", text="resume", schedule={"kind": "limit_reset"})
        self.assertEqual(routine["when"], "once, when this engine's usage limit resets")


class UntilTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = [1_000_000.0]
        self.store = RoutineStore(Path(self.tmp.name) / "routines.json", clock=lambda: self.clock[0])

    def tearDown(self):
        self.tmp.cleanup()

    def test_it_keeps_checking_until_the_bot_resolves_it(self):
        routine = self.store.add(bot="b-1", text="watch for the deploy to finish",
                                 schedule={"kind": "until", "condition": "the deploy finished", "minutes": 10})
        self.clock[0] += 601
        due = self.store.claim_due()
        self.assertEqual(len(due), 1)
        still = self.store.get(routine["id"])
        self.assertTrue(still["enabled"])                     # still recurring, not auto-disabled
        self.clock[0] += 601
        self.assertEqual(len(self.store.claim_due()), 1)       # fires again
        self.store.resolve(routine["id"])
        self.assertFalse(self.store.get(routine["id"])["enabled"])
        self.clock[0] += 601
        self.assertEqual(self.store.claim_due(), [])           # resolved: no more checks

    def test_minutes_out_of_range_is_refused(self):
        with self.assertRaises(RoutineError):
            clean_schedule({"kind": "until", "condition": "x", "minutes": 1})
        with self.assertRaises(RoutineError):
            clean_schedule({"kind": "until", "condition": "", "minutes": 10})


if __name__ == "__main__":
    unittest.main()
