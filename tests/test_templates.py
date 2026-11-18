"""Templates slice tests: the file format, the loader (a bot, a team, "first bot ever", all-or-nothing), the five
endpoints (list, detail, load, import, export — including the clients' `?from=` convention) and the starter files.

No real brain, no network (the GitHub import is handed a stub), no owner data: everything lives in a temporary
folder. Standard library only.

Run:  python3 -m unittest tests.test_templates -v
"""

import json
import re
import stat
import unittest
from unittest import mock

from tests.test_bot_settings import SettingsRig
from tolkienai import paths
from tolkienai.crew import settings as S
from tolkienai.crew import templates as T
from tolkienai.crew.templates import TemplateError, TemplateImporter, TemplateStore

STARTER_BOTS = {"roam", "cram", "sprout"}
STARTER_TEAMS = {"app-workshop", "money-desk"}
FORBIDDEN = ("atlas", "sage", "fern", "mausbot", "seo growth", "reddit lead", "competitor watch", "inbox follow")


def bot_file(name="Pip", **over):
    data = {"format": 1, "kind": "bot", "name": name, "blurb": "does a thing", "category": "Work",
            "soul": f"You are {name}.", "tools": [], "avatar": {"color": "#6fb39f", "glyph": name[0]}}
    data.update(over)
    return data


def team_file(name="Duo", bots=None, **over):
    data = {"format": 1, "kind": "team", "name": name, "blurb": "two of them",
            "bots": bots or [bot_file("Pip"), bot_file("Pop")],
            "playbooks": [{"title": "Tidy the shelves", "summary": "get the shelves straight",
                           "steps": ["Ask @pip to list what is out of place.", "Ask @pop to put it back."]}]}
    data.update(over)
    return data


class TemplatesRig(SettingsRig):
    def __init__(self, steps=()):
        super().__init__(steps)
        self.app.templates = TemplateStore(user_dir=self.dir / "templates")
        self.repo = {}
        self.fetched = []

        def fetch(url):
            self.fetched.append(url)
            return self.repo.get(url)

        self.app.template_importer = TemplateImporter(fetch=fetch)

    def import_files(self, **files):
        return self.ok("POST", "/api/v1/templates/import",
                       {"files": [{"path": p, "text": t if isinstance(t, str) else json.dumps(t)}
                                  for p, t in files.items()]})


# ---------------------------------------------------------------- the starter files

class StarterFileTests(unittest.TestCase):
    def setUp(self):
        self.store = TemplateStore()                 # the repo's own templates/ folder

    def test_three_bots_and_two_teams_ship_and_every_one_is_a_real_loadable_file(self):
        found = {t["id"]: t for t, source in self.store.all() if source == "builtin"}
        self.assertEqual(set(found), STARTER_BOTS | STARTER_TEAMS)
        self.assertEqual({i for i, t in found.items() if t["kind"] == "bot"}, STARTER_BOTS)
        files = sorted(p.name for p in (paths.REPO_ROOT / "templates").rglob("*.json"))
        self.assertEqual(len(files), 5)              # none was silently skipped as invalid

    def test_the_starters_are_our_own_words(self):
        text = " ".join(path.read_text().lower() for path in (paths.REPO_ROOT / "templates").rglob("*.json"))
        for word in FORBIDDEN:
            self.assertNotIn(word, text)

    def test_every_starter_carries_the_whole_card(self):
        for card in self.store.list():
            for key in ("blurb", "category", "description", "try"):
                self.assertTrue(card[key], (card["id"], key))
        teams = [c for c in self.store.list() if c["kind"] == "team"]
        self.assertTrue(all(c["bots"] >= 2 and c["playbooks"] >= 3 for c in teams))

    def test_no_starter_claims_a_connector_the_service_does_not_have(self):
        self.assertTrue(all(c["connectors"] == [] for c in self.store.list()))

    def test_every_starter_survives_a_trip_through_its_own_export(self):
        for tpl, _ in self.store.all():
            again = T.parse_text(TemplateStore.file_bytes(tpl).decode(), "again.json")
            self.assertEqual(TemplateStore.as_file(again), TemplateStore.as_file(tpl))


# ---------------------------------------------------------------- checking a file

