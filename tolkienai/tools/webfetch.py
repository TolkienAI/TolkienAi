"""Web fetch: read a page, nothing more.

By construction this can only send a plain GET:
* there is no way to pass a method, a body, form fields, headers, cookies or
  credentials — the function takes a URL and nothing else;
* no cookies are kept between requests; a URL carrying a username/password is
  refused; a page that answers "log in first" is reported as such, not worked
  around;
* only http/https, only public internet addresses — never this machine, the
  home network or the tailnet — and the connection goes to the exact address
  that was checked;
* redirects are followed a few times, each one re-checked the same way;
* the download is size-capped and HTML is reduced to readable text.
Standard library only.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import urllib.parse
from html.parser import HTMLParser

USER_AGENT = "TolkienAI/0 (personal read-only page fetcher)"
_URL = re.compile(r"https?://[^\s<>\"'`\]\[)(]+", re.I)
_BARE = re.compile(r"(?<![\w@/.-])((?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s<>\"'`\]\[)(]*)?)", re.I)
_TEXTUAL = ("text/", "application/json", "application/xml", "application/xhtml+xml", "application/rss+xml",
            "application/atom+xml")


class FetchRefused(Exception):
    """Refused by design, before anything was sent."""


class FetchFailed(Exception):
    """The request was sent (or attempted) and did not produce a readable page."""


def normalise(url: str) -> str:
    """Canonical form used to compare a URL with the ones the owner linked."""
    parts = urllib.parse.urlsplit(url.strip())
    host = (parts.hostname or "").lower().rstrip(".")
    port = f":{parts.port}" if parts.port and parts.port != {"http": 80, "https": 443}.get(parts.scheme.lower()) else ""
    return urllib.parse.urlunsplit((parts.scheme.lower(), host + port, parts.path or "/", parts.query, ""))


def linked_urls(texts: list[str]) -> set[str]:
    """Every URL the owner actually wrote, in canonical form."""
    found: set[str] = set()
    for text in texts:
        for raw in _URL.findall(text or ""):
            try:
                found.add(normalise(raw.rstrip(".,;:!?")))
            except ValueError:
                pass
        for raw in _BARE.findall(_URL.sub(" ", text or "")):
            for scheme in ("https://", "http://"):
                try:
                    found.add(normalise(scheme + raw.rstrip(".,;:!?")))
                except ValueError:
                    pass
    return found


def check_url(url) -> urllib.parse.SplitResult:
    if not isinstance(url, str) or not url.strip():
        raise FetchRefused("a URL is required")
    if any(ch <= " " or ch == "\x7f" for ch in url.strip()):
        raise FetchRefused("that URL contains spaces or control characters — refused")
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise FetchRefused("that is not a valid URL") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise FetchRefused(f"only http and https pages can be read (not {parts.scheme or 'no scheme'}://)")
    if parts.username is not None or parts.password is not None:
        raise FetchRefused("URLs carrying a username or password are refused — this tool never logs in")
    if not parts.hostname:
        raise FetchRefused("that URL has no host")
    return parts


_PRIVATE_NAMES = ("localhost", ".localhost", ".local", ".internal", ".lan", ".home.arpa", ".ts.net")
_OFF_LIMITS = ("is not a public internet address (this machine, the home network and the tailnet are "
               "off limits to web fetch)")


def refuse_if_plainly_private(url: str, allow_private: bool = False) -> None:
    """Refuse addresses that are private on their face — without a DNS lookup, so
    nothing is sent and the owner is never asked to approve something that could
    not be fetched anyway. (Names are checked again, after DNS, in fetch().)"""
    host = (check_url(url).hostname or "").lower().rstrip(".")
    if allow_private:
        return
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or any(host == n or host.endswith(n) for n in _PRIVATE_NAMES):
            raise FetchRefused(f"{host} {_OFF_LIMITS}") from None
        return
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if not ip.is_global:
        raise FetchRefused(f"{host} {_OFF_LIMITS}")


def _public_address(host: str, port: int, allow_private: bool) -> str:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise FetchFailed(f"could not find the host {host!r}") from None
    addresses = [info[4][0] for info in infos]
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global and not allow_private:
            raise FetchRefused(f"{host} {_OFF_LIMITS}")
    return addresses[0]


class _Pinned(http.client.HTTPConnection):
    """Connects to the address that was vetted, whatever DNS says a moment later."""

    def __init__(self, host, port, address, timeout, tls: ssl.SSLContext | None):
        super().__init__(host, port, timeout=timeout)
        self._address, self._tls = address, tls

    def connect(self):
        self.sock = socket.create_connection((self._address, self.port), self.timeout)
        if self._tls is not None:
            self.sock = self._tls.wrap_socket(self.sock, server_hostname=self.host)


class _Text(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "template", "head", "iframe", "form", "nav"}
    _BREAK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
              "header", "footer", "blockquote", "pre", "table", "ul", "ol", "dd", "dt", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag in self._SKIP:
            self._skip += 1
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.out.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        pass  # keep whatever was readable so far
    lines = [re.sub(r"[ \t\r\f\v\xa0]+", " ", ln).strip() for ln in "".join(parser.out).split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return re.sub(r"\s+", " ", parser.title).strip(), text


class WebFetcher:
    def __init__(self, cfg: dict | None = None, *, allow_private_for_tests: bool = False):
        cfg = cfg or {}
        self.timeout_s = float(cfg.get("timeout_s", 20))
        self.max_bytes = int(cfg.get("max_bytes", 2_000_000))
        self.max_text_chars = int(cfg.get("max_text_chars", 20000))
        self.max_redirects = int(cfg.get("max_redirects", 5))
        self._allow_private = allow_private_for_tests
        self._tls = ssl.create_default_context()

    def refuse_if_plainly_private(self, url: str) -> None:
        refuse_if_plainly_private(url, self._allow_private)

    def fetch(self, url: str) -> dict:
        """GET `url`. There is deliberately no other parameter."""
        hops = []
        current = url.strip() if isinstance(url, str) else url
        for _ in range(self.max_redirects + 1):
            parts = check_url(current)
            scheme = parts.scheme.lower()
            if hops and scheme == "http" and hops[0].startswith("https://"):
                raise FetchRefused("the page redirected from https to plain http — refused")
            port = parts.port or (443 if scheme == "https" else 80)
            address = _public_address(parts.hostname, port, self._allow_private)
            target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            conn = _Pinned(parts.hostname, port, address, self.timeout_s, self._tls if scheme == "https" else None)
            try:
                conn.request("GET", target, headers={
                    "User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9,*/*;q=0.5",
                    "Accept-Encoding": "identity", "Connection": "close"})
                resp = conn.getresponse()
                hops.append(current)
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.getheader("Location")
                    if not location:
                        raise FetchFailed(f"the page redirected (HTTP {resp.status}) without saying where")
                    current = urllib.parse.urljoin(current, location)
                    continue
                if resp.status in (401, 403, 407):
                    raise FetchFailed(f"the page wants a login or denies access (HTTP {resp.status}). "
                                      "This tool cannot log in.")
                if resp.status >= 400:
                    raise FetchFailed(f"the site answered HTTP {resp.status} {resp.reason}")
                ctype = (resp.getheader("Content-Type") or "").lower()
                body = resp.read(self.max_bytes + 1)
            except (OSError, http.client.HTTPException) as exc:
                raise FetchFailed(f"could not read the page ({exc.__class__.__name__}: {exc})") from None
            finally:
                conn.close()
            return self._readable(current, hops, resp.status, ctype, body)
        raise FetchFailed(f"too many redirects (more than {self.max_redirects})")

    def _readable(self, final_url: str, hops: list[str], status: int, ctype: str, body: bytes) -> dict:
        cut = len(body) > self.max_bytes
        body = body[: self.max_bytes]
        info = {"url": final_url, "http_status": status, "content_type": ctype or "not stated",
                "bytes": len(body), "redirected_from": hops[:-1] or None}
        if not any(ctype.startswith(t) for t in _TEXTUAL) or b"\x00" in body[:2048]:
            # Behaviour rail: an input that cannot be read is reported, not guessed at.
            return {**info, "readable": False,
                    "note": "This is not a readable text page (it looks like a file or media). "
                            "Its contents cannot be read here; do not guess what it shows."}
        match = re.search(r"charset=([\w.-]+)", ctype)
        try:
            raw = body.decode(match.group(1) if match else "utf-8", errors="replace")
        except LookupError:
            raw = body.decode("utf-8", errors="replace")
        title, text = html_to_text(raw) if "html" in ctype else ("", raw.strip())
        text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
        shown = text[: self.max_text_chars]
        return {**info, "readable": True, "title": title, "text": shown,
                "truncated": cut or len(text) > len(shown), "text_chars": len(text)}
