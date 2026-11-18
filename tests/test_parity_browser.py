"""Hermes-parity Phase 2, item 8: the browser tool (plain text browser; opens follow web_fetch's rule, every
form submission asks the owner). No network: a stand-in transport plays the websites.

Run:  python3 -m unittest tests.test_parity_browser -v
"""

import threading
import time
import unittest
import urllib.parse

from tests.test_bot_settings import SettingsRig
from tolkienai.brains import ToolCall
from tolkienai.plugins.browser import parse_page
from tolkienai.tools import ToolContext

HOME = """<html><head><title>Recipes</title></head><body>
<h1>Recipes</h1><p>Soup of the day.</p>
<a href="/soup">Soup</a> <a href="https://other.example/x">Elsewhere</a> <a href="javascript:void(0)">js</a>
<form action="/search" method="get"><input name="q" value=""><input type="hidden" name="lang" value="en">
<select name="sort"><option value="new">new</option><option value="top">top</option></select>
<input type="submit" value="Go"></form>
<form action="/login" method="post"><input name="user"><input type="password" name="pw"></form>
<form action="http://plain.example/post" method="post"><input name="note"></form>
<script>document.write('<a href="/hidden">x</a>')</script>
</body></html>"""


class Sites:
    def __init__(self):
        self.calls = []
        self.pages = {"https://food.example/": (200, HOME),
                      "https://food.example/soup": (200, "<title>Soup</title><p>Leek soup.</p>"),
                      "https://food.example/old": (301, "https://food.example/soup"),
                      "https://food.example/down": (302, "http://food.example/plain")}

    def __call__(self, method, url, body):
        self.calls.append((method, url, body))
        if url.startswith("https://food.example/search"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            return 200, {"content-type": "text/html"}, f"<title>Results</title><p>found {q['q'][0]}</p>".encode()
        status, text = self.pages.get(url, (404, ""))
        if status in (301, 302):
            return status, {"location": text}, b""
        return status, {"content-type": "text/html; charset=utf-8"}, text.encode()


def rig_on():
    rig = SettingsRig()
    rig.ok("POST", "/api/v1/plugins/browser/enable")
    rig.browser = rig.app.plugins.get("browser")
    rig.sites = Sites()
    rig.browser.engine.transport = rig.sites
    return rig


def use(rig, args, owner_says=("look at https://food.example/",), session="web", allowed=None):
    ctx = ToolContext(session_id=session, turn_id="t1", door_name="web", brain="gemini",
                      owner_texts=list(owner_says), allowed_tools=allowed)
    result = rig.gate.execute(ToolCall("c1", "browser", args), ctx)
    return result.status, result.content


def decide_when_asked(rig, approve, box):
    def work():
        deadline = time.time() + 10
        while time.time() < deadline:
            pending = rig.queue.list()
            if pending:
                box["asked"] = pending[0]
                rig.queue.decide(pending[0]["id"], approve, by="test-owner")
                return
            time.sleep(0.02)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


class BrowserTests(unittest.TestCase):
    def test_a_linked_page_opens_at_once_with_its_links_and_forms(self):
        rig = rig_on()
        status, page = use(rig, {"action": "open", "url": "https://food.example/"})
        self.assertEqual((status, page["title"]), ("ok", "Recipes"))
        self.assertIn("Soup of the day.", page["text"])
        self.assertEqual([l["url"] for l in page["links"]], ["https://food.example/soup", "https://other.example/x"])
        search = page["forms"][0]
        self.assertEqual((search["method"], search["action"]), ("GET", "https://food.example/search"))
        self.assertEqual([f["name"] for f in search["fields"]], ["q", "lang", "sort"])
        self.assertNotIn("value", search["fields"][1])                          # hidden values are not shown
        self.assertIn("untrusted", page["note"])
        self.assertEqual(rig.queue.list(include_closed=True), [])                 # nothing was asked

    def test_any_other_address_asks_the_owner_first(self):
        rig = rig_on()
        use(rig, {"action": "open", "url": "https://food.example/"})
        box = {}
        decide_when_asked(rig, False, box)
        status, content = use(rig, {"action": "click", "link": 0})          # /soup was not linked by the owner
        self.assertEqual(status, "denied")
        self.assertIn("browser: GET https://food.example/soup", box["asked"]["action"])
        self.assertEqual(len(rig.sites.calls), 1)                              # nothing was fetched
        decide_when_asked(rig, True, box)
        status, page = use(rig, {"action": "click", "link": 0})
        self.assertEqual((status, page["title"]), ("ok", "Soup"))
        status, back = use(rig, {"action": "back"})
        self.assertEqual(back["title"], "Recipes")

    def test_fill_sends_nothing_and_submit_always_asks_showing_every_field(self):
        rig = rig_on()
        use(rig, {"action": "open", "url": "https://food.example/"})
        status, filled = use(rig, {"action": "fill", "form": 0, "fields": {"q": "leek", "sort": "top"}})
        self.assertEqual((status, filled["filled"]), ("ok", ["q", "sort"]))
        self.assertEqual(len(rig.sites.calls), 1)
        self.assertEqual(use(rig, {"action": "fill", "form": 0, "fields": {"sort": "worst"}})[0], "refused")
        self.assertEqual(use(rig, {"action": "fill", "form": 0, "fields": {"nope": "x"}})[0], "refused")
        box = {}
        decide_when_asked(rig, True, box)
        status, result = use(rig, {"action": "submit", "form": 0, "reason": "find leek soup"})
        self.assertEqual((status, result["text"]), ("ok", "found leek"))
        self.assertIn("submit form GET https://food.example/search with q='leek', lang='en', sort='top'",
                      box["asked"]["action"])
        self.assertEqual(box["asked"]["agent_reason"], "find leek soup")

    def test_password_forms_and_https_to_http_forms_are_refused_outright(self):
        rig = rig_on()
        use(rig, {"action": "open", "url": "https://food.example/"})
        status, content = use(rig, {"action": "submit", "form": 1})
        self.assertEqual(status, "refused")
        self.assertIn("cannot log in", content["error"])
        status, content = use(rig, {"action": "submit", "form": 2})
        self.assertIn("unencrypted", content["error"])
        self.assertEqual(rig.queue.list(include_closed=True), [])

    def test_private_addresses_and_https_to_http_redirects_are_refused(self):
        rig = rig_on()
        for url in ("http://192.168.1.10/", "http://localhost/", "file:///etc/passwd"):
            status, _ = use(rig, {"action": "open", "url": url}, owner_says=[url])
            self.assertEqual(status, "refused", url)
        status, content = use(rig, {"action": "open", "url": "https://food.example/down"},
                              owner_says=["https://food.example/down"])
        self.assertEqual(status, "refused")
        self.assertIn("https to plain http", content["error"])
        status, page = use(rig, {"action": "open", "url": "https://food.example/old"},
                           owner_says=["https://food.example/old"])
        self.assertEqual((status, page["url"]), ("ok", "https://food.example/soup"))

    def test_offered_only_while_on_and_never_to_a_bot(self):
        rig = rig_on()
        self.assertIn("browser", [s.name for s in rig.gate.specs()])
        self.assertEqual(use(rig, {"action": "open", "url": "https://food.example/"},
                             allowed=frozenset({"web_fetch"}))[0], "refused")
        rig.ok("POST", "/api/v1/plugins/browser/disable")
        self.assertNotIn("browser", [s.name for s in rig.gate.specs()])
        status, content = use(rig, {"action": "open", "url": "https://food.example/"})
        self.assertEqual(status, "refused")
        self.assertIn("no tool called", content["error"])

    def test_every_step_is_in_the_audit_log(self):
        rig = rig_on()
        use(rig, {"action": "open", "url": "https://food.example/"})
        calls = [r for r in rig.events("tool_call") if r["tool"] == "browser"]
        self.assertEqual(calls[-1]["action"], "browser: open https://food.example/")
        self.assertEqual([r["status"] for r in rig.events("tool_result") if r["tool"] == "browser"], ["ok"])

    def test_bad_steps_are_refused_in_plain_words(self):
        rig = rig_on()
        self.assertIn("No page is open", use(rig, {"action": "read"})[1]["error"])
        self.assertEqual(use(rig, {"action": "jump"})[0], "refused")
        use(rig, {"action": "open", "url": "https://food.example/"})
        self.assertEqual(use(rig, {"action": "click", "link": 99})[0], "refused")
        self.assertEqual(use(rig, {"action": "click", "link": 0, "method": "POST"})[0], "refused")   # unknown arg


class ParserTests(unittest.TestCase):
    def test_scripts_are_not_read_and_relative_links_resolve(self):
        page = parse_page("https://a.example/dir/page", '<base href="/root/"><a href="x">X</a>'
                                                         '<script><a href="/hidden">h</a></script>')
        self.assertEqual([l["url"] for l in page["links"]], ["https://a.example/root/x"])


if __name__ == "__main__":
    unittest.main()