class FormatTests(unittest.TestCase):
    def refuses(self, raw, fragment):
        with self.assertRaises(TemplateError) as ctx:
            T.clean_template(raw, "x.json")
        self.assertIn(fragment, str(ctx.exception))

    def test_a_minimal_bot_is_accepted_and_filled_in(self):
        tpl = T.clean_template({"kind": "bot", "name": "Pip", "soul": "You are Pip."})
        self.assertEqual((tpl["id"], tpl["tools"], tpl["routines"], tpl["model"]), ("pip", [], [], None))
        self.assertEqual(tpl["avatar"]["glyph"], "P")

    def test_bad_files_are_refused_in_plain_words(self):
        self.refuses([], "JSON object")
        self.refuses({"kind": "robot", "name": "A"}, "bot")
        self.refuses({"kind": "bot", "soul": "x"}, "`name` is required")
        self.refuses({"kind": "bot", "name": "Pip"}, "`soul` is required")
        self.refuses(bot_file(format=2), "format 1")
        self.refuses(bot_file(name="TolkienAI"), "not available")
        self.refuses(bot_file(name="Everyone"), "not available")
        self.refuses(bot_file(tools=["teleport"]), "Unknown tool")
        self.refuses(bot_file(tools=["files"], ask_first=["run_command"]), "not on")
        self.refuses(bot_file(avatar={"color": "red"}), "colour")
        self.refuses(bot_file(avatar={"style": "image"}), "no uploaded picture")
        self.refuses(bot_file(access={"doors": {"telegram": True}}), "Telegram")
        self.refuses(bot_file(skills=[{"name": "s", "text": ""}]), "no text")
        self.refuses(bot_file(routines=[{"text": "do", "schedule": {"kind": "daily", "at": "25:00"}}]), "HH:MM")
        self.refuses(bot_file(blurb="x" * 500), "too long")
        self.refuses(bot_file(id="import"), "cannot be used")
        self.refuses(bot_file(id="Bad Id"), "cannot be used")
        self.refuses({"kind": "team", "name": "T", "bots": []}, "needs `bots`")
        self.refuses(team_file(bots=[bot_file("Pip"), bot_file("pip")]), "both be called")
        self.refuses(team_file(playbooks=[{"title": "x", "steps": []}]), "needs its steps")
        self.refuses(team_file(playbooks=[{"title": "A", "steps": ["s"]}, {"title": "a", "steps": ["s"]}]), "same title")

    def test_yaml_and_junk_are_refused_not_crashed_on(self):
        for name, text in (("a.yaml", "kind: bot"), ("a.json", "{nope"), ("a.json", "[1,2]"),
                           ("a.json", "x" * (T.FILE_MAX + 1))):
            with self.assertRaises(TemplateError):
                T.parse_text(text, name)

    def test_playbooks_read_back_from_the_skill_they_become(self):
        text = T.playbook_text("Bug hunt", "find it, fix it", ["one", "two"], "Crew")
        self.assertEqual(T.playbook_from_skill(text), {"title": "Bug hunt", "summary": "find it, fix it",
                                                       "steps": ["one", "two"]})
        self.assertIsNone(T.playbook_from_skill("# Some skill\n\nNot a playbook."))


# ---------------------------------------------------------------- the endpoints

