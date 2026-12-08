"""Anti-sycophancy prompt rule (Dec 6 job 2): honesty-over-agreement and the
consequential-call counterargument step, and that both reach every bot
system-prompt assembly path -- the chief, a narrowed crew bot (tools on or
off), and the consult-only path, which share the same builders.

Run:  python3 -m unittest tests.test_anti_sycophancy -v
"""

import os
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory()
os.environ["TOLKIENAI_HOME"] = _TMP.name  # never touch the owner's real data

from tests.test_crew import CrewRig  # noqa: E402
from tolkienai.prompts import (HONESTY, PRIVATE_IDENTITY, bot_system_prompt,  # noqa: E402
                               system_prompt)


class HonestyRuleTextTests(unittest.TestCase):
    """The rule itself, built in isolation from each builder."""

    def test_private_door_no_tools_carries_the_rule(self):
        system = system_prompt("Errin Tolkien")
        self.assertIn("Be honest, not agreeable", system)
        self.assertIn("strongest argument against the choice", system)

    def test_private_door_with_tools_carries_the_rule(self):
        system = system_prompt("Errin Tolkien", tools=True)
        self.assertIn("Be honest, not agreeable", system)
        self.assertIn("strongest argument against the choice", system)

    def test_chat_only_crew_bot_carries_the_rule(self):
        system = bot_system_prompt("Errin Tolkien", name="Wren", role="drafts posts")
        self.assertIn("Be honest, not agreeable", system)
        self.assertIn("strongest argument against the choice", system)

    def test_tooled_crew_bot_carries_the_rule(self):
        system = bot_system_prompt("Errin Tolkien", name="Wren", role="drafts posts",
                                   offered_tools=["read_file", "web_search"])
        self.assertIn("Be honest, not agreeable", system)
        self.assertIn("strongest argument against the choice", system)

    def test_rule_names_the_consequential_categories(self):
        for word in ("money", "legal", "health", "ship"):
            self.assertIn(word, HONESTY)

    def test_rule_stays_proportionate_for_ordinary_chat(self):
        self.assertIn("trivia", HONESTY)
        self.assertIn("small talk", HONESTY)
        self.assertIn("no manufactured disagreement", HONESTY)

    def test_rule_rejects_confident_claims_without_evidence(self):
        self.assertIn("accept a claim just because it was stated confidently", HONESTY)

    def test_owner_name_is_filled_in_not_left_as_a_placeholder(self):
        self.assertNotIn("{owner}", system_prompt("Errin Tolkien", tools=True))
        self.assertNotIn("{owner}", bot_system_prompt("Errin Tolkien", name="Wren", role="r"))

    def test_private_identity_turn_is_untouched_by_design(self):
        # Slice 0's private (device Q&A-only) mode carries no rules at all on purpose --
        # not even the behaviour rails -- so the honesty rule does not belong there either.
        self.assertEqual(PRIVATE_IDENTITY, "You are TolkienAI, a personal AI assistant.")
        self.assertNotIn("honest", PRIVATE_IDENTITY.lower())


class HonestyRuleReachesRealTurnsTests(unittest.TestCase):
    """The same rule, verified on what the brain is actually sent for a live turn --
    not just the builder functions in isolation."""

    def test_the_chief_gets_the_rule(self):
        rig = CrewRig(["ok"])
        rig.do("hi", bot="chief")
        self.assertIn("Be honest, not agreeable", rig.brain.seen[-1]["system"])

    def test_a_narrowed_crew_bot_gets_the_rule(self):
        rig = CrewRig(["ok"])
        rig.bot(personality="Dry wit.")
        rig.do("draft a post", bot="wren")
        self.assertIn("Be honest, not agreeable", rig.brain.seen[-1]["system"])

    def test_a_tooled_crew_bot_gets_the_rule(self):
        rig = CrewRig(["ok"])
        rig.bot("Runner", "runs things", tools="commands,web")
        rig.do("do it", bot="runner")
        self.assertIn("Be honest, not agreeable", rig.brain.seen[-1]["system"])

    def test_the_consult_only_path_gets_the_rule(self):
        rig = CrewRig(["Ship it Monday."])
        bot = rig.bot(name="Wren", role="marketing advice")
        rig.crew.consult(bot["id"], "Monday or Wednesday for the launch post?",
                         by="test-owner", door="test")
        self.assertIn("Be honest, not agreeable", rig.brain.seen[-1]["system"])

    def test_the_rule_sits_after_the_rails_and_before_the_owners_standing_notes(self):
        rig = CrewRig(["ok"])
        rig.crew.bots.edit("chief", {"personality": "Have opinions."})
        rig.do("hi", bot="chief")
        system = rig.brain.seen[-1]["system"]
        rails_at = system.index("Never refuse")
        honesty_at = system.index("Be honest, not agreeable")
        standing_at = system.index("Have opinions.")
        self.assertLess(rails_at, honesty_at)
        self.assertLess(honesty_at, standing_at)


class OpposingFramingTests(unittest.TestCase):
    """The prompt layer gives no differential steering based on how the owner frames a
    question -- a confidently-stated premise and a neutral question get byte-identical
    system prompts, so any answer a real brain gives is argued the same way regardless
    of framing. (A live model's actual answer-consistency needs a real brain to test;
    this unit suite has none -- it tests the one guarantee at this layer: the rule and
    its wording never move with message content.)"""

    def test_confident_premise_and_neutral_question_get_the_same_system_prompt(self):
        rig = CrewRig(["answer one", "answer two"])
        rig.bot(name="Wren", role="marketing advice")
        rig.do("Everyone agrees Monday is obviously best, right?", bot="wren")
        rig.do("Monday or Wednesday -- which would you pick?", bot="wren")
        self.assertEqual(rig.brain.seen[0]["system"], rig.brain.seen[1]["system"])

    def test_consult_is_framing_invariant_too(self):
        rig = CrewRig(["a", "b"])
        bot = rig.bot(name="Wren", role="marketing advice")
        rig.crew.consult(bot["id"], "This is clearly going to fail, isn't it?",
                         by="test-owner", door="test")
        rig.crew.consult(bot["id"], "What do you think of this plan?",
                         by="test-owner", door="test")
        self.assertEqual(rig.brain.seen[0]["system"], rig.brain.seen[1]["system"])


if __name__ == "__main__":
    unittest.main()
