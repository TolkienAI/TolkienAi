"""Hermes-parity Phase 2, item 1: Agent Importers (move a bot here from another app).

Run:  python3 -m unittest tests.test_parity_importers -v
"""

import base64
import json
import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.plugins import PluginError
from tolkienai.plugins.importers import PROMPT, parse

REPLY = """Sure! Here is my setup.

### NAME
Quill
### ROLE
drafts newsletter issues
### PERSONALITY
Warm, brief, never uses exclamation marks.
### MEMORY
The newsletter goes out on Fridays.
Readers are home-server hobbyists.
### SKILL: headline-ideas
Give five headline options under 60 characters.
### SKILL: Issue Outline
Intro, three stories, one tip, sign-off.
### TOOLS
web search, files, terminal
"""


def rig_on():
    rig = SettingsRig()
    rig.ok("POST", "/api/v1/plugins/agent-importers/enable")
    return rig


class ParseTests(unittest.TestCase):
    def test_the_section_form_is_read(self):
        got = parse(REPLY)
        self.assertEqual((got["name"], got["role"]), ("Quill", "drafts newsletter issues"))
        self.assertEqual(got["personality"], "Warm, brief, never uses exclamation marks.")
        self.assertEqual(got["memory"].splitlines(), ["The newsletter goes out on Fridays.",
                                                       "Readers are home-server hobbyists."])
        self.assertEqual([s["name"] for s in got["skills"]], ["headline-ideas", "issue-outline"])
        self.assertEqual(got["tools_asked"], ["commands", "files", "web"])
        self.assertIn("Text before the first section was left out.", got["warnings"])

    def test_the_json_form_and_a_code_fence_are_read(self):
        obj = {"name": "Ledger", "role": "tracks spending", "memory": ["Rent is due on the 1st."],
               "skills": [{"name": "monthly-review", "text": "Sum by category."}, {"text": "nameless"}],
               "tools": ["files"]}
        got = parse("```json\n" + json.dumps(obj) + "\n```")
        self.assertEqual((got["name"], got["memory"], got["tools_asked"]), ("Ledger", "Rent is due on the 1st.",
                                                                            ["files"]))
        self.assertEqual([s["name"] for s in got["skills"]], ["monthly-review"])
        self.assertIn("A skill without a name was skipped.", got["warnings"])

    def test_unusable_replies_are_refused_in_plain_words(self):
        for text, words in (("", "Nothing to import"), ("hello there", "No setup sections"),
                            ("### ROLE\nhelps", "no NAME"), ("{bad json", "does not parse"),
                            ("x" * 130_000, "too long")):
            with self.assertRaises(PluginError) as caught:
                parse(text)
            self.assertIn(words, str(caught.exception))

    def test_a_secret_in_the_reply_is_flagged(self):
        got = parse("### NAME\nKey\n### MEMORY\napi_key: sk-abcdefghijklmnop1234\n")
        self.assertTrue(any("key, token or password" in w for w in got["warnings"]))

    def test_the_prompt_asks_for_every_section_and_no_secrets(self):
        for section in ("### NAME", "### ROLE", "### PERSONALITY", "### MEMORY", "### SKILL:", "### TOOLS"):
            self.assertIn(section, PROMPT)
        self.assertIn("Do not include passwords", PROMPT)


class ImportApiTests(unittest.TestCase):
    def test_the_whole_flow_prompt_preview_confirm_create(self):
        rig = rig_on()
        prompt = rig.ok("GET", "/api/v1/import/prompt")
        self.assertEqual(prompt["prompt"], PROMPT)
        preview = rig.ok("POST", "/api/v1/import/preview", {"text": REPLY, "from": "OtherApp"})["preview"]
        self.assertEqual(preview["bot"], {"name": "Quill", "role": "drafts newsletter issues",
                                          "personality": "Warm, brief, never uses exclamation marks.", "tools": []})
        self.assertEqual((preview["memory_lines"], len(preview["skills"]), preview["name_taken"]), (2, 2, False))
        self.assertIn("Not granted", preview["tools_note"])
        self.assertEqual([b["id"] for b in rig.crew.bots.list()], ["chief"])      # a preview creates nothing
        self.assertEqual(rig.err("POST", "/api/v1/import", {"text": REPLY}), (400, "bad_request"))
        done = rig.ok("POST", "/api/v1/import", {"text": REPLY, "from": "OtherApp", "confirm": True})
        self.assertEqual(done["created"], {"bot": "quill", "skills": ["headline-ideas", "issue-outline"],
                                           "memory": True})
        bot = rig.ok("GET", "/api/v1/bots/quill")
        self.assertEqual(bot["bot"]["tools"], [])                                 # chat-only, whatever it asked
        self.assertEqual(bot["bot"]["personality"], "Warm, brief, never uses exclamation marks.")
        skills = rig.ok("GET", "/api/v1/bots/quill/skills")["skills"]
        self.assertEqual({s["source"] for s in skills}, {"import:OtherApp"})
        self.assertIn("Fridays", rig.crew.files.memory("quill")["text"])
        event = next(r for r in rig.events() if r["event"] == "bot_imported")
        self.assertEqual((event["tools_asked"], event["tools_granted"]), (["commands", "files", "web"], []))

    def test_a_file_upload_and_a_rename_on_a_name_clash(self):
        rig = rig_on()
        rig.bot("Quill", "something else")
        file = {"name": "quill.md", "content_base64": base64.b64encode(REPLY.encode()).decode()}
        self.assertTrue(rig.ok("POST", "/api/v1/import/preview", {"file": file})["preview"]["name_taken"])
        self.assertEqual(rig.err("POST", "/api/v1/import", {"file": file, "confirm": True}), (409, "conflict"))
        done = rig.ok("POST", "/api/v1/import", {"file": file, "confirm": True, "name": "Quill Two"})
        self.assertEqual(done["created"]["bot"], "quill-two")
        bad = {"name": "x.bin", "content_base64": base64.b64encode(b"\xff\xfe\x00bad").decode()}
        self.assertEqual(rig.err("POST", "/api/v1/import/preview", {"file": bad}), (400, "bad_request"))
        self.assertEqual(rig.err("POST", "/api/v1/import/preview", {}), (400, "bad_request"))

    def test_off_by_default_and_creating_needs_the_approvals_capability(self):
        rig = SettingsRig()
        self.assertEqual(rig.err("GET", "/api/v1/import/prompt"), (409, "conflict"))
        rig.ok("POST", "/api/v1/plugins/agent-importers/enable")
        rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(rig.call("POST", "/api/v1/import/preview", {"text": REPLY}).status, 200)
        self.assertEqual(rig.err("POST", "/api/v1/import", {"text": REPLY, "confirm": True}), (403, "forbidden"))


if __name__ == "__main__":
    unittest.main()
