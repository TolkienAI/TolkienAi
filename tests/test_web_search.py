"""web_search tests. No network: the provider's page is a stand-in.

Run:  python3 -m unittest tests.test_web_search -v
"""

import os
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("TOLKIENAI_HOME", _TMP.name)

from pathlib import Path  # noqa: E402

from tolkienai import config as config_mod  # noqa: E402
from tolkienai.approvals import ApprovalQueue  # noqa: E402
from tolkienai.audit import AuditLog  # noqa: E402
from tolkienai.brains.base import ToolCall  # noqa: E402
from tolkienai.tools import ToolContext, ToolGate  # noqa: E402
from tolkienai.tools.files import Workspace  # noqa: E402
from tolkienai.tools.websearch import SearchFailed, WebSearcher, parse_results  # noqa: E402

PAGE = """
<div class="result results_links results_links_deep web-result result--ad"><h2 class="result__title">
<a class="result__a" href="//duckduckgo.com/y.js?ad_domain=ads.example">Buy stuff</a></h2></div>
<div class="result results_links results_links_deep web-result "><h2 class="result__title">
<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fweather.example%2Fwalla&amp;rut=abc">Walla Walla <b>Weather</b></a></h2>
<a class="result__snippet" href="x">Sunny &amp; 54&deg;F today.</a></div>
<div class="result results_links results_links_deep web-result "><h2 class="result__title">
<a class="result__a" href="https://other.example/wx">Other Forecast</a></h2>
<a class="result__snippet" href="x">Cloudy later.</a></div>
"""


class Stub(WebSearcher):
    def __init__(self, page=None, error=None):
        super().__init__({})
        self.page, self.error, self.queries = page, error, []

    def _page(self, query):
        self.queries.append(query)
        if self.error:
            raise self.error
        return self.page


def gate(searcher, redact=None):
    d = Path(tempfile.mkdtemp(dir=_TMP.name))
    (d / "ws").mkdir()
    cfg = config_mod.load_config(user_file=d / "none.json")
    audit = AuditLog(d / "audit.jsonl")
    return ToolGate(cfg, audit=audit, approvals=ApprovalQueue(d / "a.json", audit=audit),
                    workspace=Workspace(d / "ws"), searcher=searcher, redact=redact)


def run(g, query="walla walla weather"):
    ctx = ToolContext(session_id="s", turn_id="t", door_name="test", brain="fake")
    return g.execute(ToolCall("c1", "web_search", {"query": query}), ctx)


class ParseTests(unittest.TestCase):
    def test_parses_title_url_snippet_and_skips_ads(self):
        got = parse_results(PAGE)
        self.assertEqual(got, [
            {"title": "Walla Walla Weather", "url": "https://weather.example/walla", "snippet": "Sunny & 54°F today."},
            {"title": "Other Forecast", "url": "https://other.example/wx", "snippet": "Cloudy later."}])

    def test_limit(self):
        self.assertEqual(len(parse_results(PAGE, 1)), 1)


class SearcherTests(unittest.TestCase):
    def test_empty_results_is_clean_error(self):
        with self.assertRaisesRegex(SearchFailed, "no results"):
            Stub("<html></html>").search("x")

    def test_blocked_page_is_clean_error(self):
        with self.assertRaisesRegex(SearchFailed, "human check"):
            Stub("<html>anomaly detected</html>").search("x")

    def test_blank_query(self):
        with self.assertRaises(SearchFailed):
            Stub(PAGE).search("   ")

    def test_timeout_and_network_errors_are_clean(self):
        s = WebSearcher({"timeout_s": 1}, host="127.0.0.1:1")  # nothing listens: refused, not a crash
        with self.assertRaises(SearchFailed):
            s.search("x")

        class Slow(WebSearcher):
            def _page(self, q):
                raise SearchFailed("the search timed out after 15s")
        with self.assertRaisesRegex(SearchFailed, "timed out"):
            Slow().search("x")


class GateTests(unittest.TestCase):
    def test_listed_in_specs_with_cap_default(self):
        g = gate(Stub(PAGE))
        self.assertIn("web_search", [s.name for s in g.specs()])
        self.assertEqual(g.searcher.max_results, 8)

    def test_ok_result_is_citable_text(self):
        res = run(gate(Stub(PAGE)))
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.content["count"], 2)
        self.assertIn("https://weather.example/walla", res.content["text"])

    def test_provider_error_returns_error_not_crash(self):
        res = run(gate(Stub(error=SearchFailed("the search timed out after 15s"))))
        self.assertEqual(res.status, "error")
        self.assertIn("timed out", res.content["error"])

    def test_empty_results_via_gate(self):
        res = run(gate(Stub("<html></html>")))
        self.assertEqual(res.status, "error")

    def test_secret_in_query_and_results_is_redacted(self):
        s = Stub(PAGE.replace("Cloudy later.", "key hunter2secret here"))
        g = gate(s, redact=lambda t: t.replace("hunter2secret", "[redacted]"))
        res = run(g, "find hunter2secret")
        self.assertEqual(s.queries, ["find [redacted]"])
        self.assertNotIn("hunter2secret", str(res.content))

    def test_extra_args_refused_and_switch_off_works(self):
        g = gate(Stub(PAGE))
        ctx = ToolContext(session_id="s", turn_id="t", door_name="test", brain="fake")
        self.assertEqual(g.execute(ToolCall("c", "web_search", {"query": "x", "url": "http://a"}), ctx).status, "refused")
        g.switched_off.add("web_search")
        self.assertNotIn("web_search", [s.name for s in g.specs()])
        self.assertEqual(run(g).status, "refused")


if __name__ == "__main__":
    unittest.main()
