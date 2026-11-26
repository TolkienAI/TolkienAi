"""End-to-end: the PII filter and canary-leak check actually run inside Agent.turn(), for every door and
even in private mode (release brief, pii-filter-brief.md) -- not just the standalone pii_filter/canary
units."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_slice0 import FakeBrain, make_agent
from tolkienai.brains import Completed, Delta, Usage
from tolkienai.canary import CanaryStore


class EchoBrain(FakeBrain):
    """Echoes back whatever it was sent, so a test can see exactly what reached the 'cloud'."""
    def send(self, messages, system, *, reasoning="medium", fast=False):
        sent = messages[-1].text
        self.seen.append(list(messages))
        yield Delta(sent)
        yield Completed(sent, self.usage, "fake-1")


def agent_with_canary(brain):
    tmp = tempfile.TemporaryDirectory()
    canaries = CanaryStore(Path(tmp.name) / "canaries.json")
    agent = make_agent({"gemini": brain})
    agent.canaries = canaries
    return agent, canaries, tmp


class PiiFilterInTurnTests(unittest.TestCase):
    def test_a_phone_number_never_reaches_the_brain_and_the_user_is_told(self):
        brain = EchoBrain()
        agent, _, tmp = agent_with_canary(brain)
        try:
            result = agent.turn(session_id="s1", text="call me at 555-123-4567 please")
            sent = brain.seen[0][-1].text
            self.assertNotIn("555-123-4567", sent)
            self.assertIn("phone number", result.note)
        finally:
            tmp.cleanup()

    def test_it_still_runs_in_private_mode(self):
        brain = EchoBrain()
        agent, _, tmp = agent_with_canary(brain)
        try:
            result = agent.turn(session_id="s1", text="my ssn is 123-45-6789", private=True)
            sent = brain.seen[0][-1].text
            self.assertNotIn("123-45-6789", sent)
            self.assertIn("Social Security number", result.note)
        finally:
            tmp.cleanup()

    def test_an_ordinary_message_gets_no_note_and_is_sent_untouched(self):
        brain = EchoBrain()
        agent, _, tmp = agent_with_canary(brain)
        try:
            result = agent.turn(session_id="s1", text="what's the capital of France?")
            sent = brain.seen[0][-1].text
            self.assertEqual(sent, "what's the capital of France?")
            self.assertEqual(result.note, "")
        finally:
            tmp.cleanup()

    def test_a_canary_that_comes_back_in_the_reply_is_flagged_and_marked_triggered(self):
        canary_holder = {}

        class LeakyBrain(FakeBrain):
            def send(self, messages, system, *, reasoning="medium", fast=False):
                self.seen.append(list(messages))
                leaked = canary_holder["token"]
                yield Delta(leaked)
                yield Completed(leaked, self.usage, "fake-1")

        brain = LeakyBrain()
        agent, canaries, tmp = agent_with_canary(brain)
        try:
            canary = canaries.add()
            canary_holder["token"] = f"oops, here it is: {canary['token']}"
            result = agent.turn(session_id="s1", text="hi there")
            self.assertIn("canary", result.note.lower())
            self.assertEqual(canaries.list()[0]["triggered"], 1)
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
