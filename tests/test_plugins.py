"""Hermes-parity Phase 1 tests: the plugin registry (load, list, switch on/off), local data-only
plugins, the skill library, and the API routes for both.

No real brain, no network, no owner data: everything lives in a temporary folder.
Run:  python3 -m unittest tests.test_plugins -v
"""

import json
import unittest

from tests.test_bot_settings import SettingsRig, skill_md
from tolkienai.plugins import Plugin, PluginError, Status, route
from tolkienai.plugins.skills import LIBRARY_DIR, SkillLibrary
from tolkienai.web.plugin_routes import PluginRouter


def _hello(app, req, node, match):
    return {"hello": match.group(1)}


class Demo(Plugin):
    id = "demo"
    name = "Demo"
    category = "tools"
    summary = "A plugin for the tests."

    def routes(self):
        return [route("GET", r"/api/v1/demo/([a-z]+)", "chat", _hello)]


class Keyed(Plugin):
    id = "keyed"
    name = "Keyed"
    category = "media"
    needs_secrets = ("KEYED_API_KEY",)


class Broken(Plugin):
    id = "broken"
    name = "Broken"

    def status(self):
        raise RuntimeError("boom")


class OnByDefault(Plugin):
    id = "always"
    name = "Always"
    default_enabled = True


def plugin_rig(*classes):
    rig = SettingsRig(["ok"])
    rig.app.router = PluginRouter(rig.app, builtins=list(classes or (Demo, Keyed, Broken, OnByDefault)))
    rig.app.plugins = rig.app.router.registry
    return rig


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.rig = plugin_rig()
        self.reg = self.rig.app.plugins

    def test_plugins_load_off_unless_they_say_otherwise(self):
        listing = self.rig.ok("GET", "/api/v1/plugins")
        by_id = {p["id"]: p for p in listing["plugins"]}
        self.assertEqual(list(by_id), ["demo", "keyed", "broken", "always"])
        self.assertEqual({k: v["enabled"] for k, v in by_id.items()},
                         {"demo": False, "keyed": False, "broken": False, "always": True})
        self.assertEqual(listing["counts"]["enabled"], 1)
        self.assertIn("tools", listing["categories"])

    def test_a_missing_key_is_not_configured_never_an_error(self):
        keyed = self.reg.view(self.reg.get("keyed"))
        self.assertEqual(keyed["state"], "not_configured")
        self.assertIn("KEYED_API_KEY", keyed["detail"])
        self.assertEqual(keyed["secrets_present"], [])
        broken = self.reg.view(self.reg.get("broken"))          # a failing status check is reported, not raised
        self.assertEqual(broken["state"], "error")

    def test_switching_on_and_off_is_remembered_and_audited(self):
        on = self.rig.ok("POST", "/api/v1/plugins/demo/enable")
        self.assertTrue(on["plugin"]["enabled"])
        state = json.loads(self.reg.state_file.read_text())
        self.assertTrue(state["plugins"]["demo"]["enabled"])
        self.assertTrue(state["plugins"]["demo"]["by"].startswith("node:"))
        off = self.rig.ok("POST", "/api/v1/plugins/always/disable")
        self.assertFalse(off["plugin"]["enabled"])
        events = [(r["event"], r.get("plugin")) for r in self.rig.events() if r["event"].startswith("plugin_")]
        self.assertEqual(events, [("plugin_enabled", "demo"), ("plugin_disabled", "always")])

    def test_a_plugins_routes_answer_only_while_it_is_on(self):
        self.assertEqual(self.rig.err("GET", "/api/v1/demo/abc"), (409, "conflict"))
        self.rig.ok("POST", "/api/v1/plugins/demo/enable")
        self.assertEqual(self.rig.ok("GET", "/api/v1/demo/abc")["hello"], "abc")
        self.assertEqual(self.rig.err("POST", "/api/v1/demo/abc"), (405, "bad_request"))

    def test_who_may_call_what(self):
        self.assertEqual(self.rig.err("GET", "/api/v1/plugins", token=None), (401, "unauthorized"))
        self.rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(self.rig.call("GET", "/api/v1/plugins").status, 200)
        self.assertEqual(self.rig.err("POST", "/api/v1/plugins/demo/enable"), (403, "forbidden"))
        self.rig.pair("Status only", capabilities=["status"])
        self.assertEqual(self.rig.err("GET", "/api/v1/plugins"), (403, "forbidden"))

    def test_unknown_plugin_is_not_found(self):
        self.assertEqual(self.rig.err("GET", "/api/v1/plugins/nope"), (404, "not_found"))
        self.assertEqual(self.rig.err("POST", "/api/v1/plugins/nope/enable"), (404, "not_found"))
        detail = self.rig.ok("GET", "/api/v1/plugins/demo")["plugin"]
        self.assertEqual(detail["routes"], [r"GET /api/v1/demo/([a-z]+)"])

    def test_one_broken_plugin_class_never_stops_the_others(self):
        class Bad(Plugin):
            id = "BAD ID"
        rig = plugin_rig(Demo, Bad)
        listing = rig.ok("GET", "/api/v1/plugins")
        self.assertEqual([p["id"] for p in listing["plugins"]], ["demo"])
        self.assertTrue(any("BAD ID" in p for p in listing["problems"]))

    def test_the_service_ships_its_builtins_through_the_catalog(self):
        from tolkienai.plugins import catalog
        ids = [cls.id for cls in catalog.builtins()]
        self.assertEqual(len(ids), len(set(ids)))


