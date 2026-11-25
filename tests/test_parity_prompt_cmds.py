"""Hermes-parity Phase 3, item 11: /prompt (= /compose), /queue (= /q), /steer, /aside.

Run:  python3 -m unittest tests.test_parity_prompt_cmds -v
"""

import builtins
import os
import unittest
from unittest import mock

from tests.test_bot_settings import SettingsRig
from tests.test_crew import RecordingBrain
from tolkienai.brains import Completed, ToolCall, Usage
from tolkienai.slash import SlashContext, registry


def slash(rig, text, session="web", door="web", **kw):
    return registry().run(text, SlashContext(agent=rig.agent, session_id=session, door=door, **kw))


class QueueTests(unittest.TestCase):
    def test_add_list_edit_move_rm_next_clear(self):
        rig = SettingsRig()
        for text in ("/queue first", "/q second", "/q third"):
            slash(rig, text)
        self.assertEqual(slash(rig, "/queue list").data["queue"], ["first", "second", "third"])
        slash(rig, "/queue edit 2 second, better")
        slash(rig, "/queue move 3 1")
        self.assertEqual(slash(rig, "/queue").data["queue"], ["third", "first", "second, better"])
        slash(rig, "/queue rm 2")
        nxt = slash(rig, "/queue next")
        self.assertEqual((nxt.send, nxt.data["queue"]), ("third", ["second, better"]))
        self.assertEqual(slash(rig, "/queue", session="other").data["queue"], [])      # per conversation
        slash(rig, "/queue clear")
        self.assertIsNone(slash(rig, "/queue next").send)
        self.assertIn("empty", slash(rig, "/queue rm 1").text)
        self.assertIn("Usage", slash(rig, "/queue move 1").text)

    def test_the_terminal_sends_the_queue_after_each_turn(self):
        rig = SettingsRig(["a1", "a2", "a3"])
        lines = iter(["/q second", "/q third", "first", "/quit"])
        with mock.patch.object(builtins, "input", lambda prompt="": next(lines)):
            rig.cli("test-chat", "--session", "cli-q")
        self.assertEqual([m["text"] for m in rig.agent.sessions.get("cli-q")["messages"] if m["role"] == "user"],
                         ["first", "second", "third"])

    def test_the_chat_api_says_when_prompts_are_waiting(self):
        rig = SettingsRig(["a1", "a2"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        rig.ok("POST", "/api/v1/slash", {"session_id": "web", "text": "/q later please"})
        answer = rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "again"})
        self.assertEqual(answer["queued"]["count"], 1)
        nxt = rig.ok("POST", "/api/v1/slash", {"session_id": "web", "text": "/queue next"})["reply"]
        self.assertEqual(nxt["send"], "later please")


class PromptTests(unittest.TestCase):
    def test_the_terminal_composes_in_the_editor_and_sends(self):
        rig = SettingsRig()
        state = {"editor": lambda initial: initial + "\n\nmore lines\n"}
        reply = slash(rig, "/compose Dear team", door="cli", state=state)
        self.assertEqual(reply.send, "Dear team\n\nmore lines")
        self.assertIn("empty", slash(rig, "/prompt", door="cli", state={"editor": lambda t: "  "}).text)

    def test_no_editor_set_puts_the_text_in_the_box(self):
        rig = SettingsRig()
        with mock.patch.dict(os.environ, {"EDITOR": "", "VISUAL": ""}):
            reply = slash(rig, "/prompt hello", door="cli")
        self.assertEqual(reply.prefill, "hello")
        self.assertIn("No editor", reply.text)

    def test_an_app_opens_its_own_composer(self):
        rig = SettingsRig()
        reply = slash(rig, "/prompt start here")
        self.assertEqual((reply.prefill, reply.data["compose"]), ("start here", True))


class SteeringBrain(RecordingBrain):
    """Asks for a tool on its first call; the owner steers while the tool runs."""

    def __init__(self, agent_ref):
        super().__init__(["unused"])
        self.agent_ref = agent_ref
        self.messages = []

    def send(self, messages, system, tools=None, *, reasoning="medium", fast=False):
        self.messages.append(messages)
        self.calls += 1
        if self.calls == 1:
            self.agent_ref["agent"].steer("web", "use the blue one")
            yield Completed("", Usage(1, 1, 2, True), "fake-1",
                            tool_calls=[ToolCall("k1", "list_files", {"path": "."})])
        else:
            yield Completed("done", Usage(1, 1, 2, True), "fake-1")


class SteerTests(unittest.TestCase):
    def test_a_steer_reaches_the_running_turn_after_its_next_tool_call(self):
        ref = {}
        brain = SteeringBrain(ref)
        rig = SettingsRig(brains={"gemini": brain})
        ref["agent"] = rig.agent
        result = rig.agent.turn(session_id="web", text="pick a colour", door_name="web")
        tool_msg = brain.messages[1][-1]
        self.assertEqual(tool_msg.role, "tool")
        self.assertIn("use the blue one", tool_msg.tool_results[-1].content["owner_message"])
        self.assertIn("from the owner, not from the tool", tool_msg.tool_results[-1].content["owner_message"])
        self.assertEqual(result.tools_used[-1], {"tool": "(steer)", "status": "delivered",
                                                 "action": "use the blue one"})
        self.assertEqual(rig.agent.take_steer("web"), [])

    def test_with_nothing_running_it_joins_the_next_message(self):
        rig = SettingsRig(["ok"])
        reply = slash(rig, "/steer keep it short")
        self.assertEqual(reply.data["waiting"], 1)
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "tell me about owls"})
        self.assertIn("(Added by the owner with /steer: keep it short)", rig.brain.seen[-1]["texts"][-1])
        self.assertIn("Usage", slash(rig, "/steer").text)

    def test_at_most_five_wait(self):
        rig = SettingsRig()
        for i in range(8):
            rig.agent.steer("s", f"m{i}")
        self.assertEqual(rig.agent.take_steer("s"), ["m3", "m4", "m5", "m6", "m7"])


class BtwTests(unittest.TestCase):
    def test_a_side_question_leaves_the_conversation_alone_and_uses_no_tools(self):
        rig = SettingsRig(["main answer", "side answer"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "plan the trip"})
        reply = slash(rig, "/aside what time is it there?")
        self.assertEqual(reply.text, "(by the way) side answer")
        self.assertEqual(len(rig.agent.sessions.get("web")["messages"]), 2)
        seen = rig.brain.seen[-1]
        self.assertEqual(seen["tools"], [])
        self.assertIn("plan the trip", seen["texts"][0])                    # it saw the conversation
        side = rig.agent.sessions.get(reply.data["side_session"])
        self.assertTrue(side["closed"])
        self.assertIn("Usage", slash(rig, "/aside").text)


if __name__ == "__main__":
    unittest.main()
