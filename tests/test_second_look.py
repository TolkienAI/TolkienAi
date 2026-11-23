"""#57 "Second look": a second brain checks a finished answer against the request before it ships.
Off by default, never in private mode, up to 3 checks / 2 fixes, a checker that isn't ready ships the
answer unchecked with a one-line note.

Run:  python3 -m unittest tests.test_second_look -v
"""

import unittest

from tests.test_crew import RecordingBrain
from tolkienai.brains import BrainStatus

from tests.test_bot_settings import SettingsRig


class NotReadyBrain(RecordingBrain):
    def status(self):
        return BrainStatus("unavailable")


def _rig(answerer_steps, checker_steps=("PASS",), enabled=True, checker_cls=RecordingBrain):
    answerer = RecordingBrain(list(answerer_steps))
    checker = checker_cls(list(checker_steps), name="checker")
    rig = SettingsRig(brains={"gemini": answerer, "checker": checker})
    rig.brain, rig.checker = answerer, checker
    rig.ok("PUT", "/api/v1/settings/second-look", {"enabled": enabled, "checker_brain": "checker"})
    return rig


class SecondLookTests(unittest.TestCase):
    def test_off_by_default_is_one_brain_call(self):
        rig = SettingsRig(["an answer"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        self.assertEqual(out["text"], "an answer")
        self.assertEqual(len(rig.brain.seen), 1)

    def test_correct_answer_passes_check_1(self):
        rig = _rig(["an answer"], ["PASS"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        self.assertEqual(out["text"], "an answer")
        self.assertNotIn("did not pass", out["note"])
        self.assertEqual(rig.checker.calls, 1)
        records = [r for r in rig.audit.records() if r["event"] == "second_look"]
        self.assertEqual(records[-1]["result"], "pass")
        self.assertEqual(records[-1]["checks"], 1)
        self.assertEqual(records[-1]["fixes"], 0)

    def test_wrong_answer_is_fixed_and_passes_check_2(self):
        rig = _rig(["first try", "fixed answer"], ["FAIL: missing the point", "PASS"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        self.assertEqual(out["text"], "fixed answer")
        self.assertNotIn("did not pass", out["note"])
        records = [r for r in rig.audit.records() if r["event"] == "second_look"]
        self.assertEqual(records[-1]["result"], "pass")
        self.assertEqual(records[-1]["checks"], 2)
        self.assertEqual(records[-1]["fixes"], 1)

    def test_checker_not_ready_ships_unchecked_with_note(self):
        rig = _rig(["an answer"], ["PASS"], checker_cls=NotReadyBrain)
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        self.assertEqual(out["text"], "an answer")
        self.assertIn("checker brain", out["note"])
        self.assertIn("ships unchecked", out["note"])
        self.assertEqual(rig.checker.calls, 0)

    def test_caps_are_respected_when_always_failing(self):
        rig = _rig(["try 1", "try 2", "try 3"],
                   ["FAIL: still wrong", "FAIL: still wrong", "FAIL: still wrong"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi"})
        self.assertIn("did not pass Second look verification", out["note"])
        self.assertEqual(rig.checker.calls, 3)                 # 3 checks
        self.assertEqual(len(rig.brain.seen), 3)                # the original call + 2 fix revisions
        records = [r for r in rig.audit.records() if r["event"] == "second_look"]
        self.assertEqual(records[-1]["result"], "fail")
        self.assertEqual(records[-1]["checks"], 3)
        self.assertEqual(records[-1]["fixes"], 2)

    def test_private_mode_never_runs_second_look(self):
        rig = _rig(["an answer"], ["FAIL: would have failed"])
        out = rig.ok("POST", "/api/v1/chat", {"session_id": "s1", "text": "hi", "private": True})
        self.assertEqual(out["text"], "an answer")
        self.assertEqual(rig.checker.calls, 0)
        self.assertFalse([r for r in rig.audit.records() if r["event"] == "second_look"])


if __name__ == "__main__":
    unittest.main()