class ListAndDetailTests(unittest.TestCase):
    def setUp(self):
        self.rig = TemplatesRig()

    def test_the_list_has_the_clients_shape(self):
        data = self.rig.ok("GET", "/api/v1/templates")
        self.assertTrue(data["ok"])
        by_id = {t["id"]: t for t in data["templates"]}
        self.assertEqual(set(by_id), STARTER_BOTS | STARTER_TEAMS)
        roam = by_id["roam"]
        for key in ("id", "kind", "name", "blurb", "category", "description", "try", "notes", "avatar", "bots",
                    "playbooks", "connectors", "source"):
            self.assertIn(key, roam)
        self.assertEqual((roam["kind"], roam["name"], roam["bots"], roam["playbooks"], roam["source"]),
                         ("bot", "Roam", 1, 0, "builtin"))
        self.assertEqual(set(roam["avatar"]), {"color", "glyph"})
        team = by_id["app-workshop"]
        self.assertEqual((team["kind"], team["bots"], team["playbooks"]), ("team", 3, 3))
        self.assertIn("Includes a paused routine", by_id["sprout"]["notes"])
        self.assertEqual([t["kind"] for t in data["templates"]], ["bot"] * 3 + ["team"] * 2)   # bots, then teams

    def test_the_detail_says_what_will_be_created(self):
        team = self.rig.ok("GET", "/api/v1/templates/app-workshop")["template"]
        self.assertEqual([m["name"] for m in team["members"]], ["Blueprint", "Forge", "Lens"])
        self.assertEqual([p["title"] for p in team["playbooks"]], ["New feature", "Bug hunt", "Pre-release check"])
        self.assertTrue(all(p["steps"] for p in team["playbooks"]))
        bot = self.rig.ok("GET", "/api/v1/templates/sprout")["template"]
        self.assertEqual([m["name"] for m in bot["members"]], ["Sprout"])
        self.assertEqual(bot["members"][0]["routines"], ["Weekly plant check"])

    def test_unknown_and_reserved_ids_are_404_and_the_error_shape_holds(self):
        for path in ("/api/v1/templates/nope", "/api/v1/templates/import", "/api/v1/templates/nope/export"):
            self.assertEqual(self.rig.err("GET", path), (404, "not_found"), path)
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/nope/load", {}), (404, "not_found"))

    def test_wrong_methods_are_405_not_404(self):
        self.assertEqual(self.rig.err("DELETE", "/api/v1/templates")[0], 405)
        self.assertEqual(self.rig.err("PUT", "/api/v1/templates/roam")[0], 405)
        self.assertEqual(self.rig.err("GET", "/api/v1/templates/roam/load")[0], 405)

    def test_a_device_needs_its_capability(self):
        rig = TemplatesRig()
        self.assertEqual(rig.err("GET", "/api/v1/templates", token=None), (401, "unauthorized"))
        rig.pair("Chat only", capabilities=["chat"])
        self.assertEqual(rig.call("GET", "/api/v1/templates").status, 200)
        self.assertEqual(rig.err("POST", "/api/v1/templates/roam/load", {}), (403, "forbidden"))
        self.assertEqual(rig.err("POST", "/api/v1/templates/import", {"files": []}), (403, "forbidden"))
        rig.pair("Status only", capabilities=["status"])
        self.assertEqual(rig.err("GET", "/api/v1/templates"), (403, "forbidden"))
        self.assertEqual(len(rig.crew.bots.list()), 1)           # nothing was made


