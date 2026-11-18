"""Hermes-parity Phase 2, item 5: projects — group conversations and work by project.

Run:  python3 -m unittest tests.test_parity_projects -v
"""

import unittest

from tests.test_bot_settings import SettingsRig
from tests.test_parity_artifacts import wrote


def rig_on():
    rig = SettingsRig(["hello back"] * 5)
    for plugin in ("projects", "artifacts", "scheduled-jobs"):
        rig.ok("POST", f"/api/v1/plugins/{plugin}/enable")
    return rig


class ProjectTests(unittest.TestCase):
    def test_create_list_rename_archive_delete(self):
        rig = rig_on()
        p = rig.ok("POST", "/api/v1/projects", {"name": "  Home   server ", "description": "the server"})["project"]
        self.assertEqual((p["name"], p["items_total"], p["archived"]), ("Home server", 0, False))
        self.assertEqual(rig.err("POST", "/api/v1/projects", {"name": "home SERVER"}), (409, "conflict"))
        self.assertEqual(rig.err("POST", "/api/v1/projects", {}), (400, "bad_request"))
        renamed = rig.ok("PUT", f"/api/v1/projects/{p['id']}", {"name": "Server", "archived": True})["project"]
        self.assertEqual((renamed["name"], renamed["archived"]), ("Server", True))
        self.assertEqual(rig.ok("GET", "/api/v1/projects")["projects"], [])          # archived ones are hidden
        self.assertEqual(len(rig.ok("GET", "/api/v1/projects?archived=1")["projects"]), 1)
        self.assertEqual(rig.err("PUT", f"/api/v1/projects/{p['id']}", {"colour": "red"}), (400, "bad_request"))
        self.assertEqual(rig.ok("DELETE", f"/api/v1/projects/{p['id']}")["deleted"], p["id"])
        self.assertEqual(rig.err("GET", f"/api/v1/projects/{p['id']}"), (404, "not_found"))
        events = [r["event"] for r in rig.events() if r["event"].startswith("project_")]
        self.assertEqual(events, ["project_created", "project_changed", "project_deleted"])

    def test_assigning_items_of_every_kind_checks_they_exist(self):
        rig = rig_on()
        p = rig.ok("POST", "/api/v1/projects", {"name": "Blog"})["project"]
        rig.ok("POST", "/api/v1/chat", {"session_id": "web-blog", "text": "start the blog plan"})
        rig.bot("Wren", "drafts blog posts")
        task, _ = rig.do("draft the intro", bot="wren")
        wrote(rig, "blog/intro.md", "# Intro")
        art = rig.ok("GET", "/api/v1/artifacts")["artifacts"][0]
        job = rig.ok("POST", "/api/v1/jobs", {"prompt": "blog ideas", "schedule": "@weekly"})["job"]
        for kind, ref in (("session", "web-blog"), ("thread", task["thread"]), ("task", task["id"]),
                          ("artifact", art["id"]), ("job", job["id"])):
            rig.ok("POST", f"/api/v1/projects/{p['id']}/items", {"type": kind, "ref": ref})
        detail = rig.ok("GET", f"/api/v1/projects/{p['id']}")["project"]
        self.assertEqual(detail["counts"], {"session": 1, "thread": 1, "task": 1, "job": 1, "artifact": 1})
        items = {i["type"]: i for i in detail["items"]}
        self.assertEqual(items["session"]["title"], "start the blog plan")
        self.assertEqual((items["task"]["bot"], items["task"]["status"]), ("wren", "done"))
        self.assertEqual(items["artifact"]["title"], "intro.md")
        self.assertTrue(all(i["present"] for i in detail["items"]))
        for kind, ref, code in (("session", "nope", 404), ("task", "t-00000000", 404), ("task", "bad id", 400),
                                ("spaceship", "x", 400), ("job", "j-00000000", 404)):
            self.assertEqual(rig.call("POST", f"/api/v1/projects/{p['id']}/items",
                                      {"type": kind, "ref": ref}).status, code, (kind, ref))

    def test_an_item_lives_in_one_project_and_moving_it_says_from_where(self):
        rig = rig_on()
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        a = rig.ok("POST", "/api/v1/projects", {"name": "A"})["project"]
        b = rig.ok("POST", "/api/v1/projects", {"name": "B"})["project"]
        rig.ok("POST", f"/api/v1/projects/{a['id']}/items", {"type": "session", "ref": "web"})
        moved = rig.ok("POST", f"/api/v1/projects/{b['id']}/items", {"type": "session", "ref": "web"})
        self.assertEqual(moved["moved_from"], {"id": a["id"], "name": "A"})
        self.assertEqual(rig.ok("GET", f"/api/v1/projects/{a['id']}")["project"]["items_total"], 0)
        self.assertEqual(rig.ok("GET", "/api/v1/projects?type=session&ref=web")["project"]["id"], b["id"])
        rig.ok("POST", f"/api/v1/projects/{b['id']}/items/remove", {"type": "session", "ref": "web"})
        self.assertIsNone(rig.ok("GET", "/api/v1/projects?type=session&ref=web")["project"])
        self.assertEqual(rig.err("POST", f"/api/v1/projects/{b['id']}/items/remove", {"type": "session", "ref": "web"}),
                         (404, "not_found"))

    def test_deleting_a_project_leaves_its_conversations(self):
        rig = rig_on()
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        p = rig.ok("POST", "/api/v1/projects", {"name": "A"})["project"]
        rig.ok("POST", f"/api/v1/projects/{p['id']}/items", {"type": "session", "ref": "web"})
        rig.ok("DELETE", f"/api/v1/projects/{p['id']}")
        self.assertEqual(len(rig.ok("GET", "/api/v1/chat/history?session_id=web")["messages"]), 2)

    def test_capabilities(self):
        rig = rig_on()
        rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(rig.call("GET", "/api/v1/projects").status, 200)
        self.assertEqual(rig.err("POST", "/api/v1/projects", {"name": "x"}), (403, "forbidden"))


if __name__ == "__main__":
    unittest.main()