class LocalPluginTests(unittest.TestCase):
    def setUp(self):
        self.rig = plugin_rig(Demo)
        self.reg = self.rig.app.plugins
        self.root = self.reg.local_dir

    def make(self, folder, manifest, skills=()):
        path = self.root / folder
        path.mkdir(parents=True)
        (path / "plugin.json").write_text(json.dumps(manifest))
        for name, desc in skills:
            (path / "skills" / name).mkdir(parents=True)
            (path / "skills" / name / "SKILL.md").write_bytes(skill_md(name, desc))
        self.reg._local_cache = (0.0, {}, [])

    def test_a_data_plugin_is_loaded_and_carries_skills(self):
        self.make("garden", {"id": "garden", "name": "Garden pack", "category": "skills"},
                  skills=[("plant-care", "watering and repotting houseplants")])
        listing = self.rig.ok("GET", "/api/v1/plugins")
        garden = next(p for p in listing["plugins"] if p["id"] == "garden")
        self.assertEqual((garden["tier"], garden["enabled"]), ("local", False))
        skill = next(s for s in self.rig.ok("GET", "/api/v1/skills")["skills"] if s["name"] == "plant-care")
        self.assertEqual((skill["origin"], skill["available"]), ("plugin:garden", False))
        self.rig.ok("POST", "/api/v1/plugins/garden/enable")
        skill = next(s for s in self.rig.ok("GET", "/api/v1/skills")["skills"] if s["name"] == "plant-care")
        self.assertTrue(skill["available"])

    def test_code_bad_ids_and_name_clashes_are_refused_and_listed(self):
        self.make("runner", {"id": "runner", "name": "Runner", "module": "evil.py"})
        self.make("mismatch", {"id": "other", "name": "X"})
        self.make("demo", {"id": "demo", "name": "Fake demo"})
        (self.root / "nojson").mkdir()
        self.reg._local_cache = (0.0, {}, [])
        listing = self.rig.ok("GET", "/api/v1/plugins")
        self.assertEqual([p["id"] for p in listing["plugins"]], ["demo"])
        problems = " | ".join(listing["problems"])
        for words in ("data only", "must match the folder", "already a built-in", "no plugin.json"):
            self.assertIn(words, problems)


