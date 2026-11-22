"""Web search: ask a public search engine a question, get titles, links and snippets back.

Read-only by construction: one POST of the query text to one fixed host (DuckDuckGo's keyless HTML
endpoint). The function takes a query and nothing else — no cookies are kept, no headers or addresses
are chosen by the caller, and the result links are only ever *listed*, never opened (reading one is
web_fetch's job, with web_fetch's rules). Standard library only. No key, no signup.
"""

from __future__ import annotations

import html
import http.client
import re
import ssl
import urllib.parse

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) TolkienAI"
HOST = "html.duckduckgo.com"
DEFAULT_RESULTS = 8
MAX_RESULTS = 10
MAX_QUERY_CHARS = 400


class SearchFailed(Exception):
    """The search could not be done; the message is safe to show the owner."""


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", fragment))).strip()


def _real_url(href: str) -> str:
    href = html.unescape(href)
    if href.startswith("//"):
        href = "https:" + href
    parts = urllib.parse.urlsplit(href)
    if parts.hostname and parts.hostname.endswith("duckduckgo.com") and parts.path.startswith("/l/"):
        target = urllib.parse.parse_qs(parts.query).get("uddg", [""])[0]
        return target
    return href


_BLOCK = re.compile(r'<div[^>]+class="[^"]*\bresult\b[^"]*"[^>]*>(.*?)(?=<div[^>]+class="[^"]*\bresult\b[^"]*"|\Z)',
                    re.S)
_LINK = re.compile(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_SNIP = re.compile(r'class="result__snippet"[^>]*>(.*?)</(?:a|td|div)>', re.S)


def parse_results(page: str, limit: int = DEFAULT_RESULTS) -> list[dict]:
    """Title, URL and snippet for each organic result in a DuckDuckGo HTML page (ads are skipped)."""
    out: list[dict] = []
    for block in _BLOCK.findall(page):
        if "result--ad" in block[:300] or "result__ad" in block[:300]:
            continue
        link = _LINK.search(block)
        if not link:
            continue
        url = _real_url(link.group(1))
        if not url.startswith(("http://", "https://")) or "duckduckgo.com/y.js" in url:
            continue
        snip = _SNIP.search(block)
        out.append({"title": _text(link.group(2)), "url": url, "snippet": _text(snip.group(1)) if snip else ""})
        if len(out) >= limit:
            break
    return out


class WebSearcher:
    def __init__(self, cfg: dict | None = None, *, host: str = HOST):
        cfg = cfg or {}
        self.timeout_s = float(cfg.get("timeout_s", 15))
        self.max_results = max(1, min(int(cfg.get("max_results", DEFAULT_RESULTS)), MAX_RESULTS))
        self.max_bytes = int(cfg.get("max_bytes", 1_000_000))
        self._host = host
        self._tls = ssl.create_default_context()

    def _page(self, query: str) -> str:
        """The provider's raw answer. Separate so tests can stub the network."""
        conn = http.client.HTTPSConnection(self._host, timeout=self.timeout_s, context=self._tls)
        try:
            conn.request("POST", "/html/", body=urllib.parse.urlencode({"q": query}), headers={
                "User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "text/html", "Accept-Encoding": "identity", "Connection": "close"})
            resp = conn.getresponse()
            if resp.status in (202, 403, 429):
                raise SearchFailed(f"the search provider is blocking or rate-limiting requests (HTTP {resp.status}); "
                                   "try again later")
            if resp.status >= 400:
                raise SearchFailed(f"the search provider answered HTTP {resp.status}")
            return resp.read(self.max_bytes).decode("utf-8", errors="replace")
        except TimeoutError:
            raise SearchFailed(f"the search timed out after {self.timeout_s:g}s") from None
        except (OSError, http.client.HTTPException) as exc:
            raise SearchFailed(f"the search provider could not be reached ({exc.__class__.__name__}: {exc})") from None
        finally:
            conn.close()

    def search(self, query: str, max_results: int | None = None) -> dict:
        query = re.sub(r"\s+", " ", query or "").strip()
        if not query:
            raise SearchFailed("a search query is required")
        query = query[:MAX_QUERY_CHARS]
        limit = max(1, min(int(max_results or self.max_results), MAX_RESULTS))
        page = self._page(query)
        results = parse_results(page, limit)
        if not results:
            if re.search(r"anomaly|captcha|unusual traffic", page, re.I):
                raise SearchFailed("the search provider is asking for a human check (rate-limited); try again later")
            raise SearchFailed("no results found for that query")
        return {"query": query, "provider": "duckduckgo", "count": len(results), "results": results}
