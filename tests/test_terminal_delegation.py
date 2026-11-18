"""Owner decision (Nov 17 2026): `tolkienai task assign` in a terminal consults Advanced Delegation's routes
too, exactly as tasks queued through the service do.

Run:  python3 -m unittest tests.test_terminal_delegation -v
"""

import unittest
from unittest import mock

from tests.test_parity_delegation import SETTINGS, rig_with_brains
from tolkienai.crew import commands as crew_commands


def terminal_rig(enable=True):
    rig = rig_with_brains()
    if enable:
        rig.ok("PUT", "/api/v1/delegation", SETTINGS)
    else:
        rig.ok("POST", "/api/v1/plugins/advanced-delegation/disable")
    rig.bot("Wren", "drafts blog posts")
    rig.agent.delegation = None              # a terminal process: no service WebApp installed a planner
    return rig


def assign(rig, *words):
    """`tolkienai task assign …` through the real crew_for (only the Crew it builds is the rig's)."""
    import contextlib
    import io
    from tolkienai import cli
    out = io.StringIO()
    with mock.patch.object(crew_commands, "Crew", lambda agent: rig.crew), \
            mock.patch.object(cli, "_agent", lambda: rig.agent), \
            mock.patch("sys.stdin.isatty", lambda: False), contextlib.redirect_stdout(out):
        code = cli.main(["task", "assign", *words])
    return code, out.getvalue()


class TerminalDelegationTests(unittest.TestCase):
    def test_task_assign_takes_the_model_route_and_says_so(self):
        rig = terminal_rig()
        code, out = assign(rig, "--bot", "wren", "analyse the post carefully")
        self.assertEqual(code, 0, out)
        self.assertIn("Model route: deep (the chatgpt brain)", out)
        task = rig.crew.tasks.list(bot="wren")[-1]
        self.assertEqual((task["delegation"]["route"], task["delegation"]["brain"]), ("deep", "chatgpt"))
        done = rig.crew.run(task["id"])                    # the service (or `task run`) works it on that brain
        self.assertEqual((done["brain"], done["result"]), ("chatgpt", "chatgpt answer"))

    def test_an_explicit_route_tag_works_from_the_terminal_and_is_taken_off_the_task(self):
        rig = terminal_rig()
        code, out = assign(rig, "--bot", "wren", "#deep: say hello")
        self.assertEqual(code, 0, out)
        task = rig.crew.tasks.list(bot="wren")[-1]
        self.assertEqual((task["text"], task["delegation"]["route"]), ("say hello", "deep"))

    def test_with_the_plugin_off_terminal_routing_is_unchanged(self):
        rig = terminal_rig(enable=False)
        code, out = assign(rig, "--bot", "wren", "analyse the post carefully")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Model route", out)
        self.assertIsNone(rig.crew.tasks.list(bot="wren")[-1].get("delegation"))

    def test_the_planner_reads_the_owner_files_fresh_for_each_task(self):
        rig = terminal_rig(enable=False)
        crew_commands.wire_delegation(rig.crew)
        planner = rig.agent.delegation
        bot = rig.crew.bots.get("wren")
        self.assertIsNone(planner("analyse it", bot))
        rig.ok("POST", "/api/v1/plugins/advanced-delegation/enable")
        rig.ok("PUT", "/api/v1/delegation", SETTINGS)
        self.assertEqual(planner("analyse it", bot)["route"], "deep")

    def test_a_planner_already_there_is_kept(self):
        rig = rig_with_brains()
        service_planner = rig.agent.delegation               # the WebApp's own
        crew_commands.wire_delegation(rig.crew)
        self.assertIs(rig.agent.delegation, service_planner)


if __name__ == "__main__":
    unittest.main()