class SkillLibraryTests(unittest.TestCase):
    def setUp(self):
        self.rig = plugin_rig(Demo)
        self.rig.bot("Wren", "drafts blog posts")

    def test_the_shipped_library_is_listed_with_descriptions(self):
        skills = {s["name"]: s for s in self.rig.ok("GET", "/api/v1/skills")["skills"]}
        shipped = {p.name for p in LIBRARY_DIR.iterdir() if (p / "SKILL.md").is_file()}
        self.assertTrue(shipped and shipped <= set(skills))
        for name in shipped:
            self.assertEqual(skills[name]["origin"], "library")
            self.assertTrue(skills[name]["description"])

    def test_the_owners_own_skill_wins_over_the_library(self):
        own = self.rig.app.plugins.host.home / "skills" / "plain-summary"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_bytes(skill_md("plain-summary", "my own way of summarising"))
        one = self.rig.ok("GET", "/api/v1/skills/plain-summary")["skill"]
        self.assertEqual((one["origin"], one["shadows"]), ("owner", ["library"]))
        self.assertIn("my own way", one["text"])

    def test_install_copies_a_skill_into_a_bot_and_it_shows_as_installed(self):
        done = self.rig.ok("POST", "/api/v1/skills/step-checklist/install", {"bot": "wren"})
        self.assertTrue(done["new"])
        self.assertEqual(done["skill"]["source"], "library:library")
        mine = self.rig.ok("GET", "/api/v1/bots/wren/skills/step-checklist")
        self.assertIn("Step checklist", mine["skill"]["text"])
        listed = {s["name"]: s for s in self.rig.ok("GET", "/api/v1/skills?bot=wren")["skills"]}
        self.assertEqual(listed["step-checklist"]["installed_in"], ["wren"])
        self.assertTrue(listed["step-checklist"]["installed"])
        self.assertFalse(listed["plain-summary"]["installed"])
        self.assertIn("skill_installed", [r["event"] for r in self.rig.events()])

    def test_install_refusals(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/skills/step-checklist/install", {}), (400, "bad_request"))
        self.assertEqual(self.rig.err("POST", "/api/v1/skills/nope/install", {"bot": "wren"}), (404, "not_found"))
        self.assertEqual(self.rig.err("POST", "/api/v1/skills/step-checklist/install", {"bot": "ghost"}),
                         (404, "not_found"))
        self.assertEqual(self.rig.err("GET", "/api/v1/skills?bot=ghost"), (404, "not_found"))

    def test_library_get_refuses_odd_names(self):
        lib = SkillLibrary(self.rig.app.plugins)
        with self.assertRaises(PluginError):
            lib.get("...")


if __name__ == "__main__":
    unittest.main()


class ContractTests(unittest.TestCase):
    def test_every_plugin_route_is_written_in_the_contract(self):
        import re
        from tolkienai import paths
        from tolkienai.plugins import catalog
        from tolkienai.web.plugin_routes import CORE_ROUTES
        from tolkienai.web.settings_routes import SETTINGS_ROUTES
        doc = (paths.REPO_ROOT / "docs" / "API-CONTRACT.md").read_text(encoding="utf-8")
        # /relay/v1/... is the Android relay's own namespace (outside /api/, see docs/PHONE-SETUP.md and
        # the §29 contract entry) — included here too so every registered route is still checked.
        written = {re.sub(r"\{[^}]*\}", "{}", m)
                   for m in re.findall(r"`((?:GET|POST|PUT|PATCH|DELETE) (?:/api|/relay)/[^`\s\[?]+)", doc)}
        rig = SettingsRig()
        table = list(CORE_ROUTES) + list(SETTINGS_ROUTES)
        for cls in catalog.builtins():
            table.extend(cls(rig.app.plugins.host).routes())
        for r in table:
            path = re.sub(r"\((?:[^()]|\([^()]*\))*\)", "{}", r.pattern.pattern.strip("^$"))
            options = [path]
            last = re.findall(r"\(([a-z|/-]+)\)\$?$", r.pattern.pattern)
            if last and "|" in last[0]:
                options = [path[: path.rfind("{}")] + word for word in last[0].split("|")]
            for option in options:
                self.assertIn(f"{r.method} {option}", written, f"{r.method} {option} is not in docs/API-CONTRACT.md")