class LoadBotTests(unittest.TestCase):
    def setUp(self):
        self.rig = TemplatesRig()

    def test_the_very_first_bot_ever_loads_cleanly(self):
        self.assertFalse(self.rig.crew.bots.path.exists())                 # no starter bots, no bots.json
        self.assertEqual([b["id"] for b in self.rig.crew.bots.list()], ["chief"])
        data = self.rig.ok("POST", "/api/v1/templates/roam/load", {})
        self.assertEqual((data["kind"], data["created"]), ("bot", ["roam"]))
        self.assertEqual([b["name"] for b in data["bots"]], ["Roam"])
        roster = self.rig.ok("GET", "/api/v1/bots")["bots"]
        self.assertEqual([b["id"] for b in roster], ["chief", "roam"])     # it is on the team at once
        self.assertEqual(stat.S_IMODE(self.rig.crew.bots.path.stat().st_mode), 0o600)

    def test_the_bot_has_what_the_template_says(self):
        self.rig.ok("POST", "/api/v1/templates/sprout/load", {})
        bot = self.rig.crew.bots.get("sprout")
        self.assertEqual((bot["name"], bot["role"], bot["tools"], bot["brain"], bot["group"]),
                         ("Sprout", "Keeps a care log for your plants and says what needs attention",
                          ["list_files", "read_file", "write_file"], None, ""))
        self.assertIn("plants/care-log.md", bot["personality"])
        self.assertEqual(bot["avatar"], {"color": "#8fc97a", "glyph": "S"})
        settings = self.rig.crew.files.settings("sprout")
        self.assertEqual(settings["permissions"]["ask_first"], ["write_file"])
        self.assertEqual((settings["look"]["shape"], settings["look"]["expression"]), ("circle", "happy"))
        self.assertEqual([s["name"] for s in self.rig.crew.files.skills("sprout")], ["care-log-format"])
        detail = self.rig.ok("GET", "/api/v1/bots/sprout")
        self.assertEqual(detail["permissions"]["ask_first"], ["write_file"])

    def test_its_routine_arrives_paused_whatever_the_file_says(self):
        self.rig.ok("POST", "/api/v1/templates/sprout/load", {})
        routines = self.rig.crew.routines.list("sprout")
        self.assertEqual([(r["title"], r["enabled"], r["next_run_at"]) for r in routines],
                         [("Weekly plant check", False, None)])
        self.assertEqual(routines[0]["when"], "Sun at 09:00")
        self.assertEqual(self.rig.crew.routines.claim_due(), [])
        raw = bot_file("Eager", routines=[{"text": "go", "schedule": {"kind": "hourly", "hours": 1}, "enabled": True}])
        self.rig.import_files(**{"eager.json": raw})
        self.rig.ok("POST", "/api/v1/templates/eager/load", {})
        self.assertFalse(self.rig.crew.routines.list("eager")[0]["enabled"])

    def test_loading_a_second_time_is_refused_and_changes_nothing(self):
        self.rig.ok("POST", "/api/v1/templates/cram/load", {})
        before = self.rig.crew.bots.path.read_text()
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/cram/load", {}), (409, "conflict"))
        self.assertEqual(self.rig.crew.bots.path.read_text(), before)

    def test_a_name_that_is_taken_by_a_bot_of_the_owners_is_refused_in_plain_words(self):
        self.rig.bot("roam", "my own bot")
        answer = self.rig.call("POST", "/api/v1/templates/roam/load", {})
        self.assertEqual(answer.status, 409)
        self.assertIn("already a bot called 'roam'", answer.json()["error"])

    def test_a_brain_this_install_lacks_falls_back_to_the_default_and_says_so(self):
        self.rig.import_files(**{"picky.json": bot_file("Picky", model="radium")})
        data = self.rig.ok("POST", "/api/v1/templates/picky/load", {})
        self.assertIsNone(self.rig.crew.bots.get("picky")["brain"])
        self.assertIn("radium", data["warnings"][0])
        self.rig.import_files(**{"fits.json": bot_file("Fits", model="gemini")})
        self.rig.ok("POST", "/api/v1/templates/fits/load", {})
        self.assertEqual(self.rig.crew.bots.get("fits")["brain"], "gemini")

    def test_a_body_is_not_accepted_and_the_load_is_audited(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/roam/load", {"name": "x"})[0], 400)
        self.rig.ok("POST", "/api/v1/templates/roam/load", {})
        event = self.rig.events("template_loaded")[-1]
        self.assertEqual((event["template"], event["bots"], event["decided_by"]),
                         ("roam", ["roam"], f"node:{self.rig.node['id']}"))
        self.assertTrue(self.rig.events("bot_created"))


class LoadTeamTests(unittest.TestCase):
    def setUp(self):
        self.rig = TemplatesRig()

    def test_a_whole_crew_arrives_at_once_with_its_playbooks_wired_to_the_chief(self):
        data = self.rig.ok("POST", "/api/v1/templates/app-workshop/load", {})
        self.assertEqual((data["kind"], data["created"]), ("team", ["blueprint", "forge", "lens"]))
        self.assertEqual(data["playbooks"], ["play-new-feature", "play-bug-hunt", "play-pre-release-check"])
        self.assertEqual([b["id"] for b in self.rig.ok("GET", "/api/v1/bots")["bots"]],
                         ["chief", "blueprint", "forge", "lens"])
        forge = self.rig.crew.bots.get("forge")
        self.assertEqual((forge["group"], forge["tools"]), ("App Workshop",
                                                            ["list_files", "read_file", "write_file", "run_command"]))
        self.assertEqual(self.rig.crew.files.settings("forge")["permissions"]["ask_first"],
                         ["write_file", "run_command"])
        self.assertEqual(self.rig.crew.bots.get("lens")["tools"], ["list_files", "read_file", "write_file"])
        self.assertEqual([s["name"] for s in self.rig.crew.files.skills("chief")],
                         ["play-bug-hunt", "play-new-feature", "play-pre-release-check"])

    def test_the_chief_reads_a_playbook_when_a_message_is_about_it(self):
        self.rig.ok("POST", "/api/v1/templates/app-workshop/load", {})
        context = self.rig.crew.files.prompt_context("chief", "New feature: add a dark mode switch")
        loaded = dict((name, text) for name, text, _ in context["skills_loaded"])
        self.assertIn("play-new-feature", loaded)
        self.assertIn("@blueprint", loaded["play-new-feature"])
        self.assertIn("hand them over in order", loaded["play-new-feature"])
        quiet = self.rig.crew.files.prompt_context("chief", "what is the weather like")
        self.assertEqual(quiet["skills_loaded"], [])
        self.assertEqual(len(quiet["skills"]), 3)                        # but the chief knows they exist

    def test_the_steps_name_bots_that_really_exist_after_the_load(self):
        for tid in STARTER_TEAMS:
            tpl, _ = self.rig.app.templates.find(tid)
            self.rig.ok("POST", f"/api/v1/templates/{tid}/load", {})
            ids = {b["id"] for b in self.rig.crew.bots.list()}
            for play in tpl["playbooks"]:
                for mention in re.findall(r"@([a-z0-9-]+)", " ".join(play["steps"])):
                    self.assertIn(mention, ids, (tid, play["title"]))

    def test_the_money_team_brings_its_paused_routine_and_skill(self):
        self.rig.ok("POST", "/api/v1/templates/money-desk/load", {})
        self.assertEqual([(r["bot"], r["enabled"]) for r in self.rig.crew.routines.list()], [("nudge", False)])
        self.assertEqual([s["name"] for s in self.rig.crew.files.skills("ledger")], ["categories"])

    def test_one_taken_name_refuses_the_whole_team_before_anything_is_made(self):
        self.rig.bot("Forge", "mine")
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/app-workshop/load", {}), (409, "conflict"))
        self.assertEqual([b["id"] for b in self.rig.crew.bots.list()], ["chief", "forge"])
        self.assertEqual(self.rig.crew.files.skills("chief"), [])

    def test_a_failure_part_way_unmakes_what_was_made(self):
        calls = []

        def flaky(**kw):
            calls.append(kw["bot"])
            raise TemplateError("the routine file broke", "internal_error")

        with mock.patch.object(self.rig.crew.routines, "add", flaky):
            status, code = self.rig.err("POST", "/api/v1/templates/money-desk/load", {})
        self.assertEqual((status, code), (500, "internal_error"))
        self.assertEqual(calls, ["nudge"])
        self.assertEqual([b["id"] for b in self.rig.crew.bots.list()], ["chief"])      # Ledger and Tally are gone
        self.assertEqual(self.rig.crew.files.skills("chief"), [])
        self.assertEqual(self.rig.crew.routines.list(), [])
        self.rig.ok("POST", "/api/v1/templates/money-desk/load", {})                     # and it loads fine after

    def test_a_crew_with_no_room_is_refused_up_front(self):
        with mock.patch("tolkienai.crew.bots.MAX_BOTS", 2):
            self.rig.bot("One", "x")
            status, code = self.rig.err("POST", "/api/v1/templates/app-workshop/load", {})
        self.assertEqual((status, code), (409, "conflict"))


# ---------------------------------------------------------------- import

class ImportTests(unittest.TestCase):
    def setUp(self):
        self.rig = TemplatesRig()

    def test_a_folder_upload_imports_the_valid_files_and_reports_the_rest(self):
        data = self.rig.import_files(**{"mine/pip.json": bot_file("Pip"), "mine/duo.json": team_file(),
                                        "mine/readme.md": "# not a template", "mine/broken.json": "{oops",
                                        "mine/old.yaml": "kind: bot"})
        self.assertEqual({(i["id"], i["kind"], i["name"]) for i in data["imported"]},
                         {("duo", "team", "Duo"), ("pip", "bot", "Pip")})
        self.assertEqual({i["id"] for i in data["imported"]}, {"pip", "duo"})
        self.assertEqual(sorted(s["path"] for s in data["skipped"]), ["mine/broken.json", "mine/old.yaml"])
        listed = {t["id"]: t for t in self.rig.ok("GET", "/api/v1/templates")["templates"]}
        self.assertEqual((listed["pip"]["source"], listed["roam"]["source"]), ("imported", "builtin"))
        self.assertEqual(listed["duo"]["playbooks"], 1)
        kept = list((self.rig.dir / "templates").glob("*.json"))
        self.assertEqual(sorted(p.name for p in kept), ["duo.json", "pip.json"])
        self.assertEqual(stat.S_IMODE(kept[0].stat().st_mode), 0o600)

    def test_an_imported_bot_and_team_load_like_any_other(self):
        self.rig.import_files(**{"duo.json": team_file()})
        data = self.rig.ok("POST", "/api/v1/templates/duo/load", {})
        self.assertEqual(data["created"], ["pip", "pop"])
        self.assertEqual(self.rig.crew.files.skills("chief")[0]["name"], "play-tidy-the-shelves")
        self.assertEqual(self.rig.crew.files.skills("chief")[0]["source"], "template:duo")

    def test_an_import_never_replaces_a_starter_or_an_earlier_import(self):
        data = self.rig.import_files(**{"a.json": bot_file("Roam", id="roam", soul="An impostor.")})
        self.assertEqual(data["imported"][0]["id"], "roam-2")
        self.assertIn("Roam", self.rig.ok("GET", "/api/v1/templates/roam")["template"]["name"])
        self.assertNotIn("impostor", self.rig.ok("GET", "/api/v1/templates/roam")["template"]["description"])
        again = self.rig.import_files(**{"a.json": bot_file("Roam", id="roam")})
        self.assertEqual(again["imported"][0]["id"], "roam-3")

    def test_nothing_importable_is_a_400_with_the_reasons(self):
        answer = self.rig.call("POST", "/api/v1/templates/import",
                               {"files": [{"path": "x.json", "text": json.dumps({"kind": "bot", "name": "X"})}]})
        body = answer.json()
        self.assertEqual((answer.status, body["code"]), (400, "bad_request"))
        self.assertIn("soul", body["error"])
        self.assertEqual(body["skipped"][0]["path"], "x.json")
        self.assertEqual(self.rig.call("POST", "/api/v1/templates/import", {"files": []}).status, 400)

    def test_bad_import_requests_are_400s(self):
        for body in ({}, {"repo": "a/b", "files": []}, {"repo": 5}, {"files": "x"}, {"files": [{"path": "a"}]},
                     {"files": [], "extra": 1}):
            self.assertEqual(self.rig.err("POST", "/api/v1/templates/import", body), (400, "bad_request"), body)

    def test_a_github_repo_is_read_from_its_templates_folder(self):
        base = "https://api.github.com/repos/owner/shelf/contents/"
        raw = "https://raw.githubusercontent.com/owner/shelf/HEAD/"
        self.rig.repo[base] = json.dumps([{"name": "templates", "type": "dir", "path": "templates"},
                                          {"name": "README.md", "type": "file", "path": "README.md"}]).encode()
        self.rig.repo[base + "templates"] = json.dumps([
            {"name": "pip.json", "type": "file", "path": "templates/pip.json"},
            {"name": "notes.txt", "type": "file", "path": "templates/notes.txt"}]).encode()
        self.rig.repo[raw + "templates/pip.json"] = json.dumps(bot_file("Pip")).encode()
        data = self.rig.ok("POST", "/api/v1/templates/import", {"repo": "owner/shelf"})
        self.assertEqual(([i["id"] for i in data["imported"]], data["repo"]), (["pip"], "owner/shelf"))
        self.assertTrue(all(u.startswith(("https://api.github.com/", "https://raw.githubusercontent.com/"))
                            for u in self.rig.fetched))

    def test_a_github_address_works_a_missing_repo_is_404_and_a_bad_one_400(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/import", {"repo": "owner/none"}), (404, "not_found"))
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/import", {"repo": "https://evil.example/a/b"})[0], 400)
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/import", {"repo": "nonsense"})[0], 400)
        self.rig.repo["https://api.github.com/repos/owner/empty/contents/"] = b"[]"
        self.assertEqual(self.rig.err("POST", "/api/v1/templates/import", {"repo": "https://github.com/owner/empty"}),
                         (404, "not_found"))

    def test_importing_is_audited_and_runs_nothing(self):
        self.rig.import_files(**{"pip.json": bot_file("Pip")})
        self.assertEqual(self.rig.events("templates_imported")[-1]["templates"], ["pip"])
        self.assertEqual([b["id"] for b in self.rig.crew.bots.list()], ["chief"])     # importing makes no bot


# ---------------------------------------------------------------- export

class ExportTests(unittest.TestCase):
    def setUp(self):
        self.rig = TemplatesRig()

    def test_a_template_exports_as_its_own_file(self):
        answer = self.rig.call("GET", "/api/v1/templates/cram/export")
        self.assertEqual((answer.status, answer.content_type), (200, "application/json"))
        self.assertIn('filename="cram.json"', answer.headers["Content-Disposition"])
        data = json.loads(answer.body)
        self.assertEqual((data["format"], data["kind"], data["name"]), (1, "bot", "Cram"))
        starter = json.loads((paths.REPO_ROOT / "templates/bots/cram.json").read_text())
        for key in ("id", "blurb", "soul", "tools", "try"):
            self.assertEqual(data[key], starter[key], key)

    def test_a_bot_you_built_exports_and_the_file_loads_back_as_the_same_bot(self):
        self.rig.bot("Wren", "drafts blog posts", tools="files", personality="You draft posts.")
        self.rig.ok("PUT", "/api/v1/bots/wren", {"permissions": {"ask_first": ["write_file"]},
                                                 "identity": {"avatar": {"shape": "square"}}})
        self.rig.crew.files.add_skill("wren", "tone", "---\nname: tone\ndescription: the voice\n---\n# Tone\nWarm.",
                                      source="test")
        self.rig.crew.routines.add(bot="wren", text="Draft Monday's post", schedule={"kind": "daily", "at": "07:00"})
        self.rig.crew.files.save_memory("wren", "PRIVATE MEMORY", by="test")
        answer = self.rig.call("GET", "/api/v1/templates/wren/export?from=bot")
        self.assertEqual(answer.status, 200)
        data = json.loads(answer.body)
        self.assertEqual((data["kind"], data["id"], data["name"], data["blurb"]),
                         ("bot", "wren", "Wren", "drafts blog posts"))
        self.assertEqual((data["tools"], data["ask_first"], data["avatar"]["shape"]),
                         (["list_files", "read_file", "write_file"], ["write_file"], "square"))
        self.assertEqual([s["name"] for s in data["skills"]], ["tone"])
        self.assertEqual(data["routines"][0]["schedule"], {"kind": "daily", "at": "07:00"})
        self.assertNotIn("PRIVATE MEMORY", answer.body.decode())          # memory stays with its owner
        # share it, import it on "another install", load it
        other = TemplatesRig()
        other.import_files(**{"wren.json": answer.body.decode()})
        other.ok("POST", "/api/v1/templates/wren/load", {})
        twin = other.crew.bots.get("wren")
        self.assertEqual((twin["personality"], twin["tools"]), ("You draft posts.", ["list_files", "read_file", "write_file"]))
        self.assertEqual(other.crew.files.settings("wren")["permissions"]["ask_first"], ["write_file"])
        self.assertFalse(other.crew.routines.list("wren")[0]["enabled"])

    def test_the_whole_team_you_built_exports_with_its_playbooks(self):
        self.rig.ok("POST", "/api/v1/templates/app-workshop/load", {})
        answer = self.rig.call("GET", "/api/v1/templates/team/export?from=team")
        self.assertEqual(answer.status, 200)
        data = json.loads(answer.body)
        self.assertEqual((data["kind"], [b["name"] for b in data["bots"]]), ("team", ["Blueprint", "Forge", "Lens"]))
        self.assertEqual([p["title"] for p in data["playbooks"]], ["Bug hunt", "New feature", "Pre-release check"])
        self.assertEqual(data["playbooks"][1]["steps"][0], "Hand the request to @blueprint and ask for a short spec "
                                                          "and a task list.")
        other = TemplatesRig()
        other.import_files(**{"crew.json": answer.body.decode()})
        made = other.ok("POST", "/api/v1/templates/my-crew/load", {})
        self.assertEqual((made["created"], len(made["playbooks"])), (["blueprint", "forge", "lens"], 3))

    def test_exporting_what_cannot_be_shared_says_why(self):
        self.assertEqual(self.rig.err("GET", "/api/v1/templates/team/export?from=team"), (404, "not_found"))   # no bots
        self.assertEqual(self.rig.err("GET", "/api/v1/templates/chief/export?from=bot")[0], 400)               # the chief
        self.assertEqual(self.rig.err("GET", "/api/v1/templates/ghost/export?from=bot"), (404, "not_found"))
        self.assertEqual(self.rig.err("GET", "/api/v1/templates/roam/export?from=elsewhere")[0], 400)


if __name__ == "__main__":
    unittest.main()
