"""Export a conversation as JSON, Markdown or HTML, optionally redacted (0.6.0 feature set: /save).

Redacting removes the service's own secret values (as everywhere), and also
anything that looks like an e-mail address, a phone number, a long card- or
account-like number, an API key or a bearer token — so an export can be shared.
The HTML is a single self-contained page with every message escaped: nothing in
a conversation can run when the page is opened.
"""

from __future__ import annotations

import html
import json
import re
import time
from typing import Callable

FORMATS = ("json", "md", "html")
_PATTERNS = (
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "[email]"),
    (re.compile(r"\b(?:sk|pk|rk|ghp|gho|xox[abp]|AIza)[-_A-Za-z0-9]{12,}\b"), "[key]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer [token]"),
    (re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)"), "[number]"),
    (re.compile(r"(?<![\w])\+?\d[\d ().-]{7,}\d(?![\w])"), "[phone]"),
)


def redactor(secret_redact: Callable[[str], str] | None = None) -> Callable[[str], str]:
    def clean(text: str) -> str:
        text = secret_redact(text) if secret_redact else text
        for pattern, mark in _PATTERNS:
            text = pattern.sub(mark, text)
        return text
    return clean


def export(session: dict, fmt: str, *, redact: Callable[[str], str] | None = None,
           redacted: bool | None = None) -> tuple[bytes, str]:
    """(bytes, content type). `redact` is applied to every message text and the title; `redacted` is what the
    export says about itself (default: whether `redact` was given)."""
    redacted = (redact is not None) if redacted is None else redacted
    if fmt not in FORMATS:
        raise ValueError(f"format is one of {', '.join(FORMATS)}")
    clean = redact or (lambda t: t)
    title = clean(session.get("title") or session.get("id") or "conversation")
    messages = [{"role": m.get("role"), "at": m.get("at"), "text": clean(m.get("text") or ""),
                 **({"brain": m["brain"]} if m.get("brain") else {})}
                for m in session.get("messages") or [] if m.get("text")]
    meta = {"session": session.get("id"), "title": title, "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "redacted": redacted, "messages": len(messages)}
    if fmt == "json":
        return json.dumps({**meta, "conversation": messages}, indent=2, ensure_ascii=False).encode(), \
            "application/json"
    if fmt == "md":
        lines = [f"# {title}", "", f"_Exported from TolkienAI · {meta['exported_at']}"
                 + (" · redacted" if redacted else "") + "_", ""]
        for m in messages:
            who = "You" if m["role"] == "user" else ("TolkienAI" + (f" ({m['brain']})" if m.get("brain") else ""))
            lines += [f"**{who}** · {m['at'] or ''}", "", m["text"], ""]
        return "\n".join(lines).encode(), "text/markdown; charset=utf-8"
    rows = "\n".join(
        f'<div class="m {"you" if m["role"] == "user" else "bot"}"><div class="who">'
        f'{"You" if m["role"] == "user" else "TolkienAI"} · {html.escape(m["at"] or "")}</div>'
        f'<div class="t">{html.escape(m["text"])}</div></div>' for m in messages)
    page = (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            "<style>body{font:15px/1.5 system-ui,sans-serif;background:#15171a;color:#e8e8e8;max-width:46rem;"
            "margin:2rem auto;padding:0 1rem}.m{margin:1rem 0;padding:.75rem 1rem;border-radius:10px;"
            "background:#1e2126}.you{border-left:3px solid #6fb39f}.who{font-size:12px;opacity:.7}"
            ".t{white-space:pre-wrap}</style></head><body>"
            f"<h1>{html.escape(title)}</h1><p>Exported from TolkienAI · {html.escape(meta['exported_at'])}"
            f"{' · redacted' if redacted else ''}</p>{rows}</body></html>")
    return page.encode(), "text/html; charset=utf-8"
